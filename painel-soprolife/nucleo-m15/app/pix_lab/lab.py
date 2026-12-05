"""Fluxo Pix simulado em memória, ligado ao contrato do lançamento canônico."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import uuid
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Protocol


class PixLabError(Exception):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class LedgerEntry:
    id: str
    tenant: str
    amount: Decimal
    status: str = "Pendente"


class FinancialLedger(Protocol):
    """Porta estreita para FinancialEntry; o laboratório só recebe referências sintéticas."""

    def get_entry(self, entry_id: str) -> LedgerEntry | None: ...

    def mark_pix_paid(self, entry_id: str, tenant: str, amount: Decimal, paid_at: datetime) -> bool: ...


def exact_amount(value: str | Decimal) -> Decimal:
    try:
        raw = Decimal(str(value))
        cents = raw.quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise PixLabError("amount_invalid", 400) from None
    if not raw.is_finite() or raw != cents or not 0 < cents <= Decimal("9999999999.99"):
        raise PixLabError("amount_invalid", 400)
    return cents


@dataclass
class ProviderCharge:
    account_id: str
    txid: str
    amount: str
    currency: str
    status: str
    idempotency_key: str
    copy_paste: str
    qr_svg: str
    payment_event: dict | None = None


def _qr_svg_for_text(payload: str) -> str:
    """Dependency-free QR v4-L encoder; payload is a lab marker, never a Pix BR Code."""
    raw = payload.encode("utf-8")
    if len(raw) > 78:
        raise PixLabError("test_qr_payload_too_long", 400)
    data_bits: list[int] = []

    def append_bits(value: int, width: int) -> None:
        data_bits.extend((value >> shift) & 1 for shift in range(width - 1, -1, -1))

    append_bits(0b0100, 4)  # byte mode
    append_bits(len(raw), 8)
    for byte in raw:
        append_bits(byte, 8)
    data_bits.extend([0] * min(4, 80 * 8 - len(data_bits)))
    while len(data_bits) % 8:
        data_bits.append(0)
    words = [sum(data_bits[i + bit] << (7 - bit) for bit in range(8))
             for i in range(0, len(data_bits), 8)]
    pad = (0xEC, 0x11)
    while len(words) < 80:
        words.append(pad[(len(words) - ((len(data_bits) + 7) // 8)) % 2])

    def gf_multiply(x: int, y: int) -> int:
        product = 0
        while y:
            if y & 1:
                product ^= x
            y >>= 1
            x <<= 1
            if x & 0x100:
                x ^= 0x11D
        return product

    generator = [1]
    root = 1
    for _ in range(20):  # QR version 4-L: 80 data + 20 Reed-Solomon codewords
        nxt = [0] * (len(generator) + 1)
        for i, coefficient in enumerate(generator):
            nxt[i] ^= coefficient
            nxt[i + 1] ^= gf_multiply(coefficient, root)
        generator = nxt
        root = gf_multiply(root, 2)
    remainder = [0] * 20
    for byte in words:
        factor = byte ^ remainder[0]
        remainder = remainder[1:] + [0]
        for i in range(20):
            remainder[i] ^= gf_multiply(generator[i + 1], factor)
    codewords = words + remainder

    size = 33
    matrix = [[False] * size for _ in range(size)]
    function = [[False] * size for _ in range(size)]

    def set_function(x: int, y: int, dark: bool) -> None:
        if 0 <= x < size and 0 <= y < size:
            matrix[y][x] = dark
            function[y][x] = True

    def finder(left: int, top: int) -> None:
        for dy in range(-1, 8):
            for dx in range(-1, 8):
                dark = (0 <= dx <= 6 and 0 <= dy <= 6 and
                        (dx in (0, 6) or dy in (0, 6) or (2 <= dx <= 4 and 2 <= dy <= 4)))
                set_function(left + dx, top + dy, dark)

    finder(0, 0)
    finder(size - 7, 0)
    finder(0, size - 7)
    for i in range(8, size - 8):
        set_function(i, 6, i % 2 == 0)
        set_function(6, i, i % 2 == 0)
    for dy in range(-2, 3):
        for dx in range(-2, 3):
            set_function(26 + dx, 26 + dy, max(abs(dx), abs(dy)) != 1)

    fmt_data = (0b01 << 3)  # error correction level L, mask 0
    fmt_rem = fmt_data
    for _ in range(10):
        fmt_rem = (fmt_rem << 1) ^ ((fmt_rem >> 9) * 0x537)
    fmt = ((fmt_data << 10) | fmt_rem) ^ 0x5412
    for i in range(6):
        set_function(8, i, ((fmt >> i) & 1) != 0)
    set_function(8, 7, ((fmt >> 6) & 1) != 0)
    set_function(8, 8, ((fmt >> 7) & 1) != 0)
    set_function(7, 8, ((fmt >> 8) & 1) != 0)
    for i in range(9, 15):
        set_function(14 - i, 8, ((fmt >> i) & 1) != 0)
    for i in range(8):
        set_function(size - 1 - i, 8, ((fmt >> i) & 1) != 0)
    for i in range(8, 15):
        set_function(8, size - 15 + i, ((fmt >> i) & 1) != 0)
    set_function(8, size - 8, True)

    bits = [((byte >> shift) & 1) != 0 for byte in codewords for shift in range(7, -1, -1)]
    bit_index = 0
    right = size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vertical in range(size):
            y = size - 1 - vertical if ((right + 1) & 2) == 0 else vertical
            for offset in range(2):
                x = right - offset
                if not function[y][x]:
                    bit = bits[bit_index] if bit_index < len(bits) else False
                    bit_index += 1
                    matrix[y][x] = bit ^ ((x + y) % 2 == 0)  # mask 0
        right -= 2

    path = "".join(f"M{x + 4},{y + 4}h1v1h-1z"
                   for y, row in enumerate(matrix) for x, dark in enumerate(row) if dark)
    height = size + 16
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size + 8} {height}" role="img" '
            'aria-label="Pix de laboratório, não pagável">'
            f'<rect width="{size + 8}" height="{height}" fill="white"/>'
            f'<path fill="#111" d="{path}"/>'
            f'<text x="4" y="{size + 13}" font-size="2">TESTE - NAO PAGAVEL</text></svg>')


class SimulatedPixProvider:
    """Provider fake idempotente. Nunca gera cobrança Pix bancária válida."""

    account_prefix = "pix-lab"

    def __init__(self, signing_key: bytes = b"pix-lab-only-key-not-a-secret"):
        self._key = signing_key
        self._lock = threading.Lock()
        self.charges_by_txid: dict[str, ProviderCharge] = {}
        self.by_idempotency: dict[str, str] = {}
        self.create_count = 0
        self.timeout_after_create = False

    def create_charge(self, *, tenant: str, txid: str, amount: Decimal,
                      idempotency_key: str) -> ProviderCharge:
        with self._lock:
            return self._create_charge(tenant, txid, amount, idempotency_key)

    def _create_charge(self, tenant: str, txid: str, amount: Decimal, idempotency_key: str) -> ProviderCharge:
        previous_txid = self.by_idempotency.get(f"{tenant}:{idempotency_key}")
        if previous_txid:
            return deepcopy(self.charges_by_txid[previous_txid])
        payload = f"PIX-LAB-NOT-PAYABLE|{tenant}|{txid}|{amount:.2f}"
        row = ProviderCharge(
            account_id=f"{self.account_prefix}-{tenant}", txid=txid, amount=f"{amount:.2f}",
            currency="BRL", status="active", idempotency_key=idempotency_key,
            copy_paste=payload, qr_svg=_qr_svg_for_text(payload))
        self.charges_by_txid[txid] = row
        self.by_idempotency[f"{tenant}:{idempotency_key}"] = txid
        self.create_count += 1
        if self.timeout_after_create:
            self.timeout_after_create = False
            raise TimeoutError("simulated response timeout after provider acceptance")
        return deepcopy(row)

    def lookup(self, txid: str) -> ProviderCharge | None:
        with self._lock:
            return deepcopy(self.charges_by_txid.get(txid))

    def sign_event(self, event: dict) -> str:
        raw = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
        return hmac.new(self._key, raw, hashlib.sha256).hexdigest()

    def simulate_payment(self, txid: str, *, amount: str | None = None,
                         event_id: str | None = None, end_to_end_id: str | None = None,
                         paid_at: datetime | None = None) -> tuple[dict, str]:
        with self._lock:
            charge = self.charges_by_txid.get(txid)
            if charge is None:
                raise PixLabError("provider_charge_not_found", 404)
            event = {
                "event_id": event_id or "lab_evt_" + uuid.uuid4().hex,
                "account_id": charge.account_id, "txid": txid, "status": "paid",
                "amount": charge.amount if amount is None else amount, "currency": "BRL",
                "paid_at": (paid_at or datetime.now(timezone.utc)).isoformat(),
                "end_to_end_id": end_to_end_id or "lab_e2e_" + uuid.uuid4().hex,
            }
            charge.status = "paid"
            charge.payment_event = event.copy()
        return event, self.sign_event(event)


@dataclass
class PixCharge:
    id: str
    tenant: str
    financial_entry_id: str
    amount: str
    currency: str
    txid: str
    idempotency_key: str
    fingerprint: str
    status: str
    approved_by: str
    account_id: str | None = None
    copy_paste: str | None = None
    qr_svg: str | None = None
    created_at: str | None = None
    expires_at: str | None = None
    paid_at: str | None = None
    end_to_end_id: str | None = None
    reason: str | None = None


class PixLab:
    TENANTS = {"soprolife", "eeglife"}
    ACTIVE_STATES = {"creating", "active", "uncertain", "reconciliation_required"}

    def __init__(self, ledger: FinancialLedger, provider: SimulatedPixProvider | None = None,
                 *, clock=None):
        self.ledger = ledger
        self.provider = provider or SimulatedPixProvider()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.charges: dict[str, PixCharge] = {}
        self.by_idempotency: dict[tuple[str, str], str] = {}
        self.by_entry: dict[tuple[str, str], str] = {}
        self.events: dict[str, str] = {}
        self.event_fingerprints: dict[str, str] = {}
        self.payment_refs: dict[str, str] = {}
        self._lock = threading.RLock()

    def create_charge(self, *, tenant: str, financial_entry_id: str, amount: str | Decimal,
                      idempotency_key: str, approved_by: str) -> PixCharge:
        if not isinstance(tenant, str) or tenant not in self.TENANTS:
            raise PixLabError("tenant_invalid", 400)
        if (not isinstance(financial_entry_id, str) or not financial_entry_id.startswith("lab_fin_")
                or not isinstance(approved_by, str) or not approved_by.startswith("lab_user_")):
            raise PixLabError("synthetic_reference_required", 400)
        if not isinstance(idempotency_key, str) or not idempotency_key.startswith("lab_idem_") or len(idempotency_key) > 64:
            raise PixLabError("idempotency_key_invalid", 400)
        value = exact_amount(amount)
        approval = (tenant, financial_entry_id, str(value), "BRL", approved_by)
        fingerprint = hashlib.sha256(json.dumps(approval).encode()).hexdigest()
        key = (tenant, idempotency_key)
        with self._lock:
            previous_id = self.by_idempotency.get(key)
            if previous_id:
                previous = self.charges[previous_id]
                if previous.fingerprint != fingerprint:
                    raise PixLabError("idempotency_conflict", 409)
                return replace(previous)
            entry = self.ledger.get_entry(financial_entry_id)
            if not entry or entry.tenant != tenant:
                raise PixLabError("financial_entry_not_found", 404)
            if entry.amount != value:
                raise PixLabError("amount_mismatch", 409)
            if entry.status != "Pendente":
                raise PixLabError("financial_entry_not_pending", 409)
            previous_id = self.by_entry.get((tenant, financial_entry_id))
            if previous_id and self.charges[previous_id].status in self.ACTIVE_STATES:
                raise PixLabError("active_charge_exists", 409)
            now = self.clock()
            txid = "L" + uuid.uuid4().hex[:25].upper()
            charge = PixCharge(
                id="lab_charge_" + uuid.uuid4().hex, tenant=tenant,
                financial_entry_id=financial_entry_id, amount=f"{value:.2f}", currency="BRL",
                txid=txid, idempotency_key=idempotency_key, fingerprint=fingerprint,
                account_id=f"{self.provider.account_prefix}-{tenant}",
                status="creating", approved_by=approved_by, created_at=now.isoformat(),
                expires_at=(now + timedelta(minutes=15)).isoformat())
            self.charges[charge.id] = charge
            self.by_idempotency[key] = charge.id
            self.by_entry[(tenant, financial_entry_id)] = charge.id
            try:
                remote = self.provider.create_charge(tenant=tenant, txid=txid, amount=value,
                                                     idempotency_key=idempotency_key)
            except TimeoutError:
                charge.status = "uncertain"
                charge.reason = "provider_timeout_after_request"
                return replace(charge)
            if not self._matches_charge(charge, remote):
                self._flag(charge, "provider_charge_mismatch")
                return replace(charge)
            self._copy_provider(charge, remote)
            charge.status = "active"
            return replace(charge)

    @staticmethod
    def _matches_charge(charge: PixCharge, remote: ProviderCharge) -> bool:
        return (remote.account_id, remote.txid, remote.currency, remote.amount, remote.idempotency_key) == (
            charge.account_id, charge.txid, charge.currency, charge.amount, charge.idempotency_key)

    @staticmethod
    def _copy_provider(charge: PixCharge, remote: ProviderCharge) -> None:
        charge.copy_paste = remote.copy_paste
        charge.qr_svg = remote.qr_svg

    @staticmethod
    def _flag(charge: PixCharge, reason: str) -> dict:
        if charge.status != "paid":
            charge.status = "reconciliation_required"
        charge.reason = reason
        return {"result": "reconciliation_required", "status": charge.status}

    def receive_webhook(self, event: dict, signature: str) -> dict:
        if (not isinstance(event, dict) or not isinstance(signature, str) or not signature.isascii()
                or not hmac.compare_digest(self.provider.sign_event(event), signature)):
            raise PixLabError("webhook_signature_invalid", 401)
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id.startswith("lab_evt_"):
            raise PixLabError("synthetic_event_reference_required", 400)
        payload_hash = hashlib.sha256(json.dumps(event, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        with self._lock:
            seen_charge_id = self.events.get(event_id)
            if seen_charge_id:
                if self.event_fingerprints[event_id] != payload_hash:
                    raise PixLabError("webhook_event_conflict", 409)
                charge = self.charges[seen_charge_id]
                if charge.status != "reconciliation_required":
                    return {"result": "duplicate", "status": charge.status}
            else:
                charge = next((item for item in self.charges.values() if item.txid == event.get("txid")), None)
                if not charge or charge.tenant not in self.TENANTS:
                    raise PixLabError("charge_not_found", 404)
                self.events[event_id] = charge.id
                self.event_fingerprints[event_id] = payload_hash
            if (event.get("account_id") != charge.account_id or event.get("status") != "paid"
                    or event.get("currency") != "BRL"):
                return self._flag(charge, "provider_event_identity_mismatch")
            try:
                received = exact_amount(event.get("amount", ""))
            except PixLabError:
                return self._flag(charge, "payment_amount_mismatch")
            if received != Decimal(charge.amount):
                return self._flag(charge, "payment_amount_mismatch")
            payment_ref = event.get("end_to_end_id")
            if not isinstance(payment_ref, str) or not payment_ref.startswith("lab_e2e_"):
                return self._flag(charge, "synthetic_payment_reference_required")
            previous = self.payment_refs.get(payment_ref)
            if previous:
                if previous != charge.id:
                    return self._flag(charge, "duplicate_payment_reference")
                return {"result": "duplicate", "status": charge.status}
            paid_at = event.get("paid_at")
            try:
                if not isinstance(paid_at, str):
                    raise ValueError
                timestamp = datetime.fromisoformat(paid_at.replace("Z", "+00:00"))
                if timestamp.tzinfo is None:
                    raise ValueError
            except ValueError:
                return self._flag(charge, "payment_timestamp_invalid")
            if not datetime.fromisoformat(charge.created_at) <= timestamp <= datetime.fromisoformat(charge.expires_at):
                return self._flag(charge, "payment_outside_validity")
            remote = self.provider.lookup(charge.txid)
            confirmed = remote.payment_event if remote and remote.status == "paid" else None
            settlement_fields = ("account_id", "txid", "status", "currency", "amount", "end_to_end_id", "paid_at")
            if (not remote or not self._matches_charge(charge, remote) or not confirmed
                    or any(confirmed.get(field) != event.get(field) for field in settlement_fields)):
                return self._flag(charge, "payment_not_confirmed_by_provider")
            if charge.status == "paid":
                return self._flag(charge, "additional_payment")
            if charge.status not in {"active", "uncertain", "reconciliation_required"}:
                return self._flag(charge, "charge_not_settleable")
            if not self.ledger.mark_pix_paid(charge.financial_entry_id, charge.tenant, received, timestamp):
                return self._flag(charge, "canonical_financial_entry_conflict")
            self._copy_provider(charge, remote)
            self.payment_refs[payment_ref] = charge.id
            charge.status, charge.paid_at, charge.end_to_end_id, charge.reason = "paid", paid_at, payment_ref, None
            return {"result": "paid", "status": charge.status, "financial_entry_id": charge.financial_entry_id}

    def reconcile(self, charge_id: str) -> PixCharge:
        with self._lock:
            charge = self.charges.get(charge_id)
            if not charge:
                raise PixLabError("charge_not_found", 404)
            remote = self.provider.lookup(charge.txid)
            if remote is None:
                self._flag(charge, "provider_charge_not_found")
                return replace(charge)
            if not self._matches_charge(charge, remote):
                self._flag(charge, "provider_charge_mismatch")
                return replace(charge)
            self._copy_provider(charge, remote)
            if remote.status == "paid" and remote.payment_event:
                event = remote.payment_event
                signature = self.provider.sign_event(event)
                self.receive_webhook(event, signature)
            elif remote.status == "active" and charge.status == "uncertain":
                charge.status, charge.reason = "active", None
            elif remote.status in {"cancelled", "expired"} and charge.status != "paid":
                charge.status, charge.reason = remote.status, None
            return replace(charge)

    def snapshot(self) -> dict:
        """Redacted aggregate for the isolated prototype's test/status view."""
        with self._lock:
            counts: dict[str, int] = {}
            for charge in self.charges.values():
                counts[charge.status] = counts.get(charge.status, 0) + 1
            return {"charges": len(self.charges), "by_status": counts,
                    "provider": self.provider.account_prefix, "mode": "simulation"}
