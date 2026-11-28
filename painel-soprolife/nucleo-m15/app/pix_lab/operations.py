"""CONNECT-INTEGRATION-03 — operação do laboratório Pix: visão, exceções e resoluções.

Camada sobre `PersistentPixLab` (CONNECT-09-C), sem alterar o fluxo de cobrança:

- **Exceções** são derivadas do estado (nunca de um campo editável): emissão incerta,
  worker interrompido, evento aguardando o PSP, evento divergente do PSP, liquidação
  divergente (parcial, excedente, fora da validade, adicional, conflito canônico) e
  cobrança em revisão sem item aberto.
- **Resoluções** são decisões humanas de quem APROVA, nunca de quem preparou a
  cobrança, com motivo de vocabulário fechado. Cada liquidação ou evento recebe no
  máximo uma (UNIQUE), gravada na mesma transação que muda o estado.
- `accept_late` é a única que dá baixa: só para valor EXATO, receita ainda
  `Pendente` e nenhuma outra divergência da cobrança sem decisão. `refund_simulated`
  só registra a decisão de devolver — nenhum dinheiro se move no laboratório.
- Tudo é sintético (`lab_fin_*`, PSP simulado). Não há provedor real.
"""
from __future__ import annotations

from uuid import UUID, uuid4

from .lab import PixLabError
from .persistent import Operator, PersistentPixLab
from .postgres import execute

DIVERGENT = ("partial_payment", "excess_payment", "payment_outside_validity", "additional_payment",
             "prior_payment_requires_review", "canonical_financial_conflict")
ACCEPTABLE = ("payment_outside_validity", "prior_payment_requires_review")
REASONS = {
    "accept_late": {"pagamento_confirmado_no_extrato": "Pagamento confirmado no extrato (simulado)",
                    "atraso_justificado": "Atraso do pagador justificado"},
    "refund_simulated": {"devolucao_ao_pagador": "Devolver ao pagador",
                         "pagamento_duplicado": "Pagamento em duplicidade",
                         "valor_divergente": "Valor diferente do cobrado"},
    "discard_event": {"evento_invalido": "Evento não confere com o PSP",
                      "evento_duplicado": "Evento repetido"},
    "close_review": {"conflito_tratado_fora": "Conflito tratado fora do laboratório",
                     "cobranca_encerrada": "Cobrança encerrada sem recebimento"},
    "reprocess": {"falha_tecnica": "Falha técnica transitória",
                  "confirmacao_pendente": "Confirmação do PSP pendente"},
}
STATUSES = ("awaiting_approval", "queued", "active", "uncertain", "review", "paid", "expired", "closed")
LIST_FIELDS = ("id", "financial_entry_id", "amount", "status", "reason", "txid", "expires_at",
               "prepared_by", "approved_by", "approved_at")


def _row(charge) -> dict:
    out = {k: charge[k] for k in LIST_FIELDS}
    out["amount"] = str(charge["amount"])
    out["id"] = str(charge["id"])
    return out


class PixOperations:
    def __init__(self, lab: PersistentPixLab):
        self.lab = lab
        self.db = lab.database

    # ------------------------------------------------------------------ leitura
    def overview(self, tenant: str) -> dict:
        with self.db.transaction() as conn:
            counts = dict(execute(conn, """
                SELECT status, count(*) FROM pix_lab_charges WHERE tenant=:t GROUP BY status
            """, t=tenant).all())
            received = execute(conn, """
                SELECT coalesce(sum(c.amount), 0) FROM pix_lab_charges c WHERE c.tenant=:t AND c.status='paid'
            """, t=tenant).scalar_one()
            backlog = dict(execute(conn, """
                SELECT 'outbox_' || o.kind, count(*) FROM pix_lab_outbox o JOIN pix_lab_charges c ON c.id=o.charge_id
                WHERE c.tenant=:t AND o.state IN ('pending','leased') GROUP BY o.kind
                UNION ALL
                SELECT 'inbox', count(*) FROM pix_lab_inbox i JOIN pix_lab_charges c ON c.id=i.charge_id
                WHERE c.tenant=:t AND i.outcome='received'
            """, t=tenant).all())
        return {"counts": {s: counts.get(s, 0) for s in STATUSES}, "received_total": str(received),
                "backlog": {"issue": backlog.get("outbox_issue", 0), "notify": backlog.get("outbox_notify", 0),
                            "inbox": backlog.get("inbox", 0)},
                "exceptions": len(self.exceptions(tenant))}

    def charges(self, tenant: str, status: str | None = None, limit: int = 50) -> list[dict]:
        if status is not None and status not in STATUSES:
            raise PixLabError("invalid_status_filter", 400)
        with self.db.transaction() as conn:
            rows = execute(conn, """
                SELECT * FROM pix_lab_charges WHERE tenant=:t AND (CAST(:s AS text) IS NULL OR status=:s)
                ORDER BY coalesce(approved_at, '-infinity'::timestamptz) DESC, id LIMIT :n
            """, t=tenant, s=status, n=max(1, min(limit, 200))).mappings().all()
        return [_row(r) for r in rows]

    def revenues(self, tenant: str) -> list[dict]:
        """Receitas sintéticas da marca que ainda podem receber cobrança."""
        with self.db.transaction() as conn:
            rows = execute(conn, """
                SELECT f.id, f.public_code, f.valor FROM financial_entries f
                JOIN pix_lab_finance_scope s ON s.financial_entry_id=f.id AND s.tenant=:t
                WHERE f.status='Pendente' AND f.tipo='receita' AND f.moeda='BRL' AND f.partner_settlement_id IS NULL
                  AND NOT EXISTS (SELECT 1 FROM pix_lab_charges c WHERE c.financial_entry_id=f.id)
                ORDER BY f.public_code LIMIT 100
            """, t=tenant).mappings().all()
        return [{"id": r["id"], "public_code": r["public_code"], "amount": f"{r['valor']:.2f}"} for r in rows]

    def exceptions(self, tenant: str) -> list[dict]:
        with self.db.transaction() as conn:
            return self._exceptions(conn, tenant)

    def _exceptions(self, conn, tenant, charge_id=None) -> list[dict]:
        now = self.lab.clock()
        only = "" if charge_id is None else " AND c.id=:cid"
        items = []
        for r in execute(conn, f"""
            SELECT c.id, c.status, o.state, o.lease_until FROM pix_lab_charges c
            JOIN pix_lab_outbox o ON o.charge_id=c.id AND o.kind='issue'
            WHERE c.tenant=:t{only} AND (c.status='uncertain'
                  OR (c.status='queued' AND o.state='leased' AND o.lease_until <= :now))
        """, t=tenant, cid=charge_id, now=now).mappings():
            items.append({"kind": "issue_uncertain" if r["status"] == "uncertain" else "worker_interrupted",
                          "charge_id": str(r["id"]), "actions": ["reprocess"]})
        for r in execute(conn, f"""
            SELECT i.event_id, i.outcome, c.id FROM pix_lab_inbox i JOIN pix_lab_charges c ON c.id=i.charge_id
            WHERE c.tenant=:t{only} AND i.outcome IN ('waiting_provider','provider_mismatch')
              AND NOT EXISTS (SELECT 1 FROM pix_lab_resolutions r WHERE r.event_id=i.event_id)
            ORDER BY i.received_at
        """, t=tenant, cid=charge_id).mappings():
            waiting = r["outcome"] == "waiting_provider"
            items.append({"kind": "awaiting_provider" if waiting else "provider_mismatch",
                          "charge_id": str(r["id"]), "event_id": r["event_id"],
                          "actions": ["reprocess"] if waiting else ["discard_event"]})
        open_by_charge: dict = {}
        for r in execute(conn, f"""
            SELECT s.payment_ref, s.outcome, s.amount, s.paid_at, c.id, c.amount AS charged, c.status
            FROM pix_lab_settlements s JOIN pix_lab_charges c ON c.id=s.charge_id
            WHERE c.tenant=:t{only} AND s.outcome = ANY(:divergent)
              AND NOT EXISTS (SELECT 1 FROM pix_lab_resolutions r WHERE r.payment_ref=s.payment_ref)
            ORDER BY s.paid_at
        """, t=tenant, cid=charge_id, divergent=list(DIVERGENT)).mappings():
            open_by_charge.setdefault(r["id"], []).append(r)
        for cid, rows in open_by_charge.items():
            for r in rows:
                actions = ["refund_simulated"]
                if (r["outcome"] in ACCEPTABLE and r["amount"] == r["charged"] and r["status"] == "review"
                        and len(rows) == 1):
                    actions.insert(0, "accept_late")
                items.append({"kind": r["outcome"], "charge_id": str(cid), "payment_ref": r["payment_ref"],
                              "amount": str(r["amount"]), "paid_at": r["paid_at"], "actions": actions})
        flagged = {i["charge_id"] for i in items}
        for r in execute(conn, f"""
            SELECT c.id, c.reason FROM pix_lab_charges c WHERE c.tenant=:t{only} AND c.status='review'
        """, t=tenant, cid=charge_id).mappings():
            if str(r["id"]) not in flagged:
                items.append({"kind": "review_without_item", "charge_id": str(r["id"]), "reason": r["reason"],
                              "actions": ["close_review"]})
        return items

    def detail(self, operator: Operator, charge_id: UUID) -> dict:
        charge = self.lab.get(operator, charge_id)
        charge["id"] = str(charge["id"])
        charge["amount"] = str(charge["amount"])
        with self.db.transaction() as conn:
            charge["settlements"] = [dict(r, amount=str(r["amount"])) for r in execute(conn, """
                SELECT s.payment_ref, s.amount, s.paid_at, s.outcome, r.action AS resolution
                FROM pix_lab_settlements s LEFT JOIN pix_lab_resolutions r ON r.payment_ref=s.payment_ref
                WHERE s.charge_id=:id ORDER BY s.paid_at
            """, id=charge_id).mappings()]
            charge["events"] = [dict(r) for r in execute(conn, """
                SELECT i.event_id, i.outcome, i.received_at, r.action AS resolution
                FROM pix_lab_inbox i LEFT JOIN pix_lab_resolutions r ON r.event_id=i.event_id
                WHERE i.charge_id=:id ORDER BY i.received_at
            """, id=charge_id).mappings()]
            charge["resolutions"] = [dict(r, id=str(r["id"])) for r in execute(conn, """
                SELECT id, action, reason_code, resolved_by, resolved_at, payment_ref, event_id
                FROM pix_lab_resolutions WHERE charge_id=:id ORDER BY resolved_at
            """, id=charge_id).mappings()]
            charge["exceptions"] = self._exceptions(conn, operator.tenant, charge_id)
        return charge

    # ------------------------------------------------------------------ decisão humana
    def resolve(self, operator: Operator, charge_id: UUID, action: str, reason_code: str, *,
                payment_ref: str | None = None, event_id: str | None = None) -> dict:
        if operator.role != "approve":
            raise PixLabError("resolution_forbidden", 403)
        if action not in REASONS:
            raise PixLabError("resolution_action_invalid", 400)
        if reason_code not in REASONS[action]:
            raise PixLabError("resolution_reason_invalid", 400)
        if action == "reprocess":
            return self._reprocess(operator, charge_id, reason_code)
        with self.db.transaction() as conn:
            charge = self.lab._charge(conn, charge_id, tenant=operator.tenant, lock=True)
            if charge["prepared_by"] == operator.identity:
                raise PixLabError("independent_resolution_required", 403)
            open_items = self._exceptions(conn, operator.tenant, charge_id)
            target = next((i for i in open_items if action in i["actions"]
                           and i.get("payment_ref") == payment_ref and i.get("event_id") == event_id), None)
            if target is None:
                raise PixLabError("resolution_not_applicable")
            if action == "accept_late":
                if not self.lab._credit_canonical(conn, charge, target["paid_at"]):
                    raise PixLabError("canonical_obligation_mismatch")
                PersistentPixLab._set_charge(conn, charge_id, "paid", "accepted_after_review")
            elif action == "discard_event":
                execute(conn, "UPDATE pix_lab_inbox SET outcome='discarded' WHERE event_id=:e", e=event_id)
            execute(conn, """
                INSERT INTO pix_lab_resolutions (id, charge_id, payment_ref, event_id, action, reason_code,
                                                 resolved_by, resolved_at)
                VALUES (:id, :charge, :ref, :event, :action, :reason, :actor, :now)
            """, id=uuid4(), charge=charge_id, ref=payment_ref, event=event_id, action=action,
                reason=reason_code, actor=operator.identity, now=self.lab.clock())
            remaining = [i for i in self._exceptions(conn, operator.tenant, charge_id)
                         if i["kind"] != "review_without_item"]
            if action != "accept_late" and charge["status"] == "review" and not remaining:
                PersistentPixLab._set_charge(conn, charge_id, "closed", "resolved_without_receipt")
        return self.detail(operator, charge_id)

    def _reprocess(self, operator, charge_id, reason_code):
        with self.db.transaction() as conn:
            charge = self.lab._charge(conn, charge_id, tenant=operator.tenant)
            if not any("reprocess" in i["actions"] for i in self._exceptions(conn, operator.tenant, charge_id)):
                raise PixLabError("resolution_not_applicable")
            if charge["approved_at"] is None:
                raise PixLabError("approval_required")
            execute(conn, """
                INSERT INTO pix_lab_resolutions (id, charge_id, action, reason_code, resolved_by, resolved_at)
                VALUES (:id, :charge, 'reprocess', :reason, :actor, :now)
            """, id=uuid4(), charge=charge_id, reason=reason_code, actor=operator.identity, now=self.lab.clock())
        self.lab.reconcile(operator, charge_id)    # mesmo txid; consulta o PSP simulado e reaplica o inbox
        return self.detail(operator, charge_id)
