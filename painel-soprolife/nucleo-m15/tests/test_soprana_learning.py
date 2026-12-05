"""CONNECT-05-B — inteligência no atendimento: fatos verificados, base publicada nos rascunhos,
aprovação médica, correção → proposta → nova versão, métricas e lacunas.

Somente dados SINTÉTICOS (unidade "Clínica Exemplo", valores fictícios); sem LLM, sem rede.
Repositório em SQLite e, com `M15_TEST_POSTGRES_URL`, em PostgreSQL 16 descartável.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import typing
import uuid

import pytest
from sqlalchemy import select

from app.connect.facts import FactBook, payment_vocabulary, render, services, validate_fact
from app.connect.intelligence import Brain, IntelError, is_clinical
from app.connect.learning import Learning, PublishedKnowledge, describe_refs, metrics
from app.ids import allocate_public_code
from app.models import AuditLog, Partner, PartnerUnit, SopranaArticleVersion, SopranaFact, SopranaProposal, User
from app.schemas import FormaPagamento
from app.security import ensure_roles_exist, get_role, hash_password, user_effective_roles
from tests import test_connect_persistence as tp
from tests.test_connect_persistence import Clock, backend, pg, pg_engine  # noqa: F401
from tests.test_connect import enabled  # noqa: F401

T0 = datetime(2026, 11, 27, 13, 0, tzinfo=timezone.utc)
FONTE = "Fonte sintética de teste"
EMPTY = __import__("app.connect.directory", fromlist=["FixtureDirectory"]).FixtureDirectory({"soprolife": {}, "eeglife": {}})


def mkuser(s, *roles) -> User:
    ensure_roles_exist(s)
    u = User(email=f"sp-{uuid.uuid4().hex[:8]}@teste.local", nome="Sintético", password_hash=hash_password("x-123456"))
    for r in roles:
        u.roles.append(get_role(s, r))
    s.add(u)
    s.commit()
    return u


def team(s):
    """autor (gestor), revisor (gestor), médico (médico + operacional) e atendente."""
    return mkuser(s, "gestor"), mkuser(s, "gestor"), mkuser(s, "medico", "operacional"), mkuser(s, "operacional")


def unit(s, ativo=True, tenants=("soprolife",)) -> PartnerUnit:
    """Unidade sintética do cadastro existente. CONNECT-05-C: a marca só usa unidade AUTORIZADA."""
    from app.models import SopranaUnitAuthorization
    p = Partner(public_code=allocate_public_code(s, "partners"), nome="Clínica Exemplo", tipo="clinica", status="ativo")
    s.add(p)
    s.flush()
    u = PartnerUnit(public_code=allocate_public_code(s, "partner_units"), partner_id=p.id, nome="Unidade Exemplo",
                    logradouro="Rua Sintética, 10", bairro="Centro", cidade="Rio de Janeiro", uf="RJ", ativo=ativo)
    s.add(u)
    s.flush()
    if tenants:
        admin = mkuser(s, "admin")
        for t in tenants:
            s.add(SopranaUnitAuthorization(tenant=t, partner_unit_id=u.id, authorized_by=admin.id,
                                           authorized_at=datetime.now(timezone.utc)))
    s.commit()
    return u


def publish_fact(s, author, reviewer, kind, slug, fields, tenant="soprolife", clock=None):
    book = FactBook(s, clock) if clock else FactBook(s)
    f = book.create(tenant, kind, slug, {"source": FONTE, **fields}, author.id)
    book.transition(tenant, f["id"], "approve", reviewer.id)
    out = book.transition(tenant, f["id"], "publish", reviewer.id)
    s.commit()
    return out


def publish_article(s, author, reviewer, category, slug, title, body, kws, facts=(), tenant="soprolife", clock=None):
    b = Brain(s, clock=clock) if clock else Brain(s)
    a = b.create(tenant, category, slug, {"title": title, "body": body, "keywords": list(kws), "source": FONTE,
                                          "fact_slugs": list(facts)}, author.id)
    vid = a["versions"][0]["id"]
    b.approve(tenant, vid, reviewer.id, user_effective_roles(reviewer))
    b.publish(tenant, vid, reviewer.id)
    s.commit()
    return a["id"]


def priced(s, author, reviewer, clock=None):
    publish_fact(s, author, reviewer, "preco", "preco-domicilio", {"label": "Espirometria em domicílio",
                 "service_ref": "espirometria:residencial", "amount": "220.00"}, clock=clock)
    return publish_article(s, author, reviewer, "precos", "valores", "Valores dos exames",
                           "Os valores dependem do exame e do local. Veja abaixo os valores vigentes; a equipe confirma.",
                           ["valor", "preço", "quanto custa"], facts=["preco-domicilio"], clock=clock)


# ------------------------------------------------------------------ fatos verificados

def test_fact_validation_reuses_existing_catalogs_and_vocabularies(db):
    assert payment_vocabulary() == typing.get_args(FormaPagamento)            # sem lista paralela
    assert set(services("soprolife")) == {"espirometria:clinica_parceira", "espirometria:cowork",
                                          "espirometria:residencial"}
    assert all(k.startswith("eeg:") for k in services("eeglife"))
    u = unit(db)
    inactive = unit(db, ativo=False)
    base = {"label": "Rótulo de teste", "source": FONTE}
    cases = [
        ("preco", {**base, "service_ref": "massagem", "amount": "10"}, "soprana_fact_service_invalid"),
        ("preco", {**base, "service_ref": "espirometria:cowork", "amount": "0"}, "soprana_fact_amount_invalid"),
        ("preco", {**base, "service_ref": "espirometria:cowork", "amount": "abc"}, "soprana_fact_amount_invalid"),
        ("unidade", {**base}, "soprana_fact_unit_required"),
        ("unidade", {**base, "partner_unit_id": inactive.id}, "soprana_fact_unit_invalid"),
        ("horario", {**base, "schedule": [{"dias": ["seg"], "abre": "18:00", "fecha": "08:00"}]},
         "soprana_fact_schedule_invalid"),
        ("horario", {**base, "schedule": [{"dias": ["xyz"], "abre": "08:00", "fecha": "12:00"}]},
         "soprana_fact_schedule_invalid"),
        ("pagamento", {**base, "payment_methods": ["bitcoin"]}, "soprana_fact_payment_invalid"),
        ("pagamento", {**base, "label": "Pix custa 10 reais", "payment_methods": ["Pix"]},
         "soprana_fact_label_states_unapproved_fact"),
        # CONNECT-05-C — observação é vocabulário fechado (nada de texto livre na resposta).
        ("preco", {**base, "note": "ligue 21 0000 9999", "service_ref": "espirometria:cowork", "amount": "10"},
         "soprana_fact_note_invalid"),
    ]
    for kind, fields, code in cases:
        with pytest.raises(IntelError, match=code):
            validate_fact(fields, tenant="soprolife", kind=kind, db=db)
    ok = validate_fact({**base, "partner_unit_id": u.id}, tenant="soprolife", kind="unidade", db=db)
    assert ok["partner_unit_id"] == u.id


def test_fact_four_eyes_publication_rendering_and_live_unit(db):
    author, reviewer, _, _ = team(db)
    u = unit(db)
    book = FactBook(db)
    f = book.create("soprolife", "preco", "preco-domicilio", {"label": "Espirometria em domicílio", "source": FONTE,
                    "service_ref": "espirometria:residencial", "amount": "1234.5"}, author.id)
    with pytest.raises(IntelError, match="soprana_four_eyes_required"):
        book.transition("soprolife", f["id"], "approve", author.id)
    with pytest.raises(IntelError, match="soprana_not_approved"):
        book.transition("soprolife", f["id"], "publish", reviewer.id)
    book.transition("soprolife", f["id"], "approve", reviewer.id)
    out = book.transition("soprolife", f["id"], "publish", reviewer.id)
    assert out["preview"] == "Espirometria em domicílio: R$ 1.234,50"
    v2 = book.create("soprolife", "preco", "preco-domicilio", {"label": "Espirometria em domicílio", "source": FONTE,
                     "service_ref": "espirometria:residencial", "amount": "240"}, author.id)
    book.transition("soprolife", v2["id"], "approve", reviewer.id)
    book.transition("soprolife", v2["id"], "publish", reviewer.id)
    states = sorted((x.version, x.state) for x in db.scalars(select(SopranaFact)))
    assert states == [(1, "archived"), (2, "published")]
    hours = publish_fact(db, author, reviewer, "horario", "horario-centro", {"label": "Atendimento",
                         "partner_unit_id": u.id, "schedule": [{"dias": ["seg", "ter", "qua", "qui", "sex"],
                                                                "abre": "08:00", "fecha": "17:00"},
                                                               {"dias": ["sab"], "abre": "08:00", "fecha": "12:00"}]})
    assert hours["preview"] == "Atendimento (Unidade Exemplo): seg a sex, 08:00 às 17:00; sáb, 08:00 às 12:00"
    place = publish_fact(db, author, reviewer, "unidade", "unidade-centro", {"label": "Unidade", "partner_unit_id": u.id})
    assert place["preview"] == "Unidade: Unidade Exemplo — Rua Sintética, 10, Centro, Rio de Janeiro/RJ"
    pay = publish_fact(db, author, reviewer, "pagamento", "pagamento", {"label": "Formas aceitas",
                       "payment_methods": ["Cartão", "Pix"]})
    assert pay["preview"] == "Formas aceitas: Pix, Cartão"
    # Endereço é lido AO VIVO do cadastro: mudou lá, muda na resposta; unidade inativa some.
    u.logradouro = "Avenida Sintética, 20"
    db.commit()
    fact = db.scalar(select(SopranaFact).where(SopranaFact.slug == "unidade-centro"))
    assert "Avenida Sintética, 20" in render(fact, db, "soprolife")
    u.ativo = False
    db.commit()
    assert render(fact, db, "soprolife") is None


def test_fact_links_respect_category_and_lab_shows_verified_values(db):
    author, reviewer, _, oper = team(db)
    priced(db, author, reviewer)
    b = Brain(db)
    with pytest.raises(IntelError, match="soprana_fact_links_invalid"):       # preparo não liga preço
        b.create("soprolife", "preparo", "x-preparo", {"title": "Preparo", "body": "Evite exercício antes do exame.",
                                                       "source": FONTE, "fact_slugs": ["preco-domicilio"]}, author.id)
    with pytest.raises(IntelError, match="soprana_fact_links_invalid"):       # fato inexistente
        b.create("soprolife", "precos", "valores-b", {"title": "Valores", "body": "Os valores dependem do exame escolhido.",
                                              "source": FONTE, "fact_slugs": ["nao-existe"]}, author.id)
    r = b.lab("soprolife", "Quanto custa a espirometria em casa?", oper.id)
    assert r["decision"] == "answer" and "• Espirometria em domicílio: R$ 220,00" in r["answer"]
    assert r["facts"][0]["slug"] == "preco-domicilio" and not r.get("requires_human_confirmation")
    # Fato arquivado: o texto continua, o valor some e a nota avisa.
    f = db.scalar(select(SopranaFact).where(SopranaFact.state == "published"))
    FactBook(db).transition("soprolife", f.id, "archive", reviewer.id)
    r = b.lab("soprolife", "Quanto custa a espirometria em casa?", oper.id)
    assert "R$" not in r["answer"] and r["requires_human_confirmation"] is True
    assert any("indisponível" in n for n in r["notes"])


# ------------------------------------------------------------------ aprovação médica

def test_clinical_guidance_needs_medical_approval_even_outside_preparo(db):
    author, reviewer, medico, _ = team(db)
    admin = mkuser(db, "admin")
    b = Brain(db)
    a = b.create("soprolife", "faq", "resultado", {"title": "Resultado do exame", "body": "O resultado do exame é "
                 "liberado pelo médico responsável; avisamos quando estiver pronto.", "source": FONTE}, author.id)
    assert is_clinical("faq", a["versions"][0]["body"]) and not is_clinical("faq", "Há estacionamento perto.")
    vid = a["versions"][0]["id"]
    for who in (reviewer, admin):
        with pytest.raises(IntelError, match="soprana_clinical_approval_required"):
            b.approve("soprolife", vid, who.id, user_effective_roles(who))
    b.approve("soprolife", vid, medico.id, user_effective_roles(medico))
    # CONNECT-05-C — FAQ é orientação livre: médico mesmo sem termo clínico (não depende de vocabulário).
    other = b.create("soprolife", "faq", "estacionamento", {"title": "Estacionamento", "body": "Há opções de "
                     "estacionamento perto da unidade; a equipe confirma.", "source": FONTE}, author.id)
    with pytest.raises(IntelError, match="soprana_clinical_approval_required"):
        b.approve("soprolife", other["versions"][0]["id"], reviewer.id, user_effective_roles(reviewer))
    # Rota administrativa preservada: categoria operacional estruturada sem termo clínico → gestor (não médico).
    op = b.create("soprolife", "pagamentos", "formas", {"title": "Formas de pagamento", "body": "Aceitamos as formas "
                  "listadas abaixo; a equipe confirma no agendamento.", "source": FONTE}, author.id)
    with pytest.raises(IntelError, match="soprana_content_approval_requires_gestor"):
        b.approve("soprolife", op["versions"][0]["id"], medico.id, {"medico"})
    b.approve("soprolife", op["versions"][0]["id"], reviewer.id, user_effective_roles(reviewer))


# ------------------------------------------------------------------ base publicada nos rascunhos (motor)

def ce_published(s, clock):
    return tp.engine_for(s, clock).with_knowledge(PublishedKnowledge(s, clock=clock))


def test_published_base_feeds_drafts_but_guards_win(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, _ = team(s)
    priced(s, author, reviewer, clock=clock)
    ce = ce_published(s, clock)
    r = tp.deliver(ce, EMPTY, frm="+552100009801", text_="Quanto custa a espirometria em casa?")
    c = ce.get("soprolife", r["conversations"][0])
    d = c.drafts[-1]
    assert d.source == "kb:valores@1" and "R$ 220,00" in d.text
    trail = [(a, (det or {}).get("contexto")) for a, det in s.execute(
        select(AuditLog.acao, AuditLog.detalhes).where(AuditLog.entidade_id == c.id))]
    suggested = [x for a, x in trail if a == "connect.draft.suggested"]
    assert suggested and suggested[0].startswith("kb:valores@1:")            # fonte + relevância
    # Urgência vence: rascunho é o texto FIXO de segurança, nunca a base.
    r = tp.deliver(ce, EMPTY, frm="+552100009802", text_="quanto custa? meu pai está com dor no peito")
    u = ce.get("soprolife", r["conversations"][0])
    assert u.priority == "urgent" and u.state.value == "awaiting_human"
    assert all(not dr.source.startswith("kb:") for dr in u.drafts)
    # Clínica: transfere, sem base.
    r = tp.deliver(ce, EMPTY, frm="+552100009803", text_="posso tomar remédio antes do exame?")
    assert all(not dr.source.startswith("kb:") for dr in ce.get("soprolife", r["conversations"][0]).drafts)
    # Lacuna: sem texto publicado relevante ⇒ sem rascunho, lacuna registrada (sem conteúdo).
    r = tp.deliver(ce, EMPTY, frm="+552100009804", text_="vocês têm estacionamento para bicicleta?")
    g = ce.get("soprolife", r["conversations"][0])
    assert g.drafts == []
    gaps = [det for a, det in s.execute(select(AuditLog.acao, AuditLog.detalhes).where(AuditLog.entidade_id == g.id))
            if a == "connect.knowledge.gap"]
    assert gaps and "bicicleta" not in str(gaps)


def test_fixture_mode_is_unchanged_without_the_flag(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, _ = team(s)
    priced(s, author, reviewer, clock=clock)
    ce = tp.engine_for(s, clock)                                  # sem with_knowledge (padrão `fixture`)
    r = tp.deliver(ce, EMPTY, frm="+552100009805", text_="Quanto custa a espirometria em casa?")
    d = ce.get("soprolife", r["conversations"][0]).drafts[-1]
    assert not d.source.startswith("kb:") and "R$" not in d.text


# ------------------------------------------------------------------ correção → proposta → aprovação → nova versão

def test_correction_proposal_approval_new_version_and_metrics(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, medico, oper = team(s)
    aid = priced(s, author, reviewer, clock=clock)
    ce = ce_published(s, clock)
    later = datetime.now(timezone.utc) + timedelta(minutes=1)

    def row_of(m):
        return next((a for a in m["articles"] if a["ref"] == "kb:valores@1"),
                    {"suggested": 0, "corrected": 0, "approved": 0})
    # audit_logs é append-only (no PostgreSQL acumula entre testes): mede-se por DIFERENÇA.
    before = row_of(metrics(s, "soprolife", now=later))
    cid, = tp.deliver(ce, EMPTY, frm="+552100009811", text_="Qual o valor da espirometria em casa?")["conversations"]
    ce.assign("soprolife", cid, oper.id)
    draft = ce.get("soprolife", cid).drafts[-1]
    with pytest.raises(Exception, match="draft_correction_conflict"):
        ce.reply("soprolife", cid, "x", oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4(),
                 corrects_draft_id=draft.id)
    fixed = "Os valores dependem do exame e do local; para domicílio, confirmamos o valor e o deslocamento."
    ce.reply("soprolife", cid, fixed, oper.id, EMPTY, reply_key=uuid.uuid4(), corrects_draft_id=draft.id)
    c = ce.get("soprolife", cid)
    assert c.drafts[-1].status.value == "discarded" and c.messages[-1].text == fixed
    acts = [(a, (d or {}).get("contexto")) for a, d in s.execute(select(AuditLog.acao, AuditLog.detalhes)
                                                                  .where(AuditLog.entidade_id == cid))]
    assert ("connect.draft.corrected", "kb:valores@1") in acts and ("connect.message.out", "human_text") in acts

    learn = Learning(s, clock=clock)
    # CONNECT-05-D — do atendimento sai só SINAL: referência + motivo, nenhum texto.
    with pytest.raises(IntelError, match="soprana_signal_has_no_text"):
        learn.propose("soprolife", {"origin": "draft_correction", "origin_ref": "kb:valores@1", "title": "Valores",
                                    "body": fixed, "note": "desatualizado"}, oper.id)
    with pytest.raises(IntelError, match="soprana_signal_reason_required"):
        learn.propose("soprolife", {"origin": "draft_correction", "origin_ref": "kb:valores@1"}, oper.id)
    sig = learn.propose("soprolife", {"origin": "draft_correction", "origin_ref": "kb:valores@1",
                                      "note": "desatualizado"}, oper.id)
    s.commit()
    assert sig["status"] == "pending" and sig["base_version"] == 1 and sig["article_id"] == aid
    assert s.get(SopranaProposal, sig["id"]).body is None                   # nada da conversa gravado
    with pytest.raises(IntelError, match="soprana_four_eyes_required"):
        learn.review("soprolife", sig["id"], "approved", oper.id, user_effective_roles(oper))
    accepted = learn.review("soprolife", sig["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    assert accepted["status"] == "approved" and accepted["resulting_version_id"] is None   # sinal não vira texto
    # A redação nova é ato EDITORIAL (central, gestor): proposta com texto padrão operacional.
    from app.connect.intelligence import OPERATIONAL_TEMPLATES
    text = OPERATIONAL_TEMPLATES["precos"]["valor_equipe"]
    for bad in ("Paciente pediu ligar no 21 99999 0000 amanhã cedo.", "Mande para fulano@exemplo.com o valor.",
                "Veja https://exemplo.com para o valor completo."):
        with pytest.raises(IntelError):
            learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                        "body": bad}, author.id)
    p = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                    "body": text, "note": "desatualizado"}, author.id)
    s.commit()
    with pytest.raises(IntelError, match="soprana_content_approval_requires_gestor"):
        learn.review("soprolife", p["id"], "approved", medico.id, {"medico"})
    done = learn.review("soprolife", p["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    s.commit()
    v2 = s.get(SopranaArticleVersion, done["resulting_version_id"])
    assert (v2.version, v2.state, v2.author_id, v2.approved_by) == (2, "approved", author.id, reviewer.id)
    assert v2.body == text and v2.fact_slugs == ["preco-domicilio"] and v2.source == FONTE   # herda fonte e fatos
    # A versão publicada NÃO muda sozinha; publicar é ato separado.
    assert [d.version for d in Brain(s, clock=clock).published_docs("soprolife")] == [1]
    Brain(s, clock=clock).publish("soprolife", v2.id, reviewer.id)
    s.commit()
    assert describe_refs(s, "soprolife", ["kb:valores@2"])["kb:valores@2"]["state"] == "published"

    # Lacuna vira artigo novo só por proposta aprovada; clínico exige médico.
    gap = learn.propose("soprolife", {"origin": "knowledge_gap", "attest_institutional": True, "category": "faq", "slug": "resultado-prazo",
                                      "title": "Prazo do resultado", "body": "O resultado é liberado pelo médico "
                                      "responsável; avisamos quando estiver pronto."}, author.id)
    with pytest.raises(IntelError, match="soprana_clinical_approval_required"):
        learn.review("soprolife", gap["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    ok = learn.review("soprolife", gap["id"], "approved", medico.id, user_effective_roles(medico))
    assert s.get(SopranaArticleVersion, ok["resulting_version_id"]).approved_by == medico.id
    rej = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@2", "title": "Valores",
                                      "body": "Texto alternativo sem números para os valores do exame."}, author.id)
    assert learn.review("soprolife", rej["id"], "rejected", reviewer.id, {"gestor"})["status"] == "rejected"
    s.commit()

    row = row_of(metrics(s, "soprolife", now=later))
    assert (row["suggested"] - before["suggested"], row["corrected"] - before["corrected"],
            row["approved"] - before["approved"]) == (1, 1, 0) and row["avg_score"] > 0
    assert all(a["ref"] != "kb:valores@1" for a in metrics(s, "eeglife")["articles"])   # isolado por marca


def test_correction_with_same_text_counts_as_approval(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    ce = ce_published(s, clock)
    later = datetime.now(timezone.utc) + timedelta(minutes=1)
    approved_before = next((a["approved"] for a in metrics(s, "soprolife", now=later)["articles"]
                            if a["ref"] == "kb:valores@1"), 0)
    cid, = tp.deliver(ce, EMPTY, frm="+552100009821", text_="Quanto custa a espirometria em casa?")["conversations"]
    ce.assign("soprolife", cid, oper.id)
    draft = ce.get("soprolife", cid).drafts[-1]
    ce.reply("soprolife", cid, draft.text, oper.id, EMPTY, reply_key=uuid.uuid4(), corrects_draft_id=draft.id)
    assert ce.get("soprolife", cid).drafts[-1].status.value == "approved"
    m = metrics(s, "soprolife", now=later)
    assert next(a for a in m["articles"] if a["ref"] == "kb:valores@1")["approved"] - approved_before == 1


# ------------------------------------------------------------------ API

API = "/api/v1/connect"


def test_api_flag_drafts_correction_and_learning_routes(enabled, client, auth, db, monkeypatch):
    from app.config import get_settings
    from app.security import issue_token
    from tests.test_connect import api_post, payload
    gestor_u = db.scalar(select(User).where(User.email == "gestor@teste.local"))
    admin_u = db.scalar(select(User).where(User.email == "admin@teste.local"))
    priced(db, gestor_u, admin_u)
    monkeypatch.setattr(get_settings(), "connect_soprana_kb_source", "published")
    ts = datetime.now(timezone.utc) - timedelta(minutes=2)
    r = api_post(client, auth, "sim-soprolife-wa", payload("sim-soprolife-wa", "+552100009831",
                 text="Quanto custa a espirometria em casa?", ext="sp-api-1", stamp=ts))
    cid = r.json()["conversations"][0]
    oper = auth("operacional")
    client.post(f"{API}/conversations/{cid}/assign", headers=oper)
    d = client.get(f"{API}/conversations/{cid}", headers=oper).json()
    draft = d["drafts"][-1]
    assert draft["knowledge"]["title"] == "Valores dos exames" and draft["knowledge"]["facts"] == ["preco-domicilio"]
    assert draft["intent"] == "precos" and "R$ 220,00" in draft["text"]
    rr = client.post(f"{API}/conversations/{cid}/reply", json={"text": "Texto corrigido pelo atendente, sem números.",
                     "corrects_draft_id": draft["id"]}, headers={**oper, "Idempotency-Key": str(uuid.uuid4())})
    assert rr.status_code == 200 and rr.json()["corrected"]["source"] == "kb:valores@1"
    # CONNECT-05-D — do atendimento só sai SINAL sem texto; texto editorial exige gestor.
    pr = client.post(f"{API}/soprana/proposals?tenant=soprolife", headers=oper, json={
        "origin": "draft_correction", "origin_ref": "kb:valores@1", "body": "Texto corrigido pelo atendente."})
    assert pr.status_code == 422 and "soprana_signal_has_no_text" in pr.text
    assert client.post(f"{API}/soprana/proposals?tenant=soprolife", headers=oper, json={
        "origin": "manual", "origin_ref": "kb:valores@1", "title": "Valores",
        "body": "Os valores variam conforme o exame e o local; a equipe confirma."}).status_code == 403
    pr = client.post(f"{API}/soprana/proposals?tenant=soprolife", headers=oper, json={
        "origin": "draft_correction", "origin_ref": "kb:valores@1", "note": "incompleto"})
    assert pr.status_code == 200
    assert client.post(f"{API}/soprana/proposals/{pr.json()['id']}/review?tenant=soprolife",
                       json={"decision": "approved"}, headers=oper).status_code == 403   # operacional não revisa
    assert client.post(f"{API}/soprana/proposals/{pr.json()['id']}/review?tenant=soprolife",
                       json={"decision": "approved"}, headers=auth("gestor")).status_code == 200
    assert client.post(f"{API}/soprana/facts?tenant=soprolife", headers=oper, json={
        "kind": "pagamento", "slug": "pg", "label": "Formas", "source": FONTE, "payment_methods": ["Pix"]}).status_code == 403
    m = client.get(f"{API}/soprana/metrics?tenant=soprolife", headers=oper).json()
    assert any(a["ref"] == "kb:valores@1" and a["corrected"] == 1 for a in m["articles"])
    assert client.get(f"{API}/soprana/units?tenant=soprolife", headers=oper).status_code == 200
    # Médico (com acesso operacional) lê a central e aprova conteúdo clínico.
    med = User(email="med-api@teste.local", nome="Médico Sintético", password_hash=hash_password("senha-teste-123"))
    ensure_roles_exist(db)
    med.roles.extend([get_role(db, "medico"), get_role(db, "operacional")])
    db.add(med)
    db.commit()
    mh = {"Authorization": "Bearer " + issue_token(med.id, med.password_hash)}
    ov = client.get(f"{API}/soprana/overview?tenant=soprolife", headers=mh).json()
    assert ov["can"]["clinical_approve"] is True and ov["can"]["edit"] is False and ov["kb_source"] == "published"


@pytest.mark.parametrize("db_backend", ["sqlite", "postgresql"])
def test_migration_05b_additive_reversible_and_guarded(tmp_path, monkeypatch, request, db_backend):
    from alembic import command
    from sqlalchemy import create_engine, inspect, text
    from tests.test_nfse_migrations import config
    monkeypatch.delenv("M15_DATABASE_URL", raising=False)
    url = (request.getfixturevalue("postgres_url") if db_backend == "postgresql"
           else f"sqlite:///{tmp_path}/skb.db")
    cfg = config(url)
    command.upgrade(cfg, "c271127spi")
    eng = create_engine(url)
    before = set(inspect(eng).get_table_names())
    cols = {c["name"] for c in inspect(eng).get_columns("soprana_article_versions")}
    command.upgrade(cfg, "head")
    command.check(cfg)
    added = set(inspect(eng).get_table_names()) - before
    assert {name for name in added if name.startswith("soprana_")} == {"soprana_facts", "soprana_proposals",
                                                             "soprana_unit_authorizations",
                                                             "soprana_llm_usage"}   # + 05-C + 05-D
    assert {c["name"] for c in inspect(eng).get_columns("soprana_article_versions")} - cols == {"fact_slugs",
                                                                                                "from_proposal_id"}
    command.downgrade(cfg, "c271127spi")
    assert set(inspect(eng).get_table_names()) == before
    command.upgrade(cfg, "head")
    with eng.begin() as conn:
        conn.execute(text("INSERT INTO users (id, nome, email, password_hash, ativo, created_at, updated_at) VALUES "
                          "('u1','U','u1@t.invalid','x',true,CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"))
        conn.execute(text("INSERT INTO soprana_proposals (id, tenant, category, slug, origin, title, body, status, "
                          "created_by, created_at) VALUES ('p1','soprolife','faq','x','manual','T','B','pending','u1',"
                          "CURRENT_TIMESTAMP)"))
    with pytest.raises(RuntimeError, match="evidência"):
        command.downgrade(cfg, "c271127spi")
    eng.dispose()


from tests.test_nfse_migrations import postgres_url  # noqa: E402,F401 — banco PostgreSQL próprio por teste


@pytest.mark.parametrize("question,expected", [
    ("Qual o valor da espirometria?", "valores"),                 # tópico principal (preço) decide
    ("Quanto custa a espirometria? Vocês aceitam PIX?", "valores"),
    ("Aceitam convênio?", "formas-de-pagamento"),
    ("Vocês fazem domiciliar?", "atendimento-domiciliar"),
    ("Vocês abrem sábado?", "horario-de-atendimento"),
    ("O que é espirometria?", "espirometria-o-que-e"),
    ("Bom dia, tudo bem?", None),                                 # palavra de conversa não responde
    ("vocês têm estacionamento para bicicleta?", None),           # lacuna
])
def test_routing_by_primary_topic_and_strong_match(question, expected):
    import importlib.util
    import pathlib
    from app.connect.contracts import UntrustedText
    from app.connect.intelligence import Doc, best, hints_for
    from app.connect.soprana import KnowledgeBase, triage
    path = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "soprana_seed_sintetico.py"
    spec = importlib.util.spec_from_file_location("seed", path)
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    docs = [Doc(str(i), str(i), slug, cat, 1, title, body, "f", None, None, tuple(kws))
            for i, (t, cat, slug, title, body, kws, _) in enumerate(seed.ARTICLES) if t == "soprolife"]
    t = triage(UntrustedText(question), "soprolife", KnowledgeBase([]))
    primary, hints = hints_for(t.topics)
    chosen = best(docs, question, hints=hints, primary=primary)
    assert (chosen[0].slug if chosen else None) == expected
