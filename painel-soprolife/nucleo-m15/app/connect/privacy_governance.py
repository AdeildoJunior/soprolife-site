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


# ------------------------------------------------------------------ PILOT-FINAL-01: rascunho e aprovação
# Mesma estrutura do `privacy-governance.json`; aqui só se define o que um humano PODE editar.
# Rascunho nunca é aplicado. A revisão aprovada (nome + referência informados por quem aprova)
# sobrepõe o arquivo. Nada é preenchido pelo sistema.
CONTROLLER_FIELDS = ("name", "cnpj", "dpo_name", "dpo_contact", "institutional_email", "institutional_phone",
                     "address", "approved_by")
CATEGORY_FIELDS = ("action", "legal_basis", "retention")
PROCESSOR_FIELDS = ("role", "country", "contract", "dpa", "status")
PROCESSOR_ROLES = ("operador", "suboperador", "controlador_conjunto")
PROCESSOR_STATUS = ("pendente", "em_negociacao", "aprovado", "recusado")
BASES = ("consentimento", "ciencia", "obrigacao_legal", "atendimento")
RETENTION_TRIGGERS = ("ultimo_atendimento", "emissao_documento", "encerramento_relacao", "revogacao")
INDEFINITE = ("indefinid", "permanente", "para sempre", "eterno", "sem prazo")
MAX_TEXT = 300


class _Draft:
    def __init__(self):
        self.errors: list[str] = []

    def text(self, value, where, limit=MAX_TEXT):
        if value is None:
            return None
        if not isinstance(value, str) or len(value) > limit:
            self.errors.append(f"{where}:invalid")
            return None
        v = value.strip()
        return v or None


def validate_draft(content: dict, base: dict | None = None) -> dict:
    """Normaliza o rascunho. Chave desconhecida, categoria/fornecedor inexistente, prazo
    indefinido ou ação proibida em categoria protegida ⇒ GovernanceError com a lista."""
    base = base or load_governance()
    if not isinstance(content, dict):
        raise GovernanceError("draft_invalid")
    d, out = _Draft(), {}
    allowed = {"controller", "request_deadline_days", "categories", "bases", "processors"}
    d.errors += [f"{k}:unknown" for k in content if k not in allowed]
    ctrl = content.get("controller") or {}
    if not isinstance(ctrl, dict):
        d.errors.append("controller:invalid")
        ctrl = {}
    d.errors += [f"controller.{k}:unknown" for k in ctrl if k not in CONTROLLER_FIELDS]
    out["controller"] = {k: d.text(ctrl.get(k), f"controller.{k}") for k in CONTROLLER_FIELDS}
    days = content.get("request_deadline_days")
    if days is not None and (isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 90):
        d.errors.append("request_deadline_days:invalid")
        days = None
    out["request_deadline_days"] = days
    cats_in = content.get("categories") or {}
    if not isinstance(cats_in, dict):
        d.errors.append("categories:invalid")
        cats_in = {}
    d.errors += [f"categories.{k}:unknown" for k in cats_in if k not in base["categories"]]
    out["categories"] = {}
    for name in base["categories"]:
        c = cats_in.get(name) or {}
        if not isinstance(c, dict):
            d.errors.append(f"categories.{name}:invalid")
            c = {}
        d.errors += [f"categories.{name}.{k}:unknown" for k in c if k not in CATEGORY_FIELDS]
        action = c.get("action", base["categories"][name]["action"])
        if action not in ACTIONS:
            d.errors.append(f"categories.{name}.action:invalid")
            action = base["categories"][name]["action"]
        if name in PROTECTED and action != "reter":
            d.errors.append(f"categories.{name}.action:protected")
            action = "reter"
        out["categories"][name] = {"action": action,
                                   "legal_basis": d.text(c.get("legal_basis"), f"categories.{name}.legal_basis"),
                                   "retention": _retention(d, c.get("retention"), name)}
    bases_in = content.get("bases") or {}
    if not isinstance(bases_in, dict):
        d.errors.append("bases:invalid")
        bases_in = {}
    d.errors += [f"bases.{k}:unknown" for k in bases_in if k not in BASES]
    out["bases"] = {}
    for k in BASES:
        b = bases_in.get(k) or {}
        if not isinstance(b, dict) or set(b) - {"basis", "approved"}:
            d.errors.append(f"bases.{k}:invalid")
            b = {}
        out["bases"][k] = {"basis": d.text(b.get("basis"), f"bases.{k}.basis"), "approved": b.get("approved") is True}
    procs_in = content.get("processors") or {}
    names = [p["name"] for p in base["processors"]]
    if not isinstance(procs_in, dict):
        d.errors.append("processors:invalid")
        procs_in = {}
    d.errors += [f"processors.{k}:unknown" for k in procs_in if k not in names]
    out["processors"] = {}
    for n in names:
        p = procs_in.get(n) or {}
        if not isinstance(p, dict):
            d.errors.append(f"processors.{n}:invalid")
            p = {}
        d.errors += [f"processors.{n}.{k}:unknown" for k in p if k not in PROCESSOR_FIELDS]
        role = p.get("role")
        status = p.get("status") or "pendente"
        if role is not None and role not in PROCESSOR_ROLES:
            d.errors.append(f"processors.{n}.role:invalid")
            role = None
        if status not in PROCESSOR_STATUS:
            d.errors.append(f"processors.{n}.status:invalid")
            status = "pendente"
        entry = {"role": role, "country": d.text(p.get("country"), f"processors.{n}.country", 80),
                 "contract": d.text(p.get("contract"), f"processors.{n}.contract"),
                 "dpa": d.text(p.get("dpa"), f"processors.{n}.dpa"), "status": status}
        if status == "aprovado" and not (entry["role"] and entry["country"] and entry["contract"] and entry["dpa"]):
            d.errors.append(f"processors.{n}.status:approved_requires_role_country_contract_dpa")
        out["processors"][n] = entry
    if d.errors:
        exc = GovernanceError("draft_invalid")
        exc.errors = d.errors[:50]
        raise exc
    return out


def _retention(d: _Draft, value, name: str):
    """Prazo FINITO com referência: {"months": 1..1200, "trigger": ..., "legal_reference": "..."}.
    Sem retenção indefinida universal: texto livre de "permanente/indefinido" é recusado."""
    if value is None:
        return None
    where = f"categories.{name}.retention"
    if isinstance(value, str):
        d.errors.append(f"{where}:structured_required" if not any(w in value.lower() for w in INDEFINITE)
                        else f"{where}:indefinite_refused")
        return None
    if not isinstance(value, dict) or set(value) - {"months", "trigger", "legal_reference"}:
        d.errors.append(f"{where}:invalid")
        return None
    months = value.get("months")
    if isinstance(months, bool) or not isinstance(months, int) or not 1 <= months <= 1200:
        d.errors.append(f"{where}.months:invalid")
        months = None
    trigger = value.get("trigger")
    if trigger not in RETENTION_TRIGGERS:
        d.errors.append(f"{where}.trigger:invalid")
        trigger = None
    ref = d.text(value.get("legal_reference"), f"{where}.legal_reference")
    if name in PROTECTED and not ref:
        d.errors.append(f"{where}.legal_reference:required_for_protected")
    return {"months": months, "trigger": trigger, "legal_reference": ref}


def apply_draft(base: dict, draft: dict) -> dict:
    """Governança efetiva = arquivo + revisão aprovada. Proteção fiscal/clínica reaplicada."""
    g = json.loads(json.dumps(base))
    g["controller"] = {**g["controller"], **{k: v for k, v in draft["controller"].items() if v}}
    if draft.get("request_deadline_days"):
        g["request_deadline_days"] = draft["request_deadline_days"]
    for name, c in draft["categories"].items():
        g["categories"][name].update({k: v for k, v in c.items() if v is not None})
        if name in PROTECTED:
            g["categories"][name]["action"], g["categories"][name]["protected"] = "reter", True
    for k, b in draft["bases"].items():
        g["bases"].setdefault(k, {}).update({"approved": b["approved"], **({"basis": b["basis"]} if b["basis"] else {})})
    for p in g["processors"]:
        upd = draft["processors"].get(p["name"]) or {}
        p.update({k: v for k, v in upd.items() if v is not None})
    return g


def pending_decisions(g: dict) -> list[str]:
    pending = [f"legal_basis:{k}" for k, c in g["categories"].items() if c["action"] in ("reter", "anonimizar")
               and not c.get("legal_basis")]
    pending += [f"retention:{k}" for k, c in g["categories"].items() if c["action"] in ("reter", "anonimizar")
                and not (isinstance(c.get("retention"), dict) and c["retention"].get("months"))]
    pending += [f"action:{k}" for k, c in g["categories"].items() if c["action"] == "pendente_decisao"]
    pending += [f"processor:{p['name']}" for p in g["processors"] if p.get("status") != "aprovado"]
    pending += [f"controller:{k}" for k in ("name", "dpo_name", "dpo_contact") if not g["controller"].get(k)]
    pending += [f"base:{k}" for k, b in g["bases"].items() if not k.startswith("_") and not b.get("approved")]
    if not g.get("request_deadline_days"):
        pending.append("request_deadline_days")
    return pending


def effective_governance(db, path: Path | None = None) -> dict:
    from sqlalchemy import select as _select
    from ..models import PrivacyGovernanceDraft
    base = load_governance(path)
    row = db.scalar(_select(PrivacyGovernanceDraft).where(PrivacyGovernanceDraft.status == "aprovada")
                    .order_by(PrivacyGovernanceDraft.revision.desc()).limit(1))
    if row is None:
        return base
    g = apply_draft(base, validate_draft(row.content, base))
    g["_approved_revision"] = {"revision": row.revision, "approved_by_name": row.approved_by_name,
                               "approval_reference": row.approval_reference,
                               "approved_at": row.approved_at.isoformat() if row.approved_at else None}
    return g


def save_draft(db, content: dict, *, user_id: str):
    from sqlalchemy import func as _f, select as _select
    from ..models import PrivacyGovernanceDraft
    clean = validate_draft(content)
    rev = int(db.scalar(_select(_f.max(PrivacyGovernanceDraft.revision))) or 0) + 1
    row = PrivacyGovernanceDraft(revision=rev, status="rascunho", content=clean, saved_by=user_id, saved_at=_now())
    db.add(row)
    db.flush()
    return row


def approve_draft(db, revision: int, *, user_id: str, approver_name: str, approval_reference: str):
    from sqlalchemy import select as _select
    from ..models import PrivacyGovernanceDraft
    row = db.scalar(_select(PrivacyGovernanceDraft).where(PrivacyGovernanceDraft.revision == revision)
                    .with_for_update())
    if row is None:
        raise GovernanceError("draft_not_found", 404)
    if row.status != "rascunho":
        raise GovernanceError("draft_not_pending", 409)
    if not (approver_name or "").strip() or not (approval_reference or "").strip():
        raise GovernanceError("approval_requires_name_and_reference")
    validate_draft(row.content)
    for old in db.scalars(_select(PrivacyGovernanceDraft).where(PrivacyGovernanceDraft.status == "aprovada")):
        old.status = "substituida"
    row.status = "aprovada"
    row.approved_by_name, row.approval_reference = approver_name.strip()[:120], approval_reference.strip()[:200]
    row.approved_by_user, row.approved_at = user_id, _now()
    return row


def draft_dict(row) -> dict | None:
    if row is None:
        return None
    return {"revision": row.revision, "status": row.status, "content": row.content,
            "saved_at": row.saved_at.isoformat(), "approved_by_name": row.approved_by_name,
            "approval_reference": row.approval_reference,
            "approved_at": row.approved_at.isoformat() if row.approved_at else None}
