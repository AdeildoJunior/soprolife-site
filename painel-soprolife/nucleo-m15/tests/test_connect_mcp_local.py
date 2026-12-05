"""Testes sintéticos do protótipo MCP: RBAC M15 e isolamento por tenant."""

from __future__ import annotations

import json

import pytest

from app.mcp_local.api import ApiError, _validate_base_url
from app.mcp_local.server import LocalMcpServer
from app.mcp_local.server import McpToolError
from tests.test_connect import enabled  # noqa: F401 — habilita Connect só para este teste


class LocalTestApi:
    def __init__(self, client, token):
        self.client = client
        self.token = token
        self.paths = []

    def get_json(self, path, params=None):
        self.paths.append((path, params))
        response = self.client.get("/api/v1" + path, params=params,
                                   headers={"Authorization": f"Bearer {self.token}"} if self.token else {})
        if response.status_code >= 400:
            raise ApiError(response.status_code, "upstream_request_denied")
        return response.json()


def _fresh_token(users, role):
    from app.security import issue_token
    user = users[role]
    return issue_token(user.id, user.password_hash, ttl_minutes=60)


def test_metrics_tool_enforces_existing_manager_rbac(client, users, enabled):
    server = LocalMcpServer(LocalTestApi(client, _fresh_token(users, "operacional")))
    with pytest.raises(McpToolError) as denied:
        server.call_tool("connect_metrics", {"tenant": "soprolife"})
    assert denied.value.status == 403

    manager_api = LocalTestApi(client, _fresh_token(users, "gestor"))
    result = LocalMcpServer(manager_api).call_tool("connect_metrics", {"tenant": "soprolife"})
    assert result["structuredContent"]["tenant"] == "soprolife"
    assert manager_api.paths == [("/connect/metrics", {"tenant": "soprolife"})]


def test_tenant_allowlist_and_backend_brand_permission(client, users, enabled):
    api = LocalTestApi(client, _fresh_token(users, "operacional"))
    server = LocalMcpServer(api, allowed_tenants=("soprolife",))
    with pytest.raises(McpToolError) as local_denial:
        server.call_tool("soprana_public_knowledge", {"tenant": "eeglife"})
    assert local_denial.value.status == 403
    assert api.paths == []  # bloqueado antes de qualquer chamada ao M15

    api = LocalTestApi(client, _fresh_token(users, "operacional"))
    server = LocalMcpServer(api, allowed_tenants=("soprolife", "eeglife"))
    with pytest.raises(McpToolError) as role_denial:
        server.call_tool("soprana_public_knowledge", {"tenant": "eeglife"})
    assert role_denial.value.status == 403
    assert api.paths == [("/connect/soprana/facts", {"tenant": "eeglife"})]


def test_public_knowledge_filters_unpublished_and_private_fields():
    approved = {"tenant": "soprolife", "slug": "horario-publico", "kind": "horario",
                "version": 3, "label": "Atendimento", "preview": "Atendimento das 9h às 17h"}
    public = {key: value for key, value in approved.items() if key != "tenant"}
    row = {**public, "state": "published", "valid_from": None, "valid_until": None,
           "author_id": "private-author", "note": "internal"}

    class FakeApi:
        def get_json(self, path, params=None):
            return {"tenant": "soprolife", "itens": [
                row, dict(row, slug="sem-aprovacao-publica"), dict(row, slug="outra-marca"),
                dict(row, slug="cadastro-alterado", preview="Novo endereço de teste"),
                dict(row, slug="rascunho", state="draft"),
                dict(row, slug="vencido", valid_until="2000-01-01"),
                dict(row, slug="nova-versao", version=4),
            ]}

    catalog = [approved, dict(approved, tenant="eeglife", slug="outra-marca")]
    catalog.extend(dict(approved, slug=slug) for slug in (
        "cadastro-alterado", "rascunho", "vencido", "nova-versao",
    ))
    assert LocalMcpServer(FakeApi()).call_tool("soprana_public_knowledge")["structuredContent"]["facts"] == []
    result = LocalMcpServer(FakeApi(), public_facts=catalog).call_tool("soprana_public_knowledge")
    assert result["structuredContent"] == {"tenant": "soprolife", "facts": [public]}
    assert "private-author" not in result["content"][0]["text"]


@pytest.mark.parametrize("tool", ["connect_metrics", "soprana_public_knowledge"])
@pytest.mark.parametrize("response", [{}, {"tenant": "eeglife"}])
def test_mcp_rejects_missing_or_mismatched_upstream_tenant(tool, response):
    class FakeApi:
        def get_json(self, path, params=None):
            return response

    with pytest.raises(McpToolError, match="upstream_tenant_mismatch"):
        LocalMcpServer(FakeApi()).call_tool(tool, {"tenant": "soprolife"})


def test_public_facts_route_declares_the_authorized_tenant(client, users, enabled):
    api = LocalTestApi(client, _fresh_token(users, "operacional"))
    result = LocalMcpServer(api).call_tool("soprana_public_knowledge")
    assert result["structuredContent"] == {"tenant": "soprolife", "facts": []}


def test_status_is_redacted_and_only_get_endpoints_are_used():
    class FakeApi:
        def __init__(self):
            self.calls = []

        def get_json(self, path, params=None):
            self.calls.append(path)
            return {"status": "ok", "versao": "x", "ambiente": "dev", "banco": "ok",
                    "token": "must-not-leak", "cpf": "must-not-leak"}

    api = FakeApi()
    result = LocalMcpServer(api).call_tool("system_status")["structuredContent"]
    assert result == {"status": "ok", "versao": "x", "ambiente": "dev", "banco": "ok"}
    assert api.calls == ["/health"]
    with pytest.raises(ValueError):
        _validate_base_url("http://example.com/api/v1")


def test_jsonrpc_lists_only_read_tools_and_handles_calls():
    class FakeApi:
        def get_json(self, path, params=None):
            return {"status": "ok", "versao": "x", "ambiente": "dev", "banco": "ok"}

    server = LocalMcpServer(FakeApi())
    init = server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
    assert init["result"]["protocolVersion"] == "2025-11-25"
    listed = server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert {t["name"] for t in listed["result"]["tools"]} == {
        "system_status", "connect_metrics", "soprana_public_knowledge"}
    assert all(t["inputSchema"]["additionalProperties"] is False for t in listed["result"]["tools"])
    call = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                          "params": {"name": "system_status", "arguments": {}}})
    assert json.loads(call["result"]["content"][0]["text"])["status"] == "ok"
