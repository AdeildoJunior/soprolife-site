"""CONNECT-INTEGRATION-03 — painel operacional do laboratório Pix (09-C) no Núcleo.

Montado só com `M15_CONNECT_ENABLED` + `M15_CONNECT_PIX_LAB` fora de prod. Lê e grava
EXCLUSIVAMENTE o banco de laboratório `pix_lab_*` (cobranças, filas, PSP simulado e
receitas sintéticas `lab_fin_*`); o banco do núcleo só recebe a trilha de auditoria.

Papéis (RBAC do núcleo): operacional prepara; gestor aprova, trata exceções e
reprocessa; admin controla os workers. Quem preparou nunca aprova nem resolve a mesma
cobrança (o laboratório confere a identidade). `eeglife` exige `can_access_eeg`.
"""
from __future__ import annotations

import threading
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..models import User
from ..pix_lab.lab import PixLabError
from ..pix_lab.operations import REASONS, STATUSES, PixOperations
from ..pix_lab.persistent import Operator, PersistentPixLab
from ..pix_lab.postgres import LabDatabase
from ..pix_lab import workers
from ..security import (ROLE_ADMIN, ROLE_GESTOR, ROLE_OPERACIONAL, can_access_eeg, require_role,
                        user_effective_roles)

router = APIRouter(prefix="/connect/pix-lab", tags=["connect-pix-lab"])
Tenant = Literal["soprolife", "eeglife"]
_LOCK = threading.Lock()
_STATE: dict = {}
ACTIONS = {"accept_late": "Aceitar pagamento (baixa)", "refund_simulated": "Registrar devolução (simulada)",
           "discard_event": "Descartar evento", "close_review": "Encerrar revisão", "reprocess": "Reprocessar"}


def _lab() -> PersistentPixLab:
    s = get_settings()
    if not (s.connect_enabled and s.connect_pix_lab) or s.env == "prod":
        raise HTTPException(404, "Not Found")
    url = s.pix_lab_database_url.get_secret_value()
    with _LOCK:
        if _STATE.get("url") != url:
            if _STATE.get("lab"):
                _STATE["lab"].database.close()
            _STATE.update(url=url, lab=PersistentPixLab(
                LabDatabase(url), s.pix_lab_signing_key.get_secret_value().encode()))
        return _STATE["lab"]


def _tenant(tenant: str, user: User) -> str:
    if tenant == "eeglife" and not can_access_eeg(user):
        raise HTTPException(403, "Permissão insuficiente para a operação EEGLife.")
    return tenant


def identity(user: User) -> str:
    return "lab_user_" + str(user.id)


def _op(user: User, tenant: str, role: str) -> Operator:
    return Operator(identity(user), tenant, role)


def _call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except PixLabError as exc:
        raise HTTPException(exc.status, exc.code) from None


def _names(db: Session, ids) -> dict:
    wanted = {i[len("lab_user_"):] for i in ids if isinstance(i, str) and i.startswith("lab_user_")}
    rows = db.execute(select(User.id, User.nome).where(User.id.in_(wanted))).all() if wanted else []
    names = {"lab_user_" + str(uid): nome for uid, nome in rows}
    names["lab_worker_cli"] = "Worker (CLI)"
    return names


def _label(charge: dict, names: dict, me: str) -> dict:
    for key in ("prepared_by", "approved_by"):
        who = charge.get(key)
        charge[key + "_nome"] = None if who is None else ("Você" if who == me else names.get(who, "Outra pessoa"))
        charge[key + "_eu"] = who == me
    return charge


def _audit(db, request, user, acao, charge_id, **detalhes):
    audit(db, "connect.pix_lab." + acao, "pix_lab_charges", str(charge_id) if charge_id else None,
          user_id=user.id, request_id=request.state.request_id, detalhes=detalhes)
    db.commit()


@router.get("/overview")
def overview(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
             user: User = Depends(require_role(ROLE_OPERACIONAL))):
    lab = _lab()
    tenant = _tenant(tenant, user)
    roles = user_effective_roles(user)
    control = workers.control(lab)
    control["changed_by_nome"] = _names(db, [control["changed_by"]]).get(control["changed_by"])
    control["last_run_by_nome"] = _names(db, [control["last_run_by"]]).get(control["last_run_by"])
    return {"tenant": tenant, **PixOperations(lab).overview(tenant), "workers": control,
            "can": {"prepare": True, "approve": ROLE_GESTOR in roles, "workers": ROLE_ADMIN in roles},
            "vocab": {"actions": ACTIONS, "reasons": REASONS}, "statuses": list(STATUSES),
            "simulated": True}


@router.get("/charges")
def charges(tenant: Tenant = "soprolife", status: str | None = Query(None, max_length=24),
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    tenant = _tenant(tenant, user)
    rows = _call(PixOperations(_lab()).charges, tenant, status)
    names = _names(db, [r["prepared_by"] for r in rows] + [r["approved_by"] for r in rows])
    return {"itens": [_label(r, names, identity(user)) for r in rows]}


@router.get("/exceptions")
def exceptions(tenant: Tenant = "soprolife", user: User = Depends(require_role(ROLE_OPERACIONAL))):
    return {"itens": PixOperations(_lab()).exceptions(_tenant(tenant, user))}


@router.get("/revenues")
def revenues(tenant: Tenant = "soprolife", user: User = Depends(require_role(ROLE_OPERACIONAL))):
    return {"itens": PixOperations(_lab()).revenues(_tenant(tenant, user))}


@router.get("/charges/{charge_id}")
def detail(charge_id: UUID, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
           user: User = Depends(require_role(ROLE_OPERACIONAL))):
    tenant = _tenant(tenant, user)
    charge = _call(PixOperations(_lab()).detail, _op(user, tenant, "prepare"), charge_id)
    names = _names(db, [charge["prepared_by"], charge["approved_by"]]
                   + [r["resolved_by"] for r in charge["resolutions"]])
    for r in charge["resolutions"]:
        r["resolved_by_nome"] = "Você" if r["resolved_by"] == identity(user) else names.get(r["resolved_by"], "Outra pessoa")
        r.pop("resolved_by")
    return _label(charge, names, identity(user))


class Prepare(BaseModel):
    model_config = ConfigDict(extra="forbid")
    financial_entry_id: str = Field(pattern=r"^lab_fin_[A-Za-z0-9_-]{1,40}$")
    idempotency_key: str = Field(pattern=r"^lab_idem_[A-Za-z0-9_-]{8,48}$")


@router.post("/charges", status_code=201)
def prepare(payload: Prepare, request: Request, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
            user: User = Depends(require_role(ROLE_OPERACIONAL))):
    tenant = _tenant(tenant, user)
    ops = PixOperations(_lab())
    # O valor vem da receita canônica (sem digitação); a aprovação confere o snapshot.
    entry = next((r for r in ops.revenues(tenant) if r["id"] == payload.financial_entry_id), None)
    if entry is None:
        raise HTTPException(409, "financial_entry_not_available")
    actor = _op(user, tenant, "prepare")
    charge_id = _call(ops.lab.prepare, actor, payload.financial_entry_id, entry["amount"],
                      "lab_recipient_" + tenant, payload.idempotency_key)
    _audit(db, request, user, "preparada", charge_id, contexto=tenant, status="awaiting_approval")
    return detail(charge_id, tenant, db, user)


class Approve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: str = Field(pattern=r"^[0-9a-f]{64}$")


@router.post("/charges/{charge_id}/approve")
def approve(charge_id: UUID, payload: Approve, request: Request, tenant: Tenant = "soprolife",
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    tenant = _tenant(tenant, user)
    _call(_lab().approve, _op(user, tenant, "approve"), charge_id, payload.snapshot)
    _audit(db, request, user, "aprovada", charge_id, contexto=tenant, status="queued")
    return detail(charge_id, tenant, db, user)


class Resolve(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["accept_late", "refund_simulated", "discard_event", "close_review", "reprocess"]
    reason_code: str = Field(pattern=r"^[a-z_]{3,40}$")
    payment_ref: str | None = Field(None, pattern=r"^lab_e2e_[A-Za-z0-9_-]{1,56}$")
    event_id: str | None = Field(None, pattern=r"^lab_evt_[A-Za-z0-9_-]{1,56}$")


@router.post("/charges/{charge_id}/resolve")
def resolve(charge_id: UUID, payload: Resolve, request: Request, tenant: Tenant = "soprolife",
            db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    tenant = _tenant(tenant, user)
    result = _call(PixOperations(_lab()).resolve, _op(user, tenant, "approve"), charge_id, payload.action,
                   payload.reason_code, payment_ref=payload.payment_ref, event_id=payload.event_id)
    _audit(db, request, user, "excecao_resolvida", charge_id, contexto=tenant, decisao=payload.action,
           reason_code=payload.reason_code, status=result["status"])
    return detail(charge_id, tenant, db, user)


class Toggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    paused: bool


@router.post("/workers/control")
def workers_control(payload: Toggle, request: Request, db: Session = Depends(get_db),
                    user: User = Depends(require_role(ROLE_ADMIN))):
    result = workers.set_paused(_lab(), payload.paused, identity(user))
    _audit(db, request, user, "workers_pausados" if payload.paused else "workers_retomados", None,
           status="paused" if payload.paused else "running")
    return result


class Run(BaseModel):
    model_config = ConfigDict(extra="forbid")
    budget: int = Field(20, ge=1, le=workers.MAX_BUDGET)


@router.post("/workers/run")
def workers_run(payload: Run, request: Request, db: Session = Depends(get_db),
                user: User = Depends(require_role(ROLE_ADMIN))):
    result = workers.run_cycle(_lab(), actor=identity(user), budget=payload.budget, manual=True)
    _audit(db, request, user, "workers_ciclo_manual", None, resultado=result["state"])
    return result
