"""CONNECT-02-C — outbox transacional, atualização automática, não lidas, busca e Soprana.

Somente dados, identificadores e chaves SINTÉTICOS; transporte simulado.
Testes de repositório rodam em SQLite e, com `M15_TEST_POSTGRES_URL`, em
PostgreSQL 16 descartável (concorrência e trigger só no PostgreSQL).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.connect import KB_FIXTURE, build_simulation
from app.connect.contracts import ConversationState as S, UntrustedText
from app.connect.directory import FixtureDirectory
from app.connect.engine import (OUTBOX_LEASE, OUTBOX_MAX_ATTEMPTS, RECONCILE_MAX, ConnectError, backoff,
                                serialize)
from app.connect.soprana import KnowledgeBase, KnowledgeEntry, triage
from app.connect.store import InMemoryStore, SqlStore
from app.models import AuditLog, ConnectMessage, ConnectOutbox
from tests.test_connect import BASE, api_post, enabled, payload  # noqa: F401 — fixture reutilizada
from tests.test_connect_persistence import (KEY, SECRET, Clock, _parallel, backend, cipher, count, deliver,  # noqa: F401
                                            engine_for, needs_pg, person, pg, pg_engine, users)
from tests.conftest import SYNTH_PHONE_NORM

T0 = datetime(2026, 11, 27, 12, 0, tzinfo=timezone.utc)
PHONE = "+552100009401"
EMPTY = FixtureDirectory({"soprolife": {}, "eeglife": {}})


def setup_reply(ce, session, text_="Queria agendar"):
    """Conversa assumida por um atendente sintético, pronta para responder."""
    cid, = deliver(ce, EMPTY, text_=text_)["conversations"]
    uid, = users(session, 1)
    ce.assign("soprolife", cid, uid)
    return cid, uid


def reply(ce, cid, uid, key=None, text_="Resposta sintética"):
    return ce.reply("soprolife", cid, text_, uid, EMPTY, reply_key=key or uuid.uuid4())


def delivery(ce, cid):
    return ce.get("soprolife", cid).deliveries[-1]


def sim(ce):
    return ce.adapters["simulated"]


# ------------------------------------------------------------------ outbox

def test_reply_requires_idempotency_key_and_queues_then_sends_once(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock(T0))
    cid, uid = setup_reply(ce, s)
    with pytest.raises(ConnectError, match="idempotency_key_required") as exc:
        ce.reply("soprolife", cid, "Olá", uid, EMPTY)
    assert exc.value.status == 428
    key = uuid.uuid4()
    first = reply(ce, cid, uid, key)
    again = reply(ce, cid, uid, key)            # replay do cliente: mesma mensagem, nada novo
    d = delivery(ce, cid)
    assert first.id == again.id and d.state == "sent" and d.attempts == 1 and sim(ce).sent_count == 1
    assert ce.get("soprolife", cid).messages[-1].provider_ref == d.provider_ref
    actions = [a for (a,) in s.execute(select(AuditLog.acao).where(AuditLog.entidade_id == cid))]
    assert "connect.outbox.queued" in actions and "connect.outbox.sent" in actions
    assert count(s, ConnectOutbox) == 1


def test_transient_failure_backs_off_then_sends_and_exhaustion_needs_human(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults(["transient"])
    reply(ce, cid, uid)
    d = delivery(ce, cid)
    assert d.state == "retry_wait" and d.next_attempt_at == T0 + backoff(1) and d.last_error == "provider_unavailable"
    assert ce.dispatch_due(EMPTY) == {}         # ainda não venceu: nada acontece
    clock.at = T0 + backoff(1)
    assert ce.dispatch_due(EMPTY) == {"sent": 1}
    assert delivery(ce, cid).attempts == 2 and sim(ce).sent_count == 1

    sim(ce).inject_faults(["transient"] * OUTBOX_MAX_ATTEMPTS)
    reply(ce, cid, uid, text_="Segunda resposta")
    for _ in range(OUTBOX_MAX_ATTEMPTS):
        clock.at += backoff(OUTBOX_MAX_ATTEMPTS)
        ce.dispatch_due(EMPTY)
    d = delivery(ce, cid)
    assert d.state == "failed" and d.last_error == "attempts_exhausted" and d.attempts == OUTBOX_MAX_ATTEMPTS
    # Humano decide reenviar: novo ciclo, mesma chave de idempotência.
    assert ce.retry_delivery("soprolife", cid, d.id, uid, EMPTY) == "sent"
    assert sim(ce).sent_count == 2


def test_permanent_rejection_fails_without_retry(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults(["reject"])
    reply(ce, cid, uid)
    d = delivery(ce, cid)
    assert d.state == "failed" and d.last_error == "provider_rejected" and d.next_attempt_at is None
    clock.at += timedelta(hours=1)
    assert ce.dispatch_due(EMPTY) == {} and sim(ce).sent_count == 0


@pytest.mark.parametrize("fault,expected,sent", [
    ("timeout_after", "sent", 1),        # chegou: a consulta acha e NÃO reenvia
    ("timeout_before", "retry_wait", 0),  # provou ausência: reenvio seguro com backoff
])
def test_uncertain_result_is_reconciled_by_lookup_never_blind_resend(backend, fault, expected, sent):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults([fault])
    reply(ce, cid, uid)
    assert delivery(ce, cid).state == expected and sim(ce).sent_count == sent
    clock.at += backoff(OUTBOX_MAX_ATTEMPTS)
    ce.dispatch_due(EMPTY)
    assert delivery(ce, cid).state == "sent" and sim(ce).sent_count == 1
    actions = {a for (a,) in s.execute(select(AuditLog.acao).where(AuditLog.entidade_id == cid))}
    assert {"connect.outbox.uncertain", "connect.outbox.reconciled"} <= actions


def test_unknown_result_waits_for_human_and_resend_keeps_the_key(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults(["timeout_unknown"])
    reply(ce, cid, uid)
    for _ in range(RECONCILE_MAX + 2):
        clock.at += backoff(RECONCILE_MAX)
        ce.dispatch_due(EMPTY)
    d = delivery(ce, cid)
    assert d.state == "uncertain" and d.last_error == "needs_human" and d.next_attempt_at is None
    assert sim(ce).sent_count == 0                     # nunca reenviou sozinho
    assert serialize(ce.get("soprolife", cid), detail=True)["messages"][-1]["delivery"]["needs_human"]
    other, = users(s, 1)
    with pytest.raises(ConnectError, match="assign_before_reply"):
        ce.retry_delivery("soprolife", cid, d.id, other, EMPTY)
    assert ce.retry_delivery("soprolife", cid, d.id, uid, EMPTY) == "sent"
    assert delivery(ce, cid).id == d.id and sim(ce).sent_count == 1
    # Mesma chave no provedor: um segundo envio do mesmo item não duplica.
    assert sim(ce).send(__import__("dataclasses").replace(_out(ce, cid), idempotency_key=d.id)).provider_ref \
        == delivery(ce, cid).provider_ref and sim(ce).sent_count == 1


def _out(ce, cid):
    from app.connect.contracts import Channel, OutboundMessage
    return OutboundMessage("soprolife", Channel.WHATSAPP, "sim-soprolife-wa", "x", "t", "u", cid)


def test_human_cancel_and_terminal_states(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock(T0))
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults(["transient"])
    reply(ce, cid, uid)
    d = delivery(ce, cid)
    ce.cancel_delivery("soprolife", cid, d.id, uid)
    assert delivery(ce, cid).state == "cancelled" and delivery(ce, cid).last_error == "human_cancel"
    with pytest.raises(ConnectError, match="delivery_not_cancellable"):
        ce.cancel_delivery("soprolife", cid, d.id, uid)
    with pytest.raises(ConnectError, match="delivery_not_retryable"):
        ce.retry_delivery("soprolife", cid, d.id, uid, EMPTY)


def test_restart_recovers_queue_and_marks_interrupted_send_uncertain(backend):
    """Reinício: item em espera é enviado pelo processo novo; envio interrompido vira incerto, sem reenvio cego."""
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults(["transient"])
    reply(ce, cid, uid)                                   # fica em retry_wait no banco
    cid2, = deliver(ce, EMPTY, frm="+552100009402", text_="Oi")["conversations"]
    ce.assign("soprolife", cid2, uid)
    # Segundo item: reivindicado ("sending") e o processo morre antes do resultado.
    sim(ce).inject_faults(["transient"])
    reply(ce, cid2, uid)
    clock.at = T0 + backoff(1)
    d2 = delivery(ce, cid2)
    ce._run(lambda tx: ce._claim(tx, "soprolife", cid2, d2.id, EMPTY))
    assert delivery(ce, cid2).state == "sending"
    s.close()

    # "Reinício": sessão, motor e adaptador novos (o provedor simulado não lembra de nada).
    s2 = Session()
    clock.at = T0 + backoff(1) + OUTBOX_LEASE + timedelta(seconds=1)
    ce2 = engine_for(s2, clock)
    ce2.dispatch_due(EMPTY)
    assert delivery(ce2, cid).state == "sent" and sim(ce2).sent_count == 1
    d2 = delivery(ce2, cid2)
    assert d2.state == "uncertain" and d2.last_error in ("lease_expired", None)
    for _ in range(RECONCILE_MAX + 1):
        clock.at += backoff(RECONCILE_MAX)
        ce2.dispatch_due(EMPTY)
    assert delivery(ce2, cid2).state == "uncertain" and sim(ce2).sent_count == 1   # humano decide


def test_block_after_queue_wins_and_erasure_cancels(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults(["transient"])
    reply(ce, cid, uid)
    deliver(ce, EMPTY, text_="PARAR")                    # opt-out chega antes do retry
    d = delivery(ce, cid)
    assert d.state == "cancelled" and d.last_error == "opt_out_requested"
    clock.at += timedelta(hours=1)
    assert ce.dispatch_due(EMPTY) == {} and sim(ce).sent_count == 0

    cid2, = deliver(ce, EMPTY, frm="+552100009403", text_="Oi")["conversations"]
    ce.assign("soprolife", cid2, uid)
    sim(ce).inject_faults(["transient"])
    reply(ce, cid2, uid)
    ce.erase_contact("soprolife", cid2, uid)
    assert delivery(ce, cid2).state == "cancelled" and delivery(ce, cid2).last_error == "erased"


def test_window_closed_at_dispatch_time_cancels(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    sim(ce).inject_faults(["transient"])
    reply(ce, cid, uid)
    clock.at = T0 + timedelta(hours=25)
    ce.dispatch_due(EMPTY)
    d = delivery(ce, cid)
    assert d.state == "cancelled" and d.last_error == "service_window_closed_template_required"
    assert sim(ce).sent_count == 0


@needs_pg
def test_pg_concurrent_dispatchers_send_each_item_once(pg):
    _, Session = pg
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    uid, = users(s, 1)
    cids = []
    for i in range(8):
        cid, = deliver(ce, EMPTY, frm=f"+55210000950{i}", text_="Oi")["conversations"]
        ce.assign("soprolife", cid, uid)
        cids.append(cid)
    sim(ce).inject_faults(["transient"] * 8)
    for cid in cids:
        reply(ce, cid, uid)
    clock.at = T0 + backoff(1)

    def worker():
        ss = Session()
        try:
            return ce.with_store(SqlStore(ss, cipher())).dispatch_due(EMPTY)
        finally:
            ss.close()
    _parallel([worker] * 4)
    assert sim(ce).sent_count == 8
    states = [st for (st,) in s.execute(select(ConnectOutbox.state))]
    assert states.count("sent") == 8


@needs_pg
def test_pg_trigger_refuses_reopening_terminal_delivery(pg):
    _, Session = pg
    s = Session()
    ce = engine_for(s, Clock(T0))
    cid, uid = setup_reply(ce, s)
    reply(ce, cid, uid)
    s.rollback()
    with pytest.raises(DBAPIError, match="terminal"):
        s.execute(text("UPDATE connect_outbox SET state = 'queued'"))
        s.flush()
    s.rollback()


# ------------------------------------------------------------------ carimbo, não lidas, busca

def test_stamp_changes_with_aggregate_not_with_reading(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    cid, uid = setup_reply(ce, s)
    v1 = ce.stamp("soprolife", cid)
    ce.open("soprolife", cid, uid)
    assert ce.stamp("soprolife", cid) == v1                 # ler não muda o carimbo
    reply(ce, cid, uid)
    v2 = ce.stamp("soprolife", cid)
    assert v2 > v1
    deliver(ce, EMPTY, text_="Mais uma")
    assert ce.stamp("soprolife", cid) > v2
    with pytest.raises(ConnectError, match="conversation_not_found"):
        ce.stamp("eeglife", cid)


def test_unread_is_per_attendant_and_filterable(backend):
    _, _, Session = backend
    s = Session()
    clock = Clock(T0)
    ce = engine_for(s, clock)
    a, b = users(s, 2)
    cid, = deliver(ce, EMPTY, text_="Oi")["conversations"]
    deliver(ce, EMPTY, text_="Tem alguém?")
    deliver(ce, EMPTY, frm="+552100009404", text_="Olá")
    page = ce.inbox_page("soprolife", user_id=a)
    assert page["extras"][cid]["unread"] == 2 and page["counts"]["unread"] == 2
    clock.at += timedelta(seconds=5)
    ce.open("soprolife", cid, a)
    assert ce.inbox_page("soprolife", user_id=a)["extras"][cid]["unread"] == 0
    assert ce.inbox_page("soprolife", user_id=b)["extras"][cid]["unread"] == 2
    only = ce.inbox_page("soprolife", user_id=a, unread="1")["rows"]
    assert [c.id for c in only] != [cid] and len(only) == 1
    clock.at += timedelta(seconds=5)
    deliver(ce, EMPTY, text_="Nova", stamp=clock.at - timedelta(seconds=1))
    assert ce.inbox_page("soprolife", user_id=a)["extras"][cid]["unread"] == 1


def test_state_groups_match_clickable_indicators(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock(T0))
    uid, = users(s, 1)
    c1, = deliver(ce, EMPTY, text_="Oi")["conversations"]
    c2, = deliver(ce, EMPTY, frm="+552100009405", text_="PARAR")["conversations"]
    c3, = deliver(ce, EMPTY, frm="+552100009406", text_="Oi")["conversations"]
    ce.assign("soprolife", c3, uid)
    ids = lambda **f: {c.id for c in ce.inbox_page("soprolife", user_id=uid, **f)["rows"]}  # noqa: E731
    assert ids(state="open") == {c1, c3} and ids(state="waiting") == {c1}
    assert ids(state="blocked") == {c2} and ids(state="human_active", assigned="me") == {c3}
    with pytest.raises(ConnectError, match="connect_filter_invalid"):
        ce.inbox_page("soprolife", state="everything")


class NamedDirectory(FixtureDirectory):
    """Diretório fictício com nomes sintéticos (a busca real usa `nome_normalizado`)."""

    def __init__(self, contacts, names):
        super().__init__(contacts)
        self.names = names

    def search(self, tenant, term, limit=50):
        return [i for i, n in self.names.items() if self.exists(tenant, i) and term.lower() in n.lower()][:limit]


def test_search_by_phone_tail_and_only_confirmed_people(backend):
    _, _, Session = backend
    s = Session()
    ce = engine_for(s, Clock(T0))
    uid, = users(s, 1)
    pid = person(s)
    DIRECTORY = NamedDirectory({"soprolife": {PHONE.lstrip("+"): [pid]}, "eeglife": {}},
                               {pid: "Maria Sintética", "fora-da-marca": "Joana Sintética"})
    cid, = deliver(ce, DIRECTORY, frm=PHONE, text_="Oi")["conversations"]
    other, = deliver(ce, DIRECTORY, frm="+552100009407", text_="Oi")["conversations"]
    find = lambda q: [c.id for c in ce.inbox_page("soprolife", user_id=uid, query=q,  # noqa: E731
                                                  directory=DIRECTORY)["rows"]]
    assert find("9401") == [cid] and find("01") == [cid]
    assert find("maria") == []                       # sugestão por telefone NÃO entra na busca por nome
    ce.assign("soprolife", cid, uid)
    ce.confirm_identity("soprolife", cid, pid, uid, DIRECTORY)
    assert find("MARIA") == [cid] and other not in find("maria")
    assert find("joana") == []                       # cadastro fora da marca/elegibilidade
    with pytest.raises(ConnectError, match="connect_search_invalid"):
        find("x" * 61)
    audit_text = " ".join(str(d) for (d,) in s.execute(select(AuditLog.detalhes)))
    assert "maria" not in audit_text.lower()


# ------------------------------------------------------------------ Soprana

KB = KnowledgeBase.from_file(KB_FIXTURE)


@pytest.mark.parametrize("message,intent", [
    ("Onde fica a unidade de vocês?", "unidades"),
    ("Vocês atendem em casa?", "unidades"),
    ("Qual o horário de funcionamento?", "horarios"),
    ("Vocês abrem sábado?", "horarios"),
    ("Quanto custa a espirometria?", "precos"),
    ("Aceitam convênio?", "precos"),
    ("Quero agendar uma espirometria", "agendamento"),
    ("Tem horário amanhã de manhã?", "agendamento"),
    ("Vocês fazem teleconsulta?", "telemedicina"),
    ("Dá para fazer consulta por vídeo?", "telemedicina"),
    ("Quanto custa a teleconsulta?", "precos"),
])
def test_soprana_distinguishes_topics(message, intent):
    t = triage(UntrustedText(message), "soprolife", KB)
    assert t.intent == intent and t.priority == "normal" and t.handoff is None
    assert t.draft_ref.startswith("sl-") and KB.intent_of(t.draft_ref) == intent


@pytest.mark.parametrize("message", [
    "Estou com falta de ar, quanto custa a consulta?",
    "Onde fica a unidade? Meu pai está com dor no peito",
    "Quero agendar, é urgente, ele desmaiou",
])
def test_urgency_always_wins_over_topics(message):
    t = triage(UntrustedText(message), "soprolife", KB)
    assert t.intent == "urgency" and t.priority == "urgent" and t.draft_ref == "sl-urgencia@1"
    eeg = triage(UntrustedText(message), "eeglife", KB)
    assert eeg.priority == "urgent" and eeg.draft_ref == "eeg-urgencia@1"


def test_soprana_never_states_unapproved_facts():
    for entry in KB.summary():
        if entry["status"] == "approved":
            e = KB.approved(entry["tenant"], entry["intent"])
            assert "R$" not in e.text and not any(ch.isdigit() for ch in e.text.replace("192", ""))
    # Rascunho com tabela não aprovado nunca é usado; o aprovado encaminha ao atendente.
    assert KB.approved("soprolife", "precos").id == "sl-precos"
    with pytest.raises(ValueError, match="unapproved_fact"):
        KnowledgeBase([KnowledgeEntry("x", 1, "approved", "soprolife", "precos", "A espirometria custa R$ 150,00.",
                                      "fixture", "2026-11-27")])
    with pytest.raises(ValueError, match="unapproved_fact"):
        KnowledgeBase([KnowledgeEntry("x", 1, "approved", "soprolife", "unidades", "Rua Exemplo, 100",
                                      "fixture", "2026-11-27")])
    # Sem texto aprovado para o tópico na marca: sem rascunho (humano escreve).
    t = triage(UntrustedText("Quanto custa?"), "eeglife", KB)
    assert t.intent == "precos" and t.draft_text is None


def test_memory_store_matches_sql_semantics():
    """O repositório em memória (demonstração) segue as mesmas regras de outbox e carimbo."""
    clock = Clock(T0)
    ce = build_simulation(SECRET, KEY, clock=clock, store=InMemoryStore())
    cid, = deliver(ce, EMPTY, text_="Oi")["conversations"]
    ce.assign("soprolife", cid, "u1")
    v = ce.stamp("soprolife", cid)
    sim(ce).inject_faults(["timeout_after"])
    ce.reply("soprolife", cid, "Olá", "u1", EMPTY, reply_key=uuid.uuid4())
    assert delivery(ce, cid).state == "sent" and sim(ce).sent_count == 1 and ce.stamp("soprolife", cid) > v


# ------------------------------------------------------------------ API

def test_api_outbox_stamp_search_and_rbac(enabled, client, auth, person, db):
    now = int(datetime.now(timezone.utc).timestamp()) - 60
    p = {"object": "connect.sim.v1", "account_id": "sim-soprolife-wa",
         "events": [{"id": "obx-1", "from": "+" + SYNTH_PHONE_NORM, "type": "text",
                     "text": "Quanto custa a espirometria?", "timestamp": now}]}
    cid, = api_post(client, auth, "sim-soprolife-wa", p).json()["conversations"]
    op = auth("operacional")
    path = f"{BASE}/conversations/{cid}"
    stamp = client.get(path + "/stamp", headers=op).json()["stamp"]
    detail = client.get(path, headers=op).json()
    assert detail["drafts"][0]["intent"] == "precos"
    assert client.get(path + "/stamp", headers=op).json()["stamp"] == stamp
    assert client.post(path + "/assign", headers=op).status_code == 200
    r = client.post(path + "/reply", headers=op, json={"text": "Olá"})
    assert r.status_code == 428 and "idempotency_key_required" in r.text
    # Falha simulada só por admin.
    assert client.post(BASE + "/sim/faults", headers=op, json={"faults": ["timeout_unknown"]}).status_code == 403
    assert client.post(BASE + "/sim/faults", headers=auth("admin"),
                       json={"faults": ["timeout_unknown"]}).status_code == 200
    assert client.post(BASE + "/sim/faults", headers=auth("admin"), json={"faults": ["boom"]}).status_code == 422
    r = client.post(path + "/reply", headers={**op, "Idempotency-Key": str(uuid.uuid4())}, json={"text": "Olá"})
    assert r.status_code == 200 and r.json()["delivery"] == "uncertain"
    msg = [m for m in client.get(path, headers=op).json()["messages"] if m["direction"] == "out"][-1]
    did = msg["delivery"]["id"]
    assert client.get(path + "/stamp", headers=op).json()["stamp"] > stamp
    assert client.post(f"{path}/deliveries/{did}/retry", headers=auth("gestor")).status_code == 409
    r = client.post(f"{path}/deliveries/{did}/retry", headers=op)
    assert r.status_code == 200 and r.json()["delivery"] == "sent"
    assert client.post(f"{path}/deliveries/{did}/cancel", headers=op).status_code == 409
    # Busca por corpo (nada na URL); por nome só com identidade confirmada.
    search = lambda q: client.post(BASE + "/inbox/search", headers=op, json={"q": q}).json()["itens"]  # noqa: E731
    assert [i["id"] for i in search("9001")] == [cid] and search("Pessoa Teste") == []
    assert client.post(path + "/identity", headers=op, json={"person_id": person["id"]}).status_code == 200
    hit, = search("pessoa teste")
    assert hit["person"]["nome"] == "Pessoa Teste 001" and "unread" in hit and hit["stamp"] >= 1
    assert client.post(BASE + "/inbox/search", headers=op, json={"q": "x" * 61}).status_code == 422
    assert client.get(BASE + "/inbox", headers=op, params={"state": "waiting"}).status_code == 200
    assert client.get(f"{path}/stamp", headers=op, params={"tenant": "eeglife"}).status_code == 403
    assert client.get(f"{path}/stamp", headers=auth("admin"), params={"tenant": "eeglife"}).status_code == 404
    trail = " ".join(str(d) for (d,) in db.execute(select(AuditLog.detalhes)))
    assert "Pessoa Teste" not in trail and "espirometria" not in trail
    assert db.scalar(select(ConnectMessage.provider_ref).where(ConnectMessage.direction == "out"))
