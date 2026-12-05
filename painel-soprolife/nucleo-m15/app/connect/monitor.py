"""CONNECT-RC-01 — verificação de monitoramento para timer/cron (sem rede, só leitura).

    python -m app.connect.monitor [--json]

Imprime UMA linha por alerta (código, severidade, marca, valor, limiar, responsável) — nunca
conteúdo — e sai com 0 (ok), 1 (aviso) ou 2 (crítico), para o systemd/alertador decidir.
Lê M15_DATABASE_URL e, se o laboratório Pix estiver ligado (fora de prod), o banco Pix.
"""
from __future__ import annotations

import argparse
import json
import sys


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="app.connect.monitor")
    ap.add_argument("--json", action="store_true", help="relatório completo em JSON (agregados)")
    args = ap.parse_args(argv)
    from ..config import get_settings
    from ..db import get_sessionmaker
    from .monitoring import collect_core, collect_pix, report
    s = get_settings()
    daily = s.connect_soprana_llm_daily_tokens if s.connect_soprana_llm_provider != "off" else None
    with get_sessionmaker()() as db:
        try:
            core = collect_core(db, daily_tokens=daily)
        except Exception:
            core = {"availability": {"db": {"ok": False, "latency_ms": None}}, "tenants": {}}
    pix = None
    if s.connect_pix_lab and s.env != "prod" and s.pix_lab_database_url is not None:
        from .monitoring_pix import open_lab
        lab = open_lab(s)
        try:
            pix = collect_pix(lab)
        finally:
            lab.database.close()
    out = report(core, pix)
    if args.json:
        print(json.dumps(out, default=str, sort_keys=True))
    else:
        for a in out["alerts"]:
            print(f"connect.alert code={a['code']} severity={a['severity']} tenant={a['tenant'] or '-'} "
                  f"value={a['value']} threshold={a['threshold']} owner={a['owner']}")
        print(f"connect.monitor status={out['status']} alerts={len(out['alerts'])}")
    return {"ok": 0, "warning": 1, "critical": 2}[out["status"]]


if __name__ == "__main__":
    sys.exit(main())
