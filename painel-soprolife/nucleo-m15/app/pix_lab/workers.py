"""CONNECT-INTEGRATION-03 — workers CONTROLADOS do laboratório Pix.

Um ciclo consome, com orçamento limitado, as filas do CONNECT-09-C na ordem do fluxo:
emissão (`issue_once`, com lease e mesmo txid), aviso simulado (`notify_once`), inbox
(`process_inbox`), nova tentativa de eventos que aguardavam o PSP e expiração das
cobranças ativas vencidas sem pagamento.

Controles:
- **um executor por vez**: `pg_try_advisory_lock` de sessão; quem não obtém volta `busy`;
- **interruptor persistido** (`pix_lab_worker_control.paused`, nasce `true`): o laço
  automático não roda pausado; o ciclo MANUAL do painel é um ato humano explícito e
  limitado, permitido mesmo pausado;
- **orçamento** por ciclo (1–100 itens por fila) e resumo só com contagens;
- a CLI exige `M15_PIX_LAB_WORKERS=true`, recusa `M15_ENV=prod` e só aceita o banco
  `pix_lab_*` em loopback (validado por `LabDatabase`).
"""
from __future__ import annotations

import json
from collections import Counter

from sqlalchemy import text

from .persistent import PersistentPixLab
from .postgres import execute

LOCK_KEY = 0x50495831          # "PIX1"
MAX_BUDGET = 100


def control(lab: PersistentPixLab) -> dict:
    with lab.database.transaction() as conn:
        row = execute(conn, "SELECT * FROM pix_lab_worker_control WHERE id=1").mappings().one()
    return {k: row[k] for k in ("paused", "changed_by", "changed_at", "last_run_at", "last_run_by", "last_summary")}


def set_paused(lab: PersistentPixLab, paused: bool, actor: str) -> dict:
    with lab.database.transaction() as conn:
        execute(conn, """
            UPDATE pix_lab_worker_control SET paused=:p, changed_by=:a, changed_at=:now WHERE id=1
        """, p=bool(paused), a=actor, now=lab.clock())
    return control(lab)


def _drain(step, budget):
    outcomes = Counter()
    for _ in range(budget):
        result = step()
        if result is None:
            break
        outcomes[result] += 1
    return dict(outcomes)


def run_cycle(lab: PersistentPixLab, *, actor: str, budget: int = 20, manual: bool = False) -> dict:
    budget = max(1, min(int(budget), MAX_BUDGET))
    with lab.database.engine.connect() as holder:
        if not holder.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar_one():
            return {"state": "busy"}
        try:
            if not manual and control(lab)["paused"]:
                return {"state": "paused"}
            summary = {
                "issue": _drain(lab.issue_once, budget),
                "notify": _drain(lab.notify_once, budget),
                "inbox": _drain(lab.process_inbox, budget),
            }
            with lab.database.transaction() as conn:
                waiting = execute(conn, """
                    SELECT event_id FROM pix_lab_inbox WHERE outcome='waiting_provider'
                    AND NOT EXISTS (SELECT 1 FROM pix_lab_resolutions r WHERE r.event_id=pix_lab_inbox.event_id)
                    ORDER BY received_at LIMIT :n
                """, n=budget).scalars().all()
            summary["retry"] = dict(Counter(lab.process_inbox(e) for e in waiting))
            with lab.database.transaction() as conn:
                summary["expired"] = execute(conn, """
                    UPDATE pix_lab_charges c SET status='expired', reason='expired_without_payment'
                    WHERE c.status='active' AND c.expires_at < :now
                      AND NOT EXISTS (SELECT 1 FROM pix_lab_settlements s WHERE s.charge_id=c.id)
                """, now=lab.clock()).rowcount
                execute(conn, """
                    UPDATE pix_lab_worker_control SET last_run_at=:now, last_run_by=:a,
                        last_summary=CAST(:s AS jsonb) WHERE id=1
                """, now=lab.clock(), a=actor, s=json.dumps(summary, sort_keys=True))
            return {"state": "ran", "summary": summary}
        finally:
            holder.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": LOCK_KEY})
            holder.rollback()
