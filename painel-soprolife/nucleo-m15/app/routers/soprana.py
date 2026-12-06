"""CONNECT-05-A — API da central Soprana Intelligence (`/connect/soprana/*`).

Mesmos portões do Connect (`ConnectRoute`: 404 com a flag desligada ou em
prod, 503 sem chaves) antes de autenticar. RBAC existente:

- ler, laboratório e retorno humano: `operacional`;
- criar/editar rascunho, aprovar, publicar, arquivar e revisar retorno: `gestor`
  (aprovar exige pessoa diferente do autor; preparo exige `medico` ou `admin`);
- persona: rascunho só `admin`; aprovação/publicação por outra pessoa (`gestor`).

CONNECT-05-B: aprovar artigo/proposta aceita `gestor` OU `medico` — o serviço
exige `medico` para orientação clínica/preparo e `gestor` para o resto; o
médico também lê a central. Fatos verificados (`/facts`): escrita `gestor`.
Propostas de aprendizado: qualquer `operacional` propõe; outra pessoa revisa.

`tenant=eeglife` exige `can_access_eeg`. Outra marca = 404. Escritas auditadas
sem corpo de texto. O laboratório não grava a pergunta.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..connect.intelligence import CATEGORIES, Brain, IntelError
from ..db import get_db
from ..models import User
from ..security import (ROLE_ADMIN, ROLE_GESTOR, ROLE_MEDICO, ROLE_OPERACIONAL, can_access_eeg, get_current_user,
                        require_role, user_effective_roles)
from .connect import ConnectRoute

router = APIRouter(prefix="/connect/soprana", tags=["connect"], route_class=ConnectRoute)
Tenant = Literal["soprolife", "eeglife"]


def _any(*roles: str):
    def dependency(user: User = Depends(get_current_user)) -> User:
        if not set(roles) & user_effective_roles(user):
            raise HTTPException(403, "Permissão insuficiente.")
        return user
    return dependency


# CONNECT-05-C — a central é administrativa: lê quem tem `operacional` (gestor e
# admin implicam). Quem é SÓ médico não lê a central; usa a fila clínica
# (`/clinical-queue`) no shell clínico e decide só o que exige médico.
READ = _any(ROLE_OPERACIONAL)
REVIEW = _any(ROLE_GESTOR, ROLE_MEDICO)
CLINICAL = _any(ROLE_MEDICO)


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
             user: User = Depends(READ)):
    t = _tenant(tenant, user)
    out = _run(db, lambda b: b.overview(t))
    roles = user_effective_roles(user)
    out["can"] = {"edit": ROLE_GESTOR in roles, "persona_draft": ROLE_ADMIN in roles,
                  "approve": bool(roles & {ROLE_GESTOR, ROLE_MEDICO}), "clinical_approve": ROLE_MEDICO in roles,
                  "propose": ROLE_OPERACIONAL in roles, "units_admin": ROLE_ADMIN in roles}
    from ..connect.facts import FACT_NOTES
    from ..connect.intelligence import CHANGE_REASONS, PROPOSAL_REASONS
    out["change_reasons"], out["fact_notes"], out["proposal_reasons"] = CHANGE_REASONS, FACT_NOTES, PROPOSAL_REASONS
    from ..connect.intelligence import OPERATIONAL_TEMPLATES
    from ..connect.intelligence import OPERATIONAL_KEYWORDS, OPERATIONAL_TITLES
    out["operational_templates"] = OPERATIONAL_TEMPLATES          # CONNECT-05-D — caminho administrativo
    out["operational_titles"], out["operational_keywords"] = OPERATIONAL_TITLES, OPERATIONAL_KEYWORDS
    out["kb_source"] = get_settings().connect_soprana_kb_source
    out["category_labels"] = CATEGORIES
    return out


@router.get("/articles")
def articles(tenant: Tenant = "soprolife", category: str | None = Query(default=None, max_length=20),
             state: str | None = Query(default=None, max_length=10), db: Session = Depends(get_db),
             user: User = Depends(READ)):
    t = _tenant(tenant, user)
    return {"itens": _run(db, lambda b: b.list(t, category=category, state=state))}


class ArticleSearch(BaseModel):
    q: str | None = Field(default=None, max_length=60)
    category: str | None = Field(default=None, max_length=20)
    state: str | None = Field(default=None, max_length=10)


@router.post("/articles/search")
def articles_search(payload: ArticleSearch, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                    user: User = Depends(READ)):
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
           user: User = Depends(READ)):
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
def transition(version_id: str, action: Literal["approve", "return", "publish", "archive"],
               tenant: Tenant = "soprolife", db: Session = Depends(get_db), user: User = Depends(REVIEW)):
    t = _tenant(tenant, user)
    vid = version_id[:36]
    if action == "return":      # CONNECT-05-C — devolver rascunho (recusa da revisão), pela mesma rota da aprovação
        return _run(db, lambda b: b.return_draft(t, vid, user.id, user_effective_roles(user)), write=True)
    if action != "approve" and ROLE_GESTOR not in user_effective_roles(user):
        raise HTTPException(403, "Permissão insuficiente.")       # publicar/arquivar: só gestor
    if action == "approve":
        return _run(db, lambda b: b.approve(t, vid, user.id, user_effective_roles(user)), write=True)
    if action == "publish":
        return _run(db, lambda b: b.publish(t, vid, user.id), write=True)
    return _run(db, lambda b: b.archive(t, vid, user.id), write=True)


@router.get("/persona")
def persona(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
            user: User = Depends(READ)):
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


# ------------------------------------------------------------------ CONNECT-05-B: fatos verificados

class FactFields(BaseModel):
    label: str = Field(max_length=120)
    source: str = Field(max_length=300)
    note: str | None = Field(default=None, max_length=300)
    change_note: str | None = Field(default=None, max_length=300)
    service_ref: str | None = Field(default=None, max_length=60)
    amount: str | None = Field(default=None, max_length=12)
    partner_unit_id: str | None = Field(default=None, max_length=36)
    schedule: list[dict] | None = Field(default=None, max_length=7)
    payment_methods: list[str] | None = Field(default=None, max_length=10)
    valid_from: str | None = Field(default=None, max_length=10)
    valid_until: str | None = Field(default=None, max_length=10)


class FactCreate(FactFields):
    kind: Literal["preco", "horario", "unidade", "pagamento"]
    slug: str = Field(max_length=60)


def _facts(db):
    from ..connect.facts import FactBook
    return FactBook(db)


@router.get("/facts")
def facts(tenant: Tenant = "soprolife", db: Session = Depends(get_db), user: User = Depends(READ)):
    from ..connect.facts import KINDS, PAYMENT_LABEL, payment_vocabulary, services
    t = _tenant(tenant, user)
    return {"tenant": t, "itens": _run(db, lambda b: _facts(db).list(t)), "kinds": KINDS, "services": services(t),
            "payment_methods": {m: PAYMENT_LABEL.get(m, m) for m in payment_vocabulary()}}


@router.get("/units")
def units(tenant: Tenant = "soprolife", db: Session = Depends(get_db), user: User = Depends(READ)):
    """Unidades ATIVAS do cadastro existente AUTORIZADAS para a marca (nunca copiadas)."""
    t = _tenant(tenant, user)
    return {"itens": _run(db, lambda b: _facts(db).units(t))}


@router.get("/units/available")
def units_available(tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                    user: User = Depends(require_role(ROLE_ADMIN))):
    """CONNECT-05-C — admin decide quais unidades do cadastro a marca pode usar."""
    t = _tenant(tenant, user)
    return {"itens": _run(db, lambda b: _facts(db).available_units(t))}


@router.post("/units/{unit_id}/{action}")
def unit_authorization(unit_id: str, action: Literal["authorize", "revoke"], tenant: Tenant = "soprolife",
                       db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_ADMIN))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: _facts(db).authorize_unit(t, unit_id[:36], user.id, allow=action == "authorize"),
                write=True)


@router.post("/facts")
def fact_create(payload: FactCreate, tenant: Tenant = "soprolife", db: Session = Depends(get_db),
                user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    data = payload.model_dump()
    kind, slug = data.pop("kind"), data.pop("slug")
    return _run(db, lambda b: _facts(db).create(t, kind, slug, data, user.id), write=True)


@router.post("/facts/{fact_id}/{action}")
def fact_transition(fact_id: str, action: Literal["approve", "publish", "archive"], tenant: Tenant = "soprolife",
                    db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_GESTOR))):
    t = _tenant(tenant, user)
    return _run(db, lambda b: _facts(db).transition(t, fact_id[:36], action, user.id), write=True)


# ------------------------------------------------------------------ CONNECT-05-B: aprendizado e métricas

class ProposalFields(BaseModel):
    origin: Literal["draft_correction", "knowledge_gap", "manual"] = "manual"
    origin_ref: str | None = Field(default=None, max_length=80)
    article_id: str | None = Field(default=None, max_length=36)
    category: str | None = Field(default=None, max_length=20)
    slug: str | None = Field(default=None, max_length=60)
    title: str | None = Field(default=None, max_length=200)
    body: str | None = Field(default=None, max_length=4000)
    note: str | None = Field(default=None, max_length=400)
    # CONNECT-05-E — proposta editorial: atestado explícito de texto institucional sem dado de pessoa.
    attest_institutional: bool = False


class ProposalReview(BaseModel):
    decision: Literal["approved", "rejected"]
    # CONNECT-05-C — base vencida: aprovar exige decisão EXPLÍCITA de nova vigência.
    renew_until: str | None = Field(default=None, max_length=10)


@router.get("/proposals")
def proposals(tenant: Tenant = "soprolife", status: str | None = Query(default=None, max_length=10),
              db: Session = Depends(get_db), user: User = Depends(READ)):
    from ..connect.learning import Learning
    t = _tenant(tenant, user)
    # Conteúdo (título/corpo/nota) só para quem revisa; o atendente vê o andamento.
    content = bool(user_effective_roles(user) & {ROLE_GESTOR, ROLE_MEDICO})
    return {"itens": _run(db, lambda b: Learning(db).list(t, status, content=content))}


@router.get("/clinical-queue")
def clinical_queue(tenant: Tenant = "soprolife", db: Session = Depends(get_db), user: User = Depends(CLINICAL)):
    """CONNECT-05-C — só o que EXIGE médico (versões em rascunho e propostas pendentes)."""
    from ..connect.learning import Learning
    t = _tenant(tenant, user)
    return _run(db, lambda b: Learning(db).clinical_queue(t, user.id))


@router.post("/proposals")
def proposal_create(payload: ProposalFields, tenant: Tenant = "soprolife",
                    db: Session = Depends(get_db), user: User = Depends(require_role(ROLE_OPERACIONAL))):
    """CONNECT-05-D — do atendimento sai só SINAL (referência + motivo, sem texto).
    Proposta com texto institucional é ato editorial da central: exige gestor."""
    from ..connect.learning import Learning
    t = _tenant(tenant, user)
    fields = payload.model_dump()
    if fields.get("origin") != "draft_correction" and ROLE_GESTOR not in user_effective_roles(user):
        raise HTTPException(403, "Permissão insuficiente.")
    return _run(db, lambda b: Learning(db).propose(t, fields, user.id), write=True)


@router.post("/proposals/{proposal_id}/review")
def proposal_review(proposal_id: str, payload: ProposalReview, tenant: Tenant = "soprolife",
                    db: Session = Depends(get_db), user: User = Depends(REVIEW)):
    from ..connect.learning import Learning
    t = _tenant(tenant, user)
    return _run(db, lambda b: Learning(db).review(t, proposal_id[:36], payload.decision, user.id,
                                                  user_effective_roles(user), renew_until=payload.renew_until),
                write=True)


@router.get("/metrics")
def metrics(tenant: Tenant = "soprolife", days: int = Query(default=30, ge=1, le=180),
            db: Session = Depends(get_db), user: User = Depends(READ)):
    from ..connect.learning import metrics as compute
    t = _tenant(tenant, user)
    return _run(db, lambda b: compute(db, t, days=days))


# ------------------------------------------------------------------ copiloto interno (CONNECT-SOPRANA-COPILOT)

class CopilotRecord(BaseModel):
    id: str = Field(max_length=64)
    label: str = Field(max_length=80)


class CopilotContext(BaseModel):
    last_tool: str | None = Field(default=None, max_length=40)
    records: list[CopilotRecord] = Field(default_factory=list, max_length=10)


class CopilotAsk(BaseModel):
    question: str = Field(min_length=2, max_length=300)
    context: CopilotContext | None = None
    tool: str | None = Field(default=None, max_length=40)       # escolha do usuário num esclarecimento


class CopilotConfirm(BaseModel):
    token: str = Field(max_length=8000)
    fill: dict[str, str] = Field(default_factory=dict, max_length=4)


@router.get("/copilot/tools")
def copilot_tools(user: User = Depends(READ)):
    from ..connect.copilot import interpreter_for, tools_for
    interp, note = interpreter_for(get_settings())
    return {"context": "interno", "interpreter": interp.name, "interpreter_note": note,
            "tools": tools_for(set(user_effective_roles(user)))}


def _copilot(request: Request, tenant: str, user: User):
    from ..connect.copilot import Copilot, interpreter_for
    from ..db import get_sessionmaker
    s = get_settings()
    interp, note = interpreter_for(s, tenant=tenant, sessionmaker=get_sessionmaker())
    return Copilot(request.app, request.headers, tenant=tenant, user_id=user.id, secret=s.resolved_auth_secret(),
                   interpreter=interp, note=note)


@router.post("/copilot")
async def copilot_ask(payload: CopilotAsk, request: Request, tenant: Tenant = "soprolife", user: User = Depends(READ),
                      db: Session = Depends(get_db)):
    """Copiloto do funcionário: cada ferramenta chama a API existente com a credencial DESTE usuário.

    Sem escrita: ações voltam preparadas e assinadas para confirmação humana."""
    ctx = payload.context.model_dump() if payload.context else None
    t = _tenant(tenant, user)
    db.close()                     # as rotas reaproveitadas abrem a própria sessão; nada fica preso aqui
    return await _copilot(request, t, user).ask(payload.question, ctx, payload.tool)


@router.post("/copilot/confirm")
async def copilot_confirm(payload: CopilotConfirm, request: Request, tenant: Tenant = "soprolife",
                          user: User = Depends(READ), db: Session = Depends(get_db)):
    """Executa SÓ a ação exata assinada para este usuário, com os campos que o humano preencheu."""
    t = _tenant(tenant, user)
    db.close()
    return await _copilot(request, t, user).confirm(payload.token, payload.fill)
