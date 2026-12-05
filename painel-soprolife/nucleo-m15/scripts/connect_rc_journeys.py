"""CONNECT-RC-02 — jornadas completas contra a demonstração unificada AO VIVO (dados sintéticos).

    CONNECT_DEMO_SENHA=$(cat <pasta-da-demo>/senha-demo.txt) \\
      python scripts/connect_rc_journeys.py [--api http://127.0.0.1:18016/api/v1] \\
                                            [--commercial http://127.0.0.1:18017]

Pelo caminho HTTP real, com os papéis da demo:
  1 atendimento  operacional assume uma conversa do WhatsApp simulado e responde; o despachante
                 entrega (outbox); a mesma chave de idempotência devolve a mesma mensagem
  2 agendamento  operacional remarca a espirometria do fluxo comercial (reserva canônica)
  3 Soprana      laboratório de redação assistida (provedor mock; nada externo)
  4 Pix          gestor lê exceções; admin roda um ciclo manual dos workers (PSP simulado)
  5 saúde        gestor lê o monitoramento e roda um ensaio de alerta SIMULADO
  6 MCP          servidor MCP local (stdio, só leitura) com o token do gestor: status e métricas
Imprime só estados e contagens — nunca conteúdo, telefone ou nome. Sai 1 se alguma jornada falhar.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import httpx

CORE = Path(__file__).resolve().parents[1]


def token(api, who, senha):
    r = api.post("/auth/token", json={"email": f"{who}@connect.local", "password": senha})
    r.raise_for_status()
    return {"Authorization": "Bearer " + r.json()["token"]}


def ok(name, detail):
    print(f"  ok  {name:<12} {detail}")


def attendance(api, oper):
    inbox = api.get("/connect/inbox", params={"tenant": "soprolife", "limit": 50, "channel": "whatsapp"},
                    headers=oper).json()["itens"]
    candidates = [c for c in inbox if c["state"] in ("awaiting_human", "triage", "new") and not c.get("assigned_to")]
    cid = None
    for c in candidates:              # a semente tem conversas bloqueadas de propósito (opt-out, janela)
        if api.post(f"/connect/conversations/{c['id']}/assign", params={"tenant": "soprolife"},
                    headers=oper).status_code == 200:
            probe = api.get(f"/connect/conversations/{c['id']}", params={"tenant": "soprolife"}, headers=oper).json()
            if not probe.get("blocked") and not probe.get("reply_block"):
                cid = c["id"]
                break
    assert cid, "nenhuma conversa do WhatsApp simulado disponível para resposta"
    key = str(uuid.uuid4())
    body = {"text": "Resposta sintética da jornada RC-02"}
    first = api.post(f"/connect/conversations/{cid}/reply", params={"tenant": "soprolife"}, json=body,
                     headers={**oper, "Idempotency-Key": key})
    if first.status_code != 200:
        raise AssertionError(f"reply {first.status_code} {first.json().get('erro', {}).get('mensagem')}")
    again = api.post(f"/connect/conversations/{cid}/reply", params={"tenant": "soprolife"}, json=body,
                     headers={**oper, "Idempotency-Key": key})
    assert again.json()["message_id"] == first.json()["message_id"], "idempotência da resposta"
    state = first.json()["delivery"]
    for _ in range(40):
        if state == "sent":
            break
        time.sleep(0.5)
        detail = api.get(f"/connect/conversations/{cid}", params={"tenant": "soprolife"}, headers=oper).json()
        mine = [m for m in detail.get("messages", []) if m.get("id") == first.json()["message_id"]]
        state = (mine[0].get("delivery") or {}).get("state", state) if mine else state
    assert state == "sent", f"entrega ficou em {state}"
    ok("atendimento", f"assumida, respondida, entregue pelo outbox (simulado); mesma chave → mesma mensagem")


def scheduling(com, oper):
    leads = com.get("/api/v1/connect/commercial/soprolife/leads", headers=oper).json()
    item = next(i for i in leads["items"] if i["status"] in ("AGENDADO", "REMARCADO"))
    cid = item["conversation_id"]
    when = (datetime.now(timezone.utc) + timedelta(days=5)).replace(hour=13, minute=0, second=0, microsecond=0)
    key = str(uuid.uuid4())
    cmd = {"key": key, "action": "reschedule", "when": when.isoformat()}
    path = f"/api/v1/connect/commercial/soprolife/conversations/{cid}/commands"
    r = com.post(path, json=cmd, headers=oper)
    assert r.status_code == 200, (r.status_code, r.text[:160])
    again = com.post(path, json=cmd, headers=oper)
    first, second = r.json(), again.json()
    assert again.status_code == 200 and second.pop("replayed") is True and first.pop("replayed") is False
    assert first == second, "mesma chave → mesmo recibo"
    st = com.get(f"/api/v1/connect/commercial/soprolife/conversations/{cid}", headers=oper).json()
    assert st, "estado da conversa"
    ok("agendamento", f"espirometria remarcada pela reserva canônica ({first['lead_status']}); repetição devolve o mesmo recibo")


def soprana(api, oper):
    r = api.post("/connect/soprana/lab", params={"tenant": "soprolife"},
                 json={"question": "Como me preparo para a espirometria?", "provider": "llm"}, headers=oper)
    assert r.status_code == 200, (r.status_code, r.text[:160])
    out = r.json()
    ok("soprana", f"laboratório respondeu (modo {out.get('llm', {}).get('mode') or out.get('mode') or 'local'}; nada externo)")


def pix(api, gestor, admin):
    exc = api.get("/connect/pix-lab/exceptions", params={"tenant": "soprolife"}, headers=gestor)
    assert exc.status_code == 200
    run = api.post("/connect/pix-lab/workers/run", params={"tenant": "soprolife"}, json={"budget": 5}, headers=admin)
    assert run.status_code == 200, (run.status_code, run.text[:160])
    ov = api.get("/connect/pix-lab/overview", params={"tenant": "soprolife"}, headers=gestor).json()
    ok("pix", f"{len(exc.json().get('itens', exc.json()))} exceções lidas; ciclo manual rodou; "
              f"{ov['counts'].get('active', 0)} ativas, {ov['counts'].get('review', 0)} em revisão (PSP simulado)")


def health(api, gestor):
    rep = api.get("/connect/monitoring", headers=gestor).json()
    chans = rep["core"]["tenants"]["soprolife"]["channels"] or {}
    assert all(set(m) == {"active"} for m in chans.values()), chans
    drill = api.post("/connect/monitoring/drills/fila_parada", headers=gestor).json()
    assert drill["simulated"] is True and any(a["code"] == "outbox_stalled" for a in drill["alerts"])
    ok("saude", f"estado {rep['status']}, {len(rep['alerts'])} alertas reais; canais {sorted(chans)} ativos; ensaio simulado ok")


def mcp(api_base, gestor):
    env = {**os.environ, "MCP_M15_API_BASE_URL": api_base,
           "MCP_M15_API_BEARER_TOKEN": gestor["Authorization"].split(" ", 1)[1], "MCP_ALLOWED_TENANTS": "soprolife"}
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "system_status", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "connect_metrics", "arguments": {"tenant": "soprolife"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "connect_metrics", "arguments": {"tenant": "eeglife"}}}]
    p = subprocess.run([sys.executable, "-m", "app.mcp_local.server"], cwd=CORE, env=env, timeout=60,
                       input="".join(json.dumps(m) + "\n" for m in msgs), capture_output=True, text=True)
    out = {r["id"]: r for r in map(json.loads, p.stdout.splitlines())}
    assert len(out[2]["result"]["tools"]) == 3
    assert out[3]["result"]["isError"] is False and out[4]["result"]["isError"] is False
    assert out[4]["result"]["structuredContent"]["tenant"] == "soprolife"
    denied = out[5].get("error") or (out[5].get("result") if out[5].get("result", {}).get("isError") else None)
    assert denied, "marca fora da lista recusada"
    ok("mcp", "stdio só leitura: 3 ferramentas, status e métricas da marca; outra marca recusada")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://127.0.0.1:18016/api/v1")
    ap.add_argument("--commercial", default="http://127.0.0.1:18017")
    args = ap.parse_args()
    senha = os.environ.get("CONNECT_DEMO_SENHA")
    if not senha:
        print("Defina CONNECT_DEMO_SENHA (senha-demo.txt da demo).", file=sys.stderr)
        return 2
    failed = 0
    with httpx.Client(base_url=args.api, timeout=30, trust_env=False) as api, \
            httpx.Client(base_url=args.commercial, timeout=30, trust_env=False) as com:
        oper, gestor, admin = (token(api, w, senha) for w in ("operacional", "gestor", "admin"))
        print("Jornadas RC-02 (demonstração sintética):")
        for name, fn in (("atendimento", lambda: attendance(api, oper)), ("agendamento", lambda: scheduling(com, oper)),
                         ("soprana", lambda: soprana(api, oper)), ("pix", lambda: pix(api, gestor, admin)),
                         ("saude", lambda: health(api, gestor)), ("mcp", lambda: mcp(args.api, gestor))):
            try:
                fn()
            except Exception as exc:          # noqa: BLE001 — relata e segue para as demais
                failed += 1
                print(f"  FALHOU {name:<10} {type(exc).__name__}: {str(exc)[:160]}")
    print("TODAS AS JORNADAS OK" if not failed else f"{failed} JORNADA(S) FALHARAM")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
