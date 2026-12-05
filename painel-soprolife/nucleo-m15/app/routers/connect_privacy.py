"""CONNECT-PRIVACY-ONBOARDING — Central de Privacidade (dentro do CRM) e laboratório do primeiro
atendimento. Montado SÓ com `M15_CONNECT_ENABLED=true` e fora de produção (ver app/main.py):
nesta entrega nada é ativado de verdade.

RBAC: leitura e registro de recusa/revogação = `operacional`; vínculo a cadastro = `gestor`;
laboratório (simulador de celular) = `admin`. EEGLife exige `can_access_eeg`. Respostas não
contêm telefone, nome nem conteúdo — só referência mascarada e códigos fechados.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..connect.adapters import keyed_digest
from ..connect.directory import CoreDirectory
from ..connect import privacy as pv
from ..db import get_db
from ..models import User
from ..security import ROLE_ADMIN, ROLE_GESTOR, ROLE_OPERACIONAL, can_access_eeg, require_role

router = APIRouter(prefix="/connect/privacy", tags=["connect-privacy"])
Tenant = Literal["soprolife", "eeglife"]
_REF = r"^[0-9a-f]{16,128}$"


def _gate() -> None:
    s = get_settings()
    if not s.connect_enabled or s.env == "prod":
        raise HTTPException(404, "connect_disabled")


def _tenant(tenant: str, user: User) -> str:
    if tenant == "eeglife" and not can_access_eeg(user):
        raise HTTPException(403, "Permissão insuficiente para a operação EEGLife.")
    return tenant


def _catalog(request: Request) -> pv.PolicyCatalog:
    cat = getattr(request.app.state, "privacy_catalog", None)
    if cat is None:
        cat = request.app.state.privacy_catalog = pv.PolicyCatalog.load()
    return cat


def _ledger(request: Request, db: Session):
    _gate()
    if get_settings().connect_persistence != "database":
        led = getattr(request.app.state, "privacy_ledger", None)
        if led is None:
            led = request.app.state.privacy_ledger = pv.MemoryLedger()
        return led
    return pv.SqlLedger(db)      # tabelas canônicas da migração c041204prv


def _fail(exc: pv.PrivacyError):
    status = 404 if exc.code == "subject_not_found" else 422
    raise HTTPException(status, exc.code) from None


@router.get("/policies")
def policies(request: Request, tenant: Tenant = "soprolife",
             user: User = Depends(require_role(ROLE_OPERACIONAL))):
    _gate()
    p = _catalog(request).current(_tenant(tenant, user))
    return {"tenant": p.tenant, "version": p.version, "status": p.status, "approved": p.approved,
            "url": p.policy_url, "summary": list(p.summary), "full_text": list(p.full_text),
            "purposes": p.purposes, "history": _catalog(request).versions(p.tenant)}


@router.get("/overview")
def overview(request: Request, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
             user: User = Depends(require_role(ROLE_OPERACIONAL))):
    center = pv.PrivacyCenter(_catalog(request), _ledger(request, db))
    return center.overview(_tenant(tenant, user))


@router.get("/subjects/{ref}")
def subject(ref: str, request: Request, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
            user: User = Depends(require_role(ROLE_OPERACIONAL))):
    if not __import__("re").fullmatch(_REF, ref):
        raise HTTPException(404, "subject_not_found")
    try:
        return pv.PrivacyCenter(_catalog(request), _ledger(request, db)).subject(_tenant(tenant, user), ref)
    except pv.PrivacyError as exc:
        _fail(exc)


class RecordIn(BaseModel):
    tenant: Tenant = "soprolife"
    purpose: Literal["lembretes", "marketing", "aprendizado_ia"]
    decision: Literal["recusado", "revogado"]
    reason: Literal["pedido_por_telefone", "pedido_presencial", "pedido_por_email", "pedido_no_canal", "outro"]


@router.post("/subjects/{ref}/record")
def record(ref: str, body: RecordIn, request: Request, db: Session = Depends(get_db),
           user: User = Depends(require_role(ROLE_OPERACIONAL))):
    tenant = _tenant(body.tenant, user)
    try:
        out = pv.PrivacyCenter(_catalog(request), _ledger(request, db)).staff_record(
            tenant, ref, body.purpose, body.decision, user_id=user.id, reason=body.reason)
    except pv.PrivacyError as exc:
        _fail(exc)
    audit(db, user_id=user.id, acao="connect.privacy.staff_record", entidade="connect_privacy",
          entidade_id=None, detalhes={"tenant": tenant, "purpose": body.purpose, "decision": body.decision,
                                     "reason": body.reason})
    db.commit()
    return out


class LinkIn(BaseModel):
    tenant: Tenant = "soprolife"
    person_id: str = Field(min_length=8, max_length=36)


@router.post("/subjects/{ref}/link")
def link(ref: str, body: LinkIn, request: Request, db: Session = Depends(get_db),
         user: User = Depends(require_role(ROLE_GESTOR))):
    tenant = _tenant(body.tenant, user)
    directory = CoreDirectory(db)
    if not directory.exists(tenant, body.person_id):
        raise HTTPException(404, "person_not_found")
    minor = directory.is_minor(tenant, body.person_id)     # pela ficha, nunca pelo cliente
    try:
        out = pv.PrivacyCenter(_catalog(request), _ledger(request, db)).link_person(
            tenant, ref, body.person_id, user_id=user.id, minor=minor)
    except pv.PrivacyError as exc:
        _fail(exc)
    audit(db, user_id=user.id, acao="connect.privacy.link", entidade="connect_privacy",
          entidade_id=None, detalhes={"tenant": tenant, "minor": minor})
    db.commit()
    return out


@router.get("/people/{person_id}")
def person_consents(person_id: str, request: Request, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                    user: User = Depends(require_role(ROLE_GESTOR))):
    """Consentimento CANÔNICO por finalidade da pessoa (vale em todos os canais)."""
    tenant = _tenant(tenant, user)
    if not CoreDirectory(db).exists(tenant, person_id):
        raise HTTPException(404, "person_not_found")
    canon = _ledger(request, db).canonical(tenant, person_id)
    return {"tenant": tenant, "purposes": {p: {**v, "updated_at": v["updated_at"].isoformat()}
                                           for p, v in canon.items()}}


# ------------------------------------------------------------- laboratório (simulador)

class LabIn(BaseModel):
    tenant: Tenant = "soprolife"
    channel: Literal["whatsapp", "instagram", "webchat"] = "whatsapp"
    sender: str = Field(pattern=r"^sim-[a-z0-9-]{1,24}$")   # rótulo SINTÉTICO, nunca telefone
    button_id: str | None = Field(None, max_length=80)
    text: str | None = Field(None, max_length=500)
    shared: bool = False
    minor: bool = False


@router.post("/lab/message")
def lab_message(body: LabIn, request: Request, db: Session = Depends(get_db),
                user: User = Depends(require_role(ROLE_ADMIN))):
    _gate()
    s = get_settings()
    secret = s.connect_sim_secret.get_secret_value().encode() if s.connect_sim_secret else b""
    if len(secret) < 16:
        raise HTTPException(503, "connect_simulation_keys_missing")
    tenant = _tenant(body.tenant, user)
    ref = keyed_digest(secret, "connect-privacy-lab-v1", f"{tenant}:{body.channel}:{body.sender}")
    ob = pv.Onboarding(_catalog(request), _ledger(request, db))
    out = ob.handle(tenant, body.channel, ref, pv.Inbound(body.button_id, body.text),
                    minor_hint=body.minor, shared_hint=body.shared)
    db.commit()
    return {"ref": ref, "step": out.step, "recorded": out.recorded, "handoff": out.handoff,
            "automation_allowed": out.automation_allowed, "held_message": out.held_message,
            "simulated": True,
            "messages": [{"step": p.step, "payload": pv.render(p, body.channel)} for p in out.prompts]}
