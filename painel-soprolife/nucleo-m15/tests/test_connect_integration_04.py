"""CONNECT-INTEGRATION-04 — validação CONJUNTA das correções SECURITY-01 (envio) e SECURITY-02 (Pix).

PostgreSQL descartável, dados sintéticos, transporte e PSP só simulados. Cada caso combina
duas falhas que as suítes de origem exercitam separadamente:

1. Timeout DURANTE o transporte + revogação concorrente: a revogação espera, o incerto não é
   reenviado sozinho e o reenvio humano é recusado.
2. Perda de trava (sessão derrubada pelo servidor; lease vencido; processo que cai após o
   aceite): nenhuma segunda saída; o resultado é gravado uma vez.
3. Idempotência e concorrência: dois despachantes, a mesma chave de resposta, webhook Pix
   repetido em paralelo — uma saída, uma baixa.
4. Pix: receita revogada durante a incerteza do PSP e lease perdido no meio da emissão.
5. Os dois workers lado a lado (envio retido + ciclo Pix) não se bloqueiam.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
from datetime import timedelta
from decimal import Decimal
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, make_url, update

from app.connect import engine as engine_mod
from app.connect.directory import CoreDirectory
from app.connect.engine import ConnectEngine, OUTBOX_LEASE
from app.models import FinancialEntry
from app.pix_lab.persistent import PersistentPixLab
from app.pix_lab.postgres import LabDatabase, execute
from app.pix_lab.workers import run_cycle
from tests import test_connect_persistence as tp
from tests import test_pix_lab_postgres as tpx
from tests.test_connect_persistence import Clock, pg, pg_engine  # noqa: F401
from tests.test_connect_security_01 import contact, do_not_contact, revoke_consent
from tests.test_pix_lab_postgres import APPROVER
from tests.test_soprana_learning import T0


# ------------------------------------------------------------------ Pix (banco próprio)

@pytest.fixture(scope="module")
def pix_db():
    """Banco `pix_lab_*` PRÓPRIO deste módulo (o da suíte 09-C exige banco vazio por módulo)."""
    base = os.environ.get("M15_PIX_LAB_POSTGRES_URL")
    if not base:
        pytest.skip("set M15_PIX_LAB_POSTGRES_URL to a disposable pix_lab_* PostgreSQL database")
    url = make_url(base)
    name = "pix_lab_i4_" + uuid.uuid4().hex[:8]
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
    target = url.set(database=name).render_as_string(hide_password=False)
    db = LabDatabase(target)
    try:
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                       cwd=Path(__file__).resolve().parents[1],
                       env={**os.environ, "M15_DATABASE_URL": target, "M15_ENV": "test"}, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        db.install()
        yield target, db
    finally:
        db.close()
        with admin.connect() as conn:
            conn.exec_driver_sql(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.dispose()


@pytest.fixture
def pix(pix_db):
    url, db = pix_db
    with db.transaction() as conn:
        for index in (1, 2):
            entry_id = f"lab_fin_{index:03}"
            conn.execute(FinancialEntry.__table__.insert().values(
                id=entry_id, public_code=f"LAB-{index:08}", tipo="receita", moeda="BRL",
                valor=Decimal(tpx.AMOUNT), status="Pendente"))
            execute(conn, "INSERT INTO pix_lab_finance_scope VALUES (:id,'soprolife')", id=entry_id)
    try:
        yield url, db, PersistentPixLab(db, tpx.SIGNING_KEY)
    finally:
        with db.transaction() as conn:
            conn.exec_driver_sql("""
                TRUNCATE pix_lab_resolutions, pix_lab_inbox, pix_lab_settlements, pix_lab_psp_payments,
                    pix_lab_psp_charges, pix_lab_outbox, pix_lab_charges, pix_lab_finance_scope
            """)
            execute(conn, "DELETE FROM financial_entries WHERE id IN ('lab_fin_001', 'lab_fin_002')")


def _queued(lab):
    cid = tpx._prepare(lab)
    tpx._approve(lab, cid)
    return cid


def _revoke_revenue(db):
    with db.transaction() as conn:
        conn.execute(update(FinancialEntry).where(FinancialEntry.id == tpx.ENTRY).values(status="Cancelado"))


# ================================================================== 1. timeout + revogação

def slow(adapter, fault=None, seconds=0.8):
    """O transporte demora `seconds` e termina com a falha simulada `fault` (sinaliza o início)."""
    real, started = adapter.send, threading.Event()
    if fault:
        adapter.inject_faults([fault])

    def send(out):
        started.set()
        time.sleep(seconds)
        return real(out)
    adapter.send = send
    return started


@pytest.mark.parametrize("fault, expected", [("timeout_unknown", "uncertain"), ("timeout_after", "sent")])
def test_timeout_during_transport_with_concurrent_revocation(pg, fault, expected):
    """Timeout no meio do transporte; a revogação chega enquanto o adaptador espera.
    Sem resposta (`timeout_unknown`) o item fica incerto para humano; com aceite comprovado
    pela consulta (`timeout_after`) fica `sent` — nos dois casos uma única tentativa saiu e o
    reenvio humano é recusado pela revogação."""
    engine, Sessions = pg
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(Sessions(), clock)
    adapter = ce.adapters["simulated"]
    before = adapter.sent_count
    started, times = slow(adapter, fault), {}

    def revoke():
        started.wait(5)
        t = time.monotonic()
        revoke_consent(engine, pid)
        times["waited"] = time.monotonic() - t

    with ThreadPoolExecutor(1) as pool:
        later = pool.submit(revoke)
        ce.dispatch_due(directory)
        later.result()
    d = ce.delivery("soprolife", cid, msg.id)
    assert d.state == expected
    assert times["waited"] >= 0.3                                   # esperou o transporte
    assert adapter.sent_count - before == (1 if fault == "timeout_after" else 0)
    for _ in range(2):                                              # despachante não reenvia incerto
        clock.at += timedelta(minutes=30)
        ce.dispatch_due(directory)
    assert adapter.sent_count - before == (1 if fault == "timeout_after" else 0)
    if expected == "uncertain":
        uid = ce.get("soprolife", cid).assigned_to
        with pytest.raises(engine_mod.ConnectError) as exc:
            ce.retry_delivery("soprolife", cid, d.id, uid, directory)
        assert exc.value.code == "consent_revoked"
        assert adapter.sent_count == before


# ================================================================== 2. perda de trava

def test_lock_loss_mid_transport_then_revocation_never_sends_twice(pg, monkeypatch):
    """O servidor derruba a sessão do portão (limite de retenção) enquanto o transporte trava;
    o escritor passa, o transporte é interrompido e a revogação barra o próximo ciclo."""
    engine, Sessions = pg
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(Sessions(), clock)
    monkeypatch.setattr(engine_mod, "send_hold_limit_s", lambda: 1)
    adapter = ce.adapters["simulated"]
    before = adapter.sent_count
    started = slow(adapter, seconds=2.2)                              # além do limite de retenção

    def writer():
        started.wait(5)
        t = time.monotonic()
        do_not_contact(engine, pid)
        return time.monotonic() - t

    with ThreadPoolExecutor(1) as pool:
        later = pool.submit(writer)
        ce.dispatch_due(directory)
        waited = later.result()
    assert waited < 2.0                                               # não esperou o transporte inteiro
    delivery = ce.delivery("soprolife", cid, msg.id)
    assert (delivery.state, delivery.last_error) == ("retry_wait", "send_guard_lost_before_send")
    clock.at += timedelta(minutes=30)
    ce.dispatch_due(directory)
    assert ce.delivery("soprolife", cid, msg.id).state == "cancelled"
    assert adapter.sent_count == before


def test_crash_after_transport_recovers_by_lookup_without_resend(pg, monkeypatch):
    """O processo cai DEPOIS do aceite e ANTES de gravar: o lease vence, o próximo ciclo
    consulta pela chave de idempotência e grava `sent` — sem segunda saída."""
    engine, Sessions = pg
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(Sessions(), clock)
    adapter = ce.adapters["simulated"]
    before = adapter.sent_count
    real_settle = ConnectEngine._settle
    crashed = {"n": 0}

    def crash_once(self, tx, *a, **k):
        if not crashed["n"]:
            crashed["n"] += 1
            raise RuntimeError("synthetic_process_crash")
        return real_settle(self, tx, *a, **k)
    monkeypatch.setattr(ConnectEngine, "_settle", crash_once)
    assert ce.dispatch_due(directory) == {"error": 1}
    assert ce.delivery("soprolife", cid, msg.id).state == "sending"
    assert adapter.sent_count - before == 1
    clock.at += OUTBOX_LEASE + timedelta(seconds=1)
    ce.dispatch_due(directory)
    d = ce.delivery("soprolife", cid, msg.id)
    assert d.state == "sent" and d.provider_ref
    assert adapter.sent_count - before == 1


# ================================================================== 3. idempotência e concorrência

def test_two_dispatchers_and_the_same_reply_key_send_once(pg):
    engine, Sessions = pg
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(Sessions(), clock)
    adapter = ce.adapters["simulated"]
    before = adapter.sent_count
    slow(adapter, seconds=0.5)
    s2 = Sessions()
    other = tp.engine_for(s2, clock)
    other.adapters["simulated"] = adapter                              # mesmo provedor, outro processo
    other_dir = CoreDirectory(s2)
    barrier = threading.Barrier(2)

    def run(e, dr):
        barrier.wait(5)
        return e.dispatch_due(dr)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda a: run(*a), [(ce, directory), (other, other_dir)]))
    assert adapter.sent_count - before == 1, results
    assert ce.delivery("soprolife", cid, msg.id).state == "sent"
    uid = ce.get("soprolife", cid).assigned_to
    key = uuid.uuid4()
    first = ce.reply("soprolife", cid, "Mensagem sintética dois", uid, directory, reply_key=key)
    again = ce.reply("soprolife", cid, "Mensagem sintética dois", uid, directory, reply_key=key)
    assert first.id == again.id
    assert adapter.sent_count - before == 2


# ================================================================== 4. Pix

def test_pix_timeout_then_revenue_revoked_goes_to_review_without_qr(pix):
    """PSP aceitou e a resposta se perdeu; enquanto incerta, a receita é cancelada. A reconciliação
    não ativa a cobrança: vai para revisão, sem QR, sem aviso e sem baixa."""
    _, db, lab = pix
    cid = _queued(lab)
    assert lab.issue_once(timeout_after_accept=True) == "uncertain"
    _revoke_revenue(db)
    charge = lab.reconcile(APPROVER, cid)
    assert (charge["status"], charge["reason"]) == ("review", "canonical_obligation_mismatch")
    assert "qr_svg" not in charge and "copy_paste" not in charge
    assert lab.notify_once() is None
    assert tpx._count(db, "psp") == 1 and tpx._count(db, "deliveries") == 0
    assert tpx._count(db, "settlements") == 0


def test_pix_lease_lost_mid_issue_yields_a_single_psp_charge(pix):
    """O worker A reivindica e demora antes do aceite; o lease vence, o worker B reivindica e emite.
    Quando A chega ao PSP, a autorização sob trava vê o lease perdido e não emite de novo."""
    url, db, lab = pix
    cid = _queued(lab)
    entered, release = threading.Event(), threading.Event()
    real_issue = lab.provider.issue

    def delayed(charge, **kw):
        entered.set()
        release.wait(10)
        return real_issue(charge, **kw)
    lab.provider.issue = delayed
    late_db = LabDatabase(url)
    base = lab.clock()
    late = PersistentPixLab(late_db, tpx.SIGNING_KEY, clock=lambda: base + timedelta(seconds=31))
    try:
        with ThreadPoolExecutor(1) as pool:
            first = pool.submit(lab.issue_once)
            assert entered.wait(5)
            assert late.issue_once() == "confirmed"
            release.set()
            assert first.result(10) == "lease_lost"
    finally:
        late_db.close()
    assert tpx._count(db, "psp") == 1
    assert lab.get(APPROVER, cid)["status"] == "active"


def test_pix_duplicate_webhooks_in_parallel_settle_once(pix):
    _, db, lab = pix
    cid = tpx._active(lab)
    event, sig = lab.provider.simulate_payment(lab.get(APPROVER, cid)["txid"], tpx.AMOUNT)
    barrier = threading.Barrier(4)

    def hook(_):
        barrier.wait(5)
        return lab.receive_webhook(event, sig)
    with ThreadPoolExecutor(4) as pool:
        received = sorted(pool.map(hook, range(4)))
    assert received == ["duplicate"] * 3 + ["received"]
    barrier = threading.Barrier(3)

    def proc(_):
        barrier.wait(5)
        return lab.process_inbox(event["event_id"])
    with ThreadPoolExecutor(3) as pool:
        outcomes = list(pool.map(proc, range(3)))
    assert outcomes == ["paid"] * 3                                    # repetição devolve o mesmo desfecho
    assert tpx._count(db, "settlements") == 1 and tpx._count(db, "inbox") == 1
    assert tpx._entry(db)["status"] != "Pendente"


# ================================================================== 5. lado a lado

def test_held_send_and_pix_cycle_do_not_block_each_other(pg, pix):
    """Um envio retido no transporte (travas do Connect) e o ciclo do worker Pix em paralelo:
    bancos distintos, nenhuma espera cruzada; cada lado conclui com uma única ação."""
    engine, Sessions = pg
    clock = Clock(T0)
    ce, directory, cid, msg, pid = contact(Sessions(), clock)
    adapter = ce.adapters["simulated"]
    started = slow(adapter, seconds=1.2)
    _, db, lab = pix
    pcid = _queued(lab)

    def pix_cycle():
        started.wait(5)
        t = time.monotonic()
        summary = run_cycle(lab, actor="lab_user_worker", budget=5, manual=True)   # pausado por padrão
        return summary, time.monotonic() - t

    with ThreadPoolExecutor(1) as pool:
        later = pool.submit(pix_cycle)
        ce.dispatch_due(directory)
        summary, took = later.result()
    assert summary["state"] == "ran" and took < 1.0                    # não esperou o envio retido
    assert ce.delivery("soprolife", cid, msg.id).state == "sent"
    assert lab.get(APPROVER, pcid)["status"] == "active"
    assert tpx._count(db, "psp") == 1
