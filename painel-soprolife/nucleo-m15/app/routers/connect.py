"""SoproLife Connect — API da caixa de entrada (CONNECT-01, simulação).

Portões, em ordem, em TODA rota:

1. `M15_CONNECT_ENABLED` (padrão false) ⇒ 404 `connect_disabled`;
2. modo `simulation` com `M15_ENV=prod` ⇒ 404 (simulação nunca em produção);
3. chaves da simulação ausentes/curtas ⇒ 503;
4. RBAC existente: caixa de entrada exige `operacional`; status e entrada
   simulada exigem `admin`; métricas exigem `gestor`. Marca `eeglife` usa a
   mesma regra do servidor que protege a Central EEG (`can_access_eeg`).

CONNECT-02-A: com `M15_CONNECT_PERSISTENCE=database` (padrão) o estado vive
nas tabelas `connect_*`, com conteúdo cifrado e auditoria canônica; cada
requisição usa um repositório ligado à própria sessão e o PostgreSQL faz a
concorrência (sem lock global). `memory` mantém a simulação de processo.
`app.state.connect_engine` guarda só contas, adaptadores e base.

CONNECT-02-C: resposta exige `Idempotency-Key` (428 sem ela) e entra no
outbox transacional; `/deliveries/{id}/retry|cancel` são as decisões humanas
sobre falha ou resultado incerto. A busca da fila vai no CORPO de um POST
(`/inbox/search`) para que nome nunca apareça em URL ou log de acesso.
`/conversations/{id}/stamp` devolve só a versão do agregado (atualização
automática sem conteúdo e sem trilha). Não existe
rota pública, webhook Meta ou envio real. O receptor oficial
`/integrations/whatsapp/*` não é tocado.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import timedelta
import re
import threading
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..config import get_settings
from ..connect import build_simulation
from ..connect.adapters import AdapterError
from ..connect.contracts import HandoffReason
from ..connect.crypto import KeyringError, keyring_from_settings
from ..connect.directory import CoreDirectory
from ..connect.store import SqlStore
from ..connect.engine import ConnectError, Conversation, MEMORY_KEYS, MEMORY_VALUES, serialize
from ..db import get_db
from ..models import User
from ..security import (ROLE_ADMIN, ROLE_GESTOR, ROLE_OPERACIONAL, can_access_eeg,
                        require_role)

Tenant = Literal["soprolife", "eeglife"]
# Inicialização do motor-modelo; no modo `memory`, também as operações.
_LOCK = threading.RLock()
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


def _content_cipher(keys: tuple[bytes, bytes]):
    s = get_settings()
    if s.connect_persistence != "database":
        return None
    receiver = s.whatsapp_identity_key.get_secret_value().encode() if s.whatsapp_identity_key else b""
    try:
        return keyring_from_settings(s, other_secrets=(*keys, receiver))
    except KeyringError as exc:
        raise HTTPException(503, str(exc)) from None


class ConnectRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def guarded(request: Request):
            # Antes de autenticar, abrir sessão ou decodificar o corpo.
            request.state.connect_keys = _simulation_keys()
            request.state.connect_cipher = _content_cipher(request.state.connect_keys)
            response = await handle(request)
            response.headers["Cache-Control"] = "no-store"
            return response

        return guarded


router = APIRouter(prefix="/connect", tags=["connect"], route_class=ConnectRoute)


def _engine(request: Request, db: Session | None):
    with _LOCK:
        engine = getattr(request.app.state, "connect_engine", None)
        if engine is None:
            s = get_settings()
            engine = build_simulation(*request.state.connect_keys,
                                      retention=timedelta(hours=s.connect_content_retention_hours))
            request.app.state.connect_engine = engine
    cipher = request.state.connect_cipher
    if cipher is None:
        return engine
    s = get_settings()
    return engine.with_store(SqlStore(db, cipher,
                                      receipt_retention=timedelta(days=s.connect_receipt_retention_days),
                                      metadata_retention=timedelta(days=s.connect_metadata_retention_days)))


def _tenant(tenant: Tenant, user: User) -> str:
    if tenant == "eeglife" and not can_access_eeg(user):
        raise HTTPException(403, "Permissão insuficiente para a operação EEGLife.")
    return tenant


@contextmanager
def _locked(request: Request, db: Session | None = None):
    try:
        if request.state.connect_cipher is None:   # memória de processo
            with _LOCK:
                yield _engine(request, db)
        else:                                       # transações do banco
            yield _engine(request, db)
    except (ConnectError, AdapterError) as exc:
        raise HTTPException(exc.status, exc.code) from None


def _identity_visible(c: Conversation, directory: CoreDirectory) -> bool:
    person_id = c.identity.person_id
    return person_id is None or directory.exists(c.tenant, person_id)


@router.get("/status")
def status(request: Request, db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_ADMIN))):
    with _locked(request, db) as engine:
        cipher = request.state.connect_cipher
        s = get_settings()
        return {
            "enabled": True, "mode": "simulation", "persistence": engine.store.persistence,
            "content_retention_hours": engine.retention.total_seconds() / 3600,
            "metadata_retention_days": s.connect_metadata_retention_days if cipher else None,
            "receipt_retention_days": s.connect_receipt_retention_days if cipher else None,
            # Só rótulos de versão — nunca material de chave.
            "content_encryption": ({"algorithm": "AES-256-GCM", "active_key": cipher.active,
                                    "key_versions": list(cipher.versions)} if cipher else None),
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
        with _locked(request, db) as engine:
            _tenant(engine.account(channel, account_id).tenant, user)
            return engine.receive(channel, account_id, bytes(body), dict(request.headers), CoreDirectory(db))

    return await run_in_threadpool(receive)


def _page(request: Request, db: Session, user: User, tenant: str, query: str | None = None, **kw) -> dict:
    with _locked(request, db) as engine:
        _tenant(tenant, user)
        directory = CoreDirectory(db)
        page = engine.inbox_page(tenant, user_id=user.id, query=query, directory=directory, **kw)
        visible = {c.id: _identity_visible(c, directory) for c in page["rows"]}
        confirmed = [c.identity.person_id for c in page["rows"]
                     if visible[c.id] and c.identity.status.value == "confirmed" and c.identity.person_id]
        people = {p["id"]: {"public_code": p["public_code"], "nome": p["nome"]}
                  for p in directory.describe(tenant, confirmed, limit=50)}
        return {"tenant": tenant, "next_cursor": page["next_cursor"], "counts": page["counts"],
                "itens": [serialize(c, identity_visible=visible[c.id], extras=page["extras"].get(c.id, {}),
                                    person=people.get(c.identity.person_id) if visible[c.id]
                                    and c.identity.status.value == "confirmed" else None)
                          for c in page["rows"]]}


@router.get("/inbox")
def inbox(request: Request, tenant: Tenant = "soprolife",
          cursor: str | None = Query(default=None, max_length=200),
          limit: int = Query(default=30, ge=1, le=50),
          channel: str | None = Query(default=None, max_length=20),
          state: str | None = Query(default=None, max_length=20),
          priority: str | None = Query(default=None, max_length=10),
          assigned: str | None = Query(default=None, max_length=10),
          unread: str | None = Query(default=None, max_length=1),
          db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    """Fila paginada por cursor. Itens sem texto; contagens só de metadados."""
    return _page(request, db, user, tenant, cursor=cursor, limit=limit, channel=channel, state=state,
                 priority=priority, assigned=assigned, unread=unread)


class InboxSearch(BaseModel):
    q: str | None = Field(default=None, max_length=60)
    cursor: str | None = Field(default=None, max_length=200)
    limit: int = Field(default=30, ge=1, le=50)
    channel: str | None = Field(default=None, max_length=20)
    state: str | None = Field(default=None, max_length=20)
    priority: str | None = Field(default=None, max_length=10)
    assigned: str | None = Field(default=None, max_length=10)
    unread: str | None = Field(default=None, max_length=1)


@router.post("/inbox/search")
def inbox_search(payload: InboxSearch, request: Request, tenant: Tenant = "soprolife",
                 db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    """Mesma fila, com busca por final do telefone ou nome/código de cadastro CONFIRMADO."""
    data = payload.model_dump()
    return _page(request, db, user, tenant, query=data.pop("q"), **data)


@router.get("/conversations/{conversation_id}/stamp")
def stamp(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
          db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        return {"stamp": engine.stamp(_tenant(tenant, user), conversation_id[:36])}


@router.get("/conversations/{conversation_id}")
def conversation(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
                 db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        c, memory = engine.open(_tenant(tenant, user), conversation_id, user.id)
        directory = CoreDirectory(db)
        visible = _identity_visible(c, directory)
        return {**serialize(c, detail=True, identity_visible=visible, kb=engine.kb), "memory": memory,
                "contact_context": engine.contact_context(tenant, c, directory, identity_visible=visible),
                "allowed_memory": {k: sorted(v) for k, v in MEMORY_VALUES.items()}}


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
    with _locked(request, db) as engine:
        c = engine.handoff(_tenant(tenant, user), conversation_id, HandoffReason(payload.reason), user.id)
        return serialize(c, identity_visible=_identity_visible(c, CoreDirectory(db)))


@router.post("/conversations/{conversation_id}/assign")
def assign(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
           db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        c = engine.assign(_tenant(tenant, user), conversation_id, user.id)
        return serialize(c, identity_visible=_identity_visible(c, CoreDirectory(db)))


@router.post("/conversations/{conversation_id}/reply")
def reply(conversation_id: str, payload: Reply, request: Request, tenant: Tenant = "soprolife",
          db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL)),
          idempotency_key: UUID | None = Header(default=None)):
    with _locked(request, db) as engine:
        directory = CoreDirectory(db)
        msg = engine.reply(_tenant(tenant, user), conversation_id, payload.text, user.id,
                           directory, draft_id=payload.draft_id, reply_key=idempotency_key)
        d = engine.delivery(tenant, conversation_id, msg.id)
        return {"message_id": msg.id, "provider_ref": d.provider_ref if d else msg.provider_ref,
                "delivery": d.state if d else None, "simulated": True}


@router.post("/conversations/{conversation_id}/deliveries/{delivery_id}/retry")
def retry_delivery(conversation_id: str, delivery_id: str, request: Request, tenant: Tenant = "soprolife",
                   db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    """Decisão humana: reenviar falha ou incerteza com a MESMA chave de idempotência."""
    with _locked(request, db) as engine:
        state = engine.retry_delivery(_tenant(tenant, user), conversation_id[:36], delivery_id[:36], user.id,
                                      CoreDirectory(db))
        return {"delivery": state, "simulated": True}


@router.post("/conversations/{conversation_id}/deliveries/{delivery_id}/cancel")
def cancel_delivery(conversation_id: str, delivery_id: str, request: Request, tenant: Tenant = "soprolife",
                    db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        engine.cancel_delivery(_tenant(tenant, user), conversation_id[:36], delivery_id[:36], user.id)
        return {"delivery": "cancelled"}


class SimFaults(BaseModel):
    faults: list[Literal["transient", "reject", "timeout_before", "timeout_after", "timeout_unknown"]] = \
        Field(max_length=10)


@router.post("/sim/faults")
def sim_faults(payload: SimFaults, request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_role(ROLE_ADMIN))):
    """Só simulação (o portão já recusa prod): enfileira falhas nas próximas tentativas simuladas."""
    with _locked(request, db) as engine:
        engine.adapters["simulated"].inject_faults(list(payload.faults))
        return {"queued_faults": len(engine.adapters["simulated"].faults)}


@router.post("/conversations/{conversation_id}/drafts/{draft_id}/discard")
def discard_draft(conversation_id: str, draft_id: str, request: Request, tenant: Tenant = "soprolife",
                  db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        c = engine.discard_draft(_tenant(tenant, user), conversation_id, draft_id[:36], user.id)
        return serialize(c, identity_visible=_identity_visible(c, CoreDirectory(db)))


@router.post("/conversations/{conversation_id}/identity")
def identity(conversation_id: str, payload: Identity, request: Request, tenant: Tenant = "soprolife",
             db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        # O motor acaba de validar o mesmo cadastro e recorte.
        return serialize(engine.confirm_identity(_tenant(tenant, user), conversation_id, payload.person_id,
                                                 user.id, CoreDirectory(db)))


@router.post("/conversations/{conversation_id}/memory")
def memory(conversation_id: str, payload: Memory, request: Request, tenant: Tenant = "soprolife",
           db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        engine.remember(_tenant(tenant, user), conversation_id, payload.key, payload.value, user.id)
        return {"memory": engine.recall(tenant, conversation_id), "allowed_keys": sorted(MEMORY_KEYS)}


@router.post("/conversations/{conversation_id}/resolve")
def resolve(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    with _locked(request, db) as engine:
        c = engine.resolve(_tenant(tenant, user), conversation_id, user.id)
        return serialize(c, identity_visible=_identity_visible(c, CoreDirectory(db)))


@router.post("/conversations/{conversation_id}/erase")
def erase(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
          db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    with _locked(request, db) as engine:
        engine.erase_contact(_tenant(tenant, user), conversation_id, user.id)
    return {"erased": True}


@router.get("/metrics")
def metrics(request: Request, tenant: Tenant = "soprolife",
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    with _locked(request, db) as engine:
        return engine.metrics(_tenant(tenant, user))
