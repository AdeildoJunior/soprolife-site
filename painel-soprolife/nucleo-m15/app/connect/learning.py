"""CONNECT-05-B/05-C — inteligência no atendimento: sugestão ao vivo, aprendizado e métricas.

1. `PublishedKnowledge` — o que o motor do Connect consulta quando
   `M15_CONNECT_SOPRANA_KB_SOURCE=published`. As guardas da Soprana já
   rodaram ANTES (urgência, clínica, opt-out, instrução, pedido de humano):
   aqui só chegam mensagens sem transferência. Devolve o texto PUBLICADO,
   literal, + fatos verificados renderizados, com a referência `kb:slug@vN`,
   as versões EXATAS dos fatos (`slug@vN`) e a relevância — ou nada (lacuna).
   `revalidate` confere tudo de novo antes de enfileirar e antes de CADA
   tentativa de despacho (05-C).
2. Propostas de aprendizado — o atendente escreve DO ZERO uma formulação
   institucional (o painel nunca pré-preenche com a resposta enviada) → outra
   pessoa revisa (médico se não for conteúdo operacional estruturado) → NOVA
   versão `approved`, que ainda precisa ser publicada. O conteúdo da proposta
   só existe enquanto ela está pendente: decisão ou expiração APAGA título,
   corpo e nota (o derivado aprovado vive na versão, rastreado por
   `from_proposal_id`). As guardas de texto são HEURÍSTICAS e não são
   garantia de anonimização: a garantia vem de não copiar, restringir quem lê,
   apagar cedo e exigir revisão humana.
3. Métricas — derivadas da trilha de auditoria (sem conteúdo), filtradas por
   marca já na consulta.
"""
from __future__ import annotations

from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import re
import uuid

from .intelligence import (_STOP, PROPOSAL_REASONS, Brain, IntelError, _audit, _clean, _date, _fold, best,
                           check_reviewer, closed_choice, compose, guard_text, hints_for, review_route,
                           validate_article)

KB_REF = re.compile(r"^kb:([a-z0-9][a-z0-9\-]{1,58}[a-z0-9])@([0-9]{1,4})$")
FACT_REF = re.compile(r"^([a-z0-9][a-z0-9\-]{1,58}[a-z0-9])@([0-9]{1,4})$")
PROPOSAL_TTL = timedelta(days=14)          # proposta pendente sem decisão: expira e o conteúdo é apagado


@dataclass(frozen=True)
class Suggestion:
    text: str
    ref: str           # kb:slug@versão
    score: float
    category: str
    facts: tuple[str, ...] = field(default=())      # versões exatas dos fatos usados: slug@vN


class PublishedKnowledge:
    """Porta do motor para a base publicada (uma por requisição/sessão)."""

    def __init__(self, db, *, clock=None, composer=None):
        self.brain = Brain(db, clock=clock) if clock else Brain(db)
        self.composer = composer          # CONNECT-05-D — redação assistida (LLM) ou None (texto literal)

    def suggest(self, tenant: str, text: str, topics: tuple[str, ...], context=()) -> Suggestion | None:
        if self.composer is not None:
            out = self.composer.compose(tenant, text, topics, context)
            if out is None:
                return None
            return Suggestion(out.text, out.ref, out.score, out.category, out.facts)
        primary, hints = hints_for(topics)
        chosen = best(self.brain.published_docs(tenant), text, hints=hints, primary=primary)
        if chosen is None:
            return None
        doc, score, _ = chosen
        facts = self.brain.render_facts(tenant, doc)
        if facts["missing"]:
            return None                   # fato ligado ausente/vencido/sem unidade: não sugere texto incompleto
        return Suggestion(compose(doc.body, facts["lines"]), f"kb:{doc.slug}@{doc.version}", score, doc.category,
                          tuple(f"{f['slug']}@{f['version']}" for f in facts["facts"]))

    def revalidate(self, tenant: str, ref: str, text: str, facts=None) -> str | None:
        """Conferência antes de enfileirar e antes de cada despacho/reenvio.

        Sai só se a MESMA versão do artigo continuar publicada e válida, cada
        fato usado continuar sendo a MESMA versão publicada e válida (quando as
        versões foram guardadas), nenhum fato ligado faltar e a renderização
        de agora for idêntica ao texto aprovado. Senão devolve o motivo.
        """
        m = KB_REF.fullmatch(ref or "")
        if not m:
            return "draft_knowledge_ref_invalid"
        doc = next((d for d in self.brain.published_docs(tenant) if d.slug == m.group(1)), None)
        if doc is None or doc.version != int(m.group(2)):
            return "draft_knowledge_stale"
        if facts is not None and any(str(x).startswith("llm:") for x in facts):
            return self._revalidate_assisted(tenant, doc, text, facts)
        rendered = self.brain.render_facts(tenant, doc)
        if rendered["missing"] or compose(doc.body, rendered["lines"]) != (text or ""):
            return "draft_knowledge_stale"
        if facts is not None and list(facts) != [f"{f['slug']}@{f['version']}" for f in rendered["facts"]]:
            return "draft_knowledge_stale"
        return None

    @contextmanager
    def send_guard(self, tenant: str, ref: str, text: str, facts):
        """CONNECT-05-E — conferência NO transporte. No PostgreSQL abre uma transação
        própria, trava para leitura (FOR SHARE) os artigos citados, as versões publicadas,
        os fatos e as unidades/autorização do cadastro usados, reconfere o conteúdo vivo e
        mantém as travas até o envio terminar (quem publica/arquiva/altera usa FOR UPDATE e
        espera). Rende o motivo da recusa ou None. Em SQLite (testes/demo) só reconfere."""
        bind = self.brain.db.get_bind()
        if bind.dialect.name != "postgresql":
            yield self.revalidate(tenant, ref, text, facts)
            return
        from sqlalchemy import select
        from sqlalchemy.orm import Session
        from ..models import (PartnerUnit, SopranaArticle as A, SopranaArticleVersion as V, SopranaFact as F,
                              SopranaUnitAuthorization as UA)
        refs = [ref] + [x for x in (facts or ()) if str(x).startswith("kb:")]
        slugs = [m.group(1) for m in (KB_REF.fullmatch(r) for r in refs) if m]
        from sqlalchemy.exc import DBAPIError
        from .engine import _lock_busy, limit_lock_duration
        from .send_guard import hold
        from ..models import SopranaPersona as SP
        with Session(bind=bind) as s:
            try:
                limit_lock_duration(s)           # SECURITY-01 — espera e retenção limitadas
                # SECURITY-01 — a PERSONA entra no conjunto travado: a revalidação re-renderiza com a
                # saudação atual, e publicar/arquivar persona (trava exclusiva) espera o envio.
                persona_lock(s, tenant, shared=True)
                s.execute(select(SP.id).where(SP.tenant == tenant, SP.state == "published")
                          .with_for_update(read=True)).all()
                arts = s.execute(select(A).where(A.tenant == tenant, A.slug.in_(slugs)).order_by(A.id)
                                 .with_for_update(read=True)).scalars().all()
                versions = s.execute(select(V).where(V.article_id.in_([a.id for a in arts]), V.state == "published")
                                     .with_for_update(read=True)).scalars().all()
                fact_slugs = sorted({f for v in versions for f in (v.fact_slugs or [])})
                rows = s.execute(select(F).where(F.tenant == tenant, F.slug.in_(fact_slugs), F.state == "published")
                                 .order_by(F.id).with_for_update(read=True)).scalars().all() if fact_slugs else []
                units = sorted({f.partner_unit_id for f in rows if f.partner_unit_id})
                if units:
                    s.execute(select(PartnerUnit.id).where(PartnerUnit.id.in_(units)).with_for_update(read=True)).all()
                    s.execute(select(UA.partner_unit_id).where(UA.tenant == tenant, UA.partner_unit_id.in_(units))
                              .with_for_update(read=True)).all()
                guard = PublishedKnowledge(s, clock=self.brain.clock)
                reason = guard.revalidate(tenant, ref, text, facts)
            except DBAPIError as exc:
                if not (_lock_busy(exc) or exc.connection_invalidated):
                    raise
                s.rollback()
                yield "send_guard_busy"
                return
            with hold(s.connection()):
                yield reason

    def _revalidate_assisted(self, tenant: str, doc, text: str, facts) -> str | None:
        """CONNECT-05-E — rascunho de SELEÇÃO assistida: re-renderiza a partir do conteúdo VIVO
        (corpos publicados, fatos e cadastro de unidades lidos agora, persona atual) e exige texto
        idêntico. Mudou o nome/endereço da unidade sem nova versão do fato, a persona, um fato ou
        um artigo — o texto muda e o rascunho é recusado."""
        from .llm import passage_for, render_selection
        published = {d.slug: d for d in self.brain.published_docs(tenant)}
        chosen_docs = [doc]
        for ref in (x for x in facts if str(x).startswith("kb:")):
            m = KB_REF.fullmatch(ref)
            d = published.get(m.group(1)) if m else None
            if d is None or d.version != int(m.group(2)):
                return "draft_knowledge_stale"
            chosen_docs.append(d)
        passages = [passage_for(self.brain, tenant, d) for d in chosen_docs]
        if any(p is None for p in passages):
            return "draft_knowledge_stale"
        selected = [x for x in facts if not str(x).startswith(("kb:", "llm:"))]
        if any(f not in {fid for p in passages for fid in p.fact_refs} for f in selected):
            return "draft_knowledge_stale"
        persona = self.brain.persona(tenant)["current"]
        if render_selection(persona, passages, [p.ref for p in passages], selected) != (text or ""):
            return "draft_knowledge_stale"
        return None

def persona_lock(db, tenant: str, *, shared: bool) -> None:
    """SECURITY-01 — trava consultiva por marca da persona (cobre também a persona PADRÃO, que não
    tem linha). Envio: compartilhada; publicar/arquivar persona: exclusiva. Só PostgreSQL."""
    from sqlalchemy import text
    if db.get_bind().dialect.name != "postgresql":
        return
    fn = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    db.execute(text(f"SELECT {fn}(hashtext(:k))"), {"k": "soprana_persona:" + tenant})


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


# ------------------------------------------------------------------ guardas (heurísticas, não anonimização)

ORIGINS = ("draft_correction", "knowledge_gap", "manual")

# A base é INSTITUCIONAL. Além da guarda comum (número, contato, link,
# instrução), recusa marcadores de dado pessoal e, quando a proposta nasce de
# uma correção, qualquer trecho copiado das mensagens daquela conversa
# (recebidas E enviadas). Conferência em memória; nada da conversa é gravado.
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
    """Trecho de 5+ palavras igual a uma mensagem da conversa, ou nome próprio que só
    aparece no que foi escrito ali: recusa (é dado do atendimento, não da base)."""
    words = re.findall(r"\w+", _fold(text))
    mine, vocab = _shingles(words), set(words)
    for msg in received:
        if not msg:
            continue
        if mine & _shingles(re.findall(r"\w+", _fold(msg))):
            raise IntelError(code + "_copies_conversation")
        for sentence in re.split(r"[.!?\n•]+", msg):
            tokens = re.findall(r"\w+", sentence)
            for tok in tokens[1:]:     # maiúscula no meio da frase ≈ nome próprio
                low = _fold(tok)
                if tok[:1].isupper() and len(tok) >= 3 and low not in _STOP and low in vocab:
                    raise IntelError(code + "_contains_personal_data")


# ------------------------------------------------------------------ propostas de aprendizado

def _pdict(p, *, content: bool) -> dict:
    out = {"id": p.id, "article_id": p.article_id, "base_version": p.base_version, "category": p.category,
           "slug": p.slug, "origin": p.origin, "origin_ref": p.origin_ref, "status": p.status,
           "created_by": p.created_by, "created_at": p.created_at.isoformat(), "reviewed_by": p.reviewed_by,
           "resulting_version_id": p.resulting_version_id, "redacted": p.redacted_at is not None}
    if content:
        out.update(title=p.title, body=p.body, note=p.note)
    return out


class Learning:
    def __init__(self, db, *, clock=None):
        self.db = db
        self.brain = Brain(db, clock=clock) if clock else Brain(db)
        self.clock = self.brain.clock

    def _published(self, art):
        versions = self.brain._versions(art.id)
        return next((v for v in versions if v.state == "published"), None), versions

    def propose(self, tenant: str, fields: dict, user_id: str) -> dict:
        """CONNECT-05-D — duas formas, separadas por construção:

        - `draft_correction` (atendimento): SINAL estruturado, SEM TEXTO — só a
          referência `kb:slug@vN` e um motivo de lista fechada. Nada escrito a
          partir de uma conversa entra na base; quem redige é a equipe editorial
          na central (nova versão, quatro olhos, médico quando não estruturado).
        - `manual`/`knowledge_gap` (central, gestor): texto institucional, fora
          de qualquer conversa, com as guardas de dado pessoal (heurísticas).
        """
        from sqlalchemy import select
        from ..models import SopranaArticle as A, SopranaProposal as P
        origin = fields.get("origin") or "manual"
        if origin not in ORIGINS:
            raise IntelError("soprana_proposal_origin_invalid")
        signal = origin == "draft_correction"
        if signal and any((fields.get(k) or "").strip() for k in ("title", "body")):
            raise IntelError("soprana_signal_has_no_text")
        ref = fields.get("origin_ref") or None
        art, base = None, None
        if ref:
            m = KB_REF.fullmatch(ref)
            if not m:
                raise IntelError("soprana_proposal_ref_invalid")
            art = self.db.execute(select(A).where(A.tenant == tenant, A.slug == m.group(1))).scalar_one_or_none()
            if art is None:
                raise IntelError("soprana_article_not_found", 404)
            published, versions = self._published(art)
            if not any(v.version == int(m.group(2)) for v in versions):
                raise IntelError("soprana_proposal_version_not_found", 404)
            # A correção vale para a versão EXATA que o atendente viu; superada, não.
            if published is None or published.version != int(m.group(2)):
                raise IntelError("soprana_proposal_base_superseded", 409)
            base = published.version
        elif fields.get("article_id"):
            art = self.brain._article(tenant, str(fields["article_id"])[:36])
            published, versions = self._published(art)
            if published is None:
                # INTEGRATION-02 — proposta sempre sobre a versão PUBLICADA (sem base viva, nada a corrigir).
                raise IntelError("soprana_proposal_base_not_published", 409)
            base = published.version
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
        note = closed_choice(fields.get("note"), PROPOSAL_REASONS, "soprana_note_invalid")
        if signal:
            if not note:
                raise IntelError("soprana_signal_reason_required")
            title = body = None
        else:
            # CONNECT-05-E — proposta editorial exige ATESTADO explícito de quem escreve: texto
            # institucional, sem dado de pessoa (a guarda é heurística; o atestado fica na trilha).
            if fields.get("attest_institutional") is not True:
                raise IntelError("soprana_proposal_attestation_required")
            title = _clean(fields.get("title"), lo=3, hi=120, code="soprana_title_invalid")
            body = _clean(fields.get("body"), lo=20, hi=2000, code="soprana_body_invalid")
            for text, code in ((title, "soprana_title"), (body, "soprana_body")):
                guard_text(text, code)          # nada de número, contato, link ou instrução
                guard_personal(text, code)
        p = P(id=str(uuid.uuid4()), tenant=tenant, article_id=art.id if art else None, base_version=base,
              category=category, slug=slug, origin=origin, origin_ref=ref, title=title, body=body, note=note,
              status="pending", created_by=user_id, created_at=self.clock())
        self.db.add(p)
        self.db.flush()
        _audit(self.db, "proposal.created", "soprana_proposal", p.id, user_id, marca=tenant, contexto=origin,
               atestado=None if signal else True)
        return _pdict(p, content=True)

    def _route(self, tenant: str, p) -> str:
        if p.origin == "draft_correction":
            return "signal"                 # sem texto: aceitar = a equipe editorial revisa o artigo
        art = self.brain._article(tenant, p.article_id) if p.article_id else None
        return review_route(art.category if art else p.category, p.title or "", p.body or "")

    def list(self, tenant: str, status: str | None = None, *, content: bool = False,
             route: str | None = None) -> list[dict]:
        """Conteúdo só para quem revisa; `route='medico'` = só o que exige médico."""
        from sqlalchemy import select
        from ..models import SopranaProposal as P
        q = select(P).where(P.tenant == tenant)
        if status:
            q = q.where(P.status == status)
        out = []
        for p in self.db.execute(q.order_by(P.created_at.desc()).limit(100)).scalars():
            r = self._route(tenant, p) if p.status == "pending" else None
            if route and r != route:
                continue
            out.append({**_pdict(p, content=content and p.status == "pending"), "route": r})
        return out

    @staticmethod
    def _redact(p, now) -> None:
        p.title = p.body = p.note = None
        p.redacted_at = now

    def review(self, tenant: str, proposal_id: str, decision: str, user_id: str, roles: set[str], *,
               renew_until=None) -> dict:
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
        now, today = self.clock(), self.clock().date()
        if decision == "approved" and p.origin == "draft_correction":
            # CONNECT-05-E — aceitar sinal também exige a MESMA publicação viva (trava do artigo):
            # arquivada sem substituta ou superada ⇒ o sinal perdeu o objeto.
            art = self.brain._article(tenant, p.article_id, lock=True) if p.article_id else None
            published = self._published(art)[0] if art else None
            if published is None:
                raise IntelError("soprana_proposal_base_withdrawn", 409)
            if p.base_version is not None and published.version != p.base_version:
                raise IntelError("soprana_proposal_base_superseded", 409)
            # Sinal aceito: nenhuma versão nasce dele; a revisão do artigo é ato editorial na central.
            p.status, p.reviewed_by, p.reviewed_at = decision, user_id, now
            self._redact(p, now)
            _audit(self.db, "proposal.approved", "soprana_proposal", p.id, user_id, marca=tenant, contexto=p.origin)
            return _pdict(p, content=False)
        if decision == "approved":
            art = self.brain._article(tenant, p.article_id, lock=True) if p.article_id else None
            category = art.category if art else p.category
            base = None
            if art is None:
                number = 1
            else:
                published, versions = self._published(art)
                if any(v.state in ("draft", "approved") for v in versions):
                    raise IntelError("soprana_review_already_open", 409)
                # INTEGRATION-02 (pendência da 05-C-AUD): a base é a versão PUBLICADA, nunca
                # `versions[-1]`. Publicação arquivada sem substituta = base retirada; outra
                # versão publicada depois da proposta = base superada. Nos dois casos, nova revisão.
                if published is None:
                    raise IntelError("soprana_proposal_base_withdrawn", 409)
                if p.base_version is not None and published.version != p.base_version:
                    raise IntelError("soprana_proposal_base_superseded", 409)
                base = published
                number = versions[-1].version + 1
            valid_from = base.valid_from if base else None
            valid_until = base.valid_until if base else None
            renewed = False
            if renew_until is not None:
                renew = _date(renew_until)
                if renew is None or renew < today or (valid_from and renew < valid_from):
                    raise IntelError("soprana_validity_invalid")
                valid_until, renewed = renew, True
            elif valid_until and valid_until < today:
                # Vigência NUNCA some no aprendizado: vencida, só com decisão explícita de renovação.
                raise IntelError("soprana_proposal_base_expired", 409)
            fields = {"title": p.title, "body": p.body,
                      "source": (base.source if base else "Aprendizado aprovado por revisão humana"),
                      "keywords": (base.keywords if base else []) or [],
                      "canonical_ref": base.canonical_ref if base else None,
                      "fact_slugs": (base.fact_slugs if base else []) or [],
                      "valid_from": valid_from, "valid_until": valid_until,
                      "change_note": "renovacao" if renewed else "aprendizado"}
            clean = self.brain._with_facts(tenant, category, validate_article(fields, category=category))
            probe = V(article_id=art.id if art else None, version=number, title=clean["title"], body=clean["body"],
                      source=clean["source"], canonical_ref=clean["canonical_ref"], valid_until=valid_until,
                      keywords=clean["keywords"], fact_slugs=clean["fact_slugs"], change_note=clean["change_note"])
            check_reviewer(category, roles, *self.brain.review_texts(tenant, category, probe))
            if art is None:
                art = A(id=str(uuid.uuid4()), tenant=tenant, category=category, slug=p.slug, created_by=p.created_by,
                        created_at=now)
                self.db.add(art)
                self.db.flush()
            # Autor = quem propôs; aprovador = quem revisou (quatro olhos também no banco).
            v = V(id=str(uuid.uuid4()), article_id=art.id, tenant=tenant, version=number, state="approved",
                  author_id=p.created_by, created_at=now, approved_by=user_id, approved_at=now,
                  from_proposal_id=p.id, **clean)
            self.db.add(v)
            self.db.flush()
            p.resulting_version_id, p.article_id = v.id, art.id
            _audit(self.db, "version.approved", "soprana_article_version", v.id, user_id, marca=tenant,
                   contexto=category, version=number)
            if renewed:
                _audit(self.db, "version.renewed", "soprana_article_version", v.id, user_id, marca=tenant,
                       version=number)
        p.status, p.reviewed_by, p.reviewed_at = decision, user_id, now
        self._redact(p, now)      # o conteúdo da proposta não sobrevive à decisão
        _audit(self.db, "proposal." + decision, "soprana_proposal", p.id, user_id, marca=tenant, contexto=p.origin)
        return _pdict(p, content=False)

    def expire(self, now: datetime, *, ttl: timedelta = PROPOSAL_TTL) -> int:
        """Pendentes sem decisão dentro do prazo: expiram e o conteúdo é apagado."""
        from sqlalchemy import select
        from ..models import SopranaProposal as P
        n = 0
        for p in self.db.execute(select(P).where(P.status == "pending", P.created_at <= now - ttl)
                                 .with_for_update()).scalars():
            p.status = "expired"
            self._redact(p, now)
            _audit(self.db, "proposal.expired", "soprana_proposal", p.id, None, marca=p.tenant, contexto=p.origin)
            n += 1
        return n

    def clinical_queue(self, tenant: str, user_id: str) -> dict:
        """Só o que EXIGE médico: versões em rascunho e propostas pendentes de rota médica."""
        from sqlalchemy import select
        from ..models import SopranaArticle as A, SopranaArticleVersion as V
        versions = []
        for a, v in self.db.execute(select(A, V).join(V, (V.article_id == A.id) & (V.tenant == A.tenant)).where(
                A.tenant == tenant, V.state == "draft").order_by(V.created_at)).all():
            texts = self.brain.review_texts(tenant, a.category, v)
            if review_route(a.category, *texts) != "medico":
                continue
            versions.append({"id": v.id, "article_id": a.id, "category": a.category, "slug": a.slug,
                             "version": v.version, "title": v.title, "body": v.body, "source": v.source,
                             "facts": texts[4:], "own": v.author_id == user_id,
                             "valid_from": v.valid_from.isoformat() if v.valid_from else None,
                             "valid_until": v.valid_until.isoformat() if v.valid_until else None})
        proposals = [{**x, "own": x["created_by"] == user_id}
                     for x in self.list(tenant, "pending", content=True, route="medico")]
        return {"versions": versions, "proposals": proposals}


# ------------------------------------------------------------------ métricas (da trilha, sem conteúdo)

_SUGGESTED = re.compile(r"^(kb:[a-z0-9\-]+@[0-9]+|[a-z0-9\-]+@[0-9]+)(?::([0-9]+(?:\.[0-9]+)?))?$")


def metrics(db, tenant: str, *, days: int = 30, now: datetime | None = None) -> dict:
    from sqlalchemy import select
    from ..models import AuditLog
    since = (now or datetime.now(timezone.utc)) - timedelta(days=days)
    actions = ("connect.draft.suggested", "connect.draft.discarded", "connect.draft.corrected", "connect.message.out",
               "connect.knowledge.gap", "soprana.lab.run")
    # CONNECT-05-C — filtro de marca NA CONSULTA (não traz trilha de outra marca para a sessão).
    rows = db.execute(select(AuditLog.acao, AuditLog.detalhes).where(
        AuditLog.acao.in_(actions), AuditLog.ts_utc >= since,
        AuditLog.detalhes["marca"].as_string() == tenant)).all()
    per = defaultdict(lambda: {"suggested": 0, "approved": 0, "corrected": 0, "discarded": 0, "score_sum": 0.0,
                               "scored": 0})
    gaps, lab = defaultdict(int), defaultdict(int)
    for action, det in rows:
        det = det or {}
        if det.get("marca") != tenant:          # defesa em profundidade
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
    from ..config import get_settings
    from .llm import usage_summary
    llm = usage_summary(db, tenant, days=days, today=(now or datetime.now(timezone.utc)).date(),
                        daily_budget=get_settings().connect_soprana_llm_daily_tokens)
    llm["provider_configured"] = get_settings().connect_soprana_llm_provider
    return {"days": days, "articles": items, "gaps": dict(sorted(gaps.items(), key=lambda x: -x[1])),
            "lab": dict(lab), "total_gaps": sum(gaps.values()),
            "total_suggested": sum(i["suggested"] for i in items), "llm": llm}
