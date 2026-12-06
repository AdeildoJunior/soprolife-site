"""SOPRANA-OPERATIONAL-01 — Central de Privacidade: solicitações, retenção protegida, versões e governança.
Somente dados sintéticos."""
from __future__ import annotations

import copy

import pytest

from app.config import get_settings
from app.connect import privacy_governance as gv
from app.models import Person, PrivacyRequest
from tests.test_connect import enabled  # noqa: F401
from tests.test_connect_persistence import backend, pg_engine  # noqa: F401

BASE = "/api/v1/connect/privacy"


def gov(**cats):
    g = gv.load_governance()
    g = copy.deepcopy(g)
    for k, v in cats.items():
        g["categories"][k].update(v)
    return g


def test_protected_categories_cannot_be_configured_for_erasure(tmp_path):
    import json
    raw = json.loads(gv.GOVERNANCE.read_text())
    raw["categories"]["fiscal"]["action"] = "eliminar"
    raw["categories"]["clinico"]["action"] = "eliminar"
    f = tmp_path / "g.json"
    f.write_text(json.dumps(raw))
    g = gv.load_governance(f)
    assert g["categories"]["fiscal"]["action"] == "reter" and g["categories"]["clinico"]["action"] == "reter"
    raw["categories"]["crm"]["action"] = "apagar_tudo"
    f.write_text(json.dumps(raw))
    with pytest.raises(gv.GovernanceError, match="governance_action_invalid"):
        gv.load_governance(f)


def test_plan_requires_human_legal_basis_before_motivated_answer():
    inv = {"counts": {"fiscal": 2, "clinico": 1, "financeiro": 0, "consentimentos": 1, "atendimento": 3, "crm": 0},
           "conversations": ["c1", "c2", "c3"]}
    p = gv.plan_for(gv.load_governance(), "eliminacao", inv)
    assert not p["ready"] and {"legal_basis:fiscal", "legal_basis:clinico", "legal_basis:consentimentos"} <= set(
        p["missing_decisions"])
    assert "legal_basis:financeiro" not in p["missing_decisions"]          # sem registros, nada a decidir
    ok = gv.plan_for(gov(fiscal={"legal_basis": "DEFINIDA-PELO-JURIDICO"},
                         clinico={"legal_basis": "DEFINIDA-PELO-JURIDICO"},
                         consentimentos={"legal_basis": "DEFINIDA-PELO-JURIDICO"}), "eliminacao", inv)
    assert ok["ready"] and ok["conversations"] == ["c1", "c2", "c3"]
    assert gv.plan_for(gv.load_governance(), "acesso", inv)["ready"]       # acesso sempre responde


def _person(s):
    from tests import test_connect_persistence as tp
    return s.get(Person, tp.person(s))


def test_request_lifecycle_erasure_keeps_protected_and_revokes(backend):
    _, _, sessions = backend
    s = sessions()
    person = _person(s)
    g = gov(consentimentos={"legal_basis": "DEFINIDA-PELO-JURIDICO"})
    req = gv.open_request(s, g, tenant="soprolife", kind="eliminacao", person_id=person.id, subject_ref=None,
                          origin="pedido_por_email", requester="titular", user_id="u1")
    assert req.status == "em_analise" and req.plan["ready"]                 # nada protegido registrado ainda
    erased, revoked = [], []
    out = gv.decide(s, g, req, user_id="u2", erase=erased.append, revoke=lambda: revoked.append(1) or ["lembretes"])
    assert out["status"] == "atendida" and out["executed"]["revoked"] == ["lembretes"]
    with pytest.raises(gv.GovernanceError, match="request_closed"):
        gv.decide(s, g, req, user_id="u2")
    with pytest.raises(gv.GovernanceError, match="subject_required"):
        gv.open_request(s, g, tenant="soprolife", kind="acesso", person_id=None, subject_ref=None,
                        origin="outro", requester="titular", user_id="u1")
    s.commit()


def test_pending_legal_decision_blocks_closing(backend, monkeypatch):
    _, _, sessions = backend
    s = sessions()
    person = _person(s)
    real = gv.inventory
    monkeypatch.setattr(gv, "inventory", lambda *a, **k: {**real(*a, **k), "counts": {
        **real(*a, **k)["counts"], "fiscal": 1}})
    req = gv.open_request(s, gv.load_governance(), tenant="soprolife", kind="eliminacao", person_id=person.id,
                          subject_ref=None, origin="outro", requester="titular", user_id="u1")
    assert req.status == "pendente_decisao_juridica"
    with pytest.raises(gv.GovernanceError, match="pendente_decisao_juridica"):
        gv.decide(s, gv.load_governance(), req, user_id="u2", erase=lambda c: pytest.fail("não apaga"))
    g = gov(fiscal={"legal_basis": "DEFINIDA-PELO-JURIDICO", "retention": "DEFINIDA"})
    out = gv.decide(s, g, req, user_id="u2", erase=lambda c: None, revoke=lambda: [])
    assert out["status"] == "atendida_parcial"
    assert out["retained"] == [{"category": "fiscal", "legal_basis": "DEFINIDA-PELO-JURIDICO",
                                "retention": "DEFINIDA"}]
    s.commit()


def test_policy_version_flow_needs_human_approval_and_publish_flag():
    class Row:
        status, approved_by_name, approval_reference, approved_at, approved_by_user = "rascunho", None, None, None, None
        content, created_by, published_at = {"policy_url": None}, "u1", None
    r = Row()
    with pytest.raises(gv.GovernanceError, match="policy_transition_invalid"):
        gv.transition(r, "publicada", user_id="u1")
    gv.transition(r, "em_revisao", user_id="u1")
    with pytest.raises(gv.GovernanceError, match="approval_requires_name_and_reference"):
        gv.transition(r, "aprovada", user_id="u2", approver_name=" ")
    gv.transition(r, "aprovada", user_id="u2", approver_name="Responsável Fictício", approval_reference="ATA-SINT-1",
                  policy_url="https://exemplo.invalid/politica")
    with pytest.raises(gv.GovernanceError, match="policy_publish_disabled"):
        gv.transition(r, "publicada", user_id="u2")
    gv.transition(r, "publicada", user_id="u2", publish_enabled=True)
    assert r.status == "publicada" and r.published_at


def test_http_governance_requests_and_versions(enabled, client, auth, monkeypatch):  # noqa: F811
    monkeypatch.setattr(get_settings(), "connect_persistence", "database")
    g = client.get(f"{BASE}/governance", headers=auth("operacional")).json()
    assert set(g["protected"]) == {"fiscal", "clinico"} and "request_deadline_days" in g["pending_decisions"]
    assert any(x.startswith("processor:") for x in g["pending_decisions"])
    r = client.post(f"{BASE}/requests", headers=auth("operacional"),
                    json={"kind": "acesso", "subject_ref": "a" * 32, "origin": "pedido_no_canal"})
    assert r.status_code == 200 and r.json()["status"] == "em_analise"
    rid = r.json()["id"]
    assert client.get(f"{BASE}/requests", headers=auth("operacional")).json()["items"][0]["id"] == rid
    assert client.get(f"{BASE}/requests/{rid}", headers=auth("operacional"), params={"tenant": "eeglife"}).status_code in (403, 404)
    assert client.post(f"{BASE}/requests/{rid}/refresh", headers=auth("operacional")).status_code == 403
    assert client.post(f"{BASE}/requests", headers=auth("leitura"),
                       json={"kind": "acesso", "subject_ref": "a" * 32, "origin": "outro"}).status_code == 403
    content = {"brand_name": "SoproLife", "assistant_name": "Soprana", "summary": ["x"], "full_text": ["y"],
               "purposes": {k: {"version": "1"} for k in ("atendimento", "lembretes", "marketing", "aprendizado_ia")}}
    v = client.post(f"{BASE}/policy-versions", headers=auth("gestor"), json={"version": "2027.1", "content": content})
    assert v.status_code == 200 and v.json()["status"] == "rascunho"
    vid = v.json()["id"]
    assert client.post(f"{BASE}/policy-versions", headers=auth("gestor"),
                       json={"version": "2027.1", "content": content}).status_code == 409
    tr = lambda role, **b: client.post(f"{BASE}/policy-versions/{vid}/transition", headers=auth(role), json=b)
    assert tr("gestor", target="em_revisao").status_code == 200
    assert tr("gestor", target="aprovada", approver_name="X", approval_reference="Y").status_code == 403
    assert tr("admin", target="aprovada", approver_name="Responsável Fictício", approval_reference="ATA-SINT",
              policy_url="https://exemplo.invalid/p").status_code == 200
    pub = tr("admin", target="publicada")
    assert pub.status_code == 409 and "policy_publish_disabled" in pub.text
    assert client.get(f"{BASE}/policy-versions", headers=auth("operacional")).json()["publish_enabled"] is False
