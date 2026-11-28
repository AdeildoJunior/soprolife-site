"""CONNECT-INTEGRATION-03 — semente SINTÉTICA do laboratório Pix para a demonstração unificada.

Instala o esquema do laboratório no banco `pix_lab_*` (já migrado pelo Alembic), cria
receitas `lab_fin_*` e monta um caso de cada situação operacional, com os operadores do
núcleo (operacional prepara; gestor aprova):

  aguardando aprovação · na fila (o worker emite) · ativa com QR de teste · paga ·
  parcial · fora da validade (aceitável) · adicional após paga · emissão incerta ·
  evento recebido ainda não processado (o worker processa).

Nada sai da máquina: PSP simulado, chave HMAC de laboratório, QR "NÃO PAGÁVEL".

    M15_DATABASE_URL=… M15_PIX_LAB_DATABASE_URL=… M15_PIX_LAB_SIGNING_KEY=… \\
      python scripts/pix_lab_seed_sintetico.py --preparador operacional@x --aprovador gestor@x
"""
from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select  # noqa: E402

from app.db import get_sessionmaker  # noqa: E402
from app.models import FinancialEntry, User  # noqa: E402
from app.pix_lab.persistent import Operator, PersistentPixLab  # noqa: E402
from app.pix_lab.postgres import LabDatabase, execute  # noqa: E402

VALUES = ["180.00", "95.50", "240.00", "180.00", "120.00", "150.00", "210.00", "99.90", "130.00", "175.00"]


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--preparador", required=True)
    p.add_argument("--aprovador", required=True)
    args = p.parse_args()
    with get_sessionmaker()() as core:
        ids = {e: core.scalar(select(User.id).where(User.email == e)) for e in (args.preparador, args.aprovador)}
    if not all(ids.values()):
        print("usuários sintéticos não encontrados", file=sys.stderr)
        return 2
    db = LabDatabase(os.environ["M15_PIX_LAB_DATABASE_URL"])
    key = os.environ["M15_PIX_LAB_SIGNING_KEY"].encode()
    db.install()
    with db.transaction() as conn:
        if execute(conn, "SELECT count(*) FROM pix_lab_charges").scalar_one():
            print("laboratório Pix já semeado")
            return 0
        for i, value in enumerate(VALUES + ["160.00", "220.00"], start=1):
            tenant = "eeglife" if i > len(VALUES) else "soprolife"
            conn.execute(FinancialEntry.__table__.insert().values(
                id=f"lab_fin_{i:03}", public_code=f"LAB-{i:05}", tipo="receita", moeda="BRL",
                valor=Decimal(value), status="Pendente"))
            execute(conn, "INSERT INTO pix_lab_finance_scope VALUES (:id, :t)", id=f"lab_fin_{i:03}", t=tenant)

    now = datetime.now(timezone.utc)
    prep = Operator("lab_user_" + str(ids[args.preparador]), "soprolife", "prepare")
    appr = Operator("lab_user_" + str(ids[args.aprovador]), "soprolife", "approve")
    lab = PersistentPixLab(db, key)
    past = PersistentPixLab(db, key, clock=lambda: now - timedelta(minutes=40))   # cobrança já vencida

    def charge(entry, which=lab, issue=True, timeout=False):
        cid = which.prepare(prep, entry, VALUES[int(entry[-3:]) - 1], "lab_recipient_soprolife",
                            "lab_idem_seed_" + entry)
        which.approve(appr, cid, which.get(appr, cid)["snapshot"])
        if issue:
            assert which.issue_once(timeout_after_accept=timeout) in ("confirmed", "uncertain")
        return which.get(appr, cid)

    def pay(c, amount, paid_at=None, process=True):
        event, sig = lab.provider.simulate_payment(c["txid"], amount, paid_at=paid_at)
        lab.receive_webhook(event, sig)
        if process:
            lab.process_inbox(event["event_id"])

    lab.prepare(prep, "lab_fin_001", VALUES[0], "lab_recipient_soprolife", "lab_idem_seed_lab_fin_001")
    charge("lab_fin_003")                                    # ativa, com QR de teste
    paid = charge("lab_fin_004"); pay(paid, VALUES[3])       # paga (baixa automática)
    partial = charge("lab_fin_005"); pay(partial, "60.00")   # parcial → revisão
    late = charge("lab_fin_006", which=past)                 # venceu há 15 min
    pay(late, VALUES[5], paid_at=now - timedelta(minutes=10))
    extra = charge("lab_fin_007"); pay(extra, VALUES[6]); pay(extra, VALUES[6])   # adicional após paga
    charge("lab_fin_008", timeout=True)                      # PSP aceitou, resposta perdida
    pending = charge("lab_fin_009"); pay(pending, VALUES[8], process=False)        # o worker processa
    charge("lab_fin_002", issue=False)   # por último: fica na fila e o ciclo do worker emite
    db.close()
    print("laboratório Pix semeado: 9 cobranças sintéticas (simuladas, não pagáveis)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
