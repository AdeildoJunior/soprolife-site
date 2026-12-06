"""SOPRANA-OPERATIONAL-01 — orçamento mensal, consumo por finalidade, custo, alertas e copiloto externo.

Somente transporte SIMULADO (`httpx2.MockTransport`) e dados sintéticos. Nenhuma chamada real.
"""
from __future__ import annotations

from datetime import date
import json

import pytest
from pydantic import SecretStr

from app.config import Settings
from app.connect import copilot as cp
from app.connect.llm import (AnthropicProvider, Budget, UsageLedger, cost_usd, monthly_ceiling, parse_prices,
                             usage_summary)
from tests.test_connect_persistence import backend, pg, pg_engine  # noqa: F401

D1, D2, D_NEXT_MONTH = date(2026, 12, 6), date(2026, 12, 7), date(2027, 1, 2)


def test_monthly_ceiling_blocks_even_with_daily_room(backend):
    _, _, sessions = backend
    s = sessions()
    b = Budget(s, daily=1000, monthly=1500)
    assert b.reserve("soprolife", D1, 900)
    assert not b.reserve("soprolife", D1, 200)                   # diário
    assert b.reserve("soprolife", D2, 600)                        # 900 + 600 = 1500 no mês
    assert not b.reserve("soprolife", D2, 1)                      # mensal esgotado
    assert b.used("soprolife", D2) == 600                         # a reserva diária foi desfeita
    assert b.reserve("soprolife", D_NEXT_MONTH, 900)              # mês novo
    assert b.reserve("eeglife", D2, 900)                          # marca separada
    assert not Budget(s, daily=1000, monthly=0).reserve("eeglife", D2, 1)   # 0 = fechado
    b.refund("soprolife", D2, 600)
    st = b.status("soprolife", D2)
    assert st["month_reserved"] == 900 and st["within_ceiling"]
    s.commit()


def test_usage_by_purpose_cost_and_alerts(backend):
    _, _, sessions = backend
    s = sessions()
    led = UsageLedger(s)
    led.record("soprolife", D1, "external", requests=2, input_tokens=1_000_000, output_tokens=100_000)
    led.record("soprolife", D1, "external", "copiloto", requests=1, input_tokens=500_000, output_tokens=0)
    Budget(s, 1000, 10_000).reserve("soprolife", D1, 850)
    s.commit()
    prices = parse_prices("modelo-a=4:20; modelo-b=1:5; quebrado=x:1")
    out = usage_summary(s, "soprolife", days=7, today=D1, daily_budget=1000, monthly_budget=10_000,
                        alert_percent=80, prices=prices, models={"atendimento": "modelo-a", "copiloto": "modelo-b"})
    by = {r["purpose"]: r for r in out["by_purpose"]}
    assert by["atendimento"]["cost_usd"] == 6.0 and by["copiloto"]["cost_usd"] == 0.5
    assert out["month_cost_usd"] == 6.5 and out["cost_known"]
    assert [p["provider"] for p in out["providers"]] == ["external"]            # compatível: agregado por provedor
    assert out["alert"] == {"day": "alerta", "month": "ok", "level": "alerta"}
    unknown = usage_summary(s, "soprolife", days=7, today=D1, daily_budget=1000, prices={},
                            models={"atendimento": "modelo-a"})
    assert unknown["cost_known"] is False and unknown["alert"]["month"] == "sem_teto"
    assert "quebrado" not in prices


def test_monthly_usd_ceiling_is_conservative_and_closes_without_price():
    s = Settings(_env_file=None, connect_soprana_llm_provider="external", connect_soprana_llm_external_model="m",
                 connect_soprana_llm_monthly_tokens=10_000_000, connect_soprana_llm_monthly_usd=20.0,
                 connect_soprana_llm_prices="m=4:20")
    assert monthly_ceiling(s) == 1_000_000                       # 20 USD / (20 USD por milhão)
    no_price = Settings(_env_file=None, connect_soprana_llm_provider="external",
                        connect_soprana_llm_external_model="m", connect_soprana_llm_monthly_usd=20.0)
    assert monthly_ceiling(no_price) == 0                         # sem preço ⇒ teto em dinheiro FECHA
    assert monthly_ceiling(Settings(_env_file=None, connect_soprana_llm_monthly_tokens=0)) is None
    assert cost_usd({"m": (4, 20)}, "m", 1000, 1000) == 0.024


def test_copilot_external_uses_budget_purpose_and_falls_back_locally(pg):
    import httpx2
    _, sessions = pg
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        q = json.loads(body["messages"][0]["content"])
        assert "11987654321" not in q["question"]                # dígitos mascarados antes de sair
        return httpx2.Response(200, json={"id": "m", "type": "message", "role": "assistant", "model": "mc",
                                          "content": [{"type": "text", "text": '{"tool": null, "args": {}}'}],
                                          "stop_reason": "end_turn", "usage": {"input_tokens": 30, "output_tokens": 5}})
    settings = Settings(_env_file=None, connect_soprana_copilot_interpreter="external",
                        connect_soprana_llm_external_model="ma", connect_soprana_llm_external_model_copiloto="mc",
                        connect_soprana_llm_daily_tokens=100_000, connect_soprana_llm_monthly_tokens=0,
                        connect_soprana_llm_external_api_key=SecretStr("sk-sintetica"))
    interp, note = cp.interpreter_for(settings, tenant="eeglife", sessionmaker=sessions,
                                      transport=httpx2.MockTransport(handler))
    assert note is None and interp.name == "external"
    tools, args, used = interp.choose("agenda de hoje do 11987654321", {})
    assert used == "local (fallback)" and seen[0]["model"] == "mc"            # null ⇒ roteador local decide
    assert seen[0]["output_config"]["format"]["schema"]["properties"]["tool"]
    s = sessions()
    out = usage_summary(s, "eeglife", days=1, today=interp.provider.clock().date(), daily_budget=100_000)
    by = {(r["provider"], r["purpose"]): r for r in out["by_purpose"]}
    assert by[("external", "copiloto")]["requests"] == 1 and by[("external", "copiloto")]["input_tokens"] == 30
    assert usage_summary(s, "soprolife", days=1, today=interp.provider.clock().date(),
                         daily_budget=100_000)["by_purpose"] == []            # marca isolada

    # Orçamento esgotado ⇒ nenhuma chamada a mais, roteador local responde.
    tight = settings.model_copy(update={"connect_soprana_llm_daily_tokens": 0})
    interp2, _ = cp.interpreter_for(tight, tenant="eeglife", sessionmaker=sessions,
                                    transport=httpx2.MockTransport(handler))
    n = len(seen)
    _, _, used2 = interp2.choose("agenda de hoje", {})
    assert used2 == "local (fallback)" and len(seen) == n and interp2.provider.last_reason == "llm_budget_exhausted"


def test_copilot_external_stays_blocked_without_simulated_transport():
    interp, note = cp.interpreter_for(Settings(_env_file=None, connect_soprana_copilot_interpreter="external",
                                               connect_soprana_llm_external_api_key=SecretStr("sk-sintetica")))
    assert interp.name == "local" and note == "copilot_interpreter_blocked"
    with pytest.raises(Exception):
        AnthropicProvider(SecretStr("sk-sintetica"))                         # sem transporte simulado: recusa


def test_synthetic_homologation_script_runs_offline_and_refuses_real():
    import importlib.util
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "scripts" / "soprana_llm_homologacao.py"
    spec = importlib.util.spec_from_file_location("homolog", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--json"]) == 0                       # simulado, nenhum vazamento para o provedor
    assert mod.main(["--real"]) == 3                       # bloqueado: nada é chamado
