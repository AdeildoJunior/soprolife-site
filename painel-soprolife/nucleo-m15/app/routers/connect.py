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
automática sem conteúdo e sem trilha). O callback de homologação tem
portão próprio e fica fechado neste build. O receptor legado
`/integrations/whatsapp/*` permanece independente.

CONNECT-03-A: adaptador WhatsApp Cloud API com transporte HTTP SIMULADO.
`/sim/cloud/{conta}/webhook` recebe o formato OFICIAL da Meta (assinado com
`X-Hub-Signature-256` pelo segredo derivado da simulação) — continua só admin
e só fora de prod, como toda a simulação. `/sim/cloud/statuses` faz o "Meta"
simulado emitir os webhooks de status pendentes; `/conversations/{id}/template`
envia modelo aprovado fora da janela de 24 h (humano, com `Idempotency-Key`).
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import timedelta
import re
import threading
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.routing import APIRoute
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from ..audit import audit
from ..config import get_settings
from ..connect import build_simulation
from ..connect.activation import ActivationRefused, assert_stage, plan as activation_plan
from ..connect.adapters import AdapterError
from ..connect import autonomy
from ..connect.cloud_config import OFFICIAL_STAGE, CloudConfigError, describe as cloud_config_describe
from ..connect.channel_config import ChannelConfigError
from ..connect.meta_channels import ChannelStageRefused
from ..connect.channel_controls import ChannelClosed, QuotaExceeded
from ..connect.pilot_readiness import pilot_readiness
from ..connect.funnel_bridge import bridge as funnel_bridge, bridge_ready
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
    if s.connect_omnichannel_lab and (len(secret_bytes) < 32 or secret_bytes == key_bytes):
        raise HTTPException(503, "omnichannel_lab_keys_invalid")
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
callback_router = APIRouter(prefix="/connect/callback", include_in_schema=False)


def _engine(request: Request, db: Session | None):
    with _LOCK:
        engine = getattr(request.app.state, "connect_engine", None)
        if engine is None:
            s = get_settings()
            try:
                engine = build_simulation(*request.state.connect_keys,
                                          retention=timedelta(hours=s.connect_content_retention_hours),
                                          cloud_stage=s.connect_whatsapp_cloud_stage, env=s.env, settings=s)
            except (ActivationRefused, CloudConfigError, AdapterError, ChannelConfigError, ChannelStageRefused) as exc:
                raise HTTPException(503, exc.code) from None
            request.app.state.connect_engine = engine
    cipher = request.state.connect_cipher
    if cipher is None:
        from ..connect import privacy_engine
        return privacy_engine.bind(engine, get_settings())
    s = get_settings()
    bound = engine.with_store(SqlStore(db, cipher,
                                       receipt_retention=timedelta(days=s.connect_receipt_retention_days),
                                       metadata_retention=timedelta(days=s.connect_metadata_retention_days)))
    if s.connect_soprana_kb_source == "published":
        # CONNECT-05-B — rascunhos a partir da base PUBLICADA (mesma sessão da requisição).
        from ..connect.learning import PublishedKnowledge
        bound = bound.with_knowledge(PublishedKnowledge(db, composer=_composer(db, s)))
    # CONNECT-08-B — adaptadores Direct/chat do laboratório omnicanal (desligado por padrão).
    from ..connect.omnichannel_lab.database import bind_lab
    from ..connect.channel_controls import bind_controls
    from ..connect import privacy_engine   # CONNECT-PRIVACY-02 (desligado por padrão)
    return privacy_engine.bind(autonomy.bind(bind_controls(bind_lab(bound, s, db), s, db), s, db), s)


def _composer(db, s):
    """CONNECT-05-D — redação assistida só com provedor configurado E autorizado; senão, texto literal."""
    if s.connect_soprana_llm_provider == "off":
        return None
    from ..connect.llm import GroundedComposer, LLMRefused
    try:
        return GroundedComposer.from_settings(db, s)
    except LLMRefused:
        return None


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
            "whatsapp_cloud": _cloud_status(engine, s),
        }


def _cloud_status(engine, s) -> dict:
    cloud = engine.adapters.get("whatsapp_cloud")
    if cloud is None:
        return {"enabled": False}
    return {
        "transport": "simulated" if cloud.simulated else "graph_http", "graph_version": cloud.graph_version,
        "real_transport": cloud_config_describe(s),
        "stage": s.connect_whatsapp_cloud_stage, "activation_plan": activation_plan(),
        "numbers": [{"tenant": n.tenant, "phone_number_id": n.phone_number_id,
                     "display": "•••• " + n.display_phone_number[-4:], "stage": n.stage,
                     "funnel_bridge": bridge_ready(s, n.waba_id, n.phone_number_id, n.tenant) or "ativa"}
                    for n in cloud.numbers.values()],
        # O que a documentação oficial garante (consulta de 27/11/2026).
        "provider_guarantees": {"idempotency_key": False, "lookup_by_our_key": False,
                                "status_correlation": "biz_opaque_callback_data",
                                "webhook_retry_days": 7, "webhook_order_guaranteed": False},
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
            account = engine.account(channel, account_id)
            if getattr(engine.adapters[account.adapter], "simulated", True) is False:
                raise HTTPException(404, "simulation_only")
            _tenant(account.tenant, user)
            return engine.receive(channel, account_id, bytes(body), dict(request.headers), CoreDirectory(db))

    return await run_in_threadpool(receive)


async def _read_body(request: Request, limit: int) -> bytes:
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,12}", length):
            raise HTTPException(400, "connect_invalid_length")
        if int(length) > limit:
            raise HTTPException(413, "connect_body_too_large")
    body = bytearray()
    try:
        async with asyncio.timeout(5):
            async for chunk in request.stream():
                if len(body) + len(chunk) > limit:
                    raise HTTPException(413, "connect_body_too_large")
                body.extend(chunk)
    except TimeoutError:
        raise HTTPException(408, "connect_body_timeout") from None
    except ClientDisconnect:
        raise HTTPException(400, "connect_body_incomplete") from None
    return bytes(body)


_CLOUD_MAX_BODY = 1024 * 1024


def _cloud_receive(request: Request, db: Session, user: User | None, account_id: str, body: bytes, headers: dict):
    """Webhook no formato oficial: Connect grava (commit) e depois a ponte alimenta o funil existente."""
    with _locked(request, db) as engine:
        acc = engine.account("whatsapp", account_id)
        if acc.adapter != "whatsapp_cloud":
            raise HTTPException(404, "cloud_account_not_found")
        cloud = engine.adapters["whatsapp_cloud"]
        if user is not None:
            if not cloud.simulated:
                raise HTTPException(404, "simulation_only")
            _tenant(acc.tenant, user)
        elif cloud.simulated or engine.channel_controls is None:
            raise HTTPException(404, "connect_callback_disabled")
        num = cloud.numbers[account_id]

        def sink(parsed):
            try:
                return funnel_bridge(db, get_settings(), parsed, waba_id=num.waba_id,
                                     phone_number_id=num.phone_number_id, tenant=num.tenant,
                                     request_id=getattr(request.state, "request_id", None))
            except HTTPException:
                db.rollback()
                raise
            except Exception:                # nunca anexa corpo, telefone ou SQL ao erro
                db.rollback()
                raise HTTPException(503, "connect_funnel_bridge_failed") from None
        admission = None
        if user is None:
            admission = lambda: engine.channel_controls.take_verified_callback(acc)
        return engine.receive("whatsapp", account_id, body, headers, CoreDirectory(db), sink=sink, admission=admission)


@router.get("/sim/cloud/{account_id}/webhook")
def cloud_verify(account_id: str, request: Request, db: Session = Depends(get_db),
                 user: User = Depends(require_role(ROLE_ADMIN))):
    """Verificação de assinatura do webhook (hub.mode/hub.verify_token/hub.challenge), simulada."""
    q = request.query_params
    with _locked(request, db) as engine:
        acc = engine.account("whatsapp", account_id)
        if acc.adapter != "whatsapp_cloud":
            raise HTTPException(404, "cloud_account_not_found")
        cloud = engine.adapters["whatsapp_cloud"]
        if not cloud.simulated:
            raise HTTPException(404, "simulation_only")
        _tenant(acc.tenant, user)
        challenge = cloud.verify_subscription(q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge"))
    return PlainTextResponse(challenge)


@router.post("/sim/cloud/{account_id}/webhook")
async def cloud_webhook(account_id: str, request: Request, db: Session = Depends(get_db),
                        user: User = Depends(require_role(ROLE_ADMIN))):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "connect_json_required")
    body = await _read_body(request, _CLOUD_MAX_BODY)
    return await run_in_threadpool(_cloud_receive, request, db, user, account_id[:40], body,
                                   dict(request.headers))


def _callback_stage(request, account_id):
    s = get_settings()
    if (request.url.scheme != "https" or not s.connect_enabled or not s.connect_rc_external_callbacks or not s.connect_rc_controls
            or s.connect_persistence != "database" or s.connect_cloud_transport != "graph_http"
            or not re.fullmatch(r"[0-9]{5,40}", account_id)):
        raise HTTPException(404, "connect_callback_disabled")
    try:
        assert_stage(s.connect_whatsapp_cloud_stage, env=s.env)
    except ActivationRefused:
        raise HTTPException(404, "connect_callback_disabled") from None


def _admit_callback(request, db, account_id):
    request.state.connect_keys = _simulation_keys()
    request.state.connect_cipher = _content_cipher(request.state.connect_keys)
    with _locked(request, db) as engine:
        cloud = engine.adapters["whatsapp_cloud"]
        if cloud.simulated or engine.channel_controls is None or account_id not in cloud.numbers:
            raise HTTPException(404, "connect_callback_disabled")
        account = engine.account("whatsapp", account_id)
        try:
            peer = request.client.host if request.client else "unknown"
            engine.channel_controls.verify_callback(db, account, peer)
        except ChannelClosed:
            raise HTTPException(503, "connect_channel_paused", headers={"Retry-After": "60"}) from None
        except QuotaExceeded:
            raise HTTPException(429, "connect_callback_rate_limited", headers={"Retry-After": "60"}) from None
        except SQLAlchemyError:
            raise HTTPException(503, "connect_controls_unavailable") from None
        return cloud


@callback_router.get("/whatsapp/{account_id}")
def external_cloud_verify(account_id: str, request: Request, db: Session = Depends(get_db)):
    _callback_stage(request, account_id)
    cloud = _admit_callback(request, db, account_id)
    q = request.query_params
    try:
        challenge = cloud.verify_subscription(q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge"))
    except AdapterError as exc:
        raise HTTPException(exc.status, exc.code) from None
    return PlainTextResponse(challenge, headers={"Cache-Control": "no-store"})


@callback_router.post("/whatsapp/{account_id}")
async def external_cloud_webhook(account_id: str, request: Request, db: Session = Depends(get_db)):
    _callback_stage(request, account_id)
    await run_in_threadpool(_admit_callback, request, db, account_id)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "connect_json_required")
    body = await _read_body(request, _CLOUD_MAX_BODY)
    try:
        await run_in_threadpool(_cloud_receive, request, db, None, account_id, body, dict(request.headers))
    except QuotaExceeded:
        raise HTTPException(429, "connect_callback_rate_limited", headers={"Retry-After": "60"}) from None
    except SQLAlchemyError:
        raise HTTPException(503, "connect_callback_unavailable") from None
    return PlainTextResponse("OK", headers={"Cache-Control": "no-store"})


class ChannelMode(BaseModel):
    mode: Literal["active", "inbound_only", "paused"]


@router.post("/rc/channels/{channel}/{account_id}")
def configure_channel(channel: str, account_id: str, payload: ChannelMode, request: Request,
                      db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_ADMIN))):
    s = get_settings()
    if not s.connect_rc_controls:
        raise HTTPException(404, "connect_controls_disabled")
    with _locked(request, db) as engine:
        account = engine.account(channel, account_id)
        _tenant(account.tenant, user)
        adapter = engine.adapters[account.adapter]
        if getattr(adapter, "simulated", True) is False and payload.mode == "active":
            if not s.connect_rc_external_callbacks:
                raise HTTPException(409, "connect_callbacks_required")
            if s.connect_whatsapp_cloud_stage == OFFICIAL_STAGE:
                blocks = set(pilot_readiness(s, db)["blocks"]) - {"pilot_outbound_closed"}
                if blocks:
                    raise HTTPException(409, "connect_pilot_preflight_blocked")
        try:
            db.execute(text("SET LOCAL lock_timeout = '12s'"))
            engine.channel_controls.set_mode(db, account, payload.mode)
            audit(db, "connect.channel." + payload.mode, "connect_channel",
                  f"{account.tenant}/{channel}/{account.account_id}", user.id,
                  getattr(request.state, "request_id", None))
            db.commit()
        except SQLAlchemyError:
            db.rollback()
            raise HTTPException(503, "connect_controls_unavailable") from None
    return {"mode": payload.mode, "tenant": account.tenant, "channel": channel}


@router.get("/knowledge/readiness")
def knowledge_readiness(user: User = Depends(require_role(ROLE_GESTOR))):
    """Contas (teste Meta / oficial 1775), janela de 24 h do histórico e mapa de capacidades — só códigos."""
    from ..connect.knowledge_map import readiness
    return readiness(get_settings())


@router.get("/rc/official-1775")
def preflight_pilot(db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_ADMIN))):
    return pilot_readiness(get_settings(), db)


def _autonomy_enabled(db):
    if not get_settings().connect_soprana_autonomy or db.get_bind().dialect.name != "postgresql":
        raise HTTPException(404, "autonomy_disabled")


@router.get("/autonomy/metrics")
def autonomy_metrics(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                     user: User = Depends(require_role(ROLE_GESTOR))):
    _autonomy_enabled(db)
    from datetime import datetime, timezone
    return autonomy.metrics(db, _tenant(tenant, user), datetime.now(timezone.utc))


@router.get("/autonomy/holidays/{year}")
def autonomy_holidays(year: int, user: User = Depends(require_role(ROLE_GESTOR))):
    """SOPRANA-OPERATIONAL-01 — sugestão de feriados para o expediente (não grava nada)."""
    try:
        return autonomy.holiday_suggestions(year)
    except ValueError:
        raise HTTPException(422, "invalid_year") from None


@router.get("/autonomy/policy/{channel}")
def autonomy_policy(channel: Literal["whatsapp", "instagram", "webchat"], tenant: Tenant = "soprolife",
                    db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_ADMIN))):
    _autonomy_enabled(db)
    revision, policy = autonomy.get_policy(db, _tenant(tenant, user), channel)
    return {"revision": revision, "policy": policy}


@router.patch("/autonomy/policy/{channel}")
def autonomy_configure(channel: Literal["whatsapp", "instagram", "webchat"], payload: autonomy.PolicyUpdate,
                       request: Request, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                       user: User = Depends(require_role(ROLE_ADMIN))):
    _autonomy_enabled(db)
    tenant = _tenant(tenant, user)
    return _autonomy_change(db, request, user, tenant, channel, payload)


@router.post("/autonomy/policy/{channel}/pause")
def autonomy_pause(channel: Literal["whatsapp", "instagram", "webchat"], request: Request,
                   tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                   user: User = Depends(require_role(ROLE_ADMIN))):
    _autonomy_enabled(db)
    return _autonomy_change(db, request, user, _tenant(tenant, user), channel, None)


def _autonomy_change(db, request, user, tenant, channel, payload):
    try:
        db.execute(text("SET LOCAL lock_timeout = '12s'"))
        if payload is None:
            revision = autonomy.pause(db, tenant, channel)
            action = "paused"
        else:
            policy = autonomy.Policy.model_validate(payload.model_dump(exclude={"expected_revision"}))
            revision = autonomy.set_policy(db, tenant, channel, policy, payload.expected_revision)
            if revision is None:
                raise HTTPException(409, "autonomy_revision_conflict")
            action = "configured"
        audit(db, "connect.autonomy." + action, "connect_autonomy_policy", f"{tenant}/{channel}", user.id,
              getattr(request.state, "request_id", None), detalhes={"marca": tenant, "canal": channel})
        db.commit()
    except (SQLAlchemyError, HTTPException) as exc:
        db.rollback()
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(503, "autonomy_policy_unavailable") from None
    return {"tenant": tenant, "channel": channel, "revision": revision}


class CloudAdvance(BaseModel):
    upto: Literal["sent", "delivered", "read"] = "read"


@router.post("/sim/cloud/statuses")
def cloud_statuses(payload: CloudAdvance, request: Request, db: Session = Depends(get_db),
                   user: User = Depends(require_role(ROLE_ADMIN))):
    """O "Meta" simulado emite os webhooks de status pendentes, assinados, pelo MESMO caminho do webhook."""
    with _locked(request, db) as engine:
        hooks = engine.adapters["whatsapp_cloud"].simulated_status_webhooks(upto=payload.upto)
    out = {"webhooks": 0, "statuses": 0, "parked": 0, "duplicates": 0}
    for pnid, body, headers in hooks:
        r = _cloud_receive(request, db, user, pnid, body, headers)
        out["webhooks"] += 1
        for k in ("statuses", "parked", "duplicates"):
            out[k] += r.get(k, 0)
    return out


class CloudFaults(BaseModel):
    faults: list[Literal["rate_limit", "pair_rate_limit", "service_unavailable", "bad_gateway", "window_closed",
                         "auth_expired", "invalid_param", "template_paused", "connection_refused",
                         "timeout_before", "timeout_after", "accepted_then_failed"]] = Field(max_length=10)


@router.post("/sim/cloud/faults")
def cloud_faults(payload: CloudFaults, request: Request, db: Session = Depends(get_db),
                 user: User = Depends(require_role(ROLE_ADMIN))):
    with _locked(request, db) as engine:
        cloud = engine.adapters["whatsapp_cloud"]
        if not cloud.simulated:
            raise HTTPException(404, "simulation_only")
        graph = cloud.transport
        graph.inject_faults(list(payload.faults))
        return {"queued_faults": len(graph.faults)}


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
        # CONNECT-UX-FINAL — prévia só com a decisão do controlador ligada (padrão: desligada).
        previews = engine.inbox_previews(tenant, page["rows"]) if get_settings().connect_inbox_preview else {}
        itens = []
        for c in page["rows"]:
            item = serialize(c, identity_visible=visible[c.id], extras=page["extras"].get(c.id, {}),
                             person=people.get(c.identity.person_id) if visible[c.id]
                             and c.identity.status.value == "confirmed" else None)
            if c.id in previews:
                item["preview"] = previews[c.id]
            itens.append(item)
        return {"tenant": tenant, "next_cursor": page["next_cursor"], "counts": page["counts"],
                "preview_enabled": bool(get_settings().connect_inbox_preview), "itens": itens}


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
        from ..connect.learning import describe_refs
        knowledge = describe_refs(db, tenant, [d.source for d in c.drafts if d.source.startswith("kb:")])
        out = serialize(c, detail=True, identity_visible=visible, kb=engine.kb, templates=engine.templates,
                        knowledge=knowledge)
        # CONNECT-UX-FINAL — autoria humana com o nome do usuário interno (nunca do contato).
        authors = {m["author"] for m in out["messages"] if m.get("author")}
        names = dict(db.execute(select(User.id, User.nome).where(User.id.in_(authors))).all()) if authors else {}
        for m in out["messages"]:
            m["author_name"] = names.get(m.get("author"))
        return {**out,
                "memory": memory,
                "contact_context": engine.contact_context(tenant, c, directory, identity_visible=visible),
                "allowed_memory": {k: sorted(v) for k, v in MEMORY_VALUES.items()}}


class Handoff(BaseModel):
    reason: Literal["human_requested", "operator_decision", "identity_required", "clinical_question"] = "operator_decision"


class Reply(BaseModel):
    text: str | None = Field(default=None, min_length=1, max_length=1000)
    draft_id: str | None = Field(default=None, min_length=1, max_length=36)
    # CONNECT-05-B — o atendente CORRIGIU esta sugestão antes de enviar (sinal de aprendizado).
    corrects_draft_id: str | None = Field(default=None, min_length=1, max_length=36)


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
                           directory, draft_id=payload.draft_id, reply_key=idempotency_key,
                           corrects_draft_id=payload.corrects_draft_id)
        d = engine.delivery(tenant, conversation_id, msg.id)
        out = {"message_id": msg.id, "provider_ref": d.provider_ref if d else msg.provider_ref,
               "delivery": d.state if d else None, "simulated": True}
        if payload.corrects_draft_id:
            # Devolve só a REFERÊNCIA da sugestão corrigida: a tela oferece "propor melhoria à base".
            c = engine.get(tenant, conversation_id)
            corrected = next((x for x in c.drafts if x.id == payload.corrects_draft_id), None)
            if corrected is not None and corrected.status.value == "discarded" and corrected.source.startswith("kb:"):
                from ..connect.learning import describe_refs
                out["corrected"] = {"source": corrected.source,
                                    "knowledge": describe_refs(db, tenant, [corrected.source]).get(corrected.source)}
        return out


class TemplateReply(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    language: str = Field(min_length=2, max_length=10)
    params: list[str] = Field(default_factory=list, max_length=3)


@router.post("/conversations/{conversation_id}/template")
def reply_template(conversation_id: str, payload: TemplateReply, request: Request, tenant: Tenant = "soprolife",
                   db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL)),
                   idempotency_key: UUID | None = Header(default=None)):
    """Fora da janela de 24 h: modelo APROVADO, por ato humano, pela mesma fila de entrega."""
    with _locked(request, db) as engine:
        directory = CoreDirectory(db)
        msg = engine.reply_template(_tenant(tenant, user), conversation_id[:36], payload.name, payload.language,
                                    payload.params, user.id, directory, reply_key=idempotency_key)
        d = engine.delivery(tenant, conversation_id[:36], msg.id)
        return {"message_id": msg.id, "delivery": d.state if d else None, "simulated": True}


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


@router.post("/conversations/{conversation_id}/identity-question")
def identity_question(conversation_id: str, request: Request, tenant: Tenant = "soprolife",
                      db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL)),
                      idempotency_key: UUID | None = Header(default=None)):
    """CONNECT-UX-FINAL — telefone compartilhado: pergunta NEUTRA de identificação (texto fixo)."""
    with _locked(request, db) as engine:
        directory = CoreDirectory(db)
        msg = engine.ask_identity(_tenant(tenant, user), conversation_id[:36], user.id, directory, idempotency_key)
        d = engine.delivery(tenant, conversation_id[:36], msg.id)
        return {"message_id": msg.id, "delivery": d.state if d else None, "simulated": True}


class PeopleSearch(BaseModel):
    q: str = Field(min_length=2, max_length=60)


@router.post("/conversations/{conversation_id}/people")
def people_search(conversation_id: str, payload: PeopleSearch, request: Request, tenant: Tenant = "soprolife",
                  db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    """CONNECT-UX-FINAL — procurar cadastro EXISTENTE para vincular (nome ou código; termo no corpo).

    Só cadastros elegíveis da marca (mesma regra de `exists`), até 8. Vincular continua sendo
    `/identity` (ato humano; telefone sugerido ou compartilhado só aceita os próprios candidatos).
    """
    with _locked(request, db) as engine:
        c = engine.get(_tenant(tenant, user), conversation_id[:36])
        directory = CoreDirectory(db)
        ids = directory.search(tenant, payload.q, limit=8)
        return {"itens": directory.describe(tenant, ids, limit=8),
                "restricted_to_candidates": c.observed_identity.status.value in ("suggested", "ambiguous")}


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


@router.post("/privacy-requests/{request_id}/decide")
def decide_privacy_request(request_id: str, request: Request, tenant: Tenant = "soprolife",
                           db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    """SOPRANA-OPERATIONAL-01 — executa a parte do Connect (eliminação com lápide, revogação no livro)
    e fecha a solicitação com resposta MOTIVADA. Fiscal/clínico nunca são apagados aqui."""
    from ..connect import privacy_governance as gv
    from .connect_privacy import _db_only, _gov, _req, revoke_all
    _db_only(db)
    t = _tenant(tenant, user)
    row = _req(db, t, request_id)
    try:
        with _locked(request, db) as engine:
            out = gv.decide(db, _gov(request, db), row, user_id=user.id,
                            erase=lambda cid: engine.erase_contact(t, cid, user.id),
                            revoke=lambda: revoke_all(request, db, row, user))
    except gv.GovernanceError as exc:
        raise HTTPException(exc.status, exc.code) from None
    audit(db, "connect.privacy.request_decided", "privacy_request", row.id, user.id,
          getattr(request.state, "request_id", None))
    db.commit()
    return out


@router.get("/metrics")
def metrics(request: Request, tenant: Tenant = "soprolife",
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    with _locked(request, db) as engine:
        return engine.metrics(_tenant(tenant, user))


@router.get("/monitoring")
def monitoring(db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    """CONNECT-RC-01 — saúde, filas, falhas, consumo e pagamentos em revisão (só agregados).
    Só as marcas que o usuário pode ver; EEGLife exige `can_access_eeg`."""
    from ..connect.monitoring import collect_core, collect_pix, report
    s = get_settings()
    daily = s.connect_soprana_llm_daily_tokens if s.connect_soprana_llm_provider != "off" else None
    pix = None
    if s.connect_pix_lab and s.env != "prod" and s.pix_lab_database_url is not None:
        from .pix_lab_panel import _lab
        pix = collect_pix(_lab())
    tenants = ("soprolife", "eeglife") if can_access_eeg(user) else ("soprolife",)
    from ..connect.integrations import integrations
    return {**report(collect_core(db, daily_tokens=daily), pix, tenants=tenants), "integrations": integrations(s, db)}


@router.get("/monitoring/drills")
def monitoring_drills(user: User = Depends(require_role(ROLE_GESTOR))):
    """RC-02 — cenários de ALERTA SIMULADO (ensaio). Fora de produção."""
    from ..connect.monitoring import SCENARIOS
    if get_settings().env == "prod":
        raise HTTPException(404, "Not Found")
    return {"cenarios": [{"id": k, "descricao": v} for k, v in SCENARIOS.items()]}


@router.post("/monitoring/drills/{scenario}")
def monitoring_drill(scenario: str, user: User = Depends(require_role(ROLE_GESTOR))):
    """Avalia um cenário sintético com as MESMAS regras dos alertas reais. Não lê nem grava o banco."""
    from ..connect.monitoring import report, simulate
    if get_settings().env == "prod":
        raise HTTPException(404, "Not Found")
    try:
        core, pix = simulate(scenario)
    except ValueError:
        raise HTTPException(404, "Cenário desconhecido.") from None
    return {**report(core, pix), "simulated": True, "scenario": scenario}


# ---------------------------------------------------------------- PILOT-FINAL-01: Instagram e chat do site
def _channel_adapter(engine, channel: str, account_id: str):
    account = engine.account(channel, account_id)
    if account.adapter not in ("instagram_graph", "webchat"):
        raise HTTPException(404, "connect_callback_disabled")
    return account, engine.adapters[account.adapter]


def _external_channel_gate(request: Request, channel: str):
    """Instagram real: mesmas condições do WhatsApp + etapa do canal liberada no código."""
    from ..connect.meta_channels import CHANNEL_AUTHORIZED_UP_TO
    s = get_settings()
    if (request.url.scheme != "https" or not s.connect_enabled or not s.connect_rc_external_callbacks
            or not s.connect_rc_controls or s.connect_persistence != "database"
            or CHANNEL_AUTHORIZED_UP_TO.get(channel, "simulated") == "simulated"):
        raise HTTPException(404, "connect_callback_disabled")


def _admit_channel(request, db, engine, account):
    if engine.channel_controls is None:
        return
    try:
        peer = request.client.host if request.client else "unknown"
        engine.channel_controls.verify_callback(db, account, peer)
    except ChannelClosed:
        raise HTTPException(503, "connect_channel_paused", headers={"Retry-After": "60"}) from None
    except QuotaExceeded:
        raise HTTPException(429, "connect_callback_rate_limited", headers={"Retry-After": "60"}) from None
    except SQLAlchemyError:
        raise HTTPException(503, "connect_controls_unavailable") from None


@callback_router.get("/instagram/{account_id}")
def external_instagram_verify(account_id: str, request: Request, db: Session = Depends(get_db)):
    _external_channel_gate(request, "instagram")
    request.state.connect_keys = _simulation_keys()
    request.state.connect_cipher = _content_cipher(request.state.connect_keys)
    with _locked(request, db) as engine:
        account, adapter = _channel_adapter(engine, "instagram", account_id[:40])
        if adapter.simulated:
            raise HTTPException(404, "connect_callback_disabled")
        _admit_channel(request, db, engine, account)
        q = request.query_params
        challenge = adapter.verify_subscription(q.get("hub.mode"), q.get("hub.verify_token"), q.get("hub.challenge"))
    return PlainTextResponse(challenge, headers={"Cache-Control": "no-store"})


@callback_router.post("/instagram/{account_id}")
async def external_instagram_webhook(account_id: str, request: Request, db: Session = Depends(get_db)):
    _external_channel_gate(request, "instagram")
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "connect_json_required")
    body = await _read_body(request, _CLOUD_MAX_BODY)

    def receive():
        request.state.connect_keys = _simulation_keys()
        request.state.connect_cipher = _content_cipher(request.state.connect_keys)
        with _locked(request, db) as engine:
            account, adapter = _channel_adapter(engine, "instagram", account_id[:40])
            if adapter.simulated:
                raise HTTPException(404, "connect_callback_disabled")
            _admit_channel(request, db, engine, account)
            admission = lambda: engine.channel_controls.take_verified_callback(account)
            return engine.receive("instagram", account.account_id, body, dict(request.headers),
                                  CoreDirectory(db), admission=admission)
    try:
        await run_in_threadpool(receive)
    except QuotaExceeded:
        raise HTTPException(429, "connect_callback_rate_limited", headers={"Retry-After": "60"}) from None
    except SQLAlchemyError:
        raise HTTPException(503, "connect_callback_unavailable") from None
    return PlainTextResponse("OK", headers={"Cache-Control": "no-store"})


def _webchat_gate(request: Request):
    from ..connect.meta_channels import CHANNEL_AUTHORIZED_UP_TO
    s = get_settings()
    if not s.connect_enabled or not s.connect_webchat_widget:
        raise HTTPException(404, "connect_callback_disabled")
    # A etapa CONFIGURADA decide o caminho; a constante do código só limita até onde se pode ir.
    if CHANNEL_AUTHORIZED_UP_TO["webchat"] == "simulated" or s.connect_webchat_stage == "simulated":
        if s.env == "prod":
            raise HTTPException(404, "connect_callback_disabled")
    elif request.url.scheme != "https" or not s.connect_rc_controls:
        raise HTTPException(404, "connect_callback_disabled")
    request.state.connect_keys = _simulation_keys()
    request.state.connect_cipher = _content_cipher(request.state.connect_keys)


def _cors(origin: str | None) -> dict:
    h = {"Cache-Control": "no-store", "Vary": "Origin"}
    if origin:
        h.update({"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Headers": "Content-Type, X-Connect-Session",
                  "Access-Control-Allow-Methods": "GET, POST"})
    return h


class WebchatSessionIn(BaseModel):
    invite: str | None = Field(default=None, max_length=64)


@callback_router.options("/webchat/{account_id}/{action}")
def webchat_preflight(account_id: str, action: str, request: Request, db: Session = Depends(get_db)):
    _webchat_gate(request)
    origin = request.headers.get("origin")
    with _locked(request, db) as engine:
        _, adapter = _channel_adapter(engine, "webchat", account_id[:40])
        if not adapter.origin_allowed(account_id, origin):
            raise HTTPException(403, "webchat_origin_not_allowed")
    return PlainTextResponse("", headers=_cors(origin))


@callback_router.post("/webchat/{account_id}/session")
def webchat_session(account_id: str, payload: WebchatSessionIn, request: Request, db: Session = Depends(get_db)):
    from fastapi.responses import JSONResponse
    _webchat_gate(request)
    origin = request.headers.get("origin")
    with _locked(request, db) as engine:
        account, adapter = _channel_adapter(engine, "webchat", account_id[:40])
        _admit_channel(request, db, engine, account)
        out = adapter.issue_session(account.account_id, origin, payload.invite)
    return JSONResponse(out, headers=_cors(origin))


@callback_router.post("/webchat/{account_id}/messages")
async def webchat_messages(account_id: str, request: Request, db: Session = Depends(get_db)):
    from fastapi.responses import JSONResponse
    _webchat_gate(request)
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(415, "connect_json_required")
    body = await _read_body(request, 16 * 1024)
    origin = request.headers.get("origin")

    def receive():
        with _locked(request, db) as engine:
            account, _ = _channel_adapter(engine, "webchat", account_id[:40])
            _admit_channel(request, db, engine, account)
            r = engine.receive("webchat", account.account_id, body, dict(request.headers), CoreDirectory(db))
            return {"accepted": r["processed"], "duplicates": r["duplicates"]}
    return JSONResponse(await run_in_threadpool(receive), headers=_cors(origin))


class WebchatInboxIn(BaseModel):
    after: str | None = Field(default=None, max_length=32)
    ack: list[Annotated[str, Field(pattern=r"^web-[0-9a-f]{24}$")]] = Field(default_factory=list, max_length=50)


@callback_router.post("/webchat/{account_id}/inbox")
def webchat_inbox(account_id: str, body: WebchatInboxIn, request: Request, db: Session = Depends(get_db)):
    """POST de propósito: navegador só manda `Origin` em GET entre origens; aqui ele vai sempre."""
    after = body.after
    from fastapi.responses import JSONResponse
    _webchat_gate(request)
    origin = request.headers.get("origin")
    with _locked(request, db) as engine:
        account, adapter = _channel_adapter(engine, "webchat", account_id[:40])
        session = adapter.authorize_pull(account.account_id, request.headers.get("x-connect-session"), origin)
        msgs = engine.webchat_mailbox(account.account_id, session, after=after, ack=tuple(body.ack))
    return JSONResponse({"messages": msgs}, headers=_cors(origin))


class ChannelFixture(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    contact: str = Field(pattern=r"^[0-9]{4}$")       # sufixo do IGSID fictício 9000000xxxxxx


@router.post("/sim/instagram/{account_id}/fixture")
def sim_instagram_fixture(account_id: str, payload: ChannelFixture, request: Request, db: Session = Depends(get_db),
                          user: User = Depends(require_role(ROLE_ADMIN))):
    """Demo: monta o webhook OFICIAL do Instagram (sintético), assina e entrega pelo mesmo caminho real."""
    import json as _json
    import time as _time
    import uuid as _uuid
    from ..connect.meta_channels import ig_inbound
    with _locked(request, db) as engine:
        account, adapter = _channel_adapter(engine, "instagram", account_id[:40])
        if not adapter.simulated:
            raise HTTPException(404, "simulation_only")
        _tenant(account.tenant, user)
        body = _json.dumps(ig_inbound(account.account_id, "900000000" + payload.contact,
                                      "aWdfZAG1demo" + _uuid.uuid4().hex[:16], int(_time.time() * 1000) - 1000,
                                      text=payload.text)).encode()
        r = engine.receive("instagram", account.account_id, body, {"X-Hub-Signature-256": adapter.sign(body)},
                           CoreDirectory(db))
    return {"processed": r["processed"], "duplicates": r["duplicates"], "conversations": r["conversations"]}


# ---------------------------------------------------------------- PILOT-FINAL-01: pausa imediata da IA
def _llm_pause_file():
    path = get_settings().connect_soprana_llm_pause_file
    if not path:
        raise HTTPException(409, "llm_pause_file_not_configured")
    return path


@router.post("/soprana/llm/pause")
def soprana_llm_pause(request: Request, db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_ADMIN))):
    """Nenhuma chamada sai a partir de agora (todas as instâncias do host). O atendimento segue com o literal."""
    path = _llm_pause_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600, exist_ok=True)
    audit(db, "connect.soprana.llm_paused", "soprana_llm", "external", user.id, getattr(request.state, "request_id", None))
    db.commit()
    return {"paused": True}


@router.post("/soprana/llm/resume")
def soprana_llm_resume(request: Request, db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_ADMIN))):
    path = _llm_pause_file()
    path.unlink(missing_ok=True)
    audit(db, "connect.soprana.llm_resumed", "soprana_llm", "external", user.id, getattr(request.state, "request_id", None))
    db.commit()
    return {"paused": False}
