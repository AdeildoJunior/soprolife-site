"""CONNECT-SOPRANA-COPILOT — copiloto interno: permissões do usuário, só leitura, preparo para humano."""
import asyncio
import json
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
             "agenda da semana": "agenda", "abc": None,
             "exames sem laudo": "laudos_pendentes", "repasses do mês": "repasses"}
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


def test_prepared_followup_writes_nothing_until_signed_confirmation(enabled, client, auth, person):  # noqa: F811
    h = auth("operacional")
    before = client.get("/api/v1/followups", headers=auth()).json()
    out = ask(client, h, "criar retorno em 2 dias").json()
    act = out["action"]
    assert act["method"] == "POST" and act["path"] == "/followups" and act["requires"] == ["patient_person_id"]
    assert client.get("/api/v1/followups", headers=auth()).json() == before        # preparar não grava
    conf = URL + "/confirm"
    # Campo a mais, outro usuário, token adulterado: recusados.
    bad = client.post(conf, json={"token": act["token"], "fill": {"patient_person_id": person["id"], "x": "1"}}, headers=h)
    assert bad.json()["code"] == "copilot_action_fields_mismatch"
    other = client.post(conf, json={"token": act["token"], "fill": {"patient_person_id": person["id"]}},
                        headers=auth("gestor"))
    assert other.json()["code"] == "copilot_action_other_user"
    forged = act["token"].split(".")[0] + "." + act["token"].split(".")[1][::-1]
    assert client.post(conf, json={"token": forged, "fill": {"patient_person_id": person["id"]}},
                       headers=h).json()["code"] == "copilot_action_invalid"
    ok = client.post(conf, json={"token": act["token"], "fill": {"patient_person_id": person["id"]}}, headers=h).json()
    assert ok["status"] == 201, ok
    again = client.post(conf, json={"token": act["token"], "fill": {"patient_person_id": person["id"]}}, headers=h)
    assert again.json()["code"] == "copilot_action_already_used"                  # uso único


def test_context_references_and_crm_contact_choices(enabled, client, auth, person):  # noqa: F811
    h = auth("operacional")
    found = ask(client, h, "buscar Pessoa Teste").json()
    rec = found["records"][0]
    assert rec["id"] == person["id"] and rec["section"] == "central-cadastros"
    ctx = {"last_tool": "buscar_pessoa", "records": [{"id": rec["id"], "label": rec["label"]}]}
    hist = client.post(URL, json={"question": "linha do tempo dele", "context": ctx}, headers=h).json()
    assert hist["tool"] == "historico_pessoa" and hist["status"] == 200
    prep = client.post(URL, json={"question": "registrar contato com o primeiro", "context": ctx}, headers=h).json()
    act = prep["action"]
    assert act["body"]["person_id"] == person["id"] and act["choices"]["resultado"][0] == "contato_realizado"
    two = {"records": [{"id": "a" * 8, "label": "A"}, {"id": "b" * 8, "label": "B"}]}
    amb = client.post(URL, json={"question": "linha do tempo dele", "context": two}, headers=h).json()
    assert len(amb["clarify_records"]) == 2 and "action" not in amb
    bad = client.post(URL + "/confirm", json={"token": act["token"], "fill": {"resultado": "apagar_tudo"}}, headers=h)
    assert bad.json()["code"] == "copilot_action_choice_invalid"
    # "e os atrasados?" reaproveita a ferramenta anterior.
    follow = client.post(URL, json={"question": "e os de hoje?", "context": {"last_tool": "retornos"}}, headers=h).json()
    assert follow["tool"] == "retornos"


def test_ambiguity_asks_and_user_choice_resolves(enabled, client, auth):  # noqa: F811
    h = auth("gestor")
    amb = ask(client, h, "lucro dos exames").json()
    assert {o["tool"] for o in amb["clarify"]} >= {"financeiro", "exames"}
    chosen = client.post(URL, json={"question": "lucro dos exames", "tool": "exames"}, headers=h).json()
    assert chosen["tool"] == "exames" and chosen["interpreter"] == "escolha do usuário"


def test_new_read_tools_respect_roles_and_minimize(enabled, client, auth):  # noqa: F811
    for q, tool in (("exames sem laudo", "laudos_pendentes"), ("relatório de laudos do ano", "relatorio_laudos"),
                    ("exames de espirometria", "exames"), ("indicadores do crm", "crm_indicadores"),
                    ("histórico de contatos", "crm_historico")):
        out = ask(client, auth("operacional"), q).json()
        assert out["tool"] == tool and out["status"] in (200, 503), (q, out)   # 503 = módulo desligado no teste
    assert ask(client, auth("operacional"), "repasses").json()["status"] == 403
    assert ask(client, auth("gestor"), "lançamentos").json()["status"] == 200
    data = cp.minimize({"itens": [{"id": "1", "nome": "X", "cpf": "1", "telefone": "2", "observacao": "y",
                                   "nested": {"email": "e", "status": "ok"}}] * 12})
    assert data["itens"][0] == {"id": "1", "nome": "X", "nested": {"status": "ok"}} and data["itens_omitidos"] == 2


def test_llm_interpreter_structured_masked_and_falls_back(monkeypatch):
    seen = []

    def hostile(req):
        seen.append(req)
        return json.dumps({"tool": "preparar_followup", "args": {"when": "x", "path": "/admin/usuarios"}})
    interp = cp.LLMInterpreter(cp.MockToolLLM(hostile))
    tools, args, via = interp.choose("buscar CPF 123.456.789-00 de fulano@x.com", {})
    assert via == "local (fallback)" and tools[0].name == "buscar_pessoa"      # argumento extra ⇒ inválido
    assert "123" not in seen[0]["question"] and "@" not in seen[0]["question"]
    assert set(seen[0]) == {"question", "last_tool", "tools"}                    # nunca dados de registros
    good = cp.LLMInterpreter(cp.MockToolLLM())
    tools, args, via = good.choose("financeiro do ano", {})
    assert via == "mock" and tools[0].name == "financeiro" and args == {"period": "ano"}
    from app.config import Settings
    interp, note = cp.interpreter_for(Settings(_env_file=None, connect_soprana_copilot_interpreter="external"))
    assert interp.name == "local" and note == "copilot_interpreter_blocked"


def test_institutional_draft_refuses_without_published_source(enabled, client, auth):  # noqa: F811
    out = ask(client, auth("gestor"), "rascunho sobre horario de funcionamento do sabado").json()
    assert "action" not in out and "Não redijo sem fonte" in out["answer"]


def test_tools_listing_reflects_role(enabled, client, auth):  # noqa: F811
    tools = {t["name"]: t for t in client.get(URL + "/tools", headers=auth("operacional")).json()["tools"]}
    assert tools["financeiro"]["available"] is False and tools["indicadores"]["available"] is True
    assert {t["kind"] for t in tools.values()} == {"consulta", "preparar"}


def test_copilot_closed_when_connect_disabled(client, auth):
    assert ask(client, auth(), "resumo").status_code == 404


def test_operational_brand_info_and_pending_panorama(enabled, client, auth):  # noqa: F811
    """SOPRANA-OPERATIONAL-01 — marca só com conteúdo publicado; panorama herda as permissões."""
    assert cp.route("pendências operacionais").name == "pendencias_operacionais"
    assert cp.route("o que dizemos sobre a eeglife").name == "info_marca"
    assert cp.route("pendências de hoje").name == "pendencias"
    info = ask(client, auth("operacional"), "o que dizemos sobre preparo").json()
    assert info["tool"] == "info_marca" and "inventado" in info["answer"]                # base vazia: não inventa
    op = ask(client, auth("operacional"), "pendências operacionais").json()
    assert op["tool"] == "pendencias_operacionais" and "Atendimento (Connect)" in op["omitted"]   # gestor-only
    names = {i["item"] for i in op["data"]["itens"]}
    assert "Pendências do painel" in names
    ge = ask(client, auth("gestor"), "pendências operacionais").json()
    assert "Atendimento (Connect)" not in ge["omitted"]
    assert cp._count({"itens": [1, 2]}) == 2 and cp._count({"total": 7}) == 7 and cp._count("x") is None
