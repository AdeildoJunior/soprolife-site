"""CONNECT-SOPRANA-KNOWLEDGE — contas independentes, janela de 24 h, mapa de capacidades e laboratório.

Somente identificadores fictícios (o telefone oficial é institucional e público); nenhum valor de configuração aparece nas respostas.
"""
from datetime import datetime, timedelta, timezone
import json

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.connect import knowledge_map as km
from app.connect.soprana_homologation.http import COOKIE, create_app
from tests.test_connect import BASE, enabled  # noqa: F401

T0 = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)
IDS = {"test": ("100000000001", "200000000001", "+5521000000001"),
       "prod": ("100000000003", "200000000003", "+5521998901775")}


def _settings(**over):
    base = dict(connect_cloud_test_waba_id=IDS["test"][0], connect_cloud_test_phone_number_id=IDS["test"][1],
                connect_cloud_test_display_phone=IDS["test"][2],
                connect_cloud_prod_waba_id=IDS["prod"][0], connect_cloud_prod_phone_number_id=IDS["prod"][1],
                connect_cloud_prod_display_phone=IDS["prod"][2])
    base.update(over)
    return Settings(_env_file=None, **base)


def _by_stage(report):
    return {a["stage"]: a for a in report["accounts"]}


def test_two_accounts_configured_independent_and_only_simulation_authorized(monkeypatch):
    monkeypatch.setattr(km, "AUTHORIZED_UP_TO", "simulated")          # build congelado (trava rebaixada)
    rep = km.transition(_settings())
    acc = _by_stage(rep)
    assert list(acc) == ["meta_test_number", "official_homologation_1775"]          # sem etapa 7192
    assert acc["official_homologation_1775"]["shared_with"] == ["production_1775"]
    assert [a["configured"] for a in acc.values()] == [True, True] and rep["independent"]
    assert not any(a["build_authorized"] for a in acc.values()) and rep["authorized_up_to"] == "simulated"
    dump = json.dumps(rep)
    assert not any(v.lstrip("+") in dump for t in IDS.values() for v in t)        # nunca identificadores


def test_accounts_refuse_shared_number_or_wrong_suffix():
    acc = _by_stage(km.transition(_settings(connect_cloud_prod_phone_number_id=IDS["test"][1])))
    assert acc["official_homologation_1775"]["problem"] == "account_not_independent"
    # Só o número oficial exato: nem o antigo 7192, nem outro final 1775.
    for other in ("+5521999417192", "+5521000001775"):
        acc = _by_stage(km.transition(_settings(connect_cloud_prod_display_phone=other)))
        assert acc["official_homologation_1775"]["problem"] == "account_number_mismatch"
    # A WABA de teste da Meta pode ser a mesma do app; o número, nunca.
    acc = _by_stage(km.transition(_settings(connect_cloud_test_waba_id=IDS["prod"][0])))
    assert acc["meta_test_number"]["configured"] and acc["official_homologation_1775"]["configured"]
    acc = _by_stage(km.transition(Settings(_env_file=None)))
    assert {a["problem"] for a in acc.values()} == {"account_not_configured"}


def test_history_window_states_and_blocks():
    assert km.history_window(None, T0)["state"] == "not_onboarded"
    w = km.history_window(T0, T0 + timedelta(hours=2))
    assert w["state"] == "open" and w["remaining_minutes"] == 22 * 60
    assert w["ready_to_request"] is False                                  # importação segue não autorizada
    assert set(w["blocks"]) == {"coexistence_history_import_not_authorized", "official_homologation_not_authorized"}
    assert km.history_window(T0, T0 + timedelta(hours=20))["state"] == "closing"
    late = km.history_window(T0.replace(tzinfo=None), T0 + timedelta(hours=24, minutes=1))
    assert late["state"] == "expired" and "history_window_expired_requires_new_onboarding" in late["blocks"]
    assert km.history_window(T0, T0 + timedelta(hours=30), requested=True)["state"] == "requested"


def test_capabilities_reuse_existing_routes_and_never_send_sensitive(client):
    paths = {getattr(r, "path", "") for r in client.app.routes}
    caps = km.capabilities()
    for m in caps["modules"]:
        for r in m["routes"]:
            assert "/api/v1" + r in paths, (m["module"], r)
        assert m["soprana"] in ("consulta", "rascunho", "nunca")
        if m["data"] in ("clinico", "financeiro"):
            assert m["soprana"] == "nunca", m["module"]
    from app.mcp_local.server import TOOLS
    assert {m["mcp"] for m in caps["modules"] if m["mcp"]} <= {t["name"] for t in TOOLS}
    assert len({m["module"] for m in caps["modules"]}) == len(caps["modules"])


def test_readiness_route_is_gestor_only(enabled, client, auth):  # noqa: F811
    assert client.get(BASE + "/knowledge/readiness", headers=auth("operacional")).status_code == 403
    body = client.get(BASE + "/knowledge/readiness", headers=auth("gestor")).json()
    assert set(body) == {"transition", "history_window", "capabilities"}
    assert body["history_window"]["state"] == "not_onboarded"


KEY = "k" * 40


def _lab(public=True):
    origin = "https://demo.exemplo.ts.net:10444"
    return TestClient(create_app(object(), 18925, public_origin=origin if public else None,
                                 entry_key=KEY if public else None), base_url=origin)


def test_lab_behind_edge_requires_entry_key_and_https():
    with pytest.raises(ValueError):
        create_app(object(), 18925, public_origin="http://demo.exemplo.ts.net:10444", entry_key=KEY)
    with pytest.raises(ValueError):
        create_app(object(), 18925, public_origin="https://demo.exemplo.ts.net:10444", entry_key="curta")
    c = _lab()
    assert c.get("/").status_code == 403 and c.get("/?k=errada").status_code == 403
    r = c.get("/?k=" + KEY)
    assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower()
    assert c.cookies.get(COOKIE)
    assert c.get("/").status_code == 200                                    # cookie da execução basta
    # POST de outra origem continua recusado.
    r = c.post("/api/turn", json={}, headers={"x-soprana-lab": "1", "origin": "https://outra.ts.net"})
    assert r.status_code == 403
    assert _lab(public=False).get("/").status_code == 403                  # sem origem pública: só loopback
