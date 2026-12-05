"""Cobrança Pix simulada: concorrência, idempotência, webhook e reconciliação."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.models import FinancialEntry
from app.pix_lab.financial import SyntheticFinancialLedger
from app.pix_lab.lab import LedgerEntry, PixLab, PixLabError, SimulatedPixProvider


def make_lab(*, entries=None):
    ledger = SyntheticFinancialLedger(entries or [
        LedgerEntry("lab_fin_001", "soprolife", Decimal("123.45")),
    ])
    provider = SimulatedPixProvider()
    return PixLab(ledger, provider), ledger, provider


def create(lab, *, entry_id="lab_fin_001", amount="123.45", key="lab_idem_001"):
    return lab.create_charge(tenant="soprolife", financial_entry_id=entry_id, amount=amount,
                             idempotency_key=key, approved_by="lab_user_001")


def test_idempotent_create_returns_same_charge_and_test_qr():
    lab, _, provider = make_lab()
    first = create(lab)
    second = create(lab)
    assert first.id == second.id
    assert provider.create_count == 1
    assert first.status == "active"
    assert first.copy_paste.startswith("PIX-LAB-NOT-PAYABLE|")
    assert "TESTE - NAO PAGAVEL" in first.qr_svg
    assert '<svg xmlns="http://www.w3.org/2000/svg"' in first.qr_svg
    assert "<path fill=\"#111\"" in first.qr_svg


def test_concurrent_same_idempotency_key_creates_once():
    lab, _, provider = make_lab()
    with ThreadPoolExecutor(max_workers=12) as pool:
        rows = list(pool.map(lambda _: create(lab), range(24)))
    assert len({row.id for row in rows}) == 1
    assert provider.create_count == 1
    assert lab.snapshot()["charges"] == 1


def test_same_key_with_other_financial_obligation_conflicts():
    entries = [LedgerEntry("lab_fin_001", "soprolife", Decimal("123.45")),
               LedgerEntry("lab_fin_002", "soprolife", Decimal("88.00"))]
    lab, _, provider = make_lab(entries=entries)
    create(lab)
    with pytest.raises(PixLabError, match="idempotency_conflict"):
        create(lab, entry_id="lab_fin_002", amount="88.00")
    assert provider.create_count == 1


def test_financial_link_cannot_cross_tenant():
    entries = [LedgerEntry("lab_fin_eeg_001", "eeglife", Decimal("123.45"))]
    lab, _, _ = make_lab(entries=entries)
    with pytest.raises(PixLabError, match="financial_entry_not_found"):
        lab.create_charge(tenant="soprolife", financial_entry_id="lab_fin_eeg_001", amount="123.45",
                          idempotency_key="lab_idem_cross_tenant", approved_by="lab_user_001")


def test_different_key_cannot_create_second_active_charge_for_entry():
    lab, _, provider = make_lab()

    def attempt(index):
        try:
            return create(lab, key=f"lab_idem_{index}").status
        except PixLabError as exc:
            return exc.code

    with ThreadPoolExecutor(max_workers=8) as pool:
        outcomes = list(pool.map(attempt, range(16)))
    assert outcomes.count("active") == 1
    assert outcomes.count("active_charge_exists") == 15
    assert provider.create_count == 1


def test_same_key_cannot_replay_with_a_changed_approver():
    lab, _, provider = make_lab()
    create(lab)
    with pytest.raises(PixLabError, match="idempotency_conflict"):
        lab.create_charge(tenant="soprolife", financial_entry_id="lab_fin_001", amount="123.45",
                          idempotency_key="lab_idem_001", approved_by="lab_user_002")
    assert provider.create_count == 1


def test_webhook_marks_canonical_entry_once_and_deduplicates():
    lab, ledger, provider = make_lab()
    charge = create(lab)
    event, signature = provider.simulate_payment(charge.txid)
    result = lab.receive_webhook(event, signature)
    duplicate = lab.receive_webhook(event, signature)
    assert result["result"] == "paid"
    assert duplicate["result"] == "duplicate"
    entry = ledger.canonical_entry(charge.financial_entry_id)
    assert isinstance(entry, FinancialEntry)
    assert entry.id == charge.financial_entry_id
    assert (entry.status, entry.forma_pagamento, entry.valor) == ("Recebido", "Pix", Decimal("123.45"))
    paid_at = datetime.fromisoformat(event["paid_at"])
    assert entry.data_recebimento == paid_at.astimezone(ZoneInfo("America/Sao_Paulo")).date()


def test_concurrent_webhook_replay_applies_single_financial_baixa():
    lab, ledger, provider = make_lab()
    charge = create(lab)
    event, signature = provider.simulate_payment(charge.txid)
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: lab.receive_webhook(event, signature), range(20)))
    assert sum(result["result"] == "paid" for result in results) == 1
    assert sum(result["result"] == "duplicate" for result in results) == 19
    assert ledger.get_entry(charge.financial_entry_id).status == "Recebido"


def test_bad_signature_and_mismatched_amount_do_not_mark_finance_paid():
    lab, ledger, provider = make_lab()
    charge = create(lab)
    event, signature = provider.simulate_payment(charge.txid)
    with pytest.raises(PixLabError, match="webhook_signature_invalid"):
        lab.receive_webhook(event, "0" * 64)
    event, signature = provider.simulate_payment(charge.txid, amount="1.00", event_id="lab_evt_002",
                                                 end_to_end_id="lab_e2e_002")
    result = lab.receive_webhook(event, signature)
    assert result["status"] == "reconciliation_required"
    assert ledger.get_entry(charge.financial_entry_id).status == "Pendente"


def test_webhook_event_id_cannot_be_reused_with_different_signed_payload():
    lab, _, provider = make_lab()
    charge = create(lab)
    event, signature = provider.simulate_payment(charge.txid, amount="1.00", event_id="lab_evt_conflict",
                                                 end_to_end_id="lab_e2e_conflict")
    lab.receive_webhook(event, signature)
    changed = dict(event, amount="123.45")
    with pytest.raises(PixLabError, match="webhook_event_conflict"):
        lab.receive_webhook(changed, provider.sign_event(changed))


def test_timeout_after_provider_acceptance_is_uncertain_then_reconciled():
    lab, ledger, provider = make_lab()
    provider.timeout_after_create = True
    charge = create(lab)
    assert charge.status == "uncertain"
    assert ledger.get_entry(charge.financial_entry_id).status == "Pendente"
    reconciled = lab.reconcile(charge.id)
    assert reconciled.status == "active"
    assert provider.create_count == 1


def test_reconcile_provider_paid_state_applies_canonical_payment_once():
    lab, ledger, provider = make_lab()
    charge = create(lab)
    provider.simulate_payment(charge.txid, event_id="lab_evt_reconcile", end_to_end_id="lab_e2e_reconcile")
    result = lab.reconcile(charge.id)
    assert result.status == "paid"
    assert ledger.get_entry(charge.financial_entry_id).status == "Recebido"
    assert lab.receive_webhook(*provider.simulate_payment(charge.txid)) == {
        "result": "reconciliation_required", "status": "paid",
    }
    assert lab.reconcile(charge.id).reason == "additional_payment"


def test_webhook_waits_for_provider_confirmation(monkeypatch):
    lab, ledger, provider = make_lab()
    charge = create(lab)
    event, signature = provider.simulate_payment(charge.txid)
    with monkeypatch.context() as context:
        context.setattr(provider, "lookup", lambda txid: None)
        assert lab.receive_webhook(event, signature)["result"] == "reconciliation_required"
        assert ledger.get_entry(charge.financial_entry_id).status == "Pendente"
    assert lab.reconcile(charge.id).status == "paid"
    assert ledger.get_entry(charge.financial_entry_id).status == "Recebido"


def test_webhook_can_recover_timeout_before_reconciliation():
    lab, ledger, provider = make_lab()
    provider.timeout_after_create = True
    charge = create(lab)
    assert charge.status == "uncertain"
    assert lab.receive_webhook(*provider.simulate_payment(charge.txid))["status"] == "paid"
    assert ledger.get_entry(charge.financial_entry_id).status == "Recebido"
    assert provider.create_count == 1


def test_same_settlement_under_new_event_id_is_duplicate():
    lab, _, provider = make_lab()
    charge = create(lab)
    event, signature = provider.simulate_payment(charge.txid)
    assert lab.receive_webhook(event, signature)["result"] == "paid"
    redelivery = dict(event, event_id="lab_evt_redelivery")
    assert lab.receive_webhook(redelivery, provider.sign_event(redelivery))["result"] == "duplicate"


def test_settlement_reference_cannot_clear_another_obligation():
    lab, ledger, provider = make_lab(entries=[
        LedgerEntry("lab_fin_001", "soprolife", Decimal("123.45")),
        LedgerEntry("lab_fin_002", "soprolife", Decimal("123.45")),
    ])
    first = create(lab)
    second = create(lab, entry_id="lab_fin_002", key="lab_idem_002")
    payment_ref = "lab_e2e_same_reference"
    assert lab.receive_webhook(*provider.simulate_payment(first.txid, end_to_end_id=payment_ref))["status"] == "paid"
    assert lab.receive_webhook(*provider.simulate_payment(second.txid, end_to_end_id=payment_ref))["status"] == (
        "reconciliation_required"
    )
    assert ledger.get_entry(second.financial_entry_id).status == "Pendente"


def test_subcent_values_are_not_rounded_into_approval_or_settlement():
    lab, ledger, provider = make_lab()
    with pytest.raises(PixLabError, match="amount_invalid"):
        create(lab, amount="123.451")
    charge = create(lab)
    assert lab.receive_webhook(*provider.simulate_payment(charge.txid, amount="123.451"))["status"] == (
        "reconciliation_required"
    )
    assert ledger.get_entry(charge.financial_entry_id).status == "Pendente"


def test_payment_outside_validity_requires_reconciliation():
    lab, ledger, provider = make_lab()
    charge = create(lab)
    paid_at = datetime.fromisoformat(charge.expires_at) + timedelta(seconds=1)
    assert lab.receive_webhook(*provider.simulate_payment(charge.txid, paid_at=paid_at))["status"] == (
        "reconciliation_required"
    )
    assert lab.reconcile(charge.id).reason == "payment_outside_validity"
    assert ledger.get_entry(charge.financial_entry_id).status == "Pendente"
