"""CONNECT-05-B — inteligência no atendimento: sugestão ao vivo, aprendizado e métricas.

1. `PublishedKnowledge` — o que o motor do Connect consulta quando
   `M15_CONNECT_SOPRANA_KB_SOURCE=published`. As guardas da Soprana já
   rodaram ANTES (urgência, clínica, opt-out, instrução, pedido de humano):
   aqui só chegam mensagens sem transferência. Devolve o texto PUBLICADO,
   literal, + fatos verificados renderizados, com referência `kb:slug@vN` e
   relevância — ou nada (lacuna de conhecimento, registrada).
2. Propostas de aprendizado — correção humana de um rascunho (ou lacuna, ou
   ideia manual) → proposta revisada → aprovação por OUTRA pessoa (médico se
   for orientação clínica/preparo) → NOVA versão `approved` do artigo, que
   ainda precisa ser publicada. Nada muda sozinho.
3. Métricas — derivadas da trilha de auditoria (sem conteúdo): sugestões,
   aprovadas sem mudança, corrigidas, descartadas por artigo/versão,
   relevância média, lacunas por intenção e decisões do laboratório.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
import uuid

from .intelligence import (_STOP, Brain, IntelError, _audit, _clean, _fold, best, compose, guard_text, hints_for,
                           is_clinical, validate_article)

KB_REF = re.compile(r"^kb:([a-z0-9][a-z0-9\-]{1,58}[a-z0-9])@([0-9]{1,4})$")


@dataclass(frozen=True)
class Suggestion:
    text: str
    ref: str           # kb:slug@versão
    score: float
    category: str


class PublishedKnowledge:
    """Porta do motor para a base publicada (uma por requisição/sessão)."""

    def __init__(self, db, *, clock=None):
        self.brain = Brain(db, clock=clock) if clock else Brain(db)

    def suggest(self, tenant: str, text: str, topics: tuple[str, ...]) -> Suggestion | None:
        primary, hints = hints_for(topics)
        chosen = best(self.brain.published_docs(tenant), text, hints=hints, primary=primary)
        if chosen is None:
            return None
        doc, score, _ = chosen
        facts = self.brain.render_facts(tenant, doc)
        return Suggestion(compose(doc.body, facts["lines"]), f"kb:{doc.slug}@{doc.version}", score, doc.category)

    def revalidate(self, tenant: str, ref: str, text: str) -> str | None:
        """CONNECT-INTEGRATION-01 — conferência no ato do envio de um rascunho da base.

        Entre a sugestão e a aprovação humana o artigo pode ter ganho versão nova,
        vencido ou sido arquivado; um fato (preço, horário, unidade, pagamento)
        pode ter vencido, mudado ou a unidade ter sido desativada. O texto só sai
        se a MESMA versão continuar publicada e válida e a renderização de hoje
        for idêntica ao rascunho. Caso contrário devolve o motivo (sem conteúdo).
        """
        m = KB_REF.fullmatch(ref or "")
        if not m:
            return "draft_knowledge_ref_invalid"
        doc = next((d for d in self.brain.published_docs(tenant) if d.slug == m.group(1)), None)
        if doc is None or doc.version != int(m.group(2)):
            return "draft_knowledge_stale"
        facts = self.brain.render_facts(tenant, doc)
        if facts["missing"] or compose(doc.body, facts["lines"]) != (text or ""):
            return "draft_knowledge_stale"
        return None


def describe_refs(db, tenant: str, refs) -> dict:
    """`kb:slug@vN` → título, categoria, fonte e fatos daquela versão (para a tela do atendimento)."""
    from sqlalchemy import select
    from ..models import SopranaArticle as A, SopranaArticleVersion as V
    out = {}
    for ref in set(refs or ()):
        m = KB_REF.fullmatch(ref or "")
        if not m:
            continue
        row = db.execute(select(A, V).join(V, (V.article_id == A.id) & (V.tenant == A.tenant)).where(
            A.tenant == tenant, A.slug == m.group(1), V.version == int(m.group(2)))).first()
        if row:
            a, v = row
            out[ref] = {"slug": a.slug, "category": a.category, "version": v.version, "title": v.title,
                        "source": v.source, "state": v.state, "facts": v.fact_slugs or []}
    return out


# ------------------------------------------------------------------ propostas de aprendizado

ORIGINS = ("draft_correction", "knowledge_gap", "manual")

# CONNECT-INTEGRATION-01 — a base é INSTITUCIONAL. Além da guarda comum (número,
# contato, link, instrução), a proposta recusa marcadores de dado pessoal e,
# quando nasce de uma correção, qualquer trecho copiado das mensagens recebidas
# naquela conversa. A conferência é feita na memória; nada da conversa é gravado
# na proposta nem na trilha.
_PERSONAL = re.compile(r"\b(?:cpf|rg|cns|cartao do sus|carteirinha|prontuario|matricula|data de nascimento|"
                       r"nascid[oa] em|meu nome|minha mae|meu pai|meu filho|minha filha|meu marido|minha esposa)\b")
_NAMED = re.compile(r"(?i:\b(?:sr|sra|srta|senhor|senhora|dona|seu|paciente|cliente|filh[oa]|m[aã]e|pai|marido|"
                    r"espos[oa])\.?)\s+[A-ZÀ-Ý][a-zà-ÿ]{2,}")
_HANDLE = re.compile(r"(?<![\w.])@\w{3,}")
SHINGLE = 5


def guard_personal(text: str, code: str) -> None:
    if _PERSONAL.search(_fold(text)) or _NAMED.search(text) or _HANDLE.search(text):
        raise IntelError(code + "_contains_personal_data")


def _shingles(words: list[str]) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + SHINGLE]) for i in range(len(words) - SHINGLE + 1)}


def guard_conversation(text: str, received: list[str], code: str) -> None:
    """Trecho de 5+ palavras igual a uma mensagem recebida, ou nome próprio que só
    aparece no que o contato escreveu: recusa (é dado do paciente, não da base)."""
    words = re.findall(r"\w+", _fold(text))
    mine, vocab = _shingles(words), set(words)
    for msg in received:
        if not msg:
            continue
        if mine & _shingles(re.findall(r"\w+", _fold(msg))):
            raise IntelError(code + "_copies_conversation")
        for sentence in re.split(r"[.!?\n]+", msg):
            tokens = re.findall(r"\w+", sentence)
            for tok in tokens[1:]:     # maiúscula no meio da frase ≈ nome próprio
                low = _fold(tok)
                if tok[:1].isupper() and len(tok) >= 3 and low not in _STOP and low in vocab:
                    raise IntelError(code + "_contains_personal_data")


def _pdict(p) -> dict:
    return {"id": p.id, "article_id": p.article_id, "base_version": p.base_version, "category": p.category,
            "slug": p.slug, "origin": p.origin, "origin_ref": p.origin_ref, "title": p.title, "body": p.body,
            "note": p.note, "status": p.status, "created_by": p.created_by, "created_at": p.created_at.isoformat(),
            "reviewed_by": p.reviewed_by, "resulting_version_id": p.resulting_version_id}


class Learning:
    def __init__(self, db, *, clock=None):
        self.db = db
        self.brain = Brain(db, clock=clock) if clock else Brain(db)
        self.clock = self.brain.clock

    def propose(self, tenant: str, fields: dict, user_id: str, *, received: list[str] | None = None) -> dict:
        from sqlalchemy import select
        from ..models import SopranaArticle as A, SopranaProposal as P
        origin = fields.get("origin") or "manual"
        if origin not in ORIGINS:
            raise IntelError("soprana_proposal_origin_invalid")
        if origin == "draft_correction" and received is None:
            # Correção sempre vem de uma conversa: sem conferir o que o contato
            # escreveu, não dá para garantir que nada dele foi copiado.
            raise IntelError("soprana_proposal_conversation_required")
        ref = fields.get("origin_ref") or None
        art = None
        if ref:
            m = KB_REF.fullmatch(ref)
            if not m:
                raise IntelError("soprana_proposal_ref_invalid")
            art = self.db.execute(select(A).where(A.tenant == tenant, A.slug == m.group(1))).scalar_one_or_none()
            if art is None:
                raise IntelError("soprana_article_not_found", 404)
        elif fields.get("article_id"):
            art = self.brain._article(tenant, str(fields["article_id"])[:36])
        category = slug = None
        if art is None:
            category, slug = fields.get("category"), fields.get("slug")
            if origin == "draft_correction" or not category or not slug:
                raise IntelError("soprana_proposal_target_required")
            from .intelligence import _SLUG, CATEGORIES
            if category not in CATEGORIES or not _SLUG.fullmatch(slug or ""):
                raise IntelError("soprana_proposal_target_required")
            if self.db.execute(select(A.id).where(A.tenant == tenant, A.slug == slug)).first():
                raise IntelError("soprana_slug_taken", 409)
        title = _clean(fields.get("title"), lo=3, hi=120, code="soprana_title_invalid")
        body = _clean(fields.get("body"), lo=20, hi=2000, code="soprana_body_invalid")
        guard_text(title, "soprana_title")
        guard_text(body, "soprana_body")          # nada de número, contato, link ou instrução — nem dado de paciente
        note = fields.get("note") or None
        note = _clean(note, lo=2, hi=300, code="soprana_note_invalid") if note else None
        if note:
            guard_text(note, "soprana_note")
        for text, code in ((title, "soprana_title"), (body, "soprana_body"), (note, "soprana_note")):
            if text:
                guard_personal(text, code)
                if received:
                    guard_conversation(text, received, code)
        base = None
        if art is not None:
            versions = self.brain._versions(art.id)
            base = next((v for v in versions if v.state == "published"), versions[-1]).version
        p = P(id=str(uuid.uuid4()), tenant=tenant, article_id=art.id if art else None, base_version=base,
              category=category, slug=slug, origin=origin, origin_ref=ref, title=title, body=body, note=note,
              status="pending", created_by=user_id, created_at=self.clock())
        self.db.add(p)
        self.db.flush()
        _audit(self.db, "proposal.created", "soprana_proposal", p.id, user_id, marca=tenant, contexto=origin)
        return _pdict(p)

    def list(self, tenant: str, status: str | None = None) -> list[dict]:
        from sqlalchemy import select
        from ..models import SopranaProposal as P
        q = select(P).where(P.tenant == tenant)
        if status:
            q = q.where(P.status == status)
        return [_pdict(p) for p in self.db.execute(q.order_by(P.created_at.desc()).limit(100)).scalars()]

    def review(self, tenant: str, proposal_id: str, decision: str, user_id: str, roles: set[str]) -> dict:
        from sqlalchemy import select
        from ..models import SopranaArticle as A, SopranaArticleVersion as V, SopranaProposal as P
        p = self.db.execute(select(P).where(P.id == proposal_id, P.tenant == tenant).with_for_update()
                            ).scalar_one_or_none()
        if p is None:
            raise IntelError("soprana_proposal_not_found", 404)
        if p.status != "pending":
            raise IntelError("soprana_proposal_already_reviewed", 409)
        if p.created_by == user_id:
            raise IntelError("soprana_four_eyes_required", 403)
        if decision not in ("approved", "rejected"):
            raise IntelError("soprana_proposal_decision_invalid")
        now = self.clock()
        if decision == "approved":
            art = self.brain._article(tenant, p.article_id) if p.article_id else None
            category = art.category if art else p.category
            if is_clinical(category, p.body):
                if "medico" not in roles:
                    raise IntelError("soprana_clinical_approval_required", 403)
            elif "gestor" not in roles:
                raise IntelError("soprana_content_approval_requires_gestor", 403)
            if art is None:
                art = A(id=str(uuid.uuid4()), tenant=tenant, category=category, slug=p.slug, created_by=p.created_by,
                        created_at=now)
                self.db.add(art)
                self.db.flush()
                base, number = None, 1
            else:
                versions = self.brain._versions(art.id)
                if any(v.state in ("draft", "approved") for v in versions):
                    raise IntelError("soprana_review_already_open", 409)
                base = next((v for v in versions if v.state == "published"), versions[-1])
                number = versions[-1].version + 1
            fields = {"title": p.title, "body": p.body,
                      "source": (base.source if base else "Aprendizado aprovado por revisão humana"),
                      "keywords": (base.keywords if base else []) or [],
                      "canonical_ref": base.canonical_ref if base else None,
                      "fact_slugs": (base.fact_slugs if base else []) or [],
                      "change_note": "Proposta de aprendizado aprovada (" + p.origin.replace("_", " ") + ")"}
            clean = self.brain._with_facts(tenant, category, validate_article(fields, category=category))
            # Autor = quem propôs; aprovador = quem revisou (quatro olhos também no banco).
            v = V(id=str(uuid.uuid4()), article_id=art.id, tenant=tenant, version=number, state="approved",
                  author_id=p.created_by, created_at=now, approved_by=user_id, approved_at=now, **clean)
            self.db.add(v)
            self.db.flush()
            p.resulting_version_id, p.article_id = v.id, art.id
            _audit(self.db, "version.approved", "soprana_article_version", v.id, user_id, marca=tenant,
                   contexto=category, version=number)
        p.status, p.reviewed_by, p.reviewed_at = decision, user_id, now
        _audit(self.db, "proposal." + decision, "soprana_proposal", p.id, user_id, marca=tenant, contexto=p.origin)
        return _pdict(p)


# ------------------------------------------------------------------ métricas (da trilha, sem conteúdo)

_SUGGESTED = re.compile(r"^(kb:[a-z0-9\-]+@[0-9]+|[a-z0-9\-]+@[0-9]+)(?::([0-9]+(?:\.[0-9]+)?))?$")


def metrics(db, tenant: str, *, days: int = 30, now: datetime | None = None) -> dict:
    from sqlalchemy import select
    from ..models import AuditLog
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    actions = ("connect.draft.suggested", "connect.draft.discarded", "connect.draft.corrected", "connect.message.out",
               "connect.knowledge.gap", "soprana.lab.run")
    rows = db.execute(select(AuditLog.acao, AuditLog.detalhes).where(
        AuditLog.acao.in_(actions), AuditLog.ts_utc >= since)).all()
    per = defaultdict(lambda: {"suggested": 0, "approved": 0, "corrected": 0, "discarded": 0, "score_sum": 0.0,
                               "scored": 0})
    gaps, lab = defaultdict(int), defaultdict(int)
    for action, det in rows:
        det = det or {}
        if det.get("marca") != tenant:
            continue
        ctx = det.get("contexto") or ""
        if action == "connect.knowledge.gap":
            gaps[ctx or "general"] += 1
        elif action == "soprana.lab.run":
            lab[det.get("decisao") or "?"] += 1
        elif action == "connect.draft.suggested":
            m = _SUGGESTED.fullmatch(ctx)
            if m:
                rec = per[m.group(1)]
                rec["suggested"] += 1
                if m.group(2):
                    rec["score_sum"] += float(m.group(2))
                    rec["scored"] += 1
        elif action == "connect.draft.discarded" and ctx:
            per[ctx]["discarded"] += 1
        elif action == "connect.draft.corrected" and ctx:
            per[ctx]["corrected"] += 1
        elif action == "connect.message.out" and ctx and ctx != "human_text" and not ctx.startswith("corrected"):
            per[ctx]["approved"] += 1
    items = []
    for ref, r in sorted(per.items()):
        items.append({"ref": ref, "suggested": r["suggested"], "approved": r["approved"], "corrected": r["corrected"],
                      "discarded": r["discarded"],
                      "avg_score": round(r["score_sum"] / r["scored"], 2) if r["scored"] else None,
                      "base": "published" if ref.startswith("kb:") else "fixture"})
    return {"days": days, "articles": items, "gaps": dict(sorted(gaps.items(), key=lambda x: -x[1])),
            "lab": dict(lab), "total_gaps": sum(gaps.values()),
            "total_suggested": sum(i["suggested"] for i in items)}
