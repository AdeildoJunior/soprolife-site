"""PostgreSQL storage and simulated PSP for CONNECT-09-C."""

import hashlib
import hmac
import json
import re
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from .lab import PixLabError, exact_amount

TOKEN = re.compile(r"[A-Za-z0-9_-]{1,64}")


def reference(value: str, prefix: str) -> str:
    if not isinstance(value, str) or not value.startswith(prefix) or not TOKEN.fullmatch(value):
        raise PixLabError("invalid_lab_reference", 400)
    return value


def json_text(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def digest(data) -> str:
    return hashlib.sha256(json_text(data).encode()).hexdigest()


def execute(conn, sql, **params):
    return conn.execute(text(sql), params)


class LabDatabase:
    def __init__(self, url: str):
        target = make_url(url)
        if (target.drivername != "postgresql+psycopg" or target.host not in {"127.0.0.1", "::1"}
                or not target.port or target.query
                or not re.fullmatch(r"pix_lab_[a-z0-9_]+", target.database or "")):
            raise ValueError("Pix lab requires an explicit loopback PostgreSQL database named pix_lab_*")
        self.engine = create_engine(target, pool_pre_ping=True, hide_parameters=True)

    @contextmanager
    def transaction(self):
        with self.engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL search_path TO public, pg_temp")
            yield conn

    def install(self):
        with self.transaction() as conn:
            conn.exec_driver_sql(Path(__file__).with_name("schema.sql").read_text())

    def close(self):
        self.engine.dispose()


class PostgresSimulatedProvider:
    def __init__(self, database: LabDatabase, signing_key: bytes):
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("Pix lab signing key must have at least 32 bytes")
        self.database = database
        self._key = signing_key

    def sign(self, event: dict) -> str:
        return hmac.new(self._key, json_text(event).encode(), "sha256").hexdigest()

    def issue(self, charge, *, authorize, timeout_after_accept=False):
        with self.database.transaction() as conn:
            blocked = authorize(conn)
            if blocked is not None:
                return blocked
            execute(conn, """
                INSERT INTO pix_lab_psp_charges (txid, account, amount)
                VALUES (:txid, :account, :amount) ON CONFLICT (txid) DO NOTHING
            """, txid=charge["txid"], account="pix-lab-" + charge["tenant"], amount=charge["amount"])
        if timeout_after_accept:
            raise TimeoutError("simulated timeout after independent commit")
        return None

    def simulate_payment(self, txid, amount, *, paid_at: datetime | None = None, payment_ref=None):
        value = exact_amount(amount)
        ref = reference(payment_ref or "lab_e2e_" + uuid4().hex, "lab_e2e_")
        explicit_time = paid_at is not None
        paid_at = paid_at or datetime.now(timezone.utc)
        if paid_at.utcoffset() is None:
            raise PixLabError("payment_timestamp_invalid", 400)
        with self.database.transaction() as conn:
            account = execute(conn, "SELECT account FROM pix_lab_psp_charges WHERE txid=:txid FOR UPDATE",
                              txid=txid).scalar_one_or_none()
            if account is None:
                raise PixLabError("provider_charge_not_found", 404)
            event = dict(event_id="lab_evt_" + uuid4().hex, txid=txid, account=account, amount=str(value),
                         currency="BRL", payment_ref=ref, paid_at=paid_at.isoformat())
            result = execute(conn, """
                INSERT INTO pix_lab_psp_payments (txid, payment_ref, event)
                VALUES (:txid, :ref, CAST(:event AS jsonb)) ON CONFLICT (txid, payment_ref) DO NOTHING
                RETURNING event
            """, txid=txid, ref=ref, event=json_text(event)).scalar_one_or_none()
            if result is None:
                result = execute(conn, """
                    SELECT event FROM pix_lab_psp_payments WHERE txid=:txid AND payment_ref=:ref
                """, txid=txid, ref=ref).scalar_one()
                if result["amount"] != str(value) or (
                        explicit_time and datetime.fromisoformat(result["paid_at"]) != paid_at):
                    raise PixLabError("provider_payment_reference_conflict")
        return result, self.sign(result)
