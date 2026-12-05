"""MCP 2025-11-25 stdio host com ferramentas locais exclusivamente GET/read-only."""

from __future__ import annotations

import json
import math
import sys
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from .api import ApiError, M15ApiClient
from .public_facts import TENANTS, public_catalog, published_public_facts
from ..connect.contracts import ConversationState, HandoffReason

PROTOCOL_VERSION = "2025-11-25"


class McpToolError(Exception):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status
        self.code = code


TOOLS = [
    {"name": "system_status", "description": "Saúde resumida da API e do banco M15 local.",
     "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False}},
    {"name": "connect_metrics", "description": "Métricas agregadas do Connect para uma marca autorizada.",
     "inputSchema": {"type": "object", "properties": {"tenant": {"type": "string", "enum": ["soprolife", "eeglife"]}},
                      "additionalProperties": False}},
    {"name": "soprana_public_knowledge", "description": "Fatos aprovados e vigentes publicados pela Soprana.",
     "inputSchema": {"type": "object", "properties": {"tenant": {"type": "string", "enum": ["soprolife", "eeglife"]}},
                      "additionalProperties": False}},
]


def _counts(data, keys):
    if not isinstance(data, dict):
        return {}
    return {key: data[key] for key in keys if type(data.get(key)) is int and data[key] >= 0}


def _metrics(raw, tenant):
    data = {"tenant": tenant, **_counts(raw, ("conversations", "urgent_open"))}
    for field, enum in (("by_state", ConversationState), ("handoffs_by_reason", HandoffReason)):
        data[field] = _counts(raw.get(field), (item.value for item in enum))
    median = raw.get("median_first_human_reply_s")
    if median is None or (type(median) in (int, float) and 0 <= median <= sys.maxsize and math.isfinite(median)):
        data["median_first_human_reply_s"] = median
    return data


class LocalMcpServer:
    def __init__(self, api=None, allowed_tenants: tuple[str, ...] = ("soprolife",), *, public_facts=()):
        if not allowed_tenants or not set(allowed_tenants) <= TENANTS:
            raise ValueError("invalid MCP tenant allowlist")
        self.api = api or M15ApiClient()
        self.allowed_tenants = frozenset(allowed_tenants)
        self.public_facts = public_catalog(public_facts)
        self._calls = defaultdict(deque)

    def _rate_limit(self, scope: str) -> None:
        now = time.monotonic()
        calls = self._calls[scope]
        while calls and calls[0] <= now - 60:
            calls.popleft()
        if len(calls) >= 60:
            raise McpToolError(429, "rate_limit_exceeded")
        calls.append(now)

    def call_tool(self, name: str, arguments: dict | None = None) -> dict:
        args = {} if arguments is None else arguments
        try:
            if not isinstance(args, dict):
                raise McpToolError(400, "invalid_arguments")
            if name == "system_status":
                if args:
                    raise McpToolError(400, "invalid_arguments")
                self._rate_limit("system")
                raw = self.api.get_json("/health")
                data = {key: raw.get(key) for key in ("status", "versao", "ambiente", "banco")}
            elif name in {"connect_metrics", "soprana_public_knowledge"}:
                if set(args) - {"tenant"}:
                    raise McpToolError(400, "invalid_arguments")
                tenant = args.get("tenant", "soprolife")
                if not isinstance(tenant, str) or tenant not in self.allowed_tenants:
                    raise McpToolError(403, "tenant_not_allowed")
                self._rate_limit(tenant)
                path = "/connect/metrics" if name == "connect_metrics" else "/connect/soprana/facts"
                raw = self.api.get_json(path, {"tenant": tenant})
                if not isinstance(raw, dict) or raw.get("tenant") != tenant:
                    raise McpToolError(502, "upstream_tenant_mismatch")
                if name == "connect_metrics":
                    data = _metrics(raw, tenant)
                else:
                    today = datetime.now(timezone.utc).date()
                    data = {"tenant": tenant, "facts": published_public_facts(
                        tenant, raw.get("itens"), self.public_facts, today)}
            else:
                raise McpToolError(404, "tool_not_found")
        except ApiError as exc:
            raise McpToolError(exc.status, exc.code) from None
        return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}],
                "structuredContent": data, "isError": False}

    def handle(self, message: dict) -> dict | None:
        request_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}
        if method == "notifications/initialized":
            return None
        try:
            if method == "initialize":
                result = {"protocolVersion": PROTOCOL_VERSION,
                          "capabilities": {"tools": {"listChanged": False}},
                          "serverInfo": {"name": "soprolife-connect-local-readonly", "version": "0.1.0"}}
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                try:
                    result = self.call_tool(params.get("name", ""), params.get("arguments", {}))
                except McpToolError as exc:
                    result = {"content": [{"type": "text", "text": exc.code}], "isError": True}
            else:
                return {"jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32601, "message": "Method not found"}}
            return {"jsonrpc": "2.0", "id": request_id, "result": result} if request_id is not None else None
        except McpToolError as exc:
            code = -32602 if exc.status == 400 else (-32601 if exc.status == 404 else -32003)
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": code, "message": exc.code}}

    def serve(self, source: TextIO = sys.stdin, sink: TextIO = sys.stdout) -> None:
        for line in source:
            try:
                message = json.loads(line)
                response = self.handle(message)
            except (json.JSONDecodeError, TypeError, AttributeError):
                response = {"jsonrpc": "2.0", "id": None,
                            "error": {"code": -32700, "message": "Parse error"}}
            if response is not None:
                sink.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
                sink.flush()


def main() -> None:
    import os
    tenants = tuple(t.strip() for t in os.getenv("MCP_ALLOWED_TENANTS", "soprolife").split(",") if t.strip())
    manifest = os.getenv("MCP_PUBLIC_FACTS_FILE")
    entries = json.loads(Path(manifest).read_text(encoding="utf-8")) if manifest else ()
    LocalMcpServer(allowed_tenants=tenants, public_facts=entries).serve()


if __name__ == "__main__":
    main()
