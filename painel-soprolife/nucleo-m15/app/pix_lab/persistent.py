"""Opt-in Pix lab. All application and provider state is synthetic."""

import hmac
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import update

from ..models import FinancialEntry
from .lab import PixLabError, _qr_svg_for_text, exact_amount
from .postgres import LabDatabase, PostgresSimulatedProvider, digest, execute, json_text, reference

CHARGE_FIELDS = ("id", "tenant", "financial_entry_id", "amount", "destination", "snapshot",
                 "status", "reason", "txid", "expires_at", "prepared_by", "approved_by", "approved_at")
PSP_MATCH = """
    SELECT 1 FROM pix_lab_psp_charges WHERE txid=:txid AND account=:account AND amount=:amount
"""


@dataclass(frozen=True)
class Operator:
    identity: str
    tenant: str
    role: str

    def __post_init__(self):
        reference(self.identity, "lab_user_")
        if self.tenant not in {"soprolife", "eeglife"} or self.role not in {"prepare", "approve"}:
            raise ValueError("invalid Pix lab operator")


class PersistentPixLab:
    def __init__(self, database: LabDatabase, signing_key: bytes, *, clock=None):
        self.database = database
        self.provider = PostgresSimulatedProvider(database, signing_key)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _charge(self, conn, charge_id, *, tenant=None, lock=False):
        query = "SELECT * FROM pix_lab_charges WHERE id=:id"
        if tenant is not None:
            query += " AND tenant=:tenant"
        if lock:
            query += " FOR UPDATE"
        result = execute(conn, query, id=charge_id, tenant=tenant).mappings().one_or_none()
        if result is None:
            raise PixLabError("charge_not_found", 404)
        return result

    def get(self, operator: Operator, charge_id: UUID):
        with self.database.transaction() as conn:
            charge = self._charge(conn, charge_id, tenant=operator.tenant, lock=True)
            result = {field: charge[field] for field in CHARGE_FIELDS}
            result["amount"] = str(charge["amount"])
            if self._can_present(conn, charge):
                result["copy_paste"] = (
                    f"PIX-LAB-NOT-PAYABLE|{charge['tenant']}|{charge['txid']}|{charge['amount']:.2f}"
                )
                result["qr_svg"] = _qr_svg_for_text(result["copy_paste"])
            return result

    def prepare(self, operator: Operator, entry_id: str, amount, destination: str, key: str) -> UUID:
        if operator.role != "prepare":
            raise PixLabError("prepare_forbidden", 403)
        reference(entry_id, "lab_fin_")
        reference(destination, "lab_recipient_")
        reference(key, "lab_idem_")
        value = exact_amount(amount)
        identity = dict(tenant=operator.tenant, entry=entry_id, amount=str(value),
                        currency="BRL", destination=destination, channel="simulation")
        snapshot = digest(identity)
        with self.database.transaction() as conn:
            canonical = self._lock_revenue(conn, operator.tenant, entry_id)
            prior = execute(conn, """
                SELECT id, snapshot FROM pix_lab_charges WHERE tenant=:tenant AND idempotency_key=:key
            """, tenant=operator.tenant, key=key).mappings().one_or_none()
            if prior is not None:
                return self._replayed_charge(prior, snapshot)
            if execute(conn, "SELECT 1 FROM pix_lab_charges WHERE financial_entry_id=:entry",
                       entry=entry_id).scalar_one_or_none():
                raise PixLabError("charge_already_exists")
            if canonical["status"] != "Pendente" or canonical["valor"] != value:
                raise PixLabError("canonical_obligation_mismatch")
            charge_id = execute(conn, """
                INSERT INTO pix_lab_charges
                    (id, tenant, financial_entry_id, txid, idempotency_key, snapshot, amount,
                     destination, prepared_by, status)
                VALUES (:id, :tenant, :entry, :txid, :key, :snapshot, :amount,
                        :destination, :operator, 'awaiting_approval')
                ON CONFLICT DO NOTHING RETURNING id
            """, id=uuid4(), tenant=operator.tenant, entry=entry_id, txid="L" + uuid4().hex[:25].upper(),
                key=key, snapshot=snapshot, amount=value, destination=destination,
                operator=operator.identity).scalar_one_or_none()
            if charge_id is not None:
                return charge_id
            prior = execute(conn, """
                SELECT id, snapshot FROM pix_lab_charges WHERE tenant=:tenant AND idempotency_key=:key
            """, tenant=operator.tenant, key=key).mappings().one_or_none()
            if prior is not None:
                return self._replayed_charge(prior, snapshot)
            raise PixLabError("charge_already_exists")

    @staticmethod
    def _replayed_charge(prior, snapshot):
        if prior["snapshot"] != snapshot:
            raise PixLabError("idempotency_conflict")
        return prior["id"]

    @staticmethod
    def _lock_revenue(conn, tenant, entry):
        row = PersistentPixLab._scoped_revenue(conn, tenant, entry)
        if row is None:
            raise PixLabError("financial_entry_not_found", 404)
        return row

    @staticmethod
    def _scoped_revenue(conn, tenant, entry):
        return execute(conn, """
            SELECT f.status, f.valor FROM financial_entries f
            JOIN pix_lab_finance_scope s ON s.financial_entry_id=f.id
            WHERE s.tenant=:tenant AND f.id=:entry AND f.moeda='BRL' AND f.tipo='receita'
              AND f.partner_settlement_id IS NULL
            FOR UPDATE OF f
        """, tenant=tenant, entry=entry).mappings().one_or_none()

    def _obligation_matches(self, conn, charge):
        canonical = self._scoped_revenue(conn, charge["tenant"], charge["financial_entry_id"])
        return (canonical is not None and canonical["status"] == "Pendente"
                and canonical["valor"] == charge["amount"])

    def approve(self, operator: Operator, charge_id: UUID, snapshot: str):
        if operator.role != "approve":
            raise PixLabError("approval_forbidden", 403)
        with self.database.transaction() as conn:
            charge = self._charge(conn, charge_id, tenant=operator.tenant, lock=True)
            if charge["prepared_by"] == operator.identity:
                raise PixLabError("independent_approval_required", 403)
            if charge["snapshot"] != snapshot:
                raise PixLabError("approval_snapshot_mismatch")
            if charge["approved_by"] == operator.identity:
                return
            if charge["status"] != "awaiting_approval":
                raise PixLabError("charge_already_approved")
            canonical = self._lock_revenue(conn, operator.tenant, charge["financial_entry_id"])
            if canonical["status"] != "Pendente" or canonical["valor"] != charge["amount"]:
                raise PixLabError("canonical_obligation_mismatch")
            now = self.clock()
            execute(conn, """
                UPDATE pix_lab_charges SET status='queued', approved_by=:actor,
                    approved_at=:now, expires_at=:expiry WHERE id=:id
            """, actor=operator.identity, now=now, expiry=now + timedelta(minutes=15), id=charge_id)
            self._enqueue(conn, charge_id, "issue")

    @staticmethod
    def _enqueue(conn, charge_id, kind):
        execute(conn, """
            INSERT INTO pix_lab_outbox (charge_id, kind, state) VALUES (:id,:kind,'pending')
            ON CONFLICT (charge_id, kind) DO NOTHING
        """, id=charge_id, kind=kind)

    def issue_once(self, *, timeout_after_accept=False):
        """Leave the mock PSP commit independent of the delivery acknowledgement."""
        now = self.clock()
        lease = uuid4()
        with self.database.transaction() as conn:
            charge_id = execute(conn, """
                WITH next AS (
                    SELECT charge_id FROM pix_lab_outbox WHERE kind='issue'
                      AND (state='pending' OR (state='leased' AND lease_until <= :now))
                    ORDER BY charge_id FOR UPDATE SKIP LOCKED LIMIT 1
                )
                UPDATE pix_lab_outbox o SET state='leased', lease_id=:lease, lease_until=:expiry
                FROM next WHERE o.charge_id=next.charge_id AND o.kind='issue'
                RETURNING o.charge_id
            """, now=now, lease=lease, expiry=now + timedelta(seconds=30)).scalar_one_or_none()
            if charge_id is None:
                return None
            charge = self._charge(conn, charge_id)
        timed_out = False
        if now <= charge["expires_at"] and charge["status"] == "queued":
            try:
                blocked = self.provider.issue(
                    charge, authorize=lambda conn: self._authorize_issue(conn, charge_id, lease),
                    timeout_after_accept=timeout_after_accept,
                )
                if blocked is not None:
                    return blocked
            except TimeoutError:
                timed_out = True
        with self.database.transaction() as conn:
            charge = self._charge(conn, charge_id, lock=True)
            owned = execute(conn, """
                SELECT 1 FROM pix_lab_outbox WHERE charge_id=:id AND kind='issue' AND lease_id=:lease
                FOR UPDATE
            """, id=charge_id, lease=lease).scalar_one_or_none()
            if owned is None:
                return "lease_lost"
            if timed_out:
                self._set_issue(conn, charge_id, "uncertain")
                if charge["status"] == "queued":
                    self._set_charge(conn, charge_id, "uncertain", "provider_timeout")
                return "uncertain"
            return self._reconcile_issue(conn, charge)

    def _authorize_issue(self, conn, charge_id, lease):
        # The fake PSP shares PostgreSQL. Hold the charge and canonical revenue
        # locks through provider acceptance, with the acknowledgement still separate.
        charge = self._charge(conn, charge_id, lock=True)
        lease_until = execute(conn, """
            SELECT lease_until FROM pix_lab_outbox WHERE charge_id=:id AND kind='issue'
              AND lease_id=:lease AND lease_until > :now FOR UPDATE
        """, id=charge_id, lease=lease, now=self.clock()).scalar_one_or_none()
        if lease_until is None:
            return "lease_lost"
        if charge["status"] != "queued" or not self._obligation_matches(conn, charge):
            return self._reconcile_issue(conn, charge)
        if self.clock() > charge["expires_at"]:
            self._set_issue(conn, charge_id, "suppressed")
            self._set_charge(conn, charge_id, "expired")
            return "expired"
        if self.clock() >= lease_until:
            return "lease_lost"
        return None

    def _reconcile_issue(self, conn, charge):
        matched = execute(conn, PSP_MATCH, txid=charge["txid"], account="pix-lab-" + charge["tenant"],
                          amount=charge["amount"]).scalar_one_or_none()
        charge_id = charge["id"]
        expired = self.clock() > charge["expires_at"]
        if charge["status"] in {"queued", "uncertain", "active"} and not self._obligation_matches(conn, charge):
            self._set_charge(conn, charge_id, "review", "canonical_obligation_mismatch")
            self._set_issue(conn, charge_id, "done" if matched else "suppressed")
            return "obsolete"
        if matched:
            self._set_issue(conn, charge_id, "done")
            if charge["status"] in {"queued", "uncertain"}:
                self._set_charge(conn, charge_id, "expired" if expired else "active")
                if not expired:
                    self._enqueue(conn, charge_id, "notify")
            elif charge["status"] == "active" and expired:
                self._set_charge(conn, charge_id, "expired")
            return "confirmed"
        if expired or charge["status"] in {"review", "paid", "expired", "closed"}:
            if charge["status"] in {"queued", "uncertain"}:
                self._set_charge(conn, charge_id, "expired")
            self._set_issue(conn, charge_id, "suppressed")
            return "expired" if expired else "suppressed"
        return "pending"

    @staticmethod
    def _set_issue(conn, charge_id, state):
        execute(conn, """
            UPDATE pix_lab_outbox SET state=:state, lease_id=NULL, lease_until=NULL
            WHERE charge_id=:id AND kind='issue' AND state NOT IN ('done','suppressed')
        """, state=state, id=charge_id)

    @staticmethod
    def _set_charge(conn, charge_id, state, reason=None):
        execute(conn, "UPDATE pix_lab_charges SET status=:state, reason=:reason WHERE id=:id",
                state=state, reason=reason, id=charge_id)

    def notify_once(self):
        with self.database.transaction() as conn:
            charge_id = execute(conn, """
                SELECT c.id FROM pix_lab_charges c JOIN pix_lab_outbox o ON o.charge_id=c.id
                WHERE o.kind='notify' AND o.state='pending' ORDER BY c.id
                FOR UPDATE OF c SKIP LOCKED LIMIT 1
            """).scalar_one_or_none()
            if charge_id is None:
                return None
            charge = self._charge(conn, charge_id)
            deliver = self._can_present(conn, charge)
            state = "done" if deliver else "suppressed"
            execute(conn, """
                UPDATE pix_lab_outbox SET state=:state, receipt=:receipt
                WHERE charge_id=:id AND kind='notify' AND state='pending'
            """, state=state, receipt=f"lab_delivery_{charge_id}" if deliver else None, id=charge_id)
            return "simulated" if deliver else state

    def _can_present(self, conn, charge):
        if charge["status"] != "active" or not self._obligation_matches(conn, charge):
            return False
        # Lock the mock provider row before looking for payments. Payment acceptance
        # takes the same lock, so a snapshot cannot race a committed receipt.
        remote = execute(conn, PSP_MATCH + " FOR UPDATE", txid=charge["txid"],
                         account="pix-lab-" + charge["tenant"], amount=charge["amount"]).scalar_one_or_none()
        if remote is None or self.clock() > charge["expires_at"]:
            return False
        return execute(conn, "SELECT 1 FROM pix_lab_psp_payments WHERE txid=:txid LIMIT 1",
                       txid=charge["txid"]).scalar_one_or_none() is None

    def receive_webhook(self, event: dict, signature: str):
        if not isinstance(signature, str) or not re.fullmatch(r"[0-9a-f]{64}", signature):
            raise PixLabError("webhook_signature_invalid", 401)
        fields = {"event_id", "txid", "account", "amount", "currency", "payment_ref", "paid_at"}
        if (not isinstance(event, dict) or set(event) != fields
                or any(not isinstance(value, str) or len(value) > 64 for value in event.values())):
            raise PixLabError("invalid_webhook_payload", 400)
        if not hmac.compare_digest(self.provider.sign(event), signature):
            raise PixLabError("webhook_signature_invalid", 401)
        event_id = reference(event["event_id"], "lab_evt_")
        reference(event["payment_ref"], "lab_e2e_")
        exact_amount(event["amount"])
        try:
            paid_at = datetime.fromisoformat(event["paid_at"])
            if paid_at.utcoffset() is None:
                raise ValueError
        except ValueError:
            raise PixLabError("payment_timestamp_invalid", 400) from None
        with self.database.transaction() as conn:
            charge = execute(conn, """
                SELECT id, tenant FROM pix_lab_charges WHERE txid=:txid AND approved_at IS NOT NULL
            """, txid=event["txid"]).mappings().one_or_none()
            if (charge is None or event["account"] != "pix-lab-" + charge["tenant"]
                    or event["currency"] != "BRL"):
                raise PixLabError("webhook_charge_mismatch", 404)
            inserted = execute(conn, """
                INSERT INTO pix_lab_inbox (event_id, charge_id, payload)
                VALUES (:event, :charge, CAST(:payload AS jsonb))
                ON CONFLICT (event_id) DO NOTHING RETURNING event_id
            """, event=event_id, charge=charge["id"], payload=json_text(event)).scalar_one_or_none()
            if inserted is not None:
                return "received"
            original = execute(conn, "SELECT payload FROM pix_lab_inbox WHERE event_id=:id",
                               id=event_id).scalar_one()
            if original != event:
                raise PixLabError("webhook_event_conflict")
            return "duplicate"

    def process_inbox(self, event_id=None):
        return self._process_inbox(event_id, waiting=False)

    def retry_waiting_once(self):
        return self._process_inbox(None, waiting=True)

    def _process_inbox(self, event_id, *, waiting):
        automatic = event_id is None
        state = "waiting_provider" if waiting else "received"
        with self.database.transaction() as conn:
            if automatic:
                # Lock the charge first, like manual review, and skip waiting events
                # that cannot advance yet so they do not consume the retry budget.
                candidate = execute(conn, """
                    SELECT i.event_id, c.id FROM pix_lab_inbox i
                    JOIN pix_lab_charges c ON c.id=i.charge_id
                    WHERE i.outcome=:state AND (NOT :waiting OR EXISTS (
                        SELECT 1 FROM pix_lab_psp_payments p
                        JOIN pix_lab_psp_charges remote ON remote.txid=p.txid
                        WHERE p.txid=c.txid AND p.payment_ref=i.payload->>'payment_ref'
                          AND remote.account=i.payload->>'account' AND remote.amount=c.amount
                    ))
                    ORDER BY i.received_at, i.event_id FOR UPDATE OF c SKIP LOCKED LIMIT 1
                """, state=state, waiting=waiting).mappings().one_or_none()
                if candidate is None:
                    return None
                event_id, charge_id = candidate["event_id"], candidate["id"]
                charge = self._charge(conn, charge_id)
            else:
                charge_id = execute(conn, "SELECT charge_id FROM pix_lab_inbox WHERE event_id=:id",
                                    id=event_id).scalar_one_or_none()
                if charge_id is None:
                    return None
                charge = self._charge(conn, charge_id, lock=True)
            inbox = execute(conn, "SELECT * FROM pix_lab_inbox WHERE event_id=:id FOR UPDATE",
                            id=event_id).mappings().one_or_none()
            if inbox is None:
                return None
            if automatic and inbox["outcome"] != state:
                return None
            if inbox["outcome"] not in ("received", "waiting_provider"):
                return inbox["outcome"]
            outcome = self._settle(conn, charge, inbox["payload"])
            execute(conn, "UPDATE pix_lab_inbox SET outcome=:outcome WHERE event_id=:id",
                    outcome=outcome, id=inbox["event_id"])
            return outcome

    def _settle(self, conn, charge, event):
        ref = event["payment_ref"]
        confirmation = execute(conn, """
            SELECT p.event, EXISTS (
                SELECT 1 FROM pix_lab_psp_payments previous
                WHERE previous.txid=p.txid AND previous.sequence < p.sequence
            ) AS prior_payment
            FROM pix_lab_psp_payments p JOIN pix_lab_psp_charges c ON c.txid=p.txid
            WHERE p.txid=:txid AND p.payment_ref=:ref AND c.account=:account AND c.amount=:amount
        """, txid=charge["txid"], ref=ref, account=event["account"],
            amount=charge["amount"]).mappings().one_or_none()
        if confirmation is None:
            return "waiting_provider"
        remote = confirmation["event"]
        if {k: v for k, v in remote.items() if k != "event_id"} != {
                k: v for k, v in event.items() if k != "event_id"}:
            return "provider_mismatch"
        value = exact_amount(event["amount"])
        paid_at = datetime.fromisoformat(event["paid_at"])
        charge_id = charge["id"]
        earlier = execute(conn, """
            SELECT 1 FROM pix_lab_settlements WHERE charge_id=:charge LIMIT 1
        """, charge=charge_id).scalar_one_or_none()
        inserted = execute(conn, """
            INSERT INTO pix_lab_settlements (payment_ref, charge_id, amount, paid_at, outcome)
            VALUES (:ref,:charge,:value,:paid_at,'pending')
            ON CONFLICT (payment_ref) DO NOTHING RETURNING payment_ref
        """, ref=ref, charge=charge_id, value=value, paid_at=paid_at).scalar_one_or_none()
        if inserted is None:
            prior = execute(conn, "SELECT charge_id FROM pix_lab_settlements WHERE payment_ref=:ref",
                            ref=ref).scalar_one()
            if prior == charge_id:
                return "duplicate_payment"
            self._review(conn, charge, "payment_reference_conflict")
            return "payment_reference_conflict"
        reason = self._classify(charge, value, paid_at, earlier or confirmation["prior_payment"])
        if reason is None and not self._credit_canonical(conn, charge, paid_at):
            reason = "canonical_financial_conflict"
        outcome = reason or "paid"
        execute(conn, "UPDATE pix_lab_settlements SET outcome=:outcome WHERE payment_ref=:ref",
                outcome=outcome, ref=ref)
        if reason:
            self._review(conn, charge, reason)
        else:
            self._set_charge(conn, charge_id, "paid")
            self._set_issue(conn, charge_id, "done")
        return outcome

    @staticmethod
    def _classify(charge, value, paid_at, earlier):
        if charge["status"] == "paid":
            return "additional_payment"
        if not charge["approved_at"] <= paid_at <= charge["expires_at"]:
            return "payment_outside_validity"
        if value < charge["amount"]:
            return "partial_payment"
        if value > charge["amount"]:
            return "excess_payment"
        if earlier or charge["status"] == "review":
            return "prior_payment_requires_review"
        return None

    def _review(self, conn, charge, reason):
        status = "paid" if charge["status"] == "paid" else "review"
        self._set_charge(conn, charge["id"], status, reason)

    @staticmethod
    def _credit_canonical(conn, charge, paid_at):
        received_on = paid_at.astimezone(ZoneInfo("America/Sao_Paulo")).date()
        result = conn.execute(
            update(FinancialEntry).where(
                FinancialEntry.id == charge["financial_entry_id"],
                FinancialEntry.tipo == "receita",
                FinancialEntry.moeda == "BRL",
                FinancialEntry.status == "Pendente",
                FinancialEntry.valor == charge["amount"],
                FinancialEntry.partner_settlement_id.is_(None),
            ).values(status="Recebido", forma_pagamento="Pix", data_recebimento=received_on)
        )
        return result.rowcount == 1

    def reconcile(self, operator: Operator, charge_id: UUID):
        if operator.role != "approve":
            raise PixLabError("reconciliation_forbidden", 403)
        with self.database.transaction() as conn:
            charge = self._charge(conn, charge_id, tenant=operator.tenant, lock=True)
            if charge["approved_at"] is None:
                raise PixLabError("approval_required")
            self._reconcile_issue(conn, charge)
            events = execute(conn, """
                SELECT event FROM pix_lab_psp_payments WHERE txid=:txid ORDER BY sequence
            """, txid=charge["txid"]).scalars().all()
        for event in events:
            self.receive_webhook(event, self.provider.sign(event))
            self.process_inbox(event["event_id"])
        return self.get(operator, charge_id)
