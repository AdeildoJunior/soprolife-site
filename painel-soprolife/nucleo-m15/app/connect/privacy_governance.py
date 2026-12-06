"""SOPRANA-OPERATIONAL-01 — Central de Privacidade: solicitações do titular, retenção e governança.

Regras (fechadas no código, não configuráveis):

* Fiscal e clínico são PROTEGIDOS: nunca entram em eliminação automática, qualquer que seja o JSON.
* Decisão jurídica é humana e explícita em `fixtures/connect/privacy-governance.json`. Categoria
  retida sem `legal_basis` ⇒ a resposta motivada não sai (`pendente_decisao_juridica`).
* Consentimento ≠ ciência ≠ obrigação legal: a revogação só mexe nas finalidades de CONSENTIMENTO.
* Nada de conteúdo, telefone ou nome na solicitação: só pessoa/referência, códigos e contagens.
* Eliminação no Connect usa o caminho existente (`engine.erase_contact`, com lápide); o resto do
  plano fica registrado para execução humana nos módulos de origem.
* Política: rascunho → em revisão → aprovada (nome e referência de quem aprovou, informados por
  humano) → publicada (só com flag `connect_privacy_policy_publish` e etapa autorizada).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from sqlalchemy import func, or_, select

GOVERNANCE = Path(__file__).resolve().parents[2] / "fixtures" / "connect" / "privacy-governance.json"
PROTECTED = frozenset({"fiscal", "clinico"})
CONSENT_PURPOSES = ("lembretes", "marketing", "aprendizado_ia")
ACTIONS = ("reter", "eliminar", "anonimizar", "pendente_decisao")
POLICY_FLOW = {"rascunho": ("em_revisao", "arquivada"), "em_revisao": ("rascunho", "aprovada", "arquivada"),
               "aprovada": ("publicada", "arquivada"), "publicada": ("arquivada",), "arquivada": ()}


class GovernanceError(Exception):
    def __init__(self, code: str, status: int = 422):
        super().__init__(code)
        self.code, self.status = code, status


def load_governance(path: Path | None = None) -> dict:
    data = json.loads((path or GOVERNANCE).read_text(encoding="utf-8"))
    for name, cat in data["categories"].items():
        if cat.get("action") not in ACTIONS:
            raise GovernanceError("governance_action_invalid")
        if name in PROTECTED:
            cat["action"], cat["protected"] = "reter", True        # proteção não depende do JSON
    return data


def _now():
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ inventário (só contagens)

def inventory(db, tenant: str, person_id: str | None, subject_ref: str | None = None) -> dict:
    from ..models import (Consent, ConsentPurpose, ConnectConversation, EegEnrollment, EegExam, FinancialEntry,
                          FiscalDocument, Followup, Interaction, Lead, SpirometryExam)
    count = lambda stmt: int(db.scalar(stmt) or 0)
    out = {k: 0 for k in ("fiscal", "clinico", "financeiro", "consentimentos", "atendimento", "crm")}
    conversations = []
    if person_id:
        if tenant == "soprolife":
            exam_ids = select(SpirometryExam.id).where(SpirometryExam.person_id == person_id)
            fiscal_col, fin_col = FiscalDocument.spirometry_exam_id, FinancialEntry.spirometry_exam_id
        else:
            exam_ids = (select(EegExam.id).join(EegEnrollment, EegEnrollment.id == EegExam.enrollment_id)
                        .where(EegEnrollment.person_id == person_id))
            fiscal_col, fin_col = FiscalDocument.eeg_exam_id, FinancialEntry.eeg_exam_id
        out["clinico"] = count(select(func.count()).select_from(exam_ids.subquery()))
        out["fiscal"] = count(select(func.count()).select_from(FiscalDocument).where(
            or_(fiscal_col.in_(exam_ids), FiscalDocument.recipient_person_id == person_id)))
        out["financeiro"] = count(select(func.count()).select_from(FinancialEntry).where(fin_col.in_(exam_ids)))
        out["consentimentos"] = (count(select(func.count()).select_from(ConsentPurpose).where(
            ConsentPurpose.person_id == person_id, ConsentPurpose.tenant == tenant))
            + count(select(func.count()).select_from(Consent).where(Consent.person_id == person_id)))
        out["crm"] = sum(count(select(func.count()).select_from(m).where(m.person_id == person_id))
                         for m in (Followup, Lead, Interaction))
        conversations += db.scalars(select(ConnectConversation.id).where(
            ConnectConversation.tenant == tenant, ConnectConversation.erased_at.is_(None),
            or_(ConnectConversation.identity_person_id == person_id,
                ConnectConversation.observed_person_id == person_id))).all()
    if subject_ref:
        conversations += db.scalars(select(ConnectConversation.id).where(
            ConnectConversation.tenant == tenant, ConnectConversation.sender_ref == subject_ref,
            ConnectConversation.erased_at.is_(None))).all()
    conversations = sorted(set(conversations))
    out["atendimento"] = len(conversations)
    return {"counts": out, "conversations": conversations}


# ------------------------------------------------------------------ plano e decisão

def plan_for(gov: dict, kind: str, inv: dict) -> dict:
    """Plano estruturado. `ready` = pode responder; senão lista o que falta decidir (humano)."""
    cats, missing = [], []
    for name, n in inv["counts"].items():
        cfg = gov["categories"][name]
        action = cfg["action"] if kind == "eliminacao" else "informar"
        if kind == "eliminacao" and n and action in ("reter", "anonimizar") and not cfg.get("legal_basis"):
            missing.append(f"legal_basis:{name}")
        if kind == "eliminacao" and n and action == "pendente_decisao":
            missing.append(f"action:{name}")
        cats.append({"category": name, "label": cfg["label"], "count": n, "action": action,
                     "protected": name in PROTECTED, "legal_basis": cfg.get("legal_basis"),
                     "retention": cfg.get("retention")})
    return {"categories": cats, "missing_decisions": missing, "ready": not missing,
            "conversations": inv["conversations"] if kind == "eliminacao" else []}


def open_request(db, gov: dict, *, tenant: str, kind: str, person_id: str | None, subject_ref: str | None,
                 origin: str, requester: str, user_id: str, now=None):
    from ..models import PrivacyRequest
    if not person_id and not subject_ref:
        raise GovernanceError("subject_required")
    now = now or _now()
    days = gov.get("request_deadline_days")
    req = PrivacyRequest(tenant=tenant, kind=kind, status="em_analise", person_id=person_id,
                         subject_ref=subject_ref, origin=origin, requester=requester, received_at=now,
                         due_at=now + timedelta(days=int(days)) if days else None, created_by=user_id)
    req.plan = plan_for(gov, kind, inventory(db, tenant, person_id, subject_ref))
    if not req.plan["ready"]:
        req.status = "pendente_decisao_juridica"
    db.add(req)
    db.flush()
    return req


def refresh(db, gov: dict, req) -> None:
    if req.status in ("atendida", "atendida_parcial", "negada_motivada"):
        raise GovernanceError("request_closed", 409)
    req.plan = plan_for(gov, req.kind, inventory(db, req.tenant, req.person_id, req.subject_ref))
    req.status = "em_analise" if req.plan["ready"] else "pendente_decisao_juridica"


def decide(db, gov: dict, req, *, user_id: str, erase=None, revoke=None, now=None) -> dict:
    """Executa o que é do Connect e fecha com resposta MOTIVADA. `erase(conversation_id)` e
    `revoke(subject_ref, purpose)` vêm do chamador (caminhos existentes, com lápide e livro)."""
    refresh(db, gov, req)
    if not req.plan["ready"]:
        raise GovernanceError("pendente_decisao_juridica", 409)
    done = {"erased_conversations": 0, "revoked": []}
    if req.kind == "eliminacao":
        cat = {c["category"]: c for c in req.plan["categories"]}
        if cat["atendimento"]["action"] == "eliminar" and erase:
            for cid in req.plan["conversations"]:
                erase(cid)
                done["erased_conversations"] += 1
    if req.kind in ("revogacao", "eliminacao") and revoke:
        done["revoked"] = revoke()
    retained = [c for c in req.plan["categories"] if c["count"] and c["action"] in ("reter", "anonimizar")]
    pending_elsewhere = [c["category"] for c in req.plan["categories"]
                         if req.kind == "eliminacao" and c["count"] and c["action"] == "eliminar"
                         and c["category"] != "atendimento"]
    if req.kind == "eliminacao":
        req.status = "atendida_parcial" if retained or pending_elsewhere else "atendida"
    elif req.kind == "correcao":
        req.status = "em_analise"            # correção é feita no cadastro pelo humano; aqui só registra
    else:
        req.status = "atendida"
    req.plan = {**req.plan, "executed": done, "pending_in_source_modules": pending_elsewhere,
                "response": {"retained": [{"category": c["category"], "legal_basis": c["legal_basis"],
                                           "retention": c["retention"]} for c in retained]}}
    req.decided_at, req.decided_by = now or _now(), user_id
    return response_for(req)


def response_for(req) -> dict:
    """Resposta ao titular, só com categorias, contagens e fundamentos CONFIGURADOS por humano."""
    p = req.plan or {}
    return {"id": req.id, "kind": req.kind, "status": req.status, "received_at": req.received_at.isoformat(),
            "due_at": req.due_at.isoformat() if req.due_at else None,
            "decided_at": req.decided_at.isoformat() if req.decided_at else None,
            "categories": [{k: c[k] for k in ("category", "label", "count", "action", "protected", "legal_basis")}
                           for c in p.get("categories", [])],
            "missing_decisions": p.get("missing_decisions", []),
            "executed": p.get("executed"), "pending_in_source_modules": p.get("pending_in_source_modules", []),
            "retained": (p.get("response") or {}).get("retained", [])}


# ------------------------------------------------------------------ versões da política

REQUIRED_CONTENT = ("brand_name", "assistant_name", "summary", "full_text", "purposes")


def create_version(db, *, tenant: str, version: str, content: dict, user_id: str):
    from ..models import PrivacyPolicyVersion
    if any(k not in content for k in REQUIRED_CONTENT):
        raise GovernanceError("policy_content_incomplete")
    if set(content["purposes"]) != {"atendimento", *CONSENT_PURPOSES}:
        raise GovernanceError("policy_purposes_invalid")
    row = PrivacyPolicyVersion(tenant=tenant, version=version, status="rascunho", content=content,
                               created_by=user_id, created_at=_now())
    db.add(row)
    db.flush()
    return row


def transition(row, target: str, *, user_id: str, approver_name: str | None = None,
               approval_reference: str | None = None, policy_url: str | None = None,
               publish_enabled: bool = False) -> None:
    if target not in POLICY_FLOW.get(row.status, ()):
        raise GovernanceError("policy_transition_invalid", 409)
    if target == "aprovada":
        if not (approver_name or "").strip() or not (approval_reference or "").strip():
            raise GovernanceError("approval_requires_name_and_reference")
        row.approved_by_name, row.approval_reference = approver_name.strip()[:120], approval_reference.strip()[:200]
        row.approved_at, row.approved_by_user = _now(), user_id
        if policy_url:
            row.content = {**row.content, "policy_url": policy_url}
    if target == "publicada":
        if not publish_enabled:
            raise GovernanceError("policy_publish_disabled", 409)
        if not row.approved_by_name or not row.content.get("policy_url"):
            raise GovernanceError("policy_not_approved", 409)
        row.published_at = _now()
    if target == "rascunho":
        row.approved_by_name = row.approval_reference = row.approved_at = row.approved_by_user = None
    row.status = target


def version_dict(row) -> dict:
    return {"id": row.id, "tenant": row.tenant, "version": row.version, "status": row.status,
            "content": row.content, "created_at": row.created_at.isoformat(),
            "approved_by_name": row.approved_by_name, "approval_reference": row.approval_reference,
            "approved_at": row.approved_at.isoformat() if row.approved_at else None,
            "published_at": row.published_at.isoformat() if row.published_at else None}
