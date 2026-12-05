#!/usr/bin/env python3
"""Validate the synthetic 11-A plan and price scenarios without contacting any service."""

from __future__ import annotations

import argparse
import json
import re
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

OFFLINE_RUNTIME = {
    "cloud_stage": "simulated",
    "cloud_transport": "simulated",
    "external_callbacks": False,
    "instagram": "simulated",
    "chat": "simulated",
    "llm": "mock",
    "pix": "simulated",
    "mcp": "stdio",
    "external_egress": False,
}
STAGES = ["simulated", "meta_test_number", "pilot_business_7192", "production_1775"]
ORIGINS = {"soprolife": "https://soprolife.example", "eeglife": "https://eeglife.example"}
MCP_TOOLS = ["system_status", "connect_metrics", "soprana_public_knowledge"]
MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
PSPS = ("efi", "asaas", "mercado_pago", "inter")
MANUAL_GATES = (
    "privacy_and_provider_terms", "meta_test_number", "whatsapp_coexistence_7192",
    "instagram_app_review", "chat_owner_and_edge", "llm_provider_and_cost",
    "pix_psp_contract_and_settlement", "mcp_remote_access_review", "operations_slo_and_restore",
)
SLO = {
    "hours": (1, 168), "callbacks": (1, 1_000_000), "ack_p95_ms": (1, 10_000),
    "oldest_outbox_s": (1, 3_600), "error_bps": (0, 10_000),
    "critical_incidents": (0, 0), "cross_tenant": (0, 0), "duplicates": (0, 0),
}
MAX_BYTES = 32 * 1024
CENT = Decimal("0.01")
MEGATOKEN = Decimal(1_000_000)


class InvalidManifest(ValueError):
    """An error code safe to print without logging input values."""


def expect(condition, code):
    if not condition:
        raise InvalidManifest(code)


def fields(value, keys, code):
    expect(isinstance(value, dict) and set(value) == set(keys), code)


def integer(value, lower, upper, code):
    expect(type(value) is int and lower <= value <= upper, code)


def money(value, code, *, maximum=Decimal(1_000_000)):
    expect(isinstance(value, str) and re.fullmatch(r"[0-9]{1,7}(?:\.[0-9]{1,4})?", value), code)
    result = Decimal(value)
    expect(result <= maximum, code)
    return result


def amount(value):
    return str(value.quantize(CENT, rounding=ROUND_HALF_UP))


def check_pilot(plan):
    fields(plan, ("sequence", "pilot_suffix", "production_suffix", "targets", "sample"), "pilot_fields")
    expect(plan["sequence"] == STAGES, "pilot_sequence")
    expect((plan["pilot_suffix"], plan["production_suffix"]) == ("7192", "1775"), "pilot_numbers")
    targets, sample = plan["targets"], plan["sample"]
    fields(targets, SLO, "slo_fields")
    for name, (lower, upper) in SLO.items():
        integer(targets[name], lower, upper, "slo_" + name)
    if sample is None:
        return {"status": "pending", "missed": []}
    fields(sample, SLO, "sample_fields")
    missed = []
    for name in SLO:
        integer(sample[name], 0, 100_000_000, "sample_" + name)
        if name in {"hours", "callbacks"}:
            within_target = sample[name] >= targets[name]
        else:
            within_target = sample[name] <= targets[name]
        if not within_target:
            missed.append(name)
    return {"status": "failed" if missed else "synthetic_passed", "missed": missed}


def llm_scenario(plan):
    fields(plan, ("sdk", "requests", "input_tokens", "output_tokens", "rates"), "llm_fields")
    expect(plan["sdk"] == "anthropic==2.14.0", "llm_sdk_version")
    integer(plan["requests"], 1, 1_000_000, "llm_requests")
    integer(plan["input_tokens"], 1, 100_000, "llm_input_tokens")
    integer(plan["output_tokens"], 1, 2_000, "llm_output_tokens")
    fields(plan["rates"], MODELS, "llm_models")
    costs = {}
    for model in MODELS:
        rate = plan["rates"][model]
        fields(rate, ("input", "output"), "llm_rate_fields")
        input_rate = money(rate["input"], "llm_rate", maximum=Decimal(1_000))
        output_rate = money(rate["output"], "llm_rate", maximum=Decimal(1_000))
        expect(min(input_rate, output_rate) > 0, "llm_rate")
        tokens = plan["input_tokens"] * input_rate + plan["output_tokens"] * output_rate
        costs[model] = amount(Decimal(plan["requests"]) * tokens / MEGATOKEN)
    return costs


def pix_scenario(plan):
    fields(plan, ("settlements", "average_brl", "rates"), "pix_fields")
    integer(plan["settlements"], 1, 1_000_000, "pix_settlements")
    average = money(plan["average_brl"], "pix_average")
    expect(average >= CENT and average == average.quantize(CENT), "pix_average")
    fields(plan["rates"], PSPS, "pix_psps")
    costs = {}
    for psp in PSPS:
        rate = plan["rates"][psp]
        fields(rate, ("fixed_brl", "percent"), "pix_rate_fields")
        if rate["fixed_brl"] is None and rate["percent"] is None:
            costs[psp] = None
            continue
        fixed = money(rate["fixed_brl"], "pix_rate", maximum=Decimal(1_000))
        percent = money(rate["percent"], "pix_rate", maximum=Decimal(100))
        costs[psp] = amount(Decimal(plan["settlements"]) * (fixed + average * percent / 100))
    return costs


def validate(config):
    fields(config, ("schema", "mode", "runtime", "pilot", "chat_origins", "mcp", "llm", "pix"), "manifest_fields")
    expect(type(config["schema"]) is int and config["schema"] == 1 and config["mode"] == "offline_fixture",
           "manifest_offline_only")
    runtime = config["runtime"]
    fields(runtime, OFFLINE_RUNTIME, "runtime_fields")
    for key, value in OFFLINE_RUNTIME.items():
        expect(type(runtime[key]) is type(value) and runtime[key] == value, "runtime_" + key)
    expect(config["chat_origins"] == ORIGINS, "chat_fixture_origins")
    mcp = config["mcp"]
    fields(mcp, ("local_revision", "remote_target", "remote_enabled", "tools"), "mcp_fields")
    expect(mcp["local_revision"] == "2025-11-25" and mcp["remote_target"] == "2026-07-28"
           and mcp["remote_enabled"] is False and mcp["tools"] == MCP_TOOLS, "mcp_read_only_offline")
    return {
        "external_release": "blocked",
        "manual_gates": {gate: "pending" for gate in MANUAL_GATES},
        "pilot_sample": check_pilot(config["pilot"]),
        "llm_usd": llm_scenario(config["llm"]),
        "pix_brl": pix_scenario(config["pix"]),
    }


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        expect(key not in result, "manifest_duplicate_key")
        result[key] = value
    return result


def load_manifest(path):
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    expect(len(raw) <= MAX_BYTES, "manifest_size")
    try:
        return json.loads(raw, object_pairs_hook=unique_object)
    except InvalidManifest:
        raise
    except (ValueError, RecursionError):
        raise InvalidManifest("manifest_json") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="JSON exclusivamente sintético")
    args = parser.parse_args(argv)
    try:
        result = validate(load_manifest(args.manifest))
    except OSError:
        result, exit_code = {"error": "manifest_read"}, 2
    except InvalidManifest as exc:
        result, exit_code = {"error": str(exc)}, 2
    else:
        exit_code = int(result["pilot_sample"]["status"] == "failed")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
