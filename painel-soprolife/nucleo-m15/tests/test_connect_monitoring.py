"""CONNECT-RC-01 — monitoramento e alertas do 11-A (filas, falhas, disponibilidade, consumo,
pagamentos em revisão). Somente agregados: nenhum conteúdo, telefone ou nome sai."""
from __future__ import annotations

from datetime import date, timedelta
import json

import pytest
from sqlalchemy import update

from app.connect import monitor as monitor_cli
from app.connect.monitoring import ACTIONS, DEFAULTS, collect_core, collect_pix, evaluate, report, thresholds
from app.models import FinancialEntry, SopranaLLMUsage
from app.pix_lab.workers import run_cycle, set_paused
from tests import test_connect_persistence as tp
from tests import test_pix_lab_postgres as tpx
from tests.test_connect import BASE, enabled  # noqa: F401
from tests.test_connect_integration_04 import _queued, pix, pix_db  # noqa: F401
from tests.test_connect_persistence import Clock, pg, pg_engine  # noqa: F401
from tests.test_connect_security_01 import PHONE, contact
from tests.test_pix_lab_postgres import APPROVER
from tests.test_soprana_learning import T0


def codes(alerts):
    return {a.code for a in alerts}


def core(**tenant):
    base = {"conversations": {"open": 0, "awaiting_human": 0, "urgent_open": 0, "oldest_unanswered_s": None},
            "outbox": {"by_state": {}, "oldest_due_s": None, "needs_human": 0, "lease_expired": 0},
            "parked_statuses": {"active": 0, "expired": 0},
            "llm": {"tokens_today": 0, "daily_tokens": None, "budget_pct": None, "requests": 0, "rejected": 0,
                    "fallbacks": 0}}
    for k, v in tenant.items():
        base[k] = {**base[k], **v}
    return {"availability": {"db": {"ok": True, "latency_ms": 1.0}}, "tenants": {"soprolife": base}}


# ------------------------------------------------------------------ avaliação (pura)

def test_quiet_system_has_no_alert():
    assert report(core())["status"] == "ok" and report(core())["alerts"] == []


@pytest.mark.parametrize("data, code, severity", [
    ({"conversations": {"awaiting_human": 20}}, "queue_backlog", "warning"),
    ({"conversations": {"oldest_unanswered_s": 31 * 60}}, "unanswered_too_long", "warning"),
    ({"conversations": {"urgent_open": 1}}, "urgent_open", "critical"),
    ({"outbox": {"oldest_due_s": 121}}, "outbox_stalled", "critical"),
    ({"outbox": {"by_state": {"failed": 1}}}, "outbox_failed", "warning"),
    ({"outbox": {"by_state": {"uncertain": 1}, "needs_human": 1}}, "outbox_uncertain", "critical"),
    ({"outbox": {"lease_expired": 1}}, "outbox_lease_expired", "warning"),
    ({"parked_statuses": {"expired": 1}}, "status_parked_expired", "warning"),
    ({"llm": {"budget_pct": 85.0}}, "llm_budget_high", "warning"),
    ({"llm": {"budget_pct": 100.0}}, "llm_budget_closed", "critical"),
    ({"llm": {"rejected": 2}}, "llm_rejected", "warning"),
])
def test_each_signal_raises_its_alert_with_owner_and_runbook_action(data, code, severity):
    alerts = evaluate(core(**data), limits=dict(DEFAULTS))
    hit = [a for a in alerts if a.code == code]
    assert len(hit) == 1 and hit[0].severity == severity and hit[0].tenant == "soprolife"
    assert hit[0].owner and hit[0].action.startswith("R")


def test_database_down_and_slow():
    down = {"availability": {"db": {"ok": False, "latency_ms": None}}, "tenants": {}}
    assert report(down)["status"] == "critical" and codes(evaluate(down)) == {"db_unavailable"}
    slow = core()
    slow["availability"]["db"]["latency_ms"] = 900
    assert codes(evaluate(slow, limits=dict(DEFAULTS))) == {"db_slow"}


def test_pix_signals():
    p = {"ok": True, "worker": {"paused": False, "last_run_s": 5000},
         "tenants": {"soprolife": {"review": 2, "uncertain": 1, "exceptions": 3, "backlog": {},
                                   "oldest_inbox_s": 400}}}
    assert codes(evaluate(core(), p, dict(DEFAULTS))) == {
        "pix_review", "pix_uncertain", "pix_exceptions", "pix_inbox_stalled", "pix_worker_stale"}
    assert codes(evaluate(core(), {"ok": False})) == {"pix_unavailable"}
    paused = {**p, "worker": {"paused": True, "last_run_s": None}, "tenants": {}}
    assert [(a.code, a.severity) for a in evaluate(core(), paused)] == [("pix_worker_paused", "info")]
    assert report(core(), paused)["status"] == "ok"                         # informativo não acende


def test_thresholds_from_environment_and_invalid_values_keep_the_default():
    th = thresholds({"M15_CONNECT_ALERT_OUTBOX_DUE_AGE_S": "30", "M15_CONNECT_ALERT_URGENT_OPEN": "abc"})
    assert th["OUTBOX_DUE_AGE_S"] == 30 and th["URGENT_OPEN"] == DEFAULTS["URGENT_OPEN"]
    assert set(ACTIONS) >= {a for a in ACTIONS}                               # todo código tem ação


def test_tenant_scope_hides_other_brand():
    data = core(conversations={"urgent_open": 1})
    data["tenants"]["eeglife"] = data["tenants"]["soprolife"]
    out = report(data, tenants=("soprolife",))
    assert set(out["core"]["tenants"]) == {"soprolife"}
    assert {a["tenant"] for a in out["alerts"]} == {"soprolife"}


# ------------------------------------------------------------------ coleta real (PostgreSQL)

def test_collect_from_real_tables_detects_stalled_outbox_and_budget(pg):
    engine, Sessions = pg
    s = Sessions()
    clock = Clock(T0)
    contact(s, clock)                                       # entrega em retry_wait, vencida há 10 min
    s.add(SopranaLLMUsage(tenant="soprolife", day=clock.at.date(), provider="mock", requests=3,
                          input_tokens=700, output_tokens=200, fallbacks=0, rejected=1))
    s.commit()
    data = collect_core(Sessions(), now=clock.at, daily_tokens=1000)
    so = data["tenants"]["soprolife"]
    assert data["availability"]["db"]["ok"] and so["outbox"]["by_state"]["retry_wait"] == 1
    assert so["outbox"]["oldest_due_s"] >= 120 and so["llm"]["budget_pct"] == 90.0
    got = codes(evaluate(data, limits=dict(DEFAULTS)))
    assert {"outbox_stalled", "llm_budget_high", "llm_rejected"} <= got
    assert data["tenants"]["eeglife"]["outbox"]["by_state"] == {}            # isolamento por marca
    text = json.dumps(report(data), default=str)
    for leak in (PHONE, PHONE.lstrip("+"), "Pessoa Sintética", "Mensagem sintética"):
        assert leak not in text                                              # só agregados


def test_collect_pix_review_uncertain_and_worker(pix):  # noqa: F811
    _, db, lab = pix
    cid = _queued(lab)
    assert lab.issue_once(timeout_after_accept=True) == "uncertain"
    data = collect_pix(lab)
    assert data["tenants"]["soprolife"]["uncertain"] == 1 and data["worker"]["paused"] is True
    with db.transaction() as conn:
        conn.execute(update(FinancialEntry).where(FinancialEntry.id == tpx.ENTRY).values(status="Cancelado"))
    lab.reconcile(APPROVER, cid)
    set_paused(lab, False, "lab_user_admin")
    run_cycle(lab, actor="lab_user_admin", budget=2)
    data = collect_pix(lab)
    so = data["tenants"]["soprolife"]
    assert (so["review"], so["uncertain"]) == (1, 0) and so["exceptions"] >= 1
    assert data["worker"]["paused"] is False and data["worker"]["last_run_s"] < 60
    assert {"pix_review", "pix_exceptions"} <= codes(evaluate(core(), data, dict(DEFAULTS)))


# ------------------------------------------------------------------ API e CLI

def test_api_requires_manager_and_scopes_brand(enabled, client, auth):  # noqa: F811
    assert client.get(BASE + "/monitoring", headers=auth("operacional")).status_code == 403
    g = client.get(BASE + "/monitoring", headers=auth("gestor"))
    assert g.status_code == 200 and set(g.json()["core"]["tenants"]) == {"soprolife"}
    a = client.get(BASE + "/monitoring", headers=auth("admin")).json()
    assert set(a["core"]["tenants"]) == {"soprolife", "eeglife"} and a["status"] == "ok"
    assert a["pix"] is None                                                    # laboratório desligado


def test_api_is_absent_while_connect_is_disabled(client, auth):
    assert client.get(BASE + "/monitoring", headers=auth("admin")).status_code == 404


def test_cli_exit_code_follows_the_worst_alert(monkeypatch, capsys):
    calls = {"status": None}

    def fake(core_, pix_=None, limits=None, tenants=None):
        return {"status": calls["status"], "alerts": [
            {"code": "outbox_stalled", "severity": "critical", "tenant": "soprolife", "value": 200,
             "threshold": 120, "owner": "técnico"}] if calls["status"] == "critical" else []}
    monkeypatch.setattr("app.connect.monitoring.report", fake)
    monkeypatch.setattr("app.connect.monitoring.collect_core", lambda db, **k: {})
    for status, code in (("ok", 0), ("warning", 1), ("critical", 2)):
        calls["status"] = status
        assert monitor_cli.main([]) == code
    out = capsys.readouterr().out
    assert "connect.alert code=outbox_stalled severity=critical tenant=soprolife" in out
