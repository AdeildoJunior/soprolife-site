"""CONNECT-SOPRANA-COPILOT — copiloto interno: permissões do usuário, só leitura, preparo para humano."""
import asyncio
from datetime import date

import pytest

from app.connect import copilot as cp
from tests.test_connect import enabled  # noqa: F401

URL = "/api/v1/connect/soprana/copilot"


def ask(client, h, q, **params):
    return client.post(URL, json={"question": q}, headers=h, params=params)


def test_router_maps_portuguese_requests():
    cases = {"Qual o resumo geral?": "indicadores", "pendências de hoje": "pendencias",
             "retornos atrasados": "retornos", "Buscar Paciente 001": "buscar_pessoa",
             "como está o financeiro?": "financeiro", "rascunho sobre preparo": "rascunho_institucional",
             "criar retorno para amanhã": "preparar_followup", "métricas do funil": "funil",
             "agenda da semana": "agenda", "abc": None}
    for q, name in cases.items():
        assert (cp.route(q).name if cp.route(q) else None) == name, q
    assert cp._due("em 3 dias", date(2026, 11, 29)) == date(2026, 12, 2)


def test_copilot_never_writes_even_if_asked():
    c = cp.Copilot(app=None, headers={"Authorization": "x", "X-Evil": "y"}, tenant="soprolife")
    assert set(c.headers) == {"Authorization"}                       # só a credencial do próprio usuário
    with pytest.raises(PermissionError):
        asyncio.run(c._call("POST", "/followups", json={}))
    with pytest.raises(PermissionError):
        asyncio.run(c._call("DELETE", "/pessoas/x"))


def test_reads_use_the_users_own_permissions(enabled, client, auth, person):  # noqa: F811
    r = ask(client, auth("operacional"), "resumo geral")
    assert r.status_code == 200 and r.json()["tool"] == "indicadores" and r.json()["status"] == 200
    found = ask(client, auth("operacional"), "buscar Pessoa Teste").json()
    assert found["tool"] == "buscar_pessoa" and found["status"] == 200
    # Financeiro exige gestor na rota existente: o copiloto herda a recusa.
    fin = ask(client, auth("operacional"), "como está o financeiro").json()
    assert fin["status"] == 403 and "permissão" in fin["answer"]
    assert ask(client, auth("gestor"), "como está o financeiro").json()["status"] == 200
    assert ask(client, auth("leitura"), "resumo geral").status_code == 403          # copiloto exige operacional
    assert client.post(URL, json={"question": "resumo"}).status_code == 401


def test_prepared_followup_writes_nothing(enabled, client, auth):  # noqa: F811
    before = client.get("/api/v1/followups", headers=auth()).json()
    out = ask(client, auth("operacional"), "criar retorno em 2 dias").json()
    assert out["action"]["method"] == "POST" and out["action"]["path"] == "/followups"
    assert "patient_person_id" in out["action"]["requires"]
    assert client.get("/api/v1/followups", headers=auth()).json() == before


def test_institutional_draft_refuses_without_published_source(enabled, client, auth):  # noqa: F811
    out = ask(client, auth("gestor"), "rascunho sobre horario de funcionamento do sabado").json()
    assert "action" not in out and "Não redijo sem fonte" in out["answer"]


def test_tools_listing_reflects_role(enabled, client, auth):  # noqa: F811
    tools = {t["name"]: t for t in client.get(URL + "/tools", headers=auth("operacional")).json()["tools"]}
    assert tools["financeiro"]["available"] is False and tools["indicadores"]["available"] is True
    assert {t["kind"] for t in tools.values()} == {"consulta", "preparar"}


def test_copilot_closed_when_connect_disabled(client, auth):
    assert ask(client, auth(), "resumo").status_code == 404
