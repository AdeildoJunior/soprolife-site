"""Baixa sintética no modelo canônico, em banco SQLite privado e descartável."""

from datetime import datetime
from decimal import Decimal
from threading import Lock
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from ..models import FinancialEntry
from .lab import LedgerEntry, exact_amount


class SyntheticFinancialLedger:
    def __init__(self, entries: list[LedgerEntry]):
        if len({entry.id for entry in entries}) != len(entries):
            raise ValueError("duplicate synthetic financial entry")
        if any(not entry.id.startswith("lab_fin_") for entry in entries):
            raise ValueError("synthetic financial entries required")
        self._tenants = {entry.id: entry.tenant for entry in entries}
        self._lock = Lock()
        self._engine = create_engine(
            "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
        )
        try:
            FinancialEntry.__table__.create(self._engine)
            with Session(self._engine) as session, session.begin():
                session.add_all([
                    FinancialEntry(id=entry.id, public_code=f"LAB-{index:08}",
                                   tipo="receita", valor=exact_amount(entry.amount),
                                   moeda="BRL", status=entry.status)
                    for index, entry in enumerate(entries, start=1)
                ])
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        self._engine.dispose()

    def get_entry(self, entry_id: str) -> LedgerEntry | None:
        row = self.canonical_entry(entry_id)
        if row is None:
            return None
        return LedgerEntry(row.id, self._tenants[row.id], row.valor, row.status)

    def canonical_entry(self, entry_id: str) -> FinancialEntry | None:
        with self._lock, Session(self._engine) as session:
            return session.get(FinancialEntry, entry_id)

    def mark_pix_paid(self, entry_id: str, tenant: str, amount: Decimal, paid_at: datetime) -> bool:
        if self._tenants.get(entry_id) != tenant:
            return False
        received_on = paid_at.astimezone(ZoneInfo("America/Sao_Paulo")).date()
        with self._lock, Session(self._engine) as session, session.begin():
            result = session.execute(
                update(FinancialEntry)
                .where(FinancialEntry.id == entry_id, FinancialEntry.tipo == "receita",
                       FinancialEntry.status == "Pendente", FinancialEntry.valor == amount,
                       FinancialEntry.moeda == "BRL")
                .values(status="Recebido", forma_pagamento="Pix", data_recebimento=received_on)
            )
            return result.rowcount == 1
