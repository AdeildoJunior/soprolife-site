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

import asyncio
from contextlib import contextmanager
import re
import threading
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..config import get_settings
from ..connect import build_simulation
from ..connect.adapters import AdapterError
from ..connect.contracts import HandoffReason
from ..connect.directory import CoreDirectory
from ..connect.engine import ConnectError, Conversation, MEMORY_KEYS, serialize
from ..db import get_db
from ..models import User
from ..security import (ROLE_ADMIN, ROLE_GESTOR, ROLE_OPERACIONAL, can_access_eeg,
                        require_role)

Tenant = Literal["soprolife", "eeglife"]
# Inicialização, mutação e montagem das respostas compartilham o mesmo lock.
_LOCK = threading.Lock()
_MAX_BODY = 64 * 1024


def _simulation_keys() -> tuple[bytes, bytes]:
    s = get_settings()
    if not s.connect_enabled or s.env == "prod":
        raise HTTPException(404, "connect_disabled")
    secret, key = s.connect_sim_secret, s.connect_identity_key
    if not secret or not key:
        raise HTTPException(503, "connect_simulation_keys_missing")
    secret_bytes, key_bytes = (value.get_secret_value().encode() for value in (secret, key))
    if len(secret_bytes) < 16 or len(key_bytes) < 32:
        raise HTTPException(503, "connect_simulation_keys_missing")
    if s.whatsapp_identity_key == key:
        raise HTTPException(503, "connect_identity_key_not_independent")
    return secret_bytes, key_bytes


class ConnectRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def guarded(request: Request):
            # Antes de autenticar, abrir sessão ou decodificar o corpo.
            request.state.connect_keys = _simulation_keys()
            response = await handle(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return guarded


router = APIRouter(prefix="/connect", tags=["connect"], route_class=ConnectRoute)


def _engine(request: Request):
    engine = getattr(request.app.state, "connect_engine", None)
    if engine is None:
        engine = build_simulation(*request.state.connect_keys)
        request.app.state.connect_engine = engine
    return engine


def _tenant(tenant: Tenant, user: User) -> str:
    if tenant == "eeglife" and not can_access_eeg(user):
        raise HTTPException(403, "Permissão insuficiente para a operação EEGLife.")
    return tenant


@contextmanager
def _locked(request: Request):
    try:
        with _LOCK:
            yield _engine(request)
    except (ConnectError, AdapterError) as exc:
        raise HTTPException(exc.status, exc.code) from None


def _identity_visible(c: Conversation, directory: CoreDirectory) -> bool:
    person_id = c.identity.person_id
    return person_id is None or directory.exists(c.tenant, person_id)


@router.get("/status")
def status(request: Request, user: User = Depends(require_role(ROLE_ADMIN))):
    with _locked(request) as engine:
        return {
            "enabled": True, "mode": "simulation", "persistence": "process_memory",
            "content_retention_hours": engine.retention.total_seconds() / 3600,
            "accounts": [{"tenant": a.tenant, "channel": a.channel.value, "account_id": a.account_id,
                          "adapter": a.adapter} for a in engine.accounts.values()],
            "adapters": {n: {"can_send": a.can_send, "blocked_reason": getattr(a, "blocked_reason", None)}
                         for n, a in engine.adapters.items()},
            "knowledge_base": engine.kb.summary(),
            "whatsapp_receiver": "independente (integrations/whatsapp), não alterado",
        }


@router.post("/sim/{channel}/{account_id}/inbound")
async def sim_inbound(channel: str, account_id: str, request: Request, db: Session = Depends(get_db),
                      user: User = Depends(require_role(ROLE_ADMIN))):
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,12}", length):
            raise HTTPException(400, "connect_invalid_length")
        if int(length) > _MAX_BODY:
            raise HTTPException(413, "connect_body_too_large")
    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(body) + len(chunk) > _MAX_BODY:
                    raise HTTPException(413, "connect_body_too_large")
                body.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "connect_body_timeout") from None
    except ClientDisconnect:
        raise HTTPException(400, "connect_body_incomplete") from None

    def receive():
        with _locked(request) as engine:
            _tenant(engine.account(channel, account_id).tenant, user)
            return engine.receive(channel, account_id, bytes(body), dict(request.headers), CoreDirectory(db))

    return await run_in_threadpool(receive)


@router.get("/inbox")
def inbox(request: Request, tenant: Tenant = "soprolife",
          db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request) as engine:
        _tenant(tenant, user)
        directory = CoreDirectory(db)
        return {"tenant": tenant, "itens": [
            serialize(c, identity_visible=_identity_visible(c, directory)) for c in engine.inbox(tenant)
        ]}


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
                 db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request) as engine:
        c = engine.get(_tenant(tenant, user), conversation_id)
        visible = _identity_visible(c, CoreDirectory(db))
        return {**serialize(c, detail=True, identity_visible=visible), "memory": engine.recall(tenant, conversation_id)}


class Handoff(BaseModel):
    reason: Literal["human_requested", "operator_decision", "identity_required", "clinical_question"] = "operator_decision"


class Reply(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=1000)
    draft_id: str | None = Field(default=None, min_length=1, max_length=36)


class Identity(BaseModel):
    person_id: str = Field(min_length=1, max_length=36)


class Memory(BaseModel):
    key: str
    value: str = Field(max_length=80)


@router.post("/conversations/{conversation_id}/handoff")
def handoff(conversation_id: str, payload: Handoff, request: Request, tenant: Tenant = "soprolife",
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request) as engine:
        c = engine.get(_tenant(tenant, user), conversation_id)
        visible = _identity_visible(c, CoreDirectory(db))
        return serialize(engine.handoff(tenant, c.id, HandoffReason(payload.reason), user.id),
                         identity_visible=visible)


@router.post("/conversations/{conversation_id}/assign")
def assign(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
           db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request) as engine:
        c = engine.get(_tenant(tenant, user), conversation_id)
        visible = _identity_visible(c, CoreDirectory(db))
        return serialize(engine.assign(tenant, c.id, user.id), identity_visible=visible)


@router.post("/conversations/{conversation_id}/reply")
def reply(conversation_id: str, payload: Reply, request: Request, tenant: Tenant = "soprolife",
          db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL)),
          idempotency_key: UUID | None = Header(default=None)):
    with _locked(request) as engine:
        msg = engine.reply(_tenant(tenant, user), conversation_id, payload.text, user.id,
                           CoreDirectory(db), draft_id=payload.draft_id, reply_key=idempotency_key)
        return {"message_id": msg.id, "provider_ref": msg.provider_ref, "simulated": True}


@router.post("/conversations/{conversation_id}/identity")
def identity(conversation_id: str, payload: Identity, request: Request, tenant: Tenant = "soprolife",
             db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request) as engine:
        # O motor acaba de validar o mesmo cadastro e recorte.
        return serialize(engine.confirm_identity(_tenant(tenant, user), conversation_id, payload.person_id,
                                                 user.id, CoreDirectory(db)))


@router.post("/conversations/{conversation_id}/memory")
def memory(conversation_id: str, payload: Memory, request: Request, tenant: Tenant = "soprolife",
           user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request) as engine:
        engine.remember(_tenant(tenant, user), conversation_id, payload.key, payload.value, user.id)
        return {"memory": engine.recall(tenant, conversation_id), "allowed_keys": sorted(MEMORY_KEYS)}


@router.post("/conversations/{conversation_id}/resolve")
def resolve(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request) as engine:
        c = engine.get(_tenant(tenant, user), conversation_id)
        visible = _identity_visible(c, CoreDirectory(db))
        return serialize(engine.resolve(tenant, c.id, user.id), identity_visible=visible)


@router.post("/conversations/{conversation_id}/erase")
def erase(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
          user: User = Depends(require_role(ROLE_GESTOR))):
    with _locked(request) as engine:
        engine.erase_contact(_tenant(tenant, user), conversation_id, user.id)
    return {"erased": True}


@router.get("/metrics")
def metrics(request: Request, tenant: Tenant = "soprolife",
            user: User = Depends(require_role(ROLE_GESTOR))):
    with _locked(request) as engine:
        return engine.metrics(_tenant(tenant, user))
