"""CONNECT-09-C against an explicitly disposable PostgreSQL database."""

import multiprocessing
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from app.models import FinancialEntry
from app.pix_lab.http import create_lab_app
from app.pix_lab.lab import PixLabError
from app.pix_lab.persistent import Operator, PersistentPixLab
from app.pix_lab.postgres import LabDatabase, execute


PREPARER = Operator("lab_user_prepare", "soprolife", "prepare")
APPROVER = Operator("lab_user_approve", "soprolife", "approve")
OTHER_BRAND = Operator("lab_user_other", "eeglife", "approve")
SIGNING_KEY = b"synthetic-pix-postgres-test-key-09c"
ENTRY = "lab_fin_001"
DESTINATION = "lab_recipient_001"
AMOUNT = "123.45"


def _prepare(lab, *, entry=ENTRY, key="lab_idem_first"):
    return lab.prepare(PREPARER, entry, AMOUNT, DESTINATION, key)


@pytest.fixture(scope="module")
def migrated_pg():
    url = os.environ.get("M15_PIX_LAB_POSTGRES_URL")
    if not url:
        pytest.skip("set M15_PIX_LAB_POSTGRES_URL to an empty disposable pix_lab_* PostgreSQL database")
    db = LabDatabase(url)
    # Refuse existing datasets, including a previously initialized lab.
    with db.transaction() as conn:
        assert execute(conn, "SELECT count(*) FROM pg_tables WHERE schemaname='public'").scalar_one() == 0
    try:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "M15_DATABASE_URL": url, "M15_ENV": "test"}, check=True,
        )
        db.install()
        db.install()  # repeatable bootstrap
        yield url, db
    finally:
        db.close()


@pytest.fixture
def pg(migrated_pg):
    url, db = migrated_pg
    with db.transaction() as conn:
        for index in (1, 2):
            entry_id = f"lab_fin_{index:03}"
            conn.execute(FinancialEntry.__table__.insert().values(
                id=entry_id, public_code=f"LAB-{index:08}", tipo="receita", moeda="BRL",
                valor=Decimal(AMOUNT), status="Pendente",
            ))
            execute(conn, "INSERT INTO pix_lab_finance_scope VALUES (:id,'soprolife')", id=entry_id)
    try:
        yield url, db, PersistentPixLab(db, SIGNING_KEY)
    finally:
        with db.transaction() as conn:
            conn.exec_driver_sql("""
                TRUNCATE pix_lab_resolutions, pix_lab_inbox, pix_lab_settlements, pix_lab_psp_payments,
                    pix_lab_psp_charges, pix_lab_outbox, pix_lab_charges, pix_lab_finance_scope
            """)
            execute(conn, "DELETE FROM financial_entries WHERE id IN ('lab_fin_001', 'lab_fin_002')")


def _approve(lab, charge_id):
    lab.approve(APPROVER, charge_id, lab.get(APPROVER, charge_id)["snapshot"])


def _active(lab):
    charge_id = _prepare(lab)
    _approve(lab, charge_id)
    assert lab.issue_once() == "confirmed"
    return charge_id


def _entry(db, entry_id=ENTRY):
    with db.transaction() as conn:
        return conn.execute(select(FinancialEntry.__table__).where(
            FinancialEntry.id == entry_id
        )).mappings().one()


def _count(db, field):
    queries = {
        "psp": "SELECT count(*) FROM pix_lab_psp_charges",
        "settlements": "SELECT count(*) FROM pix_lab_settlements",
        "inbox": "SELECT count(*) FROM pix_lab_inbox",
        "deliveries": "SELECT count(*) FROM pix_lab_outbox WHERE kind='notify' AND receipt IS NOT NULL",
        "outbox": "SELECT count(*) FROM pix_lab_outbox",
    }
    with db.transaction() as conn:
        return execute(conn, queries[field]).scalar_one()


def _worker(url, operation, values, ready, start, output):
    db = LabDatabase(url)
    lab = PersistentPixLab(db, SIGNING_KEY)
    ready.put(True)
    if not start.wait(timeout=15):
        raise TimeoutError("worker start")
    try:
        if operation == "prepare":
            result = str(_prepare(lab, key=values[0]))
        elif operation == "approve":
            result = _approve(lab, UUID(values[0]))
        elif operation == "crash":
            original = lab.provider.issue

            def stop_after_accept(*args, **kwargs):
                original(*args, **kwargs)
                os._exit(23)

            lab.provider.issue = stop_after_accept
            result = lab.issue_once()
        else:
            result = getattr(lab, operation)(*values)
        output.put(result)
    except PixLabError as exc:
        output.put(exc.code)
    finally:
        db.close()


def _run_workers(url, operation, jobs, *, crash=False):
    context = multiprocessing.get_context("spawn")
    ready, output, start = context.Queue(), context.Queue(), context.Event()
    workers = [context.Process(target=_worker, args=(url, operation, args, ready, start, output))
               for args in jobs]
    try:
        for worker in workers:
            worker.start()
        for worker in workers:
            assert ready.get(timeout=30)
        start.set()
        results = [] if crash else [output.get(timeout=30) for worker in workers]
        for worker in workers:
            worker.join(15)
            assert worker.exitcode == (23 if crash else 0)
        return results
    finally:
        for worker in workers:
            if worker.pid is not None and worker.is_alive():
                worker.kill()
                worker.join(5)
        ready.close()
        output.close()


def test_human_http_approval_rbac_snapshot_and_signed_inbox(pg):
    _, db, lab = pg
    tokens = {actor: uuid4().hex for actor in (PREPARER, APPROVER, OTHER_BRAND)}
    def headers(actor):
        return {"Authorization": "Bearer " + tokens[actor]}

    with TestClient(create_lab_app(lab, {token: actor for actor, token in tokens.items()})) as client:
        proposal = dict(financial_entry_id=ENTRY, amount=AMOUNT, destination=DESTINATION,
                        idempotency_key="lab_idem_first")
        assert client.post("/charges", json=proposal).status_code == 401
        response = client.post("/charges", json=proposal, headers=headers(PREPARER))
        assert response.status_code == 201, response.text
        charge = response.json()
        assert charge["status"] == "awaiting_approval"
        path = "/charges/" + charge["id"]
        assert client.get(path, headers=headers(OTHER_BRAND)).status_code == 404
        assert lab.issue_once() is None
        assert _count(db, "outbox") == 0
        decision = {"snapshot": charge["snapshot"]}
        assert client.post(path + "/approve", json=decision, headers=headers(PREPARER)).status_code == 403
        with pytest.raises(PixLabError, match="independent_approval_required"):
            lab.approve(Operator(PREPARER.identity, PREPARER.tenant, "approve"),
                        UUID(charge["id"]), charge["snapshot"])
        assert client.post(path + "/approve", json={"snapshot": "0" * 64},
                           headers=headers(APPROVER)).status_code == 409
        assert client.post(path + "/approve", json=decision, headers=headers(APPROVER)).json()["status"] == "queued"
        assert lab.issue_once() == "confirmed"
        assert lab.notify_once() == "simulated"
        assert "PIX-LAB-NOT-PAYABLE" in client.get(path, headers=headers(APPROVER)).json()["copy_paste"]
        event, signature = lab.provider.simulate_payment(charge["txid"], AMOUNT)
        assert client.post("/webhook", json=event).status_code == 401
        assert client.post("/webhook", content=b"a" * 4097).status_code == 413
        signed = {"X-Pix-Lab-Signature": signature}
        assert client.post("/webhook", json=event, headers=signed).status_code == 202
        assert _entry(db)["status"] == "Pendente"
        assert client.post("/webhook", json=event, headers=signed).json()["outcome"] == "duplicate"
        assert lab.process_inbox() == "paid"
        entry = _entry(db)
        assert entry["status"] == "Recebido" and entry["forma_pagamento"] == "Pix"
        assert entry["data_recebimento"] is not None and entry["valor"] == Decimal(AMOUNT)


def test_competing_processes_and_outbox_replay(pg):
    url, db, lab = pg
    results = _run_workers(url, "prepare", [("lab_idem_a",), ("lab_idem_a",)])
    assert len(set(results)) == 1
    assert _run_workers(url, "prepare", [("lab_idem_b",), ("lab_idem_c",)]) == ["charge_already_exists"] * 2
    charge_id = UUID(results[0])
    assert _run_workers(url, "approve", [(results[0],), (results[0],)]) == [None, None]
    assert _count(db, "outbox") == 1
    assert set(_run_workers(url, "issue_once", [(), ()])) == {None, "confirmed"}
    assert _count(db, "psp") == 1
    assert set(_run_workers(url, "notify_once", [(), ()])) == {None, "simulated"}
    assert _count(db, "deliveries") == 1
    txid = lab.get(APPROVER, charge_id)["txid"]
    event, sig = lab.provider.simulate_payment(txid, AMOUNT)
    assert set(_run_workers(url, "receive_webhook", [(event, sig), (event, sig)])) == {"received", "duplicate"}
    second = dict(event, event_id="lab_evt_second_delivery")
    lab.receive_webhook(second, lab.provider.sign(second))
    results = _run_workers(url, "process_inbox", [(), ()])
    results = [result for result in results if result is not None]
    if len(results) == 1:
        # The second worker can skip the locked charge and leave one item to drain.
        results.append(lab.process_inbox())
    assert sorted(results) == ["duplicate_payment", "paid"]
    assert _count(db, "settlements") == 1


def test_provider_timeout_reconciliation_and_restart(pg):
    url, db, lab = pg
    charge_id = _prepare(lab)
    _approve(lab, charge_id)
    assert lab.issue_once(timeout_after_accept=True) == "uncertain"
    event, signature = lab.provider.simulate_payment(lab.get(APPROVER, charge_id)["txid"], AMOUNT)
    assert lab.receive_webhook(event, signature) == "received"
    restarted_db = LabDatabase(url)
    try:
        restarted = PersistentPixLab(restarted_db, SIGNING_KEY)
        assert restarted.reconcile(APPROVER, charge_id)["status"] == "paid"
        assert restarted.notify_once() == "suppressed"
        assert restarted.process_inbox(event["event_id"]) == "paid"
    finally:
        restarted_db.close()
    assert _count(db, "psp") == _count(db, "inbox") == _count(db, "settlements") == 1
    assert _count(db, "deliveries") == 0


def test_process_exit_after_psp_commit_recovers_same_txid(pg):
    url, db, lab = pg
    charge_id = _prepare(lab)
    _approve(lab, charge_id)
    _run_workers(url, "crash", [()], crash=True)
    assert _count(db, "psp") == 1
    assert lab.issue_once() is None
    base_time = lab.clock()
    restarted = PersistentPixLab(db, SIGNING_KEY, clock=lambda: base_time + timedelta(seconds=31))
    assert restarted.issue_once() == "confirmed"
    assert restarted.get(APPROVER, charge_id)["status"] == "active"
    assert _count(db, "psp") == 1


@pytest.mark.parametrize(("amount", "late", "expected"), [
    ("123.44", False, "partial_payment"),
    ("123.46", False, "excess_payment"),
    (AMOUNT, True, "payment_outside_validity"),
])
def test_divergent_payments_are_preserved_for_review(pg, amount, late, expected):
    _, db, lab = pg
    charge_id = _active(lab)
    charge = lab.get(APPROVER, charge_id)
    paid_at = charge["expires_at"] + timedelta(seconds=1) if late else None
    event, sig = lab.provider.simulate_payment(charge["txid"], amount, paid_at=paid_at)
    lab.receive_webhook(event, sig)
    assert lab.process_inbox() == expected
    assert lab.reconcile(APPROVER, charge_id)["reason"] == expected
    assert _entry(db)["status"] == "Pendente"
    assert _count(db, "settlements") == 1


def test_in_time_payment_delivered_late_can_settle_and_additional_payment_stays_in_review(pg):
    _, db, lab = pg
    charge_id = _active(lab)
    charge = lab.get(APPROVER, charge_id)
    later = charge["expires_at"] + timedelta(minutes=1)
    lab.clock = lambda: later
    assert lab.reconcile(APPROVER, charge_id)["status"] == "expired"
    event, sig = lab.provider.simulate_payment(charge["txid"], AMOUNT, paid_at=charge["approved_at"])
    lab.receive_webhook(event, sig)
    assert lab.process_inbox() == "paid"
    event, sig = lab.provider.simulate_payment(charge["txid"], AMOUNT, paid_at=later)
    lab.receive_webhook(event, sig)
    assert lab.process_inbox() == "additional_payment"
    assert lab.get(APPROVER, charge_id)["status"] == "paid"
    assert _entry(db)["status"] == "Recebido"
    assert _count(db, "settlements") == 2


def test_out_of_order_notification_cannot_bypass_prior_partial(pg):
    _, db, lab = pg
    charge_id = _active(lab)
    txid = lab.get(APPROVER, charge_id)["txid"]
    partial, partial_sig = lab.provider.simulate_payment(txid, "1.00")
    exact, exact_sig = lab.provider.simulate_payment(txid, AMOUNT)
    lab.receive_webhook(exact, exact_sig)
    assert lab.process_inbox() == "prior_payment_requires_review"
    lab.receive_webhook(partial, partial_sig)
    assert lab.process_inbox() == "partial_payment"
    assert _entry(db)["status"] == "Pendente"


def test_failure_after_canonical_update_rolls_back_settlement_and_inbox(pg, monkeypatch):
    _, db, lab = pg
    charge_id = _active(lab)
    event, sig = lab.provider.simulate_payment(lab.get(APPROVER, charge_id)["txid"], AMOUNT)
    lab.receive_webhook(event, sig)
    original = lab._credit_canonical

    def interrupted(*args):
        assert original(*args)
        raise RuntimeError("interrupted transaction")

    with monkeypatch.context() as override:
        override.setattr(lab, "_credit_canonical", interrupted)
        with pytest.raises(RuntimeError, match="interrupted transaction"):
            lab.process_inbox()
    assert _entry(db)["status"] == "Pendente"
    assert _count(db, "settlements") == 0
    assert _count(db, "inbox") == 1
    assert lab.process_inbox() == "paid"


def test_cross_obligation_reference(pg):
    _, db, lab = pg
    first = _active(lab)
    second = _prepare(lab, entry="lab_fin_002", key="lab_idem_second")
    _approve(lab, second)
    lab.issue_once()
    payment_ref = "lab_e2e_shared"
    for charge_id, expected in [(first, "paid"), (second, "payment_reference_conflict")]:
        event, sig = lab.provider.simulate_payment(lab.get(APPROVER, charge_id)["txid"],
                                                   AMOUNT, payment_ref=payment_ref)
        lab.receive_webhook(event, sig)
        assert lab.process_inbox() == expected
    assert _entry(db, "lab_fin_002")["status"] == "Pendente"


def test_changed_financial_value_suppresses_notification_and_requires_review(pg):
    _, db, lab = pg
    charge_id = _active(lab)
    with db.transaction() as conn:
        conn.execute(update(FinancialEntry).where(FinancialEntry.id == ENTRY).values(valor=999))
    assert lab.notify_once() == "suppressed"
    event, sig = lab.provider.simulate_payment(lab.get(APPROVER, charge_id)["txid"], AMOUNT)
    lab.receive_webhook(event, sig)
    assert lab.process_inbox() == "canonical_financial_conflict"
    assert (_entry(db)["status"], _entry(db)["valor"]) == ("Pendente", Decimal("999.00"))


def test_notification_is_suppressed_when_provider_already_has_payment(pg):
    _, db, lab = pg
    charge_id = _active(lab)
    lab.provider.simulate_payment(lab.get(APPROVER, charge_id)["txid"], AMOUNT)
    assert "qr_svg" not in lab.get(APPROVER, charge_id)
    assert "copy_paste" not in lab.get(APPROVER, charge_id)
    assert lab.notify_once() == "suppressed"
    assert _count(db, "deliveries") == 0
    assert lab.reconcile(APPROVER, charge_id)["status"] == "paid"


def test_issue_waits_for_concurrent_canonical_change_and_suppresses_obsolete_charge(pg, monkeypatch):
    _, db, lab = pg
    charge_id = _prepare(lab)
    _approve(lab, charge_id)
    reached_provider = Event()
    issue = lab.provider.issue

    def signal(*args, **kwargs):
        reached_provider.set()
        return issue(*args, **kwargs)

    monkeypatch.setattr(lab.provider, "issue", signal)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with db.transaction() as conn:
            conn.execute(update(FinancialEntry).where(FinancialEntry.id == ENTRY).values(valor=999))
            delivery = pool.submit(lab.issue_once)
            assert reached_provider.wait(timeout=5)
        assert delivery.result(timeout=5) == "obsolete"
    charge = lab.get(APPROVER, charge_id)
    assert (charge["status"], charge["reason"]) == ("review", "canonical_obligation_mismatch")
    assert _count(db, "psp") == 0 and lab.issue_once() is None
    assert lab.notify_once() is None


@pytest.mark.parametrize("change", [{"valor": 999}, {"status": "Cancelado"}, {"moeda": "USD"}])
def test_qr_is_hidden_when_canonical_obligation_changes(pg, change):
    _, db, lab = pg
    charge_id = _active(lab)
    assert "qr_svg" in lab.get(APPROVER, charge_id)
    with db.transaction() as conn:
        conn.execute(update(FinancialEntry).where(FinancialEntry.id == ENTRY).values(**change))
    charge = lab.get(APPROVER, charge_id)
    assert "qr_svg" not in charge and "copy_paste" not in charge
    assert lab.notify_once() == "suppressed"


def test_waiting_psp_retry_skips_unready_records_and_settles_once_across_processes(pg):
    url, db, lab = pg
    first = _active(lab)
    second = _prepare(lab, entry="lab_fin_002", key="lab_idem_second")
    _approve(lab, second)
    assert lab.issue_once() == "confirmed"
    events = []
    for charge_id, suffix in ((first, "older"), (second, "available")):
        charge = lab.get(APPROVER, charge_id)
        event = {
            "event_id": "lab_evt_" + suffix, "txid": charge["txid"], "account": "pix-lab-soprolife",
            "amount": AMOUNT, "currency": "BRL", "payment_ref": "lab_e2e_" + suffix,
            "paid_at": lab.clock().isoformat(),
        }
        assert lab.receive_webhook(event, lab.provider.sign(event)) == "received"
        assert lab.process_inbox() == "waiting_provider"
        events.append(event)
    assert lab.retry_waiting_once() is None
    ready = events[1]
    lab.provider.simulate_payment(ready["txid"], AMOUNT, payment_ref=ready["payment_ref"],
                                  paid_at=datetime.fromisoformat(ready["paid_at"]))
    assert set(_run_workers(url, "retry_waiting_once", [(), ()])) == {None, "paid"}
    assert _count(db, "settlements") == 1
    assert _entry(db)["status"] == "Pendente"
    assert _entry(db, "lab_fin_002")["status"] == "Recebido"
    assert lab.retry_waiting_once() is None

    from app.pix_lab.workers import run_cycle

    delayed = events[0]
    lab.provider.simulate_payment(delayed["txid"], AMOUNT, payment_ref=delayed["payment_ref"],
                                  paid_at=datetime.fromisoformat(delayed["paid_at"]))
    summary = run_cycle(lab, actor="lab_worker_test", budget=1, manual=True)["summary"]
    assert summary["retry"] == {"paid": 1}
    assert _entry(db)["status"] == "Recebido"


def test_only_disposable_loopback_postgres_is_accepted():
    for url in (
        "postgresql+psycopg://tester@127.0.0.1:5432/m15",
        "postgresql+psycopg://tester@db.example:5432/pix_lab_x",
        "postgresql+psycopg://tester@127.0.0.1:5432/pix_lab_x?host=db.example",
        "sqlite://",
    ):
        with pytest.raises(ValueError):
            LabDatabase(url)
