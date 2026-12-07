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


# ------------------------------------------------------------- governança (SOPRANA-OPERATIONAL-01)

from ..connect import privacy_governance as gv  # noqa: E402


def _gov(request: Request, db: Session | None = None) -> dict:
    """Arquivo + revisão APROVADA mais recente (PILOT-FINAL-01). Rascunho nunca vale."""
    if db is not None and get_settings().connect_persistence == "database":
        return gv.effective_governance(db)
    g = getattr(request.app.state, "privacy_governance", None)
    if g is None:
        g = request.app.state.privacy_governance = gv.load_governance()
    return g


def _gov_fail(exc: gv.GovernanceError):
    raise HTTPException(exc.status, exc.code) from None


def _db_only(db: Session) -> None:
    _gate()
    if get_settings().connect_persistence != "database":
        raise HTTPException(404, "privacy_governance_requires_database")


@router.get("/governance")
def governance(request: Request, db: Session = Depends(get_db),
               user: User = Depends(require_role(ROLE_OPERACIONAL))):
    """Decisões jurídicas configuradas (ou pendentes), fornecedores/operadores e bases separadas."""
    _gate()
    g = _gov(request, db)
    pending = gv.pending_decisions(g)
    return {"approved_revision": g.get("_approved_revision"), "categories": g["categories"], "bases": g["bases"], "processors": g["processors"],
            "controller": g["controller"], "request_deadline_days": g.get("request_deadline_days"),
            "protected": sorted(gv.PROTECTED), "pending_decisions": pending}


class RequestIn(BaseModel):
    tenant: Tenant = "soprolife"
    kind: Literal["acesso", "eliminacao", "revogacao", "correcao"]
    person_id: str | None = Field(None, min_length=8, max_length=36)
    subject_ref: str | None = Field(None, pattern=_REF)
    origin: Literal["pedido_no_canal", "pedido_por_telefone", "pedido_presencial", "pedido_por_email", "outro"]
    requester: Literal["titular", "responsavel"] = "titular"


def _req(db, tenant, request_id):
    from ..models import PrivacyRequest
    row = db.get(PrivacyRequest, request_id[:36])
    if row is None or row.tenant != tenant:
        raise HTTPException(404, "request_not_found")
    return row


@router.post("/requests")
def open_privacy_request(body: RequestIn, request: Request, db: Session = Depends(get_db),
                         user: User = Depends(require_role(ROLE_OPERACIONAL))):
    _db_only(db)
    tenant = _tenant(body.tenant, user)
    if body.person_id and not CoreDirectory(db).exists(tenant, body.person_id):
        raise HTTPException(404, "person_not_found")
    try:
        row = gv.open_request(db, _gov(request, db), tenant=tenant, kind=body.kind, person_id=body.person_id,
                              subject_ref=body.subject_ref, origin=body.origin, requester=body.requester,
                              user_id=user.id)
    except gv.GovernanceError as exc:
        _gov_fail(exc)
    audit(db, user_id=user.id, acao="connect.privacy.request_opened", entidade="privacy_request",
          entidade_id=row.id, detalhes={"tenant": tenant, "kind": body.kind, "status": row.status})
    db.commit()
    return gv.response_for(row)


@router.get("/requests")
def list_privacy_requests(request: Request, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                          user: User = Depends(require_role(ROLE_OPERACIONAL))):
    from sqlalchemy import select
    from ..models import PrivacyRequest
    _db_only(db)
    tenant = _tenant(tenant, user)
    rows = db.scalars(select(PrivacyRequest).where(PrivacyRequest.tenant == tenant)
                      .order_by(PrivacyRequest.received_at.desc()).limit(200)).all()
    return {"tenant": tenant, "items": [gv.response_for(r) for r in rows]}


@router.get("/requests/{request_id}")
def get_privacy_request(request_id: str, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                        user: User = Depends(require_role(ROLE_OPERACIONAL))):
    _db_only(db)
    return gv.response_for(_req(db, _tenant(tenant, user), request_id))


@router.post("/requests/{request_id}/refresh")
def refresh_privacy_request(request_id: str, request: Request, tenant: Tenant = "soprolife",
                            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    _db_only(db)
    row = _req(db, _tenant(tenant, user), request_id)
    try:
        gv.refresh(db, _gov(request, db), row)
    except gv.GovernanceError as exc:
        _gov_fail(exc)
    db.commit()
    return gv.response_for(row)


def revoke_all(request: Request, db: Session, row, user: User) -> list[str]:
    """Revoga SÓ finalidades de consentimento (nunca ciência nem base legal), em todas as refs do titular."""
    from sqlalchemy import select
    from ..models import ConnectPrivacyEvent
    refs = {row.subject_ref} if row.subject_ref else set()
    if row.person_id:
        refs |= set(db.scalars(select(ConnectPrivacyEvent.subject_ref).where(
            ConnectPrivacyEvent.tenant == row.tenant, ConnectPrivacyEvent.person_id == row.person_id)).all())
    center = pv.PrivacyCenter(_catalog(request), _ledger(request, db))
    reason = row.origin if row.origin in pv.REASONS else "outro"
    done = []
    for ref in sorted(r for r in refs if r):
        try:
            snap = center.subject(row.tenant, ref)["snapshot"]
        except pv.PrivacyError:
            continue
        for purpose in gv.CONSENT_PURPOSES:
            if (snap.get("purposes") or {}).get(purpose, {}).get("status") == "concedido":
                center.staff_record(row.tenant, ref, purpose, "revogado", user_id=user.id, reason=reason)
                done.append(purpose)
    return sorted(set(done))


class VersionIn(BaseModel):
    tenant: Tenant = "soprolife"
    version: str = Field(pattern=r"^[0-9A-Za-z.\-]{1,40}$")
    content: dict


class TransitionIn(BaseModel):
    tenant: Tenant = "soprolife"
    target: Literal["rascunho", "em_revisao", "aprovada", "publicada", "arquivada"]
    approver_name: str | None = Field(None, max_length=120)
    approval_reference: str | None = Field(None, max_length=200)
    policy_url: str | None = Field(None, pattern=r"^https://[^\s]{4,300}$")


@router.get("/policy-versions")
def policy_versions(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                    user: User = Depends(require_role(ROLE_OPERACIONAL))):
    from sqlalchemy import select
    from ..models import PrivacyPolicyVersion as V
    _db_only(db)
    tenant = _tenant(tenant, user)
    rows = db.scalars(select(V).where(V.tenant == tenant).order_by(V.created_at)).all()
    return {"tenant": tenant, "publish_enabled": get_settings().connect_privacy_policy_publish,
            "items": [gv.version_dict(r) for r in rows]}


@router.post("/policy-versions")
def create_policy_version(body: VersionIn, db: Session = Depends(get_db),
                          user: User = Depends(require_role(ROLE_GESTOR))):
    from sqlalchemy.exc import IntegrityError
    _db_only(db)
    tenant = _tenant(body.tenant, user)
    try:
        row = gv.create_version(db, tenant=tenant, version=body.version, content=body.content, user_id=user.id)
        db.flush()
    except gv.GovernanceError as exc:
        _gov_fail(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "policy_version_exists") from None
    audit(db, user_id=user.id, acao="connect.privacy.policy_draft", entidade="privacy_policy_version",
          entidade_id=row.id, detalhes={"tenant": tenant, "version": body.version})
    db.commit()
    return gv.version_dict(row)


@router.post("/policy-versions/{version_id}/transition")
def transition_policy_version(version_id: str, body: TransitionIn, db: Session = Depends(get_db),
                              user: User = Depends(require_role(ROLE_GESTOR))):
    from ..models import PrivacyPolicyVersion as V
    from ..security import user_effective_roles
    _db_only(db)
    tenant = _tenant(body.tenant, user)
    row = db.get(V, version_id[:36])
    if row is None or row.tenant != tenant:
        raise HTTPException(404, "policy_version_not_found")
    if body.target in ("aprovada", "publicada") and ROLE_ADMIN not in set(user_effective_roles(user)):
        raise HTTPException(403, "Aprovar ou publicar exige administrador.")
    try:
        gv.transition(row, body.target, user_id=user.id, approver_name=body.approver_name,
                      approval_reference=body.approval_reference, policy_url=body.policy_url,
                      publish_enabled=get_settings().connect_privacy_policy_publish)
    except gv.GovernanceError as exc:
        _gov_fail(exc)
    audit(db, user_id=user.id, acao="connect.privacy.policy_" + body.target, entidade="privacy_policy_version",
          entidade_id=row.id, detalhes={"tenant": tenant, "version": row.version})
    db.commit()
    return gv.version_dict(row)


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


# ------------------------------------------------------------- PILOT-FINAL-01: formulário de governança

class GovernanceDraftIn(BaseModel):
    content: dict


class GovernanceApprovalIn(BaseModel):
    approver_name: str = Field(min_length=3, max_length=120)
    approval_reference: str = Field(min_length=3, max_length=200)


@router.get("/governance/draft")
def governance_draft(request: Request, db: Session = Depends(get_db),
                     user: User = Depends(require_role(ROLE_ADMIN))):
    """Estado do formulário: último rascunho, última aprovada, governança efetiva e o que falta."""
    from sqlalchemy import select
    from ..models import PrivacyGovernanceDraft
    _db_only(db)
    last = lambda st: db.scalar(select(PrivacyGovernanceDraft).where(PrivacyGovernanceDraft.status == st)
                                .order_by(PrivacyGovernanceDraft.revision.desc()).limit(1))
    eff = _gov(request, db)
    draft, approved = last("rascunho"), last("aprovada")
    if draft is not None and approved is not None and draft.revision < approved.revision:
        draft = None
    return {"draft": gv.draft_dict(draft), "approved": gv.draft_dict(approved), "effective": eff,
            "pending_decisions": gv.pending_decisions(eff), "protected": sorted(gv.PROTECTED),
            "options": {"actions": list(gv.ACTIONS), "roles": list(gv.PROCESSOR_ROLES),
                        "processor_status": list(gv.PROCESSOR_STATUS), "triggers": list(gv.RETENTION_TRIGGERS),
                        "bases": list(gv.BASES), "controller_fields": list(gv.CONTROLLER_FIELDS)}}


@router.post("/governance/draft")
def save_governance_draft(body: GovernanceDraftIn, db: Session = Depends(get_db),
                          user: User = Depends(require_role(ROLE_ADMIN))):
    """Salva RASCUNHO (nova revisão). Não altera a governança efetiva."""
    _db_only(db)
    try:
        row = gv.save_draft(db, body.content, user_id=user.id)
    except gv.GovernanceError as exc:
        raise HTTPException(exc.status, {"code": exc.code, "errors": getattr(exc, "errors", [])}) from None
    audit(db, user_id=user.id, acao="connect.privacy.governance_draft_saved", entidade="privacy_governance",
          entidade_id=str(row.revision), detalhes={"revision": row.revision})
    db.commit()
    return gv.draft_dict(row)


@router.post("/governance/draft/{revision}/approve")
def approve_governance_draft(revision: int, body: GovernanceApprovalIn, db: Session = Depends(get_db),
                             user: User = Depends(require_role(ROLE_ADMIN))):
    """Aprovação HUMANA: nome e referência (ata, e-mail, parecer) informados por quem aprova."""
    _db_only(db)
    try:
        row = gv.approve_draft(db, revision, user_id=user.id, approver_name=body.approver_name,
                               approval_reference=body.approval_reference)
    except gv.GovernanceError as exc:
        raise HTTPException(exc.status, exc.code) from None
    audit(db, user_id=user.id, acao="connect.privacy.governance_approved", entidade="privacy_governance",
          entidade_id=str(row.revision), detalhes={"revision": row.revision})
    db.commit()
    return gv.draft_dict(row)
