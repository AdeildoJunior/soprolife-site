"""CONNECT-05-A — API da central Soprana Intelligence (`/connect/soprana/*`).

Mesmos portões do Connect (`ConnectRoute`: 404 com a flag desligada ou em
prod, 503 sem chaves) antes de autenticar. RBAC existente:

- ler, laboratório e retorno humano: `operacional`;
- criar/editar rascunho, aprovar, publicar, arquivar e revisar retorno: `gestor`
  (aprovar exige pessoa diferente do autor; preparo exige `medico` ou `admin`);
- persona: rascunho só `admin`; aprovação/publicação por outra pessoa (`gestor`).

`tenant=eeglife` exige `can_access_eeg`. Outra marca = 404. Escritas auditadas
sem corpo de texto. O laboratório não grava a pergunta.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..connect.intelligence import CATEGORIES, Brain, IntelError
from ..db import get_db
from ..models import User
from ..security import (ROLE_ADMIN, ROLE_GESTOR, ROLE_OPERACIONAL, can_access_eeg, require_role,
                        user_effective_roles)
from .connect import ConnectRoute

router = APIRouter(prefix="/connect/soprana", tags=["connect"], route_class=ConnectRoute)
Tenant = Literal["soprolife", "eeglife"]


def _tenant(tenant: str, user: User) -> str:
    if tenant == "eeglife" and not can_access_eeg(user):
        raise HTTPException(403, "Permissão insuficiente para a operação EEGLife.")
    return tenant


def _run(db: Session, fn, *, write: bool = False):
    try:
        out = fn(Brain(db))
        if write:
            db.commit()
        return out
    except IntelError as exc:
        db.rollback()
        raise HTTPException(exc.status, exc.code) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "soprana_conflict") from None


class ArticleFields(BaseModel):
    title: str = Field(max_length=200)
    body: str = Field(max_length=4000)
    source: str = Field(max_length=300)
    keywords: list[str] = Field(default_factory=list, max_length=20)
    canonical_ref: str | None = Field(default=None, max_length=40)
    valid_from: str | None = Field(default=None, max_length=10)
    valid_until: str | None = Field(default=None, max_length=10)
    change_note: str | None = Field(default=None, max_length=300)


class ArticleCreate(ArticleFields):
    category: str = Field(max_length=20)
    slug: str = Field(max_length=60)


class PersonaFields(BaseModel):
    display_name: str = Field(max_length=60)
    tone: str = Field(max_length=300)
    greeting: str | None = Field(default=None, max_length=400)
    closing: str | None = Field(default=None, max_length=400)
    extra_limits: list[str] = Field(default_factory=list, max_length=12)
    max_answer_chars: int = 700
    change_note: str | None = Field(default=None, max_length=300)


class FeedbackFields(BaseModel):
    kind: str = Field(max_length=20)
    note: str = Field(max_length=800)
    article_id: str | None = Field(default=None, max_length=36)


class LabQuestion(BaseModel):
    question: str = Field(max_length=600)
    provider: str = Field(default="local", max_length=20)


class Review(BaseModel):
    decision: Literal["accepted", "rejected"]


@router.get("/overview")
def overview(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
             user: User = Depends(require_role(ROLE_OPERACIONAL))):
    t = _tenant(tenant, user)
    out = _run(db, lambda b: b.overview(t))
    roles = user_effective_roles(user)
    out["can"] = {"edit": ROLE_GESTOR in roles, "persona_draft": ROLE_ADMIN in roles,
                  "clinical_approve": bool(roles & {"medico", ROLE_ADMIN})}
    out["category_labels"] = CATEGORIES
    return out


@router.get("/articles")
def articles(tenant: Tenant = "soprolife", category: str | None = Query(default=None, max_length=20),
             state: str | None = Query(default=None, max_length=10), db: Session = Depends(get_db),
             user: User = Depends(require_role(ROLE_OPERACIONAL))):
    t = _tenant(tenant, user)
    return {"itens": _run(db, lambda b: b.list(t, category=category, state=state))}


class ArticleSearch(BaseModel):
    q: str | None = Field(default=None, max_length=60)
    category: str | None = Field(default=None, max_length=20)
    state: str | None = Field(default=None, max_length=10)


@router.post("/articles/search")
def articles_search(payload: ArticleSearch, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                    user: User = Depends(require_role(ROLE_OPERACIONAL))):
    t = _tenant(tenant, user)
    return {"itens": _run(db, lambda b: b.list(t, category=payload.category, state=payload.state,
                                                query=payload.q))}


@router.post("/articles")
def create(payload: ArticleCreate, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
           user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    data = payload.model_dump()
    category, slug = data.pop("category"), data.pop("slug")
    return _run(db, lambda b: b.create(t, category, slug, data, user.id), write=True)


@router.get("/articles/{article_id}")
def detail(article_id: str, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
           user: User = Depends(require_role(ROLE_OPERACIONAL))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: {**b.detail(t, article_id[:36]), "history": b.history(t, article_id[:36])})


@router.post("/articles/{article_id}/versions")
def new_version(article_id: str, payload: ArticleFields, tenant: Tenant = "soprolife",
                db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.new_version(t, article_id[:36], payload.model_dump(), user.id), write=True)


@router.put("/versions/{version_id}")
def update_draft(version_id: str, payload: ArticleFields, tenant: Tenant = "soprolife",
                 db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.update_draft(t, version_id[:36], payload.model_dump(), user.id), write=True)


@router.post("/versions/{version_id}/{action}")
def transition(version_id: str, action: Literal["approve", "publish", "archive"], tenant: Tenant = "soprolife",
               db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    vid = version_id[:36]
    if action == "approve":
        return _run(db, lambda b: b.approve(t, vid, user.id, user_effective_roles(user)), write=True)
    if action == "publish":
        return _run(db, lambda b: b.publish(t, vid, user.id), write=True)
    return _run(db, lambda b: b.archive(t, vid, user.id), write=True)


@router.get("/persona")
def persona(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
            user: User = Depends(require_role(ROLE_OPERACIONAL))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.persona(t))


@router.post("/persona")
def persona_draft(payload: PersonaFields, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                  user: User = Depends(require_role(ROLE_ADMIN))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.persona_draft(t, payload.model_dump(), user.id), write=True)


@router.post("/persona/{persona_id}/{action}")
def persona_transition(persona_id: str, action: Literal["approve", "publish", "archive"],
                       tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                       user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.persona_transition(t, persona_id[:36], action, user.id), write=True)


@router.get("/feedback")
def feedback(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
             user: User = Depends(require_role(ROLE_OPERACIONAL))):
    t = _tenant(tenant, user)
    return {"itens": _run(db, lambda b: b.feedback_list(t))}


@router.post("/feedback")
def feedback_create(payload: FeedbackFields, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                    user: User = Depends(require_role(ROLE_OPERACIONAL))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.feedback_create(t, payload.model_dump(), user.id), write=True)


@router.post("/feedback/{feedback_id}/review")
def feedback_review(feedback_id: str, payload: Review, tenant: Tenant = "soprolife",
                    db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.feedback_review(t, feedback_id[:36], payload.decision, user.id), write=True)


@router.post("/lab")
def lab(payload: LabQuestion, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
        user: User = Depends(require_role(ROLE_OPERACIONAL))):
    """Pergunta no CORPO (nunca em URL/log); não é gravada. Só auditada a decisão."""
    t = _tenant(tenant, user)
    return _run(db, lambda b: b.lab(t, payload.question, user.id, provider_id=payload.provider), write=True)
