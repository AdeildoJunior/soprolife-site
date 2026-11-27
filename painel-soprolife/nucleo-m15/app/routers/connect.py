"""SoproLife Connect — API da caixa de entrada (CONNECT-01, simulação).

Portões, em ordem, em TODA rota:

1. `M15_CONNECT_ENABLED` (padrão false) ⇒ 404 `connect_disabled`;
2. modo `simulation` com `M15_ENV=prod` ⇒ 404 (simulação nunca em produção);
3. chaves da simulação ausentes/curtas ⇒ 503;
4. RBAC existente: caixa de entrada exige `operacional`; status e entrada
   simulada exigem `admin`; métricas exigem `gestor`. Marca `eeglife` usa a
   mesma regra do servidor que protege a Central EEG (`can_access_eeg`).

O estado vive em `app.state.connect_engine` (memória do processo): reiniciar a
API apaga a simulação. Não existe rota pública, webhook Meta ou envio real.
O receptor oficial `/integrations/whatsapp/*` não é tocado.
"""
from __future__ import annotations

import json
import threading
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..config import get_settings
from ..connect import build_simulation
from ..connect.adapters import AdapterError
from ..connect.contracts import HandoffReason
from ..connect.directory import CoreDirectory
from ..connect.engine import ConnectError, MEMORY_KEYS, serialize
from ..db import get_db
from ..models import User
from ..security import (ROLE_ADMIN, ROLE_GESTOR, ROLE_OPERACIONAL, can_access_eeg,
                        require_role)

router = APIRouter(prefix="/connect", tags=["connect"])
Tenant = Literal["soprolife", "eeglife"]
# Rotas síncronas rodam em threadpool: o motor em memória é serializado aqui.
_LOCK = threading.RLock()


def _engine(request: Request):
    s = get_settings()
    if not s.connect_enabled or s.env == "prod":
        raise HTTPException(404, "connect_disabled")
    engine = getattr(request.app.state, "connect_engine", None)
    if engine is None:
        secret, key = s.connect_sim_secret, s.connect_identity_key
        if not secret or not key or len(secret.get_secret_value()) < 16 or len(key.get_secret_value()) < 32:
            raise HTTPException(503, "connect_simulation_keys_missing")
        engine = build_simulation(secret.get_secret_value().encode(), key.get_secret_value().encode())
        request.app.state.connect_engine = engine
    return engine


def _tenant(tenant: Tenant, user: User) -> str:
    if tenant == "eeglife" and not can_access_eeg(user):
        raise HTTPException(403, "Permissão insuficiente para a operação EEGLife.")
    return tenant


def _call(fn, *args, **kwargs):
    try:
        with _LOCK:
            return fn(*args, **kwargs)
    except (ConnectError, AdapterError) as exc:
        raise HTTPException(exc.status, exc.code) from None


@router.get("/status")
def status(request: Request, user: User = Depends(require_role(ROLE_ADMIN))):
    engine = _engine(request)
    return {"enabled": True, "mode": "simulation", "persistence": "process_memory",
            "content_retention_hours": engine.retention.total_seconds() / 3600,
            "accounts": [{"tenant": a.tenant, "channel": a.channel.value, "account_id": a.account_id,
                          "adapter": a.adapter} for a in engine.accounts.values()],
            "adapters": {n: {"can_send": a.can_send, "blocked_reason": getattr(a, "blocked_reason", None)}
                         for n, a in engine.adapters.items()},
            "knowledge_base": engine.kb.summary(),
            "whatsapp_receiver": "independente (integrations/whatsapp), não alterado"}


@router.post("/sim/{channel}/{account_id}/inbound")
async def sim_inbound(channel: str, account_id: str, request: Request, db: Session = Depends(get_db),
                      user: User = Depends(require_role(ROLE_ADMIN))):
    engine = _engine(request)
    body = await request.body()
    if len(body) > 64 * 1024:
        raise HTTPException(413, "connect_body_too_large")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "connect_invalid_json") from None
    acc = _call(engine.account, channel, account_id)
    _tenant(acc.tenant, user)
    return _call(engine.receive, channel, account_id, body, dict(request.headers), payload, CoreDirectory(db))


@router.get("/inbox")
def inbox(request: Request, tenant: Tenant = "soprolife",
          user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    return {"tenant": _tenant(tenant, user), "itens": [serialize(c) for c in engine.inbox(tenant)]}


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
                 user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    c = _call(engine.get, _tenant(tenant, user), conversation_id)
    return {**serialize(c, detail=True), "memory": engine.recall(tenant, conversation_id)}


class Handoff(BaseModel):
    reason: Literal["human_requested", "operator_decision", "identity_required", "clinical_question"] = "operator_decision"


class Reply(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    draft_id: str | None = None


class Identity(BaseModel):
    person_id: str = Field(min_length=1, max_length=36)


class Memory(BaseModel):
    key: str
    value: str = Field(max_length=80)


@router.post("/conversations/{conversation_id}/handoff")
def handoff(conversation_id: str, payload: Handoff, request: Request, tenant: Tenant = "soprolife",
            user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    c = _call(engine.handoff, _tenant(tenant, user), conversation_id, HandoffReason(payload.reason), user.id)
    return serialize(c)


@router.post("/conversations/{conversation_id}/assign")
def assign(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
           user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    return serialize(_call(engine.assign, _tenant(tenant, user), conversation_id, user.id))


@router.post("/conversations/{conversation_id}/reply")
def reply(conversation_id: str, payload: Reply, request: Request, tenant: Tenant = "soprolife",
          db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    msg = _call(engine.reply, _tenant(tenant, user), conversation_id, payload.text, user.id,
                CoreDirectory(db), draft_id=payload.draft_id)
    return {"message_id": msg.id, "provider_ref": msg.provider_ref, "simulated": True}


@router.post("/conversations/{conversation_id}/identity")
def identity(conversation_id: str, payload: Identity, request: Request, tenant: Tenant = "soprolife",
             db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    c = _call(engine.confirm_identity, _tenant(tenant, user), conversation_id, payload.person_id,
              user.id, CoreDirectory(db))
    return serialize(c)


@router.post("/conversations/{conversation_id}/memory")
def memory(conversation_id: str, payload: Memory, request: Request, tenant: Tenant = "soprolife",
           user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    _call(engine.remember, _tenant(tenant, user), conversation_id, payload.key, payload.value, user.id)
    return {"memory": engine.recall(tenant, conversation_id), "allowed_keys": sorted(MEMORY_KEYS)}


@router.post("/conversations/{conversation_id}/resolve")
def resolve(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
            user: User = Depends(require_role(ROLE_OPERACIONAL))):
    engine = _engine(request)
    return serialize(_call(engine.resolve, _tenant(tenant, user), conversation_id, user.id))


@router.post("/conversations/{conversation_id}/erase")
def erase(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
          user: User = Depends(require_role(ROLE_GESTOR))):
    engine = _engine(request)
    _call(engine.erase_contact, _tenant(tenant, user), conversation_id, user.id)
    return {"erased": True}


@router.get("/metrics")
def metrics(request: Request, tenant: Tenant = "soprolife",
            user: User = Depends(require_role(ROLE_GESTOR))):
    engine = _engine(request)
    return engine.metrics(_tenant(tenant, user))
