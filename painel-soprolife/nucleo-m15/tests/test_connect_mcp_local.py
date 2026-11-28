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
    class FakeApi:
        def get_json(self, path, params=None):
            return {"itens": [
                {"slug": "faq-publica", "kind": "faq", "version": 3, "state": "published",
                 "label": "Ajuda", "preview": "Conteúdo aprovado", "valid_from": None, "valid_until": None,
                 "author_id": "private-author", "note": "internal"},
                {"slug": "rascunho", "kind": "faq", "version": 4, "state": "draft",
                 "preview": "Não publicar"},
                {"slug": "vencido", "kind": "faq", "version": 1, "state": "published",
                 "preview": "Expirado", "valid_until": "2000-01-01"},
            ]}

    result = LocalMcpServer(FakeApi()).call_tool("soprana_public_knowledge", {})["structuredContent"]
    assert result["facts"] == [{"slug": "faq-publica", "kind": "faq", "version": 3,
                                "label": "Ajuda", "preview": "Conteúdo aprovado",
                                "valid_until": None}]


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
