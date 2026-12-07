"""PILOT-FINAL-01 — Anthropic só em homologação sintética, pausa imediata, guarda de dados pessoais
e situação consolidada das integrações. Nada sai da máquina."""
from __future__ import annotations

import json

import pytest

from app.config import get_settings
from app.connect import llm
from app.connect.integrations import integrations
from tests.test_connect import BASE, enabled  # noqa: F401


def test_external_stays_blocked_in_this_build(monkeypatch):
    # Homologação: só o script sintético; atendimento ("external" em LLM_AUTHORIZED) segue fechado.
    assert llm.LLM_EXTERNAL_AUTHORIZED_UP_TO == "homologation_synthetic" and "external" not in llm.LLM_AUTHORIZED
    assert not llm.external_stage_allows("pilot")
    with pytest.raises(llm.LLMRefused, match="llm_provider_not_authorized"):
        llm.AnthropicProvider("sk-sintetica", "modelo-x")                       # atendimento
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "env", "prod")
    with pytest.raises(llm.LLMRefused, match="llm_homologation_refused_in_prod"):
        llm.AnthropicProvider("sk-sintetica", "modelo-x", homologation=True)
    monkeypatch.setattr(llm, "LLM_EXTERNAL_AUTHORIZED_UP_TO", "blocked")      # build congelado
    monkeypatch.setattr(get_settings(), "env", "dev")
    with pytest.raises(llm.LLMRefused, match="llm_provider_not_authorized"):
        llm.AnthropicProvider("sk-sintetica", "modelo-x", homologation=True)


def test_pii_guard_blocks_before_any_call():
    import httpx2
    calls = []
    t = httpx2.MockTransport(lambda r: calls.append(1) or httpx2.Response(500))
    p = llm.AnthropicProvider("sk-sintetica", "modelo-x", transport=t, max_retries=0)
    req = llm.LLMRequest(system="s", user="termos: valor; CPF 000.000.000-00", max_output_tokens=50, refs=())
    with pytest.raises(llm.LLMRefused, match="llm_payload_pii_blocked"):
        p.complete(req)
    assert calls == []


def test_pause_file(tmp_path, monkeypatch):
    s = get_settings()
    f = tmp_path / "pausa"
    monkeypatch.setattr(s, "connect_soprana_llm_pause_file", f)
    assert not llm.paused(s)
    f.touch()
    assert llm.paused(s)


def test_homologation_script_simulated_report_and_real_refused(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("homolog", Path(__file__).resolve().parents[1] / "scripts" /
                                                  "soprana_llm_homologacao.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    out = tmp_path / "r.md"
    assert mod.main(["--prices", "modelo-x=1:2", "--model", "modelo-x", "--report", str(out)]) == 0
    text = out.read_text()
    assert "Vazamentos para o provedor: nenhum" in text and "SIMULADA" in text
    assert mod.main(["--real"]) == 3
    assert mod.main(["--max-total-tokens", "999999"]) == 2
    pause = tmp_path / "p"
    pause.touch()
    monkeypatch.setenv("M15_CONNECT_SOPRANA_LLM_PAUSE_FILE", str(pause))
    rows = mod.run(mod.AnthropicProvider("sk-s", "modelo-x", transport=mod.simulated_transport(), max_retries=0),
                   {}, "modelo-x", 1000, str(pause))
    assert all(r["resultado"].startswith("pausado") for r in rows)


def test_integrations_status_has_no_secrets(monkeypatch):
    s = get_settings()
    from pydantic import SecretStr
    monkeypatch.setattr(s, "connect_soprana_llm_external_api_key", SecretStr("sk-segredo-sintetico-123"))
    items = {i["id"]: i for i in integrations(s)}
    assert set(items) == {"whatsapp", "instagram", "webchat", "anthropic", "pix", "webhooks"}
    assert "sk-segredo" not in json.dumps(items)
    assert items["whatsapp"]["sequence"] == ["meta_test_number", "official_homologation_1775", "production_1775"]
    assert "falta_credencial" not in items["anthropic"]["pending"]
    assert items["instagram"]["authorized_up_to"] == "homologation"


def test_api_monitoring_includes_integrations_and_pause(enabled, client, auth, monkeypatch, tmp_path):
    r = client.get(f"{BASE}/monitoring", headers=auth("gestor"))
    assert r.status_code == 200 and {i["id"] for i in r.json()["integrations"]} >= {"anthropic", "webhooks"}
    assert client.post(f"{BASE}/soprana/llm/pause", headers=auth()).status_code == 409   # sem arquivo configurado
    f = tmp_path / "var" / "soprana-llm.PAUSADO"
    monkeypatch.setattr(get_settings(), "connect_soprana_llm_pause_file", f)
    assert client.post(f"{BASE}/soprana/llm/pause", headers=auth("gestor")).status_code == 403
    assert client.post(f"{BASE}/soprana/llm/pause", headers=auth()).json() == {"paused": True} and f.exists()
    ai = next(i for i in client.get(f"{BASE}/monitoring", headers=auth("gestor")).json()["integrations"]
              if i["id"] == "anthropic")
    assert ai["state"] == "pausado" and ai["pause"]["path"].endswith("/resume")
    assert client.post(f"{BASE}/soprana/llm/resume", headers=auth()).json() == {"paused": False} and not f.exists()
