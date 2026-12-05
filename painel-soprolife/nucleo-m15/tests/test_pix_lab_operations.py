"""CONNECT-INTEGRATION-03 — painel operacional Pix: exceções, resoluções e workers controlados.

Banco de laboratório `pix_lab_ops_*` criado e removido no servidor PostgreSQL de TESTE
(`M15_TEST_POSTGRES_URL`); o núcleo usa o SQLite dos testes (usuários e trilha).
Só dados sintéticos e PSP simulado.
"""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import AuditLog, FinancialEntry
from app.pix_lab import workers
from app.pix_lab.persistent import PersistentPixLab
from app.pix_lab.postgres import LabDatabase, execute
from app.routers import pix_lab_panel
from tests.test_connect import enabled  # noqa: F401

BASE = "/api/v1/connect/pix-lab"
KEY = "synthetic-pix-ops-signing-key-int03-000"
AMOUNT = "150.00"


@pytest.fixture(scope="module")
def pix_url():
    server = os.environ.get("M15_TEST_POSTGRES_URL")
    if not server:
        pytest.skip("M15_TEST_POSTGRES_URL (PostgreSQL de teste descartável) não definido")
    name = "pix_lab_ops_" + secrets.token_hex(4)
    admin = server.replace("postgresql+psycopg:", "postgresql:")
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    url = server.rsplit("/", 1)[0] + "/" + name
    try:
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], check=True,
                       cwd=Path(__file__).resolve().parents[1],
                       env={**os.environ, "M15_DATABASE_URL": url, "M15_ENV": "dev"}, capture_output=True)
        db = LabDatabase(url)
        db.install()
        db.install()
        db.close()
        yield url
    finally:
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")


@pytest.fixture
def pix(pix_url, enabled, monkeypatch):  # noqa: F811
    monkeypatch.setenv("M15_CONNECT_PIX_LAB", "true")
    monkeypatch.setenv("M15_PIX_LAB_DATABASE_URL", pix_url)
    monkeypatch.setenv("M15_PIX_LAB_SIGNING_KEY", KEY)
    get_settings.cache_clear()
    pix_lab_panel._STATE.clear()
    db = LabDatabase(pix_url)
    with db.transaction() as conn:
        for i, tenant in ((1, "soprolife"), (2, "soprolife"), (3, "soprolife"), (4, "eeglife")):
            conn.execute(FinancialEntry.__table__.insert().values(
                id=f"lab_fin_{i:03}", public_code=f"LAB-{i:08}", tipo="receita", moeda="BRL",
                valor=Decimal(AMOUNT), status="Pendente"))
            execute(conn, "INSERT INTO pix_lab_finance_scope VALUES (:id, :t)", id=f"lab_fin_{i:03}", t=tenant)
    lab = PersistentPixLab(db, KEY.encode())
    try:
        yield lab
    finally:
        with db.transaction() as conn:
            conn.exec_driver_sql("""
                TRUNCATE pix_lab_resolutions, pix_lab_inbox, pix_lab_settlements, pix_lab_psp_payments,
                    pix_lab_psp_charges, pix_lab_outbox, pix_lab_charges, pix_lab_finance_scope
            """)
            conn.exec_driver_sql("UPDATE pix_lab_worker_control SET paused=true, last_summary=NULL")
            conn.exec_driver_sql("DELETE FROM financial_entries WHERE id LIKE 'lab_fin_%%'")
        db.close()
        if pix_lab_panel._STATE.get("lab"):
            pix_lab_panel._STATE["lab"].database.close()
        pix_lab_panel._STATE.clear()
        get_settings.cache_clear()


def entry(lab, entry_id="lab_fin_001"):
    with lab.database.transaction() as conn:
        return conn.execute(select(FinancialEntry.__table__).where(FinancialEntry.id == entry_id)).mappings().one()


def prepared(client, auth, entry_id="lab_fin_001", role="operacional", tenant="soprolife"):
    r = client.post(f"{BASE}/charges?tenant={tenant}", headers=auth(role),
                    json={"financial_entry_id": entry_id, "idempotency_key": "lab_idem_" + secrets.token_hex(6)})
    assert r.status_code == 201, r.text
    return r.json()


def active(client, auth, entry_id="lab_fin_001"):
    charge = prepared(client, auth, entry_id)
    r = client.post(f"{BASE}/charges/{charge['id']}/approve", headers=auth("gestor"),
                    json={"snapshot": charge["snapshot"]})
    assert r.status_code == 200, r.text
    run = client.post(f"{BASE}/workers/run", headers=auth("admin"), json={"budget": 10}).json()
    assert run["state"] == "ran" and run["summary"]["issue"] == {"confirmed": 1}
    return client.get(f"{BASE}/charges/{charge['id']}", headers=auth("gestor")).json()


def pay(lab, charge, amount=AMOUNT, paid_at=None):
    event, sig = lab.provider.simulate_payment(charge["txid"], amount, paid_at=paid_at)
    assert lab.receive_webhook(event, sig) == "received"
    return event


def resolve(client, auth, charge_id, role="gestor", **body):
    return client.post(f"{BASE}/charges/{charge_id}/resolve", headers=auth(role), json=body)


# ------------------------------------------------------------------ portões

def test_router_is_absent_without_flags_and_settings_refuse_prod(client, auth, enabled, monkeypatch):  # noqa: F811
    assert client.get(f"{BASE}/overview", headers=auth()).status_code == 404
    monkeypatch.setenv("M15_CONNECT_PIX_LAB", "true")
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="Pix lab exige"):
        get_settings()                                   # sem banco nem chave
    monkeypatch.setenv("M15_PIX_LAB_DATABASE_URL", "postgresql+psycopg://x:y@127.0.0.1:5/pix_lab_x")
    monkeypatch.setenv("M15_PIX_LAB_SIGNING_KEY", "curta")
    get_settings.cache_clear()
    with pytest.raises(ValueError, match="Pix lab exige"):
        get_settings()                                   # chave curta
    get_settings.cache_clear()


def test_rbac_four_eyes_brand_isolation_and_audit(pix, client, auth, users, db):
    ov = client.get(f"{BASE}/overview", headers=auth("operacional")).json()
    assert "simulated" in ov, ov
    assert ov["simulated"] is True and ov["can"] == {"prepare": True, "approve": False, "workers": False}
    assert client.get(f"{BASE}/overview", headers=auth("leitura")).status_code == 403
    revenues = client.get(f"{BASE}/revenues", headers=auth("operacional")).json()["itens"]
    assert [r["id"] for r in revenues] == ["lab_fin_001", "lab_fin_002", "lab_fin_003"]   # só a marca
    charge = prepared(client, auth)
    assert charge["status"] == "awaiting_approval" and charge["prepared_by_eu"] is True
    assert charge["amount"] == AMOUNT                                      # valor da receita, sem digitação
    approve = f"{BASE}/charges/{charge['id']}/approve"
    assert client.post(approve, headers=auth("operacional"), json={"snapshot": charge["snapshot"]}).status_code == 403
    assert client.post(approve, headers=auth("gestor"), json={"snapshot": "0" * 64}).status_code == 409
    own = prepared(client, auth, "lab_fin_002", role="gestor")
    r = client.post(f"{BASE}/charges/{own['id']}/approve", headers=auth("gestor"), json={"snapshot": own["snapshot"]})
    assert r.status_code == 403 and "independent_approval_required" in r.text   # quem preparou não aprova
    assert client.post(approve, headers=auth("gestor"), json={"snapshot": charge["snapshot"]}).status_code == 200
    assert client.get(f"{BASE}/charges/{charge['id']}?tenant=eeglife", headers=auth("admin")).status_code == 404
    assert client.get(f"{BASE}/revenues?tenant=eeglife", headers=auth("gestor")).status_code == 403
    assert client.post(f"{BASE}/workers/run", headers=auth("gestor"), json={}).status_code == 403
    acoes = set(db.scalars(select(AuditLog.acao).where(AuditLog.acao.like("connect.pix_lab.%"))))
    assert acoes == {"connect.pix_lab.preparada", "connect.pix_lab.aprovada"}


# ------------------------------------------------------------------ exceções e resoluções

def test_late_exact_payment_is_accepted_by_human_with_closed_reason(pix, client, auth):
    charge = active(client, auth)
    pix.clock = lambda: charge_expiry(charge) + timedelta(minutes=5)
    pix_lab_panel._STATE["lab"].clock = pix.clock
    pay(pix, charge, paid_at=charge_expiry(charge) + timedelta(minutes=1))
    client.post(f"{BASE}/workers/run", headers=auth("admin"), json={})
    detail = client.get(f"{BASE}/charges/{charge['id']}", headers=auth("gestor")).json()
    assert detail["status"] == "review" and entry(pix)["status"] == "Pendente"
    [item] = detail["exceptions"]
    assert item["kind"] == "payment_outside_validity" and item["actions"] == ["accept_late", "refund_simulated"]
    bad = resolve(client, auth, charge["id"], action="accept_late", reason_code="qualquer_coisa",
                  payment_ref=item["payment_ref"])
    assert bad.status_code == 400                                          # motivo fora do vocabulário
    ok = resolve(client, auth, charge["id"], action="accept_late", reason_code="atraso_justificado",
                 payment_ref=item["payment_ref"])
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["status"] == "paid" and body["exceptions"] == [] and body["resolutions"][0]["action"] == "accept_late"
    assert entry(pix)["status"] == "Recebido" and entry(pix)["forma_pagamento"] == "Pix"
    again = resolve(client, auth, charge["id"], action="accept_late", reason_code="atraso_justificado",
                    payment_ref=item["payment_ref"])
    assert again.status_code == 409                                         # uma decisão por liquidação


def charge_expiry(charge):
    from datetime import datetime
    value = charge["expires_at"]
    return value if not isinstance(value, str) else datetime.fromisoformat(value)


def test_partial_payment_is_never_accepted_refund_closes_and_revenue_stays_pending(pix, client, auth):
    charge = active(client, auth)
    pay(pix, charge, amount="100.00")
    client.post(f"{BASE}/workers/run", headers=auth("admin"), json={})
    [item] = client.get(f"{BASE}/exceptions", headers=auth("gestor")).json()["itens"]
    assert item["kind"] == "partial_payment" and item["actions"] == ["refund_simulated"]
    no = resolve(client, auth, charge["id"], action="accept_late", reason_code="atraso_justificado",
                 payment_ref=item["payment_ref"])
    assert no.status_code == 409 and "resolution_not_applicable" in no.text
    done = resolve(client, auth, charge["id"], action="refund_simulated", reason_code="valor_divergente",
                   payment_ref=item["payment_ref"]).json()
    assert done["status"] == "closed" and entry(pix)["status"] == "Pendente"


def test_preparer_cannot_resolve_and_operational_cannot_resolve(pix, client, auth):
    own = prepared(client, auth, role="gestor")
    client.post(f"{BASE}/charges/{own['id']}/approve", headers=auth("admin"), json={"snapshot": own["snapshot"]})
    client.post(f"{BASE}/workers/run", headers=auth("admin"), json={})
    pay(pix, own, amount="149.99")
    client.post(f"{BASE}/workers/run", headers=auth("admin"), json={})
    [item] = client.get(f"{BASE}/exceptions", headers=auth("gestor")).json()["itens"]
    body = dict(action="refund_simulated", reason_code="valor_divergente", payment_ref=item["payment_ref"])
    assert resolve(client, auth, own["id"], role="operacional", **body).status_code == 403
    r = resolve(client, auth, own["id"], role="gestor", **body)
    assert r.status_code == 403 and "independent_resolution_required" in r.text
    assert resolve(client, auth, own["id"], role="admin", **body).status_code == 200


def test_additional_payment_after_paid_keeps_paid_and_needs_refund_decision(pix, client, auth):
    charge = active(client, auth)
    pay(pix, charge)
    pay(pix, charge)
    run = client.post(f"{BASE}/workers/run", headers=auth("admin"), json={}).json()
    assert run["summary"]["inbox"] == {"paid": 1, "additional_payment": 1}
    [item] = client.get(f"{BASE}/exceptions", headers=auth("gestor")).json()["itens"]
    assert item["kind"] == "additional_payment" and item["actions"] == ["refund_simulated"]
    done = resolve(client, auth, charge["id"], action="refund_simulated", reason_code="pagamento_duplicado",
                   payment_ref=item["payment_ref"]).json()
    assert done["status"] == "paid" and done["exceptions"] == [] and entry(pix)["status"] == "Recebido"


def test_uncertain_issue_is_reprocessed_with_same_txid(pix, client, auth):
    charge = prepared(client, auth)
    client.post(f"{BASE}/charges/{charge['id']}/approve", headers=auth("gestor"), json={"snapshot": charge["snapshot"]})
    lab = pix_lab_panel._STATE["lab"]
    assert lab.issue_once(timeout_after_accept=True) == "uncertain"
    [item] = client.get(f"{BASE}/exceptions", headers=auth("gestor")).json()["itens"]
    assert item["kind"] == "issue_uncertain"
    done = resolve(client, auth, charge["id"], action="reprocess", reason_code="falha_tecnica").json()
    assert done["status"] == "active" and done["txid"] == charge["txid"] and done["exceptions"] == []
    with pix.database.transaction() as conn:
        assert execute(conn, "SELECT count(*) FROM pix_lab_psp_charges").scalar_one() == 1


# ------------------------------------------------------------------ workers controlados

def test_workers_pause_single_runner_budget_and_expiry(pix, client, auth):
    lab = pix_lab_panel._STATE.get("lab") or pix_lab_panel._lab()
    assert workers.control(lab)["paused"] is True                       # nasce pausado
    assert workers.run_cycle(lab, actor="lab_worker_cli")["state"] == "paused"   # laço automático respeita
    for i in (1, 2, 3):
        c = prepared(client, auth, f"lab_fin_{i:03}")
        client.post(f"{BASE}/charges/{c['id']}/approve", headers=auth("gestor"), json={"snapshot": c["snapshot"]})
    first = client.post(f"{BASE}/workers/run", headers=auth("admin"), json={"budget": 2}).json()
    assert first["summary"]["issue"] == {"confirmed": 2}                  # orçamento por fila
    ctl = client.post(f"{BASE}/workers/control", headers=auth("admin"), json={"paused": False}).json()
    assert ctl["paused"] is False
    # Um executor por vez: com a trava tomada, o outro volta "busy".
    hold, release = threading.Event(), threading.Event()
    original = lab.issue_once

    def slow():
        hold.set()
        release.wait(5)
        return original()
    lab.issue_once = slow
    t = threading.Thread(target=lambda: workers.run_cycle(lab, actor="lab_worker_cli"))
    t.start()
    hold.wait(5)
    assert workers.run_cycle(lab, actor="lab_worker_cli")["state"] == "busy"
    release.set()
    t.join(10)
    lab.issue_once = original
    later = lab.clock() + timedelta(minutes=20)
    lab.clock = lambda: later
    expired = workers.run_cycle(lab, actor="lab_worker_cli")
    assert expired["summary"]["expired"] == 3                             # ativas vencidas sem pagamento
    summary = workers.control(lab)["last_summary"]
    assert set(summary) == {"issue", "notify", "inbox", "retry", "expired"}   # só contagens


def test_worker_cli_refuses_without_flag(pix_url, monkeypatch):
    env = {**os.environ, "M15_ENV": "dev", "M15_PIX_LAB_DATABASE_URL": pix_url, "M15_PIX_LAB_SIGNING_KEY": KEY,
           "M15_PIX_LAB_WORKERS": "false"}
    core = Path(__file__).resolve().parents[1]
    off = subprocess.run([sys.executable, "-m", "app.pix_lab.worker", "--once"], cwd=core, env=env,
                         capture_output=True, text=True)
    assert off.returncode == 2 and "desligados" in off.stderr
    prod = subprocess.run([sys.executable, "-m", "app.pix_lab.worker", "--once"], cwd=core,
                          env={**env, "M15_PIX_LAB_WORKERS": "true", "M15_ENV": "prod"},
                          capture_output=True, text=True)
    assert prod.returncode != 0 and "Pix lab exige" in prod.stderr
    on = subprocess.run([sys.executable, "-m", "app.pix_lab.worker", "--once", "--budget", "5"], cwd=core,
                        env={**env, "M15_PIX_LAB_WORKERS": "true"}, capture_output=True, text=True)
    assert on.returncode == 0 and '"state": "ran"' in on.stdout
