"""Offline preflight and a real stdio exchange with the unchanged MCP server."""

import copy
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.check_connect_external_readiness import InvalidManifest, OFFLINE_RUNTIME, load_manifest, validate

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "connect" / "external_readiness" / "offline.json"
SCRIPT = ROOT / "scripts" / "check_connect_external_readiness.py"


@pytest.fixture
def manifest():
    return load_manifest(FIXTURE)


def cli(path):
    return subprocess.run([sys.executable, str(SCRIPT), str(path)], text=True, capture_output=True, timeout=8)


def test_fixture_is_offline_and_prices_round_in_the_report_only(manifest):
    result = validate(manifest)
    assert result["external_release"] == "blocked"
    assert set(result["manual_gates"].values()) == {"pending"}
    assert result["llm_usd"] == {"claude-haiku-5-5": "2.00", "claude-sonnet-5-5": "40.00", "claude-opus-5-5": "80.00"}
    assert result["pix_brl"] == {"efi": "1428.00", "asaas": "1990.00", "mercado_pago": "1188.00", "inter": None}
    assert json.loads(cli(FIXTURE).stdout) == result


@pytest.mark.parametrize("flag", OFFLINE_RUNTIME)
def test_no_runtime_setting_can_open_egress_or_a_real_mode(manifest, flag):
    current = OFFLINE_RUNTIME[flag]
    manifest["runtime"][flag] = True if current is False else "real"
    with pytest.raises(InvalidManifest, match="^runtime_" + flag + "$"):
        validate(manifest)


def test_read_only_mcp_tenants_and_order_are_checked(manifest):
    cases = [
        ("pilot_sequence", "pilot", "sequence", list(reversed(manifest["pilot"]["sequence"]))),
        ("pilot_numbers", "pilot", "official_number", "+5521999417192"),
        ("mcp_read_only_offline", "mcp", "remote_enabled", True),
        ("mcp_read_only_offline", "mcp", "tools", ["write_patient"]),
        ("chat_fixture_origins", "chat_origins", "soprolife", "https://eeglife.example"),
    ]
    for code, group, key, value in cases:
        candidate = copy.deepcopy(manifest)
        candidate[group][key] = value
        with pytest.raises(InvalidManifest, match="^" + code + "$"):
            validate(candidate)


def test_secret_fields_duplicate_keys_and_malformed_json_are_redacted(manifest, tmp_path):
    path = tmp_path / "fixture.json"
    manifest["runtime"]["api_key"] = "fixture-value-must-not-appear"
    cases = [
        (json.dumps(manifest), "runtime_fields"),
        ('{"schema": 1, "schema": 2}', "manifest_duplicate_key"),
        ('{"fixture-value-must-not-appear":', "manifest_json"),
        (" " * (33 * 1024), "manifest_size"),
    ]
    for value, error in cases:
        path.write_text(value, encoding="utf-8")
        result = cli(path)
        assert result.returncode == 2
        assert json.loads(result.stdout) == {"error": error}
        assert result.stderr == ""


def test_slo_pass_is_synthetic_and_failure_is_nonzero(manifest, tmp_path):
    path = tmp_path / "fixture.json"
    manifest["pilot"]["sample"] = manifest["pilot"]["targets"].copy()
    report = validate(manifest)
    assert report["pilot_sample"] == {"status": "synthetic_passed", "missed": []}
    assert report["external_release"] == "blocked"
    manifest["pilot"]["sample"].update(callbacks=0, cross_tenant=1, duplicates=1, ack_p95_ms=3000)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    result = cli(path)
    assert result.returncode == 1
    assert set(json.loads(result.stdout)["pilot_sample"]["missed"]) == {
        "callbacks", "cross_tenant", "duplicates", "ack_p95_ms",
    }


@pytest.mark.parametrize(("section", "name", "value", "code"), [
    ("llm", "input_tokens", True, "llm_input_tokens"),
    ("llm", "requests", -1, "llm_requests"),
    ("llm", "sdk", "unreviewed", "llm_sdk_version"),
    ("pix", "average_brl", "120.001", "pix_average"),
    ("pix", "settlements", 1.5, "pix_settlements"),
])
def test_numeric_contracts_reject_invalid_projections(manifest, section, name, value, code):
    manifest[section][name] = value
    with pytest.raises(InvalidManifest, match="^" + code + "$"):
        validate(manifest)


def test_critical_slo_may_not_be_weakened(manifest):
    manifest["pilot"]["targets"]["duplicates"] = 1
    with pytest.raises(InvalidManifest, match="^slo_duplicates$"):
        validate(manifest)


def test_local_mcp_stdio_negotiation_permissions_and_public_projection(tmp_path):
    visited = []
    token = "fixture-gestor"

    class FakeM15(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            tenant = parse_qs(parsed.query).get("tenant", [None])[0]
            visited.append((parsed.path, tenant))
            status = 200
            if parsed.path == "/api/v1/health":
                body = {"status": "ok", "ambiente": "fixture", "secret": "discard"}
            elif self.headers.get("Authorization") != f"Bearer {token}":
                status, body = 403, {"detail": "private-detail"}
            elif parsed.path == "/api/v1/connect/metrics":
                body = {"tenant": "soprolife", "conversations": 3, "patient": "discard"}
            elif parsed.path == "/api/v1/connect/soprana/facts":
                body = {"tenant": "soprolife", "itens": [
                    {"slug": "horario", "version": 1, "kind": "horario", "state": "published",
                     "label": "Horário", "preview": "Texto público", "valid_from": None, "valid_until": None},
                    {"slug": "outro", "version": 1, "kind": "horario", "state": "published",
                     "label": "Outro", "preview": "discard"},
                ]}
            else:
                status, body = 404, {}
            raw = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    catalog = tmp_path / "public-fixture.json"
    catalog.write_text(json.dumps([{
        "tenant": "soprolife", "slug": "horario", "version": 1,
        "kind": "horario", "label": "Horário", "preview": "Texto público",
    }]), encoding="utf-8")

    def ask(i, method, params=None):
        message = {"jsonrpc": "2.0", "method": method}
        if i is not None:
            message["id"] = i
        if params is not None:
            message["params"] = params
        return json.dumps(message) + "\n"

    def call(i, tool, **args):
        return ask(i, "tools/call", {"name": tool, "arguments": args})

    with ThreadingHTTPServer(("127.0.0.1", 0), FakeM15) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            env = {"PATH": os.defpath, "PYTHONUTF8": "1",
                   "MCP_M15_API_BASE_URL": f"http://127.0.0.1:{server.server_port}/api/v1",
                   "MCP_PUBLIC_FACTS_FILE": str(catalog), "MCP_ALLOWED_TENANTS": "soprolife"}
            startup = ask(1, "initialize", {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "offline-fixture", "version": "1"},
            }) + ask(None, "notifications/initialized")

            def exchange(messages, bearer=None):
                child_env = {**env, **({"MCP_M15_API_BEARER_TOKEN": bearer} if bearer else {})}
                process = subprocess.run([sys.executable, "-m", "app.mcp_local.server"], cwd=ROOT, env=child_env,
                                         input=startup + messages, text=True, capture_output=True, timeout=12)
                assert process.returncode == 0 and process.stderr == ""
                assert "discard" not in process.stdout and "private-detail" not in process.stdout
                return {obj["id"]: obj for obj in map(json.loads, process.stdout.splitlines())}

            result = exchange(ask(2, "tools/list") + call(3, "system_status") + call(4, "connect_metrics")
                              + call(5, "soprana_public_knowledge") + call(6, "connect_metrics", tenant="eeglife")
                              + call(7, "write_patient"), token)
            assert result[1]["result"]["protocolVersion"] == "2025-11-25"
            assert [tool["name"] for tool in result[2]["result"]["tools"]] == [
                "system_status", "connect_metrics", "soprana_public_knowledge",
            ]
            assert result[3]["result"]["structuredContent"]["status"] == "ok"
            assert result[4]["result"]["structuredContent"]["conversations"] == 3
            assert [fact["slug"] for fact in result[5]["result"]["structuredContent"]["facts"]] == ["horario"]
            assert result[6]["result"]["content"][0]["text"] == "tenant_not_allowed"
            assert result[7]["result"]["isError"] is True
            denied = exchange(call(2, "connect_metrics"))
            assert denied[2]["result"]["content"][0]["text"] == "upstream_request_denied"
            assert all(tenant != "eeglife" for _, tenant in visited)
        finally:
            server.shutdown()
            thread.join(5)
