"""CONNECT-SECURITY-01 — achados de envio, agenda e LLM da CONNECT-INTEGRATION-03-AUD.

PostgreSQL de teste para concorrência real (threads e sessões independentes); dados
sintéticos; provedor LLM só `mock`; transporte só simulado. Um defeito por caso, sempre
com o caminho NEGATIVO (o que não pode acontecer).

1. Envio: consentimento, opt-out, eliminação, não-contatar e persona protegidos até o início
   efetivo do transporte; mudanças durante o transporte ESPERAM; travas com duração limitada.
2. Agenda: ordem única de travas (pessoa → lead → exames → sequência), sem impasse.
3. LLM: contexto só com identificadores controlados; orçamento com teto verificável.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import inspect
import re
import threading
import time
import uuid

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.connect import engine as engine_mod
from app.connect.directory import CoreDirectory
from app.connect.engine import ConnectEngine
from app.connect.intelligence import Brain, OPERATIONAL_TEMPLATES
from app.connect.learning import PublishedKnowledge
from app.connect.llm import CONTROLLED_TERMS, Budget, GroundedComposer, MockLLMProvider, LLMResult
from app.models import Consent, Person, PersonContact, SopranaLLMUsage
from app.services import agenda_guard
from tests import test_connect_persistence as tp
from tests.test_connect_persistence import Clock, backend, pg, pg_engine  # noqa: F401
from tests.test_soprana_learning import EMPTY, T0, priced, publish_article, publish_fact, team, unit
from tests.test_soprana_llm import _queued, assisted
from tests.test_connect_commercial_lab import lab  # noqa: F401
from tests.test_connect import enabled  # noqa: F401

PHONE = "+552100009311"


# ================================================================== 1. Envio

def contact(s, clock):
    """Conversa confirmada a uma pessoa REAL do banco (política lida do cadastro), com uma resposta
    humana na fila (falha transitória na 1ª tentativa)."""
    ce = tp.engine_for(s, clock)
    p = Person(public_code="C" + uuid.uuid4().hex[:10].upper(), nome_completo="Pessoa Sintética Envio",
               nome_normalizado="pessoa sintetica envio")
    s.add(p)
    s.flush()
    s.add(PersonContact(person_id=p.id, tipo="whatsapp", valor=PHONE, valor_normalizado=PHONE.lstrip("+"),
                        principal=True))
    s.add(Consent(person_id=p.id, canal="whatsapp", status="concedido", origem="teste"))
    s.commit()
    uid, = tp.users(s, 1)
    directory = CoreDirectory(s)
    cid, = tp.deliver(ce, directory, frm=PHONE)["conversations"]
    ce.confirm_identity("soprolife", cid, p.id, uid, directory)
    ce.assign("soprolife", cid, uid)
    ce.adapters["simulated"].inject_faults(["transient"])
    msg = ce.reply("soprolife", cid, "Mensagem sintética de teste", uid, directory, reply_key=uuid.uuid4())
    assert ce.delivery("soprolife", cid, msg.id).state == "retry_wait"
    clock.at = clock.at + timedelta(minutes=10)
    return ce, directory, cid, msg, p.id


def revoke_consent(engine, pid):
    with Session(engine) as o:
        agenda_guard.lock_person(o, pid)                  # o mesmo que POST /pessoas/{id}/consentimentos
        o.add(Consent(person_id=pid, canal="whatsapp", status="revogado", origem="teste"))
        o.commit()


def do_not_contact(engine, pid):
    with Session(engine) as o:
        o.execute(update(Person).where(Person.id == pid).values(nao_contatar=True))
        o.commit()


def erase(engine, clock, cid):
    with Session(engine) as o:
        tp.engine_for(o, clock).erase_contact("soprolife", cid, None)


def opt_out(engine, clock, cid):
    with Session(engine) as o:
        tp.deliver(tp.engine_for(o, clock), CoreDirectory(o), frm=PHONE, text_="PARAR")


CHANGES = {
    "consent_revoked": lambda engine, clock, cid, pid: revoke_consent(engine, pid),
    "do_not_contact": lambda engine, clock, cid, pid: do_not_contact(engine, pid),
    "delivery_superseded": lambda engine, clock, cid, pid: erase(engine, clock, cid),
    "conversation_blocked": lambda engine, clock, cid, pid: opt_out(engine, clock, cid),
}


@pytest.mark.parametrize("expected", sorted(CHANGES))
def test_change_between_authorization_and_transport_cancels_the_send(pg, monkeypatch, expected):
    engine, Sessions = pg
    s = Sessions()
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(s, clock)
    original = ConnectEngine._transport_gate

    def change_then_gate(self, *args):
        CHANGES[expected](engine, clock, cid, pid)       # chega DEPOIS do claim, ANTES do transporte
        return original(self, *args)
    monkeypatch.setattr(ConnectEngine, "_transport_gate", change_then_gate)
    before = ce.adapters["simulated"].sent_count
    ce.dispatch_due(directory)
    d = ce.delivery("soprolife", cid, msg.id)
    allowed = {"delivery_superseded": ("delivery_superseded", "content_unavailable", "erased"),
               "conversation_blocked": ("conversation_blocked", "sender_suppressed")}.get(expected, (expected,))
    assert d.state == "cancelled" and d.last_error in allowed, d.last_error
    assert ce.adapters["simulated"].sent_count == before                  # nada saiu


@pytest.mark.parametrize("change", ["consent_revoked", "do_not_contact", "delivery_superseded",
                                    "conversation_blocked"])
def test_change_during_transport_waits_and_holds_for_the_next_send(pg, change):
    """Limite documentado: o que já está no transporte sai; a mudança ESPERA e vale para o próximo."""
    engine, Sessions = pg
    s = Sessions()
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(s, clock)
    adapter = ce.adapters["simulated"]
    real_send, sending, times = adapter.send, threading.Event(), {}

    def slow_send(out):
        sending.set()
        time.sleep(0.8)
        res = real_send(out)
        times["sent"] = time.monotonic()
        return res
    adapter.send = slow_send

    def apply():
        sending.wait(5)
        CHANGES[change](engine, clock, cid, pid)
        times["changed"] = time.monotonic()

    with ThreadPoolExecutor(1) as pool:
        later = pool.submit(apply)
        ce.dispatch_due(directory)
        later.result()
    assert ce.delivery("soprolife", cid, msg.id).state == "sent"
    assert times["changed"] >= times["sent"]                              # a mudança esperou o transporte
    if change != "delivery_superseded":                                    # após eliminar não há conversa útil
        with pytest.raises(engine_mod.ConnectError):
            ce.reply("soprolife", cid, "Segunda mensagem", ce.get("soprolife", cid).assigned_to or "x",
                     directory, reply_key=uuid.uuid4())


def test_busy_lock_never_sends_and_returns_to_retry(pg, monkeypatch):
    engine, Sessions = pg
    s = Sessions()
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(s, clock)
    monkeypatch.setattr(engine_mod, "SEND_LOCK_TIMEOUT_MS", 400)
    before = ce.adapters["simulated"].sent_count
    with Session(engine) as holder:                    # alguém segura a pessoa (cadastro em edição longa)
        holder.execute(select(Person.id).where(Person.id == pid).with_for_update())
        started = time.monotonic()
        ce.dispatch_due(directory)
        waited = time.monotonic() - started
        holder.rollback()
    d = ce.delivery("soprolife", cid, msg.id)
    assert (d.state, d.last_error) == ("retry_wait", "send_guard_busy")
    assert ce.adapters["simulated"].sent_count == before and waited < 3     # esperou só o limite


def test_hold_limit_releases_locks_even_if_transport_hangs(pg, monkeypatch):
    engine, Sessions = pg
    s = Sessions()
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(s, clock)
    monkeypatch.setattr(engine_mod, "send_hold_limit_s", lambda: 1)
    adapter = ce.adapters["simulated"]
    real_send, sending = adapter.send, threading.Event()

    def hung_send(out):
        sending.set()
        time.sleep(2.5)                                 # além do limite de retenção
        return real_send(out)
    adapter.send = hung_send

    def writer():
        sending.wait(5)
        t = time.monotonic()
        do_not_contact(engine, pid)
        return time.monotonic() - t

    with ThreadPoolExecutor(1) as pool:
        later = pool.submit(writer)
        ce.dispatch_due(directory)
        waited = later.result()
    assert waited < 2.2                                 # o servidor derrubou a sessão no limite
    delivery = ce.delivery("soprolife", cid, msg.id)
    assert (delivery.state, delivery.last_error) == ("retry_wait", "send_guard_lost_before_send")
    assert adapter.sent_count == 0


def test_lock_limits_are_applied_to_the_transaction(pg):
    engine, _ = pg
    with Session(engine) as s:
        engine_mod.limit_lock_duration(s)
        assert s.scalar(text("SELECT setting::int FROM pg_settings WHERE name='lock_timeout'")) \
            == engine_mod.SEND_LOCK_TIMEOUT_MS
        assert s.scalar(text("SELECT setting::int FROM pg_settings WHERE name='idle_in_transaction_session_timeout'")) \
            == engine_mod.send_hold_limit_s() * 1000
        s.rollback()


# -- persona no conjunto travado (rascunho assistido)

def persona_ready(s, clock, author, reviewer):
    b = Brain(s, clock=clock)
    b.persona_draft("soprolife", {"display_name": "Soprana", "tone": "Acolhedora e objetiva.",
                                  "greeting": "Olá! Aqui é a equipe.", "change_note": "redacao"}, author.id)
    pid = b.persona("soprolife")["versions"][0]["id"]
    b.persona_transition("soprolife", pid, "approve", reviewer.id)
    s.commit()
    return pid


def test_persona_published_between_authorization_and_transport_cancels(pg, monkeypatch):
    engine, Sessions = pg
    s = Sessions()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    persona = persona_ready(s, clock, author, reviewer)
    ce, _ = assisted(s, clock, MockLLMProvider())
    cid, msg = _queued(oper, "+552100009981", ce)
    s.commit()
    original = PublishedKnowledge.send_guard

    def publish_then_guard(self, *args):
        with Session(engine) as o:
            Brain(o, clock=clock).persona_transition("soprolife", persona, "publish", reviewer.id)
            o.commit()
        return original(self, *args)
    monkeypatch.setattr(PublishedKnowledge, "send_guard", publish_then_guard)
    before = ce.adapters["simulated"].sent_count
    clock.at = T0 + timedelta(minutes=10)
    ce.dispatch_due(EMPTY)
    d = ce.delivery("soprolife", cid, msg.id)
    assert (d.state, d.last_error) == ("cancelled", "draft_knowledge_stale")   # saudação mudou
    assert ce.adapters["simulated"].sent_count == before


def test_persona_publication_waits_for_an_in_flight_send(pg):
    engine, Sessions = pg
    s = Sessions()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    priced(s, author, reviewer, clock=clock)
    persona = persona_ready(s, clock, author, reviewer)
    ce, _ = assisted(s, clock, MockLLMProvider())
    cid, msg = _queued(oper, "+552100009982", ce)
    s.commit()
    adapter = ce.adapters["simulated"]
    real_send, sending, times = adapter.send, threading.Event(), {}

    def slow_send(out):
        sending.set()
        time.sleep(0.8)
        res = real_send(out)
        times["sent"] = time.monotonic()
        return res
    adapter.send = slow_send

    def publish():
        sending.wait(5)
        with Session(engine) as o:
            Brain(o, clock=clock).persona_transition("soprolife", persona, "publish", reviewer.id)
            o.commit()
        times["published"] = time.monotonic()

    clock.at = T0 + timedelta(minutes=10)
    with ThreadPoolExecutor(1) as pool:
        later = pool.submit(publish)
        ce.dispatch_due(EMPTY)
        later.result()
    assert ce.delivery("soprolife", cid, msg.id).state == "sent"
    assert times["published"] >= times["sent"]


# ================================================================== 2. Agenda: ordem única de travas

@pytest.fixture
def crossing(monkeypatch):
    """Força o cruzamento: o funil, depois de travar a pessoa, espera o cadastro avulso alocar código."""
    from app.routers import operations
    seq_taken = threading.Event()
    real_alloc, real_lock = operations.allocate_public_code, agenda_guard.lock_person

    def alloc(db, table):
        code = real_alloc(db, table)
        if table == "spirometry_exams":
            seq_taken.set()
        return code

    def lock(db, person_id):
        real_lock(db, person_id)
        callers = {f.frame.f_globals.get("__name__") for f in inspect.stack()[1:4]}
        if "app.routers.funnel" in callers:
            seq_taken.wait(1.5)                         # na ordem antiga o avulso já teria a sequência

    monkeypatch.setattr(operations, "allocate_public_code", alloc)
    monkeypatch.setattr(agenda_guard, "lock_person", lock)
    return seq_taken


def test_standalone_and_funnel_crossing_has_no_deadlock(lab, crossing):  # noqa: F811
    """Antes: o cadastro avulso travava a SEQUÊNCIA antes da pessoa; o funil, a pessoa antes da
    sequência. Os dois se cruzam de propósito no ponto exato; com a ordem única, nenhum aborta."""
    from tests.test_agenda_integrada import API, manual_lead, race
    from app.services.funnel import TZ
    database, inbox, api, operator, admin, patient, clock, _ = lab
    lead = manual_lead(inbox, operator, patient)
    day = (clock[0] + timedelta(days=12)).astimezone(TZ).date()

    def funnel():
        return inbox.post(API + f"/funil/contatos/{lead}/eventos", headers=operator,
                          json={"evento": "AGENDADO", "data_prevista": day.isoformat()}).status_code

    def standalone():
        return inbox.post(API + "/espirometrias", headers=operator, json={
            "person_id": patient, "lead_id": lead, "data_exame": (day + timedelta(days=1)).isoformat(),
            "idempotency_key": "sec01-" + uuid.uuid4().hex[:10]}).status_code

    codes = race(funnel, standalone)
    assert 500 not in codes and all(c in (200, 201, 409) for c in codes), codes   # nenhum impasse


def test_lock_order_is_declared_once():
    assert agenda_guard.LOCK_ORDER == ("connect_conversations", "people", "leads", "exams", "code_sequences")


# ================================================================== 3. LLM: identificadores e orçamento

ALLOWED = re.compile(r'(?:ref|categoria|termos|topicos|id|tipo)="([^"]*)"')


def test_provider_context_has_only_controlled_identifiers(backend):
    _, _, Session_ = backend
    s = Session_()
    clock = Clock(T0)
    author, reviewer, _, oper = team(s)
    u = unit(s)
    publish_fact(s, author, reviewer, "unidade", "unidade-centro", {"label": "Unidade", "partner_unit_id": u.id},
                 clock=clock)
    publish_article(s, author, reviewer, "unidades", "onde-atendemos", "Onde atendemos",
                    OPERATIONAL_TEMPLATES["unidades"]["unidade_abaixo"], ["endereço", "unidade", "onde fica"],
                    facts=["unidade-centro"], clock=clock)
    mock = MockLLMProvider(record=True)
    composer = GroundedComposer(s, mock, clock=clock)
    # Palavras do paciente que coincidem por radical com a base ("Valéria"/"valor", "Unidas"/"unidade").
    q = "Sou a Valéria Unidas, moro na Rua das Acácias 45 — onde fica a unidade e qual o valor?"
    out = composer.compose("soprolife", q, ("unidades",))
    assert out.mode == "llm"
    req = mock.calls[-1]
    whole = req.system + req.user
    for leak in ("Valéria", "valeria", "Unidas", "unidas", "Acácias", "45", "Rua Sintética", "Unidade Exemplo",
                 "Onde atendemos", OPERATIONAL_TEMPLATES["unidades"]["unidade_abaixo"][:20], "Soprana"):
        assert leak not in whole, leak
    stripped = ALLOWED.sub("", req.user)
    assert not re.search(r"[^\s<>/=_a-z\"]", stripped.replace("conhecimento_autorizado", "")
                         .replace("Devolva o JSON de seleção.", "")), stripped   # nada fora dos atributos
    values = " ".join(ALLOWED.findall(req.user)).split()
    assert all(re.fullmatch(r"[a-z0-9_:@.-]+", v) for v in values)
    terms = re.search(r'<consulta topicos="[^"]*" termos="([^"]*)"', req.user).group(1).split()
    assert set(terms) <= set(CONTROLLED_TERMS) and {"unidade", "valor"} <= set(terms)


class Overreporting(MockLLMProvider):
    def complete(self, request):
        res = super().complete(request)
        return LLMResult(res.text, res.input_tokens * 50 + 10_000, res.output_tokens, res.provider)


def test_consumption_above_the_ceiling_closes_the_day(backend):
    _, _, Session_ = backend
    s = Session_()
    clock = Clock(T0)
    author, reviewer, _, _ = team(s)
    priced(s, author, reviewer, clock=clock)
    composer = GroundedComposer(s, Overreporting(), clock=clock, daily_tokens=100_000)
    out = composer.compose("soprolife", "Quanto custa a espirometria em casa?", ("precos",))
    assert (out.mode, out.reason) == ("local", "llm_budget_overrun")
    status = composer.budget.status("soprolife", clock().date())
    assert status["within_ceiling"] and status["overruns"] == 1 and status["reserved"] == 100_000
    calls = MockLLMProvider(record=True)
    again = GroundedComposer(s, calls, clock=clock, daily_tokens=100_000).compose(
        "soprolife", "Quanto custa a espirometria em casa?", ("precos",))
    assert again.reason == "llm_budget_exhausted" and calls.calls == []      # nenhuma chamada a mais


def test_reservation_is_the_verifiable_ceiling_and_only_refunds(backend):
    _, _, Session_ = backend
    s = Session_()
    clock = Clock(T0)
    author, reviewer, _, _ = team(s)
    priced(s, author, reviewer, clock=clock)
    seen = {}

    class Spy(MockLLMProvider):
        def complete(self, request):
            seen["ceiling"] = len((request.system + request.user).encode()) + request.max_output_tokens
            seen["used_before"] = Budget(s, 0).used("soprolife", clock().date())
            return super().complete(request)

    composer = GroundedComposer(s, Spy(), clock=clock, daily_tokens=50_000)
    out = composer.compose("soprolife", "Quanto custa a espirometria em casa?", ("precos",))
    assert out.mode == "llm"
    assert seen["used_before"] == seen["ceiling"]                          # reservou o teto, não a estimativa
    after = composer.budget.status("soprolife", clock().date())
    assert after["reserved"] == out.input_tokens + out.output_tokens <= seen["ceiling"]


def test_concurrent_compositions_never_pass_the_daily_ceiling(pg):
    engine, Sessions = pg
    s = Sessions()
    author, reviewer, _, _ = team(s)
    priced(s, author, reviewer)
    s.commit()
    barrier = threading.Barrier(6)

    class Slow(MockLLMProvider):
        def complete(self, request):
            time.sleep(0.3)
            return super().complete(request)

    def run(_):
        with Session(engine) as work:
            composer = GroundedComposer(work, Slow(), max_output_tokens=600, daily_tokens=3000)
            barrier.wait()
            out = composer.compose("soprolife", "Quanto custa a espirometria em casa?", ("precos",))
            work.commit()
            return out.mode

    with ThreadPoolExecutor(6) as pool:
        modes = list(pool.map(run, range(6)))
    with Session(engine) as fresh:
        day = fresh.scalar(select(SopranaLLMUsage.day).where(SopranaLLMUsage.provider == "_reserva"))
        status = Budget(fresh, 3000).status("soprolife", day)
    assert status["within_ceiling"] and 1 <= modes.count("llm") < 6
