"""CONNECT-05-C — segurança final da Soprana: testes NEGATIVOS por achado da CONNECT-05-AUD.

Só dados sintéticos (nomes e condições inventados, sem dígitos). Cada bloco
corresponde a um achado; ao final, a revisão médica no shell clínico e o
filtro de marca nas métricas. Os testes também registram o caminho
administrativo autorizado que precisa continuar funcionando.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import re
import uuid

import pytest
from sqlalchemy import select

from app.connect.engine import ConnectError
from app.connect.facts import FactBook, render, validate_fact
from app.connect.intelligence import (OPERATIONAL_TEMPLATES as TPL, Brain, IntelError, validate_article,
                                      validate_feedback, validate_persona)
from app.connect.learning import PROPOSAL_TTL, Learning, PublishedKnowledge
from app.models import AuditLog, SopranaArticleVersion, SopranaFact, SopranaProposal, User
from app.security import ensure_roles_exist, get_role, hash_password, issue_token, user_effective_roles
from tests import test_connect_persistence as tp
from tests.test_connect_persistence import Clock, backend, pg, pg_engine  # noqa: F401
from tests.test_connect import enabled  # noqa: F401
from tests.test_soprana_learning import (EMPTY, FONTE, T0, ce_published, mkuser, priced, publish_article, publish_fact,
                                         team, unit)

PANEL = Path(__file__).resolve().parents[2]
API = "/api/v1/connect/soprana"


def _conv(ce, oper, frm, text):
    cid, = tp.deliver(ce, EMPTY, frm=frm, text_=text)["conversations"]
    ce.assign("soprolife", cid, oper.id)
    return cid, ce.get("soprolife", cid).drafts[-1]


def _texts(ce, cid):
    return [getattr(m.text, "value", m.text) for m in ce.get("soprolife", cid).messages if m.text is not None]


# ================================================================== Achado 1 — dados pessoais nas propostas

def test_f1_panel_starts_the_proposal_blank_and_never_carries_the_sent_reply():
    js = (PANEL / "js" / "connect-inbox.js").read_text(encoding="utf-8")
    form = js[js.index("function proposalForm(p)"):js.index("function PROPOSAL_ERR")]
    assert "ta.value =" not in form and "p.text" not in form              # nada pré-preenchido
    assert re.search(r"state\.proposal = \{ cid: d\.id, ref: corr\.source, title: corr\.knowledge\.title \}", js)
    # 05-D — mais forte: o sinal não tem campo de texto nem envia título/corpo.
    assert "textarea" not in form
    assert 'origin: "draft_correction", origin_ref: p.ref, note: reason.value }' in form   # payload completo


def test_f1_individualized_text_never_reaches_table_listing_or_version(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, medico, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    ce = ce_published(s, clock)
    patient = "Oi, aqui é a Rosilene Bastos, tenho asma grave e queria saber o valor da espirometria em casa"
    cid, draft = _conv(ce, oper, "+552100009951", patient)
    reply = "Rosilene, o valor depende do local; para domicílio confirmamos o deslocamento com você."
    ce.reply("soprolife", cid, reply, oper.id, EMPTY, reply_key=uuid.uuid4(), corrects_draft_id=draft.id)
    learn = Learning(s, clock=clock)
    # 05-D — o atendimento não escreve NADA na proposta: qualquer texto, copiado ou não, é recusado.
    for body in (reply, "Rosilene tem asma grave e o valor depende do local de atendimento.",
                 "Os valores variam conforme o local de atendimento."):
        with pytest.raises(IntelError, match="soprana_signal_has_no_text"):
            learn.propose("soprolife", {"origin": "draft_correction", "origin_ref": "kb:valores@1", "body": body,
                                        "note": "incompleto"}, oper.id)
    assert s.scalar(select(SopranaProposal.id).where(SopranaProposal.created_by == oper.id)) is None   # nada gravado
    # Texto só no caminho EDITORIAL (gestor, central, sem conversa). Heurística NÃO é anonimização:
    base = {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores dos exames"}
    leaked = learn.propose("soprolife", {**base, "body": "Para a Marlene Prado, os preços variam conforme o "
                                                         "atendimento escolhido."}, author.id)
    s.commit()
    # ...mas fica contido: texto livre vai para MÉDICO, o atendente não lê de volta e a decisão apaga.
    assert next(x for x in learn.list("soprolife", "pending") if x["id"] == leaked["id"])["route"] == "medico"
    listed = learn.list("soprolife", content=False)
    assert all("body" not in x and "title" not in x for x in listed)
    learn.review("soprolife", leaked["id"], "rejected", medico.id, user_effective_roles(medico))
    s.commit()
    row = s.get(SopranaProposal, leaked["id"])
    assert (row.title, row.body, row.note, row.status) == (None, None, None, "rejected") and row.redacted_at
    assert not s.scalars(select(SopranaArticleVersion).where(SopranaArticleVersion.body.like("%Marlene%"))).all()
    # Condição de saúde, sem nome: gestor recusado.
    cond = learn.propose("soprolife", {**base, "body": "Pessoas com asma pagam o mesmo valor; a equipe confirma no "
                                                       "agendamento."}, author.id)
    with pytest.raises(IntelError, match="soprana_clinical_approval_required"):
        learn.review("soprolife", cond["id"], "approved", reviewer.id, user_effective_roles(reviewer))


def test_f1_database_refuses_content_outside_pending(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    p = Learning(s, clock=clock).propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1",
                                                       "title": "Valores", "body": "Os valores variam com o local de "
                                                       "atendimento escolhido."}, oper.id)
    s.commit()
    row = s.get(SopranaProposal, p["id"])
    row.status, row.reviewed_by, row.reviewed_at = "rejected", reviewer.id, T0       # sem apagar o conteúdo
    with pytest.raises(Exception):
        s.flush()
    s.rollback()


def test_f1_pending_expires_and_derivatives_are_tracked_and_discarded(backend):
    from app.connect.maintenance import purge_expired
    from app.connect.store import SqlStore
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    aid = priced(s, author, reviewer, clock=clock)
    learn = Learning(s, clock=clock)
    old = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                      "body": "Os valores variam com o local de atendimento escolhido."}, oper.id)
    s.commit()
    store = SqlStore(s, tp.cipher(), metadata_retention=timedelta(days=30))
    counts = purge_expired(store, T0 + PROPOSAL_TTL + timedelta(minutes=1))
    assert counts["proposals_expired"] == 1
    s.expire_all()
    row = s.get(SopranaProposal, old["id"])
    assert row.status == "expired" and row.body is None and row.redacted_at is not None
    # Aprovada: conteúdo da proposta apagado; o derivado (versão) é rastreado.
    ok = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                     "body": TPL["precos"]["valor_equipe"]},
                       oper.id)
    done = learn.review("soprolife", ok["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    s.commit()
    v = s.get(SopranaArticleVersion, done["resulting_version_id"])
    assert v.from_proposal_id == ok["id"] and s.get(SopranaProposal, ok["id"]).body is None
    # Derivado ARQUIVADO sem nunca ser publicado sai com o metadado; publicado vira histórico.
    Brain(s, clock=clock).archive("soprolife", v.id, reviewer.id)
    s.commit()
    vid = v.id
    counts = purge_expired(store, T0 + PROPOSAL_TTL + timedelta(days=31))
    assert counts["derived_unpublished"] >= 1 and counts["proposals_purged"] >= 2
    s.expire_all()
    assert s.get(SopranaArticleVersion, vid) is None
    assert [x.version for x in s.scalars(select(SopranaArticleVersion).where(
        SopranaArticleVersion.article_id == aid))] == [1]


def test_f1_api_hides_proposal_content_from_the_attendant(enabled, client, auth, db):
    gestor_u = db.scalar(select(User).where(User.email == "gestor@teste.local"))
    admin_u = db.scalar(select(User).where(User.email == "admin@teste.local"))
    oper_u = db.scalar(select(User).where(User.email == "oper@teste.local"))
    priced(db, gestor_u, admin_u)
    Learning(db).propose("soprolife", {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:valores@1", "title": "Valores",
                                       "body": "Os valores variam com o local de atendimento escolhido."}, oper_u.id)
    db.commit()
    as_oper = client.get(f"{API}/proposals?tenant=soprolife", headers=auth("operacional")).json()["itens"]
    as_gestor = client.get(f"{API}/proposals?tenant=soprolife", headers=auth("gestor")).json()["itens"]
    assert as_oper and all("body" not in p for p in as_oper)
    assert as_gestor[0]["body"].startswith("Os valores variam")


# ================================================================== Achado 2 — aprovação médica sem depender de vocabulário

def test_f2_free_or_ambiguous_content_needs_a_physician(db):
    author, reviewer, medico, _ = team(db)
    b = Brain(db)
    # FAQ sobre preparo SEM nenhum termo do vocabulário clínico: médico (pela categoria).
    a = b.create("soprolife", "faq", "como-vir", {"title": "Como vir ao exame", "body": "Venha com roupa leve e sem "
                 "ter comido nada nas horas anteriores ao exame.", "source": FONTE}, author.id)
    with pytest.raises(IntelError, match="soprana_clinical_approval_required"):
        b.approve("soprolife", a["versions"][0]["id"], reviewer.id, user_effective_roles(reviewer))
    b.approve("soprolife", a["versions"][0]["id"], medico.id, user_effective_roles(medico))
    # Categoria operacional, mas TÍTULO ou PALAVRA-CHAVE com orientação: médico.
    for slug, fields in (("valor-jejum", {"title": "Valor do exame em jejum", "keywords": ["valor"]}),
                         ("valor-laudo", {"title": "Valor do exame", "keywords": ["valor", "laudo"]})):
        x = b.create("soprolife", "precos", slug, {**fields, "body": "Os valores dependem do exame e do local; a "
                     "equipe confirma.", "source": FONTE}, author.id)
        with pytest.raises(IntelError, match="soprana_clinical_approval_required"):
            b.approve("soprolife", x["versions"][0]["id"], reviewer.id, user_effective_roles(reviewer))
    # Fato não carrega orientação: rótulo clínico e observação livre são recusados.
    for fields, code in (({"label": "Preparo do exame", "payment_methods": ["Pix"]}, "soprana_fact_label_clinical"),
                         ({"label": "Formas aceitas", "payment_methods": ["Pix"], "note": "evite cafeína antes"},
                          "soprana_fact_note_invalid")):
        with pytest.raises(IntelError, match=code):
            validate_fact({**fields, "source": FONTE}, tenant="soprolife", kind="pagamento", db=db)
    # Caminho administrativo AUTORIZADO preservado: operacional estruturado → gestor; médico sozinho não.
    op = b.create("soprolife", "horarios", "quando", {"title": "Horário de atendimento", "body": "Atendemos nos "
                  "horários abaixo; a equipe confirma no agendamento.", "source": FONTE}, author.id)
    with pytest.raises(IntelError, match="soprana_content_approval_requires_gestor"):
        b.approve("soprolife", op["versions"][0]["id"], medico.id, {"medico"})
    b.approve("soprolife", op["versions"][0]["id"], reviewer.id, user_effective_roles(reviewer))


def test_f2_proposal_outside_operational_categories_needs_a_physician(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, medico, oper = team(s)
    learn = Learning(s, clock=clock)
    p = learn.propose("soprolife", {"origin": "knowledge_gap", "attest_institutional": True, "category": "faq", "slug": "acompanhante",
                                    "title": "Acompanhante", "body": "Você pode vir com uma pessoa acompanhante ao "
                                    "atendimento."}, oper.id)
    with pytest.raises(IntelError, match="soprana_clinical_approval_required"):
        learn.review("soprolife", p["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    assert learn.review("soprolife", p["id"], "approved", medico.id, user_effective_roles(medico))["status"] == "approved"


# ================================================================== Achado 3 — fato que muda entre as etapas

def _queued_kb_reply(s, clock, oper, frm, faults=("transient",), expect="retry_wait"):
    ce = ce_published(s, clock)
    cid, draft = _conv(ce, oper, frm, "Quanto custa a espirometria em casa?")
    assert draft.facts == ("preco-domicilio@1",)                          # versão exata guardada
    assert ce.get("soprolife", cid).drafts[-1].facts == ("preco-domicilio@1",)   # e persistida
    ce.adapters["simulated"].inject_faults(list(faults))
    msg = ce.reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())
    d = ce.delivery("soprolife", cid, msg.id)
    assert d.state == expect                                               # 1ª tentativa falhou: não saiu
    return ce, cid, msg


def test_f3_new_fact_version_between_approval_and_retry_cancels_and_needs_a_human(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    ce, cid, msg = _queued_kb_reply(s, clock, oper, "+552100009961")
    # Mesmo valor, versão nova: o texto seria idêntico, mas a versão usada não vale mais.
    publish_fact(s, author, reviewer, "preco", "preco-domicilio", {"label": "Espirometria em domicílio",
                 "service_ref": "espirometria:residencial", "amount": "220.00"}, clock=clock)
    sent_before = len(ce.adapters["simulated"].outbox) if hasattr(ce.adapters["simulated"], "outbox") else None
    clock.at = T0 + timedelta(minutes=10)
    ce.dispatch_due(EMPTY)
    d = ce.delivery("soprolife", cid, msg.id)
    assert (d.state, d.last_error) == ("cancelled", "draft_knowledge_stale")
    if sent_before is not None:
        assert len(ce.adapters["simulated"].outbox) == sent_before
    assert ("connect.outbox.cancelled", "draft_knowledge_stale") in [
        (a, (det or {}).get("contexto")) for a, det in s.execute(select(AuditLog.acao, AuditLog.detalhes)
                                                               .where(AuditLog.entidade_id == cid))]


def test_f3_fact_expiring_between_approval_and_retry_cancels(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    publish_fact(s, author, reviewer, "preco", "preco-domicilio", {"label": "Espirometria em domicílio",
                 "service_ref": "espirometria:residencial", "amount": "220.00",
                 "valid_until": T0.date().isoformat()}, clock=clock)
    publish_article(s, author, reviewer, "precos", "valores", "Valores dos exames",
                    "Os valores dependem do exame e do local. Veja abaixo os valores vigentes; a equipe confirma.",
                    ["valor", "preço", "quanto custa"], facts=["preco-domicilio"], clock=clock)
    ce, cid, msg = _queued_kb_reply(s, clock, oper, "+552100009962")
    clock.at = T0 + timedelta(hours=11, minutes=30)              # meia-noite passou: o fato venceu
    ce.dispatch_due(EMPTY)
    assert ce.delivery("soprolife", cid, msg.id).last_error == "draft_knowledge_stale"


def test_f3_archived_fact_blocks_the_human_retry(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    ce, cid, msg = _queued_kb_reply(s, clock, oper, "+552100009963", faults=("reject",), expect="failed")
    d = ce.delivery("soprolife", cid, msg.id)                     # recusa definitiva → decisão humana
    f = s.scalar(select(SopranaFact).where(SopranaFact.state == "published"))
    FactBook(s, clock).transition("soprolife", f.id, "archive", reviewer.id)
    s.commit()
    ce.retry_delivery("soprolife", cid, d.id, oper.id, EMPTY)
    assert (ce.delivery("soprolife", cid, msg.id).state,
            ce.delivery("soprolife", cid, msg.id).last_error) == ("cancelled", "draft_knowledge_stale")


def test_f3_unchanged_base_still_sends_on_retry(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    ce, cid, msg = _queued_kb_reply(s, clock, oper, "+552100009964")
    clock.at = T0 + timedelta(minutes=10)
    ce.dispatch_due(EMPTY)
    assert ce.delivery("soprolife", cid, msg.id).state == "sent"


def test_f3_dispatcher_worker_is_bound_to_the_published_base(enabled, monkeypatch, db):
    from app.config import get_settings
    from app.connect.worker import make_engine
    monkeypatch.setattr(get_settings(), "connect_soprana_kb_source", "published")
    _, bind = make_engine(get_settings())
    assert isinstance(bind(db).knowledge, PublishedKnowledge)
    monkeypatch.setattr(get_settings(), "connect_soprana_kb_source", "fixture")
    assert bind(db).knowledge is None


# ================================================================== Achado 4 — vigência no aprendizado

def test_f4_learning_preserves_validity_and_requires_explicit_renewal(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    until = (T0 + timedelta(days=5)).date()
    b = Brain(s, clock=clock)
    a = b.create("soprolife", "pagamentos", "formas", {"title": "Formas de pagamento", "body": TPL["pagamentos"]["formas_equipe"],
                 "source": FONTE, "valid_until": until.isoformat()}, author.id)
    vid = a["versions"][0]["id"]
    b.approve("soprolife", vid, reviewer.id, user_effective_roles(reviewer))
    b.publish("soprolife", vid, reviewer.id)
    s.commit()
    learn = Learning(s, clock=clock)
    fields = {"origin": "manual", "attest_institutional": True, "origin_ref": "kb:formas@1", "title": "Formas de pagamento",
              "body": TPL["pagamentos"]["formas_abaixo"]}
    keep = learn.propose("soprolife", fields, oper.id)
    done = learn.review("soprolife", keep["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    assert s.get(SopranaArticleVersion, done["resulting_version_id"]).valid_until == until   # não some
    b.publish("soprolife", done["resulting_version_id"], reviewer.id)
    s.commit()
    # Proposta pendente cujo artigo VENCE antes da decisão: só com renovação explícita.
    late = learn.propose("soprolife", {**fields, "origin_ref": "kb:formas@2",
                                       "body": TPL["pagamentos"]["formas_equipe"]},
                         oper.id)
    clock.at = T0 + timedelta(days=7)
    with pytest.raises(IntelError, match="soprana_proposal_base_expired"):
        learn.review("soprolife", late["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    with pytest.raises(IntelError, match="soprana_validity_invalid"):
        learn.review("soprolife", late["id"], "approved", reviewer.id, user_effective_roles(reviewer),
                     renew_until=(T0 + timedelta(days=6)).date().isoformat())       # renovar para o passado
    renew = (T0 + timedelta(days=40)).date()
    ok = learn.review("soprolife", late["id"], "approved", reviewer.id, user_effective_roles(reviewer),
                      renew_until=renew.isoformat())
    assert s.get(SopranaArticleVersion, ok["resulting_version_id"]).valid_until == renew
    assert s.scalar(select(AuditLog.id).where(AuditLog.acao == "soprana.version.renewed",
                                              AuditLog.entidade_id == ok["resulting_version_id"]))


def test_f4_future_start_is_preserved(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    start = (T0 + timedelta(days=3)).date()
    b = Brain(s, clock=clock)
    a = b.create("soprolife", "horarios", "horario-novo", {"title": "Horário de atendimento", "body": TPL["horarios"]["horario_unidade"],
                 "source": FONTE, "valid_from": start.isoformat()},
                 author.id)
    b.approve("soprolife", a["versions"][0]["id"], reviewer.id, user_effective_roles(reviewer))
    b.publish("soprolife", a["versions"][0]["id"], reviewer.id)
    s.commit()
    learn = Learning(s, clock=clock)
    p = learn.propose("soprolife", {"origin": "manual", "attest_institutional": True, "article_id": a["id"], "title": "Horário de atendimento",
                                    "body": TPL["horarios"]["horario_abaixo"]}, oper.id)
    done = learn.review("soprolife", p["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    assert s.get(SopranaArticleVersion, done["resulting_version_id"]).valid_from == start


# ================================================================== Achado 5 — correção sobre versão superada

def test_f5_proposal_is_bound_to_the_exact_published_version(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    aid = priced(s, author, reviewer, clock=clock)
    learn = Learning(s, clock=clock)
    body = {"origin": "manual", "attest_institutional": True, "title": "Valores", "body": "Os valores variam conforme o local de atendimento."}
    with pytest.raises(IntelError, match="soprana_proposal_version_not_found"):
        learn.propose("soprolife", {**body, "origin_ref": "kb:valores@9"}, oper.id)
    pending = learn.propose("soprolife", {**body, "origin_ref": "kb:valores@1"}, oper.id)
    # Publicação concorrente depois da proposta: v2 vira a base.
    b = Brain(s, clock=clock)
    d = b.new_version("soprolife", aid, {"title": "Valores dos exames", "source": FONTE, "keywords": ["valor"],
                                         "body": TPL["precos"]["valor_equipe"],
                                         "fact_slugs": ["preco-domicilio"]}, author.id)
    v2 = next(v["id"] for v in d["versions"] if v["version"] == 2)
    b.approve("soprolife", v2, reviewer.id, user_effective_roles(reviewer))
    b.publish("soprolife", v2, reviewer.id)
    s.commit()
    with pytest.raises(IntelError, match="soprana_proposal_base_superseded"):
        learn.review("soprolife", pending["id"], "approved", reviewer.id, user_effective_roles(reviewer))
    with pytest.raises(IntelError, match="soprana_proposal_base_superseded"):     # correção de v1 sobre v2
        learn.propose("soprolife", {**body, "origin_ref": "kb:valores@1"}, oper.id)
    assert learn.propose("soprolife", {**body, "origin_ref": "kb:valores@2"}, oper.id)["base_version"] == 2


# ================================================================== Achado 6 — unidades por marca

def test_f6_units_need_explicit_authorization_per_brand(db):
    author, reviewer, _, _ = team(db)
    only_sl = unit(db, tenants=("soprolife",))
    shared = unit(db, tenants=("soprolife", "eeglife"))
    book = FactBook(db)
    assert {u["id"] for u in book.units("eeglife")} == {shared.id}
    assert {u["id"] for u in book.units("soprolife")} == {only_sl.id, shared.id}
    with pytest.raises(IntelError, match="soprana_fact_unit_invalid"):
        validate_fact({"label": "Unidade", "source": FONTE, "partner_unit_id": only_sl.id}, tenant="eeglife",
                      kind="unidade", db=db)
    assert validate_fact({"label": "Unidade", "source": FONTE, "partner_unit_id": shared.id}, tenant="eeglife",
                         kind="unidade", db=db)["partner_unit_id"] == shared.id
    f = publish_fact(db, author, reviewer, "unidade", "unidade-compartilhada", {"label": "Unidade",
                     "partner_unit_id": shared.id}, tenant="eeglife")
    fact = db.get(SopranaFact, f["id"])
    assert render(fact, db, "eeglife") and render(fact, db, "soprolife") is None     # fato de outra marca
    admin = mkuser(db, "admin")
    book.authorize_unit("eeglife", shared.id, admin.id, allow=False)                 # revogar some na hora
    db.commit()
    assert render(fact, db, "eeglife") is None


def test_f6_only_admin_manages_unit_authorization(enabled, client, auth, db):
    u = unit(db, tenants=())
    assert client.get(f"{API}/units?tenant=soprolife", headers=auth("gestor")).json()["itens"] == []
    assert client.get(f"{API}/units/available?tenant=soprolife", headers=auth("gestor")).status_code == 403
    assert client.post(f"{API}/units/{u.id}/authorize?tenant=soprolife", headers=auth("gestor")).status_code == 403
    assert client.post(f"{API}/units/{u.id}/authorize?tenant=soprolife", headers=auth("admin")).status_code == 200
    assert [x["id"] for x in client.get(f"{API}/units?tenant=soprolife", headers=auth("gestor")).json()["itens"]] == [u.id]
    assert client.get(f"{API}/units?tenant=eeglife", headers=auth("admin")).json()["itens"] == []


# ================================================================== Achado 7 — metadados editoriais

@pytest.mark.parametrize("call", [
    lambda db: validate_fact({"label": "Formas aceitas", "source": FONTE, "payment_methods": ["Pix"],
                              "change_note": "a pedido da Dona Lúcia"}, tenant="soprolife", kind="pagamento", db=db),
    lambda db: validate_article({"title": "Valores", "body": "Os valores dependem do exame e do local.",
                                 "source": FONTE, "change_note": "corrigido após falar com a paciente Ana"},
                                category="precos"),
    lambda db: validate_persona({"display_name": "Soprana", "tone": "Acolhedora e objetiva.",
                                 "change_note": "ajuste pedido pelo senhor Joaquim"}),
])
def test_f7_change_notes_are_a_closed_vocabulary(db, call):
    with pytest.raises(IntelError, match="soprana_note_invalid"):
        call(db)


@pytest.mark.parametrize("call,code", [
    (lambda db: validate_fact({"label": "Dona Lúcia", "source": FONTE, "payment_methods": ["Pix"]},
                              tenant="soprolife", kind="pagamento", db=db), "soprana_fact_label_contains_personal_data"),
    (lambda db: validate_fact({"label": "Formas aceitas", "source": "perfil @fulano_sintetico", "payment_methods": ["Pix"]},
                              tenant="soprolife", kind="pagamento", db=db), "soprana_source_contains_personal_data"),
    (lambda db: validate_persona({"display_name": "Soprana", "tone": "Acolhedora e objetiva.",
                                  "greeting": "Olá, Sr. Joaquim, sou a Soprana."}), "soprana_persona_contains_personal_data"),
    (lambda db: validate_feedback({"kind": "correction", "note": "A paciente Joaquina reclamou da resposta."}),
     "soprana_feedback_contains_personal_data"),
    (lambda db: validate_article({"title": "Valores", "body": "Os valores dependem do exame e do local.",
                                  "source": "conversa com o senhor Antunes"}, category="precos"),
     "soprana_source_contains_personal_data"),
])
def test_f7_every_free_field_is_guarded(db, call, code):
    with pytest.raises(IntelError, match=code):
        call(db)


def test_f7_structured_reasons_are_stored_as_labels(db):
    out = validate_fact({"label": "Formas aceitas", "source": FONTE, "payment_methods": ["Pix"], "note": "por_exame",
                         "change_note": "atualizacao"}, tenant="soprolife", kind="pagamento", db=db)
    assert (out["note"], out["change_note"]) == ("valor por exame", "Atualização de regra ou valor")


# ================================================================== revisão médica no shell clínico

def _medico_only(db):
    ensure_roles_exist(db)
    u = User(email=f"med-{uuid.uuid4().hex[:6]}@teste.local", nome="Médico Sintético", password_hash=hash_password("x-123456"))
    u.roles.append(get_role(db, "medico"))
    db.add(u)
    db.commit()
    return u, {"Authorization": "Bearer " + issue_token(u.id, u.password_hash)}


def test_physician_only_gets_the_clinical_queue_and_nothing_else(enabled, client, auth, db):
    gestor_u = db.scalar(select(User).where(User.email == "gestor@teste.local"))
    b = Brain(db)
    faq = b.create("soprolife", "faq", "acompanhante", {"title": "Acompanhante", "body": "Você pode vir com uma "
                   "pessoa acompanhante ao atendimento.", "source": FONTE}, gestor_u.id)
    op = b.create("soprolife", "precos", "valores", {"title": "Valores", "body": TPL["precos"]["valor_equipe"], "source": FONTE}, gestor_u.id)
    db.commit()
    med, h = _medico_only(db)
    for path in ("/overview", "/articles", "/facts", "/units", "/proposals", "/metrics", "/persona"):
        assert client.get(f"{API}{path}?tenant=soprolife", headers=h).status_code == 403, path
    q = client.get(f"{API}/clinical-queue?tenant=soprolife", headers=h)
    assert q.status_code == 200
    ids = [v["id"] for v in q.json()["versions"]]
    assert faq["versions"][0]["id"] in ids and op["versions"][0]["id"] not in ids     # só o que exige médico
    assert client.get(f"{API}/clinical-queue?tenant=eeglife", headers=h).status_code == 403
    assert client.get(f"{API}/clinical-queue?tenant=soprolife", headers=auth("gestor")).status_code == 403
    v_op = op["versions"][0]["id"]
    assert client.post(f"{API}/versions/{v_op}/approve?tenant=soprolife", headers=h).status_code == 403
    v_faq = faq["versions"][0]["id"]
    assert client.post(f"{API}/versions/{v_faq}/approve?tenant=soprolife", headers=h).status_code == 200
    assert client.post(f"{API}/versions/{v_faq}/publish?tenant=soprolife", headers=h).status_code == 403
    assert client.post(f"{API}/articles?tenant=soprolife", headers=h, json={"category": "faq", "slug": "x-y-z",
                       "title": "Teste", "body": "Texto institucional sintético.", "source": FONTE}).status_code == 403
    other = b.create("soprolife", "faq", "estacionamento", {"title": "Estacionamento", "body": "Há opções de "
                     "estacionamento perto da unidade; a equipe confirma.", "source": FONTE}, gestor_u.id)
    db.commit()
    r = client.post(f"{API}/versions/{other['versions'][0]['id']}/return?tenant=soprolife", headers=h)
    assert r.status_code == 200 and r.json() == {"id": other["versions"][0]["id"], "state": "archived"}


def test_boot_gate_adds_only_the_medical_review_to_the_clinical_shell():
    gate = (PANEL / "js" / "boot-gate.js").read_text(encoding="utf-8")
    assert 'var PAPEIS_ADMINISTRATIVOS = ["admin", "gestor", "operacional", "leitura"];' in gate   # médico continua fora
    assert "clinico ? [SECAO_CLINICA] : []" in gate                     # poda do shell clínico inalterada
    assert '(group === "clinical-review" && !gate.can("medico"))' in gate
    # A revisão só é MONTADA depois que o servidor responde a fila clínica; sem resposta, nunca existe.
    assert re.search(r'await window\.SoproM15\.api\("/connect/soprana/clinical-queue[^"]*"\);\s*montarRevisaoMedica\(\);', gate)
    html = (PANEL / "index.html").read_text(encoding="utf-8")
    authorized = html[html.index('<template id="authorizedPanelTemplate">'):html.index('<template id="clinicalReviewTemplate">')]
    assert "soprana-revisao-medica" not in authorized                   # fora do painel autorizado
    mod = (PANEL / "js" / "soprana-medical-review.js").read_text(encoding="utf-8")
    calls = set(re.findall(r'"/(clinical-queue|versions|proposals|articles|facts|metrics|units|persona|overview)', mod))
    assert calls == {"clinical-queue", "versions", "proposals"}            # superfície mínima


# ================================================================== métricas: filtro de marca na consulta

def test_metrics_query_filters_by_brand(db):
    from app.audit import audit
    from app.connect.learning import metrics
    audit(db, "connect.knowledge.gap", entidade="connect", detalhes={"marca": "eeglife", "contexto": "x_intent"})
    db.commit()
    assert "x_intent" not in metrics(db, "soprolife")["gaps"] and metrics(db, "eeglife")["gaps"]["x_intent"] >= 1
    src = (Path(__file__).resolve().parents[1] / "app" / "connect" / "learning.py").read_text(encoding="utf-8")
    assert 'AuditLog.detalhes["marca"].as_string() == tenant' in src
