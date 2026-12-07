"""PILOT-FINAL-01 — formulário de governança: rascunho não vale; aprovação humana; prazo finito."""
from __future__ import annotations

import pytest

from app.config import get_settings
from app.connect import privacy_governance as gv
from tests.test_connect import enabled  # noqa: F401
from tests.test_connect_persistence import backend, pg_engine  # noqa: F401

BASE = "/api/v1/connect/privacy"
RET = {"months": 240, "trigger": "ultimo_atendimento", "legal_reference": "REFERENCIA-SINTETICA-1"}


def test_validate_refuses_unknown_indefinite_and_protected_erasure():
    with pytest.raises(gv.GovernanceError) as e:
        gv.validate_draft({"categories": {"fiscal": {"action": "eliminar", "retention": "permanente"},
                                          "inventada": {}}, "extra": 1})
    errs = set(e.value.errors)
    assert {"categories.fiscal.action:protected", "categories.fiscal.retention:indefinite_refused",
            "categories.inventada:unknown", "extra:unknown"} <= errs
    with pytest.raises(gv.GovernanceError) as e:
        gv.validate_draft({"categories": {"clinico": {"retention": {"months": 240, "trigger": "ultimo_atendimento"}}}})
    assert "categories.clinico.retention.legal_reference:required_for_protected" in e.value.errors
    with pytest.raises(gv.GovernanceError) as e:
        gv.validate_draft({"processors": {"Provedor da VPS": {"status": "aprovado"}}})
    assert any("approved_requires" in x for x in e.value.errors)


def test_empty_draft_is_valid_and_changes_nothing():
    clean = gv.validate_draft({})
    base = gv.load_governance()
    eff = gv.apply_draft(base, clean)
    assert eff["controller"] == base["controller"] and gv.pending_decisions(eff) == gv.pending_decisions(base)


def test_http_draft_does_not_apply_until_human_approval(enabled, client, auth, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "connect_persistence", "database")
    before = client.get(f"{BASE}/governance/draft", headers=auth()).json()
    assert before["draft"] is None and "controller:name" in before["pending_decisions"]
    content = {"controller": {"name": "Controlador Fictício"}, "request_deadline_days": 15,
               "categories": {"clinico": {"legal_basis": "BASE-SINTETICA", "retention": RET}}}
    r = client.post(f"{BASE}/governance/draft", json={"content": content}, headers=auth())
    assert r.status_code == 200 and r.json()["status"] == "rascunho"
    rev = r.json()["revision"]
    mid = client.get(f"{BASE}/governance/draft", headers=auth()).json()
    assert mid["draft"]["revision"] == rev and "controller:name" in mid["pending_decisions"]   # rascunho não vale
    assert client.post(f"{BASE}/governance/draft", json={"content": {"x": 1}}, headers=auth()).status_code == 422
    assert client.post(f"{BASE}/governance/draft", json={"content": content},
                      headers=auth("operacional")).status_code == 403
    bad = client.post(f"{BASE}/governance/draft/{rev}/approve", json={"approver_name": "  ", "approval_reference": "x"},
                      headers=auth())
    assert bad.status_code == 422
    ok = client.post(f"{BASE}/governance/draft/{rev}/approve",
                     json={"approver_name": "Responsável Fictício", "approval_reference": "ATA-SINT-01"}, headers=auth())
    assert ok.status_code == 200 and ok.json()["status"] == "aprovada"
    after = client.get(f"{BASE}/governance", headers=auth("operacional")).json()
    assert after["controller"]["name"] == "Controlador Fictício" and after["request_deadline_days"] == 15
    assert after["categories"]["clinico"]["action"] == "reter" and after["approved_revision"]["revision"] == rev
    assert "legal_basis:clinico" not in after["pending_decisions"] and "legal_basis:fiscal" in after["pending_decisions"]
    again = client.post(f"{BASE}/governance/draft/{rev}/approve",
                        json={"approver_name": "Outro Nome", "approval_reference": "ATA-2"}, headers=auth())
    assert again.status_code == 409
