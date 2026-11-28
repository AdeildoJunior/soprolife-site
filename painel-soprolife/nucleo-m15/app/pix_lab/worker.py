"""CLI dos workers controlados do laboratório Pix (CONNECT-INTEGRATION-03).

    M15_PIX_LAB_WORKERS=true M15_PIX_LAB_DATABASE_URL=… M15_PIX_LAB_SIGNING_KEY=… \\
      python -m app.pix_lab.worker --once            # um ciclo manual (ignora a pausa)
      python -m app.pix_lab.worker --loop --interval 15

O laço respeita o interruptor do painel (pausado por padrão) e para no fim do ciclo
corrente ao receber SIGTERM/SIGINT. A saída tem só contagens.
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import threading

from ..config import get_settings
from .persistent import PersistentPixLab
from .postgres import LabDatabase
from .workers import MAX_BUDGET, run_cycle

ACTOR = "lab_worker_cli"


def build_lab(settings) -> PersistentPixLab:
    database = LabDatabase(settings.pix_lab_database_url.get_secret_value())
    return PersistentPixLab(database, settings.pix_lab_signing_key.get_secret_value().encode())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.pix_lab.worker")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--once", action="store_true")
    mode.add_argument("--loop", action="store_true")
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--budget", type=int, default=20)
    args = parser.parse_args(argv)
    settings = get_settings()          # recusa prod, banco ausente e chave curta
    if not settings.pix_lab_workers:
        print("workers do laboratório Pix desligados (M15_PIX_LAB_WORKERS)", file=sys.stderr)
        return 2
    if not 5 <= args.interval <= 300 or not 1 <= args.budget <= MAX_BUDGET:
        print("intervalo 5–300 s e orçamento 1–%d" % MAX_BUDGET, file=sys.stderr)
        return 2
    lab = build_lab(settings)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        while True:
            result = run_cycle(lab, actor=ACTOR, budget=args.budget, manual=args.once)
            print(json.dumps(result, sort_keys=True), flush=True)
            if args.once or stop.wait(args.interval):
                return 0
    finally:
        lab.database.close()


if __name__ == "__main__":
    raise SystemExit(main())
