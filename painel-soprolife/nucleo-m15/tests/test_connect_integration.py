"""CONNECT-INTEGRATION-01 — Soprana Intelligence (05-B) × laboratório de histórico (03-H/H2).

Só dados sintéticos. Cobre o que a integração acrescentou ou precisa garantir:
- revalidação de artigo e fatos NO ATO do envio de um rascunho da base;
- proposta de aprendizado sem dado pessoal e sem trecho copiado da conversa;
- retenção das propostas recusadas;
- laboratório de histórico isolado da base (nenhum caminho do histórico vira conhecimento);
- transporte real e histórico seguem desligados.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import re
import uuid

import pytest
from sqlalchemy import func, select

from app.connect.engine import ConnectError
from app.connect.facts import FactBook
from app.connect.intelligence import IntelError
from app.connect.learning import Learning, PublishedKnowledge, guard_conversation, guard_personal
from app.models import AuditLog, SopranaProposal
from app.security import user_effective_roles
from tests import test_connect_persistence as tp
from tests.test_connect_persistence import Clock, backend, pg, pg_engine  # noqa: F401
from tests.test_connect import enabled  # noqa: F401
from tests.test_soprana_learning import EMPTY, FONTE, T0, ce_published, priced, publish_article, publish_fact, team, unit

APP = Path(__file__).resolve().parents[1] / "app"


def _ask(ce, s, oper, frm, text="Quanto custa a espirometria em casa?"):
    cid, = tp.deliver(ce, EMPTY, frm=frm, text_=text)["conversations"]
    ce.assign("soprolife", cid, oper.id)
    return cid, ce.get("soprolife", cid).drafts[-1]


def _blocked(s, cid):
    return [(d or {}).get("contexto") for a, d in s.execute(select(AuditLog.acao, AuditLog.detalhes)
                                                             .where(AuditLog.entidade_id == cid))
            if a == "connect.reply.blocked"]


# ------------------------------------------------------------------ revalidação antes do envio

def test_kb_draft_is_revalidated_at_send_time(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    ce = ce_published(s, clock)

    # 1. Nada mudou: o rascunho sai como foi aprovado.
    cid, draft = _ask(ce, s, oper, "+552100009901")
    assert draft.source == "kb:valores@1" and "R$ 220,00" in draft.text
    msg = ce.reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())
    assert msg.text == draft.text

    # 2. Preço mudou depois da sugestão: recusa, nada entra na fila, trilha sem conteúdo.
    cid, draft = _ask(ce, s, oper, "+552100009902")
    publish_fact(s, author, reviewer, "preco", "preco-domicilio", {"label": "Espirometria em domicílio",
                 "service_ref": "espirometria:residencial", "amount": "240.00"}, clock=clock)
    with pytest.raises(ConnectError) as err:
        ce.reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())
    assert (err.value.code, err.value.status) == ("draft_knowledge_stale", 409)
    c = ce.get("soprolife", cid)
    assert c.deliveries == [] and all(m.direction == "in" for m in c.messages)
    assert c.drafts[-1].status.value == "pending_approval"                      # continua para decisão humana
    assert _blocked(s, cid) == ["draft_knowledge_stale"]
    # Correção com o MESMO texto é aprovação: também é conferida.
    with pytest.raises(ConnectError, match="draft_knowledge_stale"):
        ce.reply("soprolife", cid, draft.text, oper.id, EMPTY, reply_key=uuid.uuid4(), corrects_draft_id=draft.id)
    # O atendente segue livre para escrever o próprio texto.
    ce.reply("soprolife", cid, "Vou confirmar o valor atualizado e já retorno.", oper.id, EMPTY,
             reply_key=uuid.uuid4())
    # Nova sugestão já traz o valor novo, e esta sai.
    cid, draft = _ask(ce, s, oper, "+552100009903")
    assert "R$ 240,00" in draft.text
    ce.reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())

    # 3. Base desligada depois da sugestão: não há como conferir ⇒ recusa.
    cid, draft = _ask(ce, s, oper, "+552100009904")
    with pytest.raises(ConnectError, match="draft_knowledge_unverifiable"):
        tp.engine_for(s, clock).reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id,
                                      reply_key=uuid.uuid4())

    # 4. Artigo ganhou versão nova publicada: a versão do rascunho não vale mais.
    from app.connect.intelligence import Brain
    brain = Brain(s, clock=clock)
    art = next(d for d in brain.published_docs("soprolife") if d.slug == "valores")
    v2 = brain.new_version("soprolife", art.article_id, {"title": "Valores dos exames", "source": FONTE,
                           "body": "Os valores dependem do exame e do local. Confira abaixo; a equipe confirma.",
                           "keywords": ["valor", "preço", "quanto custa"], "fact_slugs": ["preco-domicilio"]},
                           author.id)
    vid = next(v["id"] for v in v2["versions"] if v["version"] == 2)
    brain.approve("soprolife", vid, reviewer.id, user_effective_roles(reviewer))
    brain.publish("soprolife", vid, reviewer.id)
    s.commit()
    with pytest.raises(ConnectError, match="draft_knowledge_stale"):
        ce.reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())


def test_inactive_unit_or_expired_fact_blocks_the_send(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    u = unit(s)
    publish_fact(s, author, reviewer, "unidade", "unidade-centro", {"label": "Unidade", "partner_unit_id": u.id},
                 clock=clock)
    publish_article(s, author, reviewer, "unidades", "onde-fica", "Onde atendemos",
                    "Atendemos na unidade abaixo e também em domicílio, conforme agendamento com a equipe.",
                    ["endereço", "onde fica", "unidade"], facts=["unidade-centro"], clock=clock)
    ce = ce_published(s, clock)
    cid, draft = _ask(ce, s, oper, "+552100009911", text="Onde fica a unidade de vocês?")
    assert draft.source == "kb:onde-fica@1" and "Rua Sintética, 10" in draft.text
    u.ativo = False                                         # cadastro existente, lido ao vivo
    s.commit()
    with pytest.raises(ConnectError, match="draft_knowledge_stale"):
        ce.reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())
    u.ativo = True
    s.commit()
    # Fato vence entre a sugestão e o envio (relógio avança além da validade).
    book = FactBook(s, clock)
    f = book.create("soprolife", "unidade", "unidade-centro", {"label": "Unidade", "partner_unit_id": u.id,
                    "source": FONTE, "valid_until": T0.date().isoformat()}, author.id)
    book.transition("soprolife", f["id"], "approve", reviewer.id)
    book.transition("soprolife", f["id"], "publish", reviewer.id)
    s.commit()
    cid, draft = _ask(ce, s, oper, "+552100009912", text="Onde fica a unidade de vocês?")
    assert "Rua Sintética, 10" in draft.text
    clock.at = T0 + timedelta(hours=11, minutes=30)     # passou da meia-noite: validade acabou, janela de 24 h não
    with pytest.raises(ConnectError, match="draft_knowledge_stale"):
        ce.reply("soprolife", cid, None, oper.id, EMPTY, draft_id=draft.id, reply_key=uuid.uuid4())


def test_revalidate_contract_has_no_content_and_rejects_bad_refs(db):
    pk = PublishedKnowledge(db)
    assert pk.revalidate("soprolife", "valores@1", "x") == "draft_knowledge_ref_invalid"
    assert pk.revalidate("soprolife", "kb:inexistente@1", "x") == "draft_knowledge_stale"
    assert pk.revalidate("eeglife", "kb:valores@1", "x") == "draft_knowledge_stale"   # outra marca


# ------------------------------------------------------------------ proposta sem dado pessoal

@pytest.mark.parametrize("text", [
    "A senhora Marta pediu remarcação para outro dia da semana.",
    "Dona Lúcia já fez o exame conosco e pediu o resultado.",
    "Informar ao paciente Joaquim que o laudo sai pelo médico responsável.",
    "Pedir CPF e carteirinha do convênio antes de confirmar o atendimento.",
    "Data de nascimento confere com o cadastro; seguir com o agendamento.",
    "Responder pelo perfil @fulano_sintetico com a orientação padrão.",
])
def test_personal_markers_are_refused(text):
    with pytest.raises(IntelError, match="contains_personal_data"):
        guard_personal(text, "soprana_body")


@pytest.mark.parametrize("text", [
    "O valor depende do exame e do local; a equipe confirma antes do agendamento.",
    "O resultado é liberado pelo médico responsável e avisamos quando estiver pronto.",
    "Seu exame pode ser feito em domicílio, conforme disponibilidade da equipe.",
    "A Soprana encaminha para a equipe humana quando o assunto é clínico.",
])
def test_institutional_text_passes(text):
    guard_personal(text, "soprana_body")
    guard_conversation(text, ["Quanto custa a espirometria em casa? Sou a Marta da Tijuca."], "soprana_body")


def test_proposal_cannot_copy_the_conversation():
    received = ["Oi, aqui é da parte da Rosângela, minha tia fez exame ontem e quer saber do laudo dela hoje"]
    with pytest.raises(IntelError, match="copies_conversation"):
        guard_conversation("Quando a tia fez exame ontem e quer saber do laudo, explicar o prazo de liberação.",
                           received, "soprana_body")
    with pytest.raises(IntelError, match="contains_personal_data"):          # nome só visto na conversa
        guard_conversation("Para Rosângela, explicar que o laudo é liberado pelo médico.", received, "soprana_body")
    guard_conversation("O laudo é liberado pelo médico responsável; avisamos quando estiver pronto.", received,
                       "soprana_body")


def test_correction_proposal_requires_the_conversation_check(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    learn = Learning(s, clock=clock)
    base = {"origin": "draft_correction", "origin_ref": "kb:valores@1", "title": "Valores",
            "body": "O valor depende do exame e do local; a equipe confirma antes do agendamento."}
    with pytest.raises(IntelError, match="soprana_proposal_conversation_required"):
        learn.propose("soprolife", base, oper.id)
    with pytest.raises(IntelError, match="soprana_note_invalid"):       # 05-C: motivo é vocabulário fechado
        learn.propose("soprolife", {**base, "note": "Pedido da senhora Marta"}, oper.id, received=[])
    ok = learn.propose("soprolife", base, oper.id, received=["Quanto custa a espirometria em casa?"])
    row = s.get(SopranaProposal, ok["id"])
    assert row.origin_ref == "kb:valores@1" and not hasattr(row, "conversation_id")   # conversa não é gravada


def test_api_proposal_checks_conversation_of_the_same_brand(enabled, client, auth, db, monkeypatch):
    from app.config import get_settings
    from app.models import User
    from tests.test_connect import api_post, payload
    gestor_u = db.scalar(select(User).where(User.email == "gestor@teste.local"))
    admin_u = db.scalar(select(User).where(User.email == "admin@teste.local"))
    priced(db, gestor_u, admin_u)
    monkeypatch.setattr(get_settings(), "connect_soprana_kb_source", "published")
    api = "/api/v1/connect"
    r = api_post(client, auth, "sim-soprolife-wa", payload(
        "sim-soprolife-wa", "+552100009921", ext="int-api-1",
        text="Quanto custa a espirometria em casa para minha mãe Lindalva de setenta anos?"))
    cid = r.json()["conversations"][0]
    oper = auth("operacional")
    body = {"origin": "draft_correction", "origin_ref": "kb:valores@1", "title": "Valores dos exames",
            "conversation_id": cid}
    copied = client.post(f"{api}/soprana/proposals?tenant=soprolife", headers=oper, json={
        **body, "body": "Informar valor para minha mãe Lindalva de setenta anos com a equipe."})
    assert copied.status_code == 422 and "soprana_body" in copied.text
    missing = client.post(f"{api}/soprana/proposals?tenant=soprolife", headers=oper, json={
        **body, "conversation_id": None, "body": "O valor depende do exame e do local; a equipe confirma."})
    assert missing.status_code == 422 and "conversation_required" in missing.text
    other = client.post(f"{api}/soprana/proposals?tenant=eeglife", headers=auth("admin"), json={
        **body, "body": "O valor depende do exame e do local; a equipe confirma."})
    assert other.status_code == 404                                     # conversa de outra marca == inexistente
    ok = client.post(f"{api}/soprana/proposals?tenant=soprolife", headers=oper, json={
        **body, "body": "O valor depende do exame e do local; a equipe confirma antes do agendamento."})
    assert ok.status_code == 200 and "Lindalva" not in ok.text


# ------------------------------------------------------------------ retenção

def test_rejected_proposals_leave_after_metadata_retention(backend):
    from app.connect.maintenance import purge_expired
    from app.connect.store import SqlStore
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    learn = Learning(s, clock=clock)
    texts = ("Texto alternativo sem números para os valores do exame.",
             "Outra redação institucional para os valores do exame.")
    rej, keep = (learn.propose("soprolife", {"origin": "manual", "origin_ref": "kb:valores@1", "title": "Valores",
                                             "body": t}, oper.id) for t in texts)
    learn.review("soprolife", rej["id"], "rejected", reviewer.id, {"gestor"})
    s.commit()
    # 05-C — a recusa já apaga o conteúdo; a linha (metadado) sai depois do prazo.
    row = s.get(SopranaProposal, rej["id"])
    assert (row.title, row.body, row.note) == (None, None, None) and row.redacted_at is not None
    store = SqlStore(s, tp.cipher(), metadata_retention=timedelta(days=30))
    s.expire_all()
    assert purge_expired(store, T0 + timedelta(days=13))["proposals_purged"] == 0
    left = {p.id for p in s.scalars(select(SopranaProposal))}
    assert rej["id"] in left and keep["id"] in left                     # pendente espera humano (até o TTL)


# ------------------------------------------------------------------ histórico × base (isolamento)

def test_history_lab_never_reaches_knowledge_or_migrations():
    """O laboratório (Codex, 03-H/H2) é offline: nenhuma rota, motor ou base o importa,
    e suas tabelas não existem no Alembic (só em banco descartável criado pelo ensaio)."""
    users = []
    for path in APP.rglob("*.py"):
        if path.name == "history_lab.py":
            continue
        text = path.read_text(encoding="utf-8")
        if re.search(r"history_lab|connect_lab_", text):
            users.append(str(path.relative_to(APP)))
    assert users == []
    versions = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    assert not any("connect_lab" in p.read_text(encoding="utf-8") for p in versions.glob("*.py"))
    for name in ("learning.py", "intelligence.py", "facts.py", "engine.py", "soprana.py"):
        src = (APP / "connect" / name).read_text(encoding="utf-8")
        assert 'kind="history"' not in src and "'history'" not in src      # ninguém abre a cifra do histórico


def test_history_lab_and_real_transport_stay_off(monkeypatch):
    from app.config import get_settings
    from app.connect import history_lab
    from app.connect.activation import AUTHORIZED_UP_TO, ActivationRefused
    from app.connect.graph_http import HttpGraphTransport
    assert AUTHORIZED_UP_TO == "simulated"
    with pytest.raises(ActivationRefused):
        HttpGraphTransport()                                 # rede real exige etapa autorizada
    s = get_settings()
    assert s.connect_soprana_kb_source == "fixture"          # base publicada só com flag
    monkeypatch.setattr(s, "env", "prod")
    with pytest.raises(ActivationRefused, match="history_refused_in_prod"):
        history_lab.setup(object())


def test_history_and_knowledge_use_separate_cipher_domains():
    from app.connect.crypto import ContentCipher, ContentUnavailable
    c = ContentCipher({"v1": b"k" * 32}, "v1")
    sealed = c.seal("sintético", tenant="soprolife", kind="history", object_id="ref-1")
    with pytest.raises(ContentUnavailable):
        c.open(sealed, tenant="soprolife", kind="message", object_id="ref-1")
    with pytest.raises(ContentUnavailable):
        c.open(sealed, tenant="eeglife", kind="history", object_id="ref-1")
    assert c.open(sealed, tenant="soprolife", kind="history", object_id="ref-1") == "sintético"


def test_trail_has_no_proposal_or_conversation_text(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    ce = ce_published(s, clock)
    cid, draft = _ask(ce, s, oper, "+552100009931", text="Quanto custa a espirometria em casa? SINT_MARCA_XYZ")
    fixed = "O valor depende do exame e do local; a equipe confirma antes do agendamento."
    ce.reply("soprolife", cid, fixed, oper.id, EMPTY, reply_key=uuid.uuid4(), corrects_draft_id=draft.id)
    Learning(s, clock=clock).propose("soprolife", {"origin": "draft_correction", "origin_ref": "kb:valores@1",
                                                   "title": "Valores", "body": fixed}, oper.id,
                                     received=["Quanto custa a espirometria em casa? SINT_MARCA_XYZ"])
    s.commit()
    dump = " ".join(str(d) for d in s.scalars(select(AuditLog.detalhes)))
    assert "SINT_MARCA_XYZ" not in dump and "equipe confirma" not in dump
    assert s.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.acao == "soprana.proposal.created")) >= 1
