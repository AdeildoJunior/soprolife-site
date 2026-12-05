"""SoproLife Connect — manutenção da persistência (CONNECT-02-A).

Rotinas idempotentes, em lotes transacionais, com contagens por classe:

- `purge_expired` — retenção: remove ciphertext vencido (mensagens,
  rascunhos), apaga preferências e recibos vencidos e conversas encerradas
  cujo metadado passou do prazo; propostas de aprendizado expiram (conteúdo
  apagado) e derivados nunca publicados saem com o metadado. Supressões (opt-out) e lápides de eliminação
  NÃO expiram aqui: são a memória do bloqueio e da eliminação.
- `rotate_content_keys` — recifra com a chave ativa tudo o que ainda está
  sob versão antiga; depois disso a versão antiga pode sair do keyring.
- `export_erasure_ledger` / `reapply_erasures` — restauração: o livro de
  eliminações (só IDs pseudonimizados e instantes) é exportado para fora do
  banco; depois de restaurar um backup, as eliminações posteriores a ele são
  reaplicadas ANTES de reabrir o acesso.

Toda rotina registra um evento-resumo em `audit_logs` sem conteúdo.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json

from sqlalchemy import and_, delete, or_, select, update

from ..audit import audit
from ..models import (ConnectConversation as CC, ConnectDraft as CD, ConnectErasure as CE,
                      ConnectEventReceipt as CR, ConnectMessage as CM, ConnectOutbox as CO,
                      ConnectPreference as CP, ConnectReadMark as CRM, ConnectChannelAddress as CA,
                      ConnectPendingStatus as CPS, SopranaProposal as SP, SopranaArticleVersion as SV)
from .crypto import ContentUnavailable
from .store import SqlStore, _aware, upsert_erasure

_CLEARED = dict(content_key_version=None, content_nonce=None, content_ct=None)
LEDGER_FORMAT = "connect.erasure-ledger.v1"


def _summary(session, action: str, tenant: str | None, **counts) -> None:
    details = {"total": sum(counts.values())}
    if tenant:
        details["marca"] = tenant
    details["contexto"] = ",".join(f"{k}:{v}" for k, v in sorted(counts.items()))[:80]
    audit(session, "connect." + action, entidade="connect", detalhes=details)


def _batched(session, table, predicate, values, batch_size: int) -> int:
    total = 0
    while True:
        ids = session.execute(select(table.id).where(predicate).limit(batch_size)).scalars().all()
        if not ids:
            return total
        session.execute(update(table).where(table.id.in_(ids), predicate).values(**values))
        session.commit()
        total += len(ids)


def purge_expired(store: SqlStore, now: datetime, *, batch_size: int = 500) -> dict[str, int]:
    s = store.session
    if s.in_transaction():
        s.commit()
    counts = {
        "messages": _batched(s, CM, and_(CM.content_state == "present", CM.expires_at <= now),
                             dict(content_state="expired", **_CLEARED), batch_size),
        "drafts_discarded": _batched(s, CD, and_(CD.status == "pending_approval", CD.expires_at <= now),
                                     dict(status="discarded", decided_at=now, content_state="expired", **_CLEARED),
                                     batch_size),
        "drafts": _batched(s, CD, and_(CD.content_state == "present", CD.expires_at <= now),
                           dict(content_state="expired", **_CLEARED), batch_size),
    }
    counts["preferences"] = s.execute(delete(CP).where(CP.expires_at <= now)).rowcount
    counts["addresses"] = s.execute(delete(CA).where(CA.expires_at <= now)).rowcount
    counts["pending_statuses"] = s.execute(delete(CPS).where(CPS.expires_at <= now)
                                           .execution_options(synchronize_session=False)).rowcount
    counts["receipts"] = s.execute(delete(CR).where(CR.expires_at <= now)).rowcount
    s.commit()
    old = now - store.metadata_retention
    conversations = 0
    while True:
        ids = s.execute(select(CC.id).where(CC.state == "resolved", CC.updated_at <= old)
                        .limit(batch_size)).scalars().all()
        if not ids:
            break
        # Mensagens e rascunhos caem por ON DELETE CASCADE da FK composta.
        s.execute(delete(CO).where(CO.conversation_id.in_(ids)))
        s.execute(delete(CRM).where(CRM.conversation_id.in_(ids)))
        s.execute(delete(CM).where(CM.conversation_id.in_(ids)))
        s.execute(delete(CD).where(CD.conversation_id.in_(ids)))
        conversations += s.execute(delete(CC).where(CC.id.in_(ids), CC.state == "resolved")).rowcount
        s.commit()
    counts["conversations"] = conversations
    # CONNECT-05-C — ciclo de vida das propostas de aprendizado e derivados:
    # 1. pendente sem decisão em PROPOSAL_TTL expira e o conteúdo é apagado;
    # 2. decididas/expiradas já não têm conteúdo; a linha (metadado) sai após o
    #    prazo de metadado;
    # 3. derivado (versão criada a partir de proposta) que foi ARQUIVADO sem
    #    nunca ter sido publicado sai após o mesmo prazo. Publicado vira
    #    histórico da base (conteúdo institucional revisado por humano).
    from .learning import Learning
    counts["proposals_expired"] = Learning(s, clock=lambda: now).expire(now)
    s.commit()
    counts["proposals_purged"] = s.execute(delete(SP).where(SP.status != "pending", SP.redacted_at <= old)
                                           .execution_options(synchronize_session=False)).rowcount
    counts["derived_unpublished"] = s.execute(delete(SV).where(
        SV.from_proposal_id.is_not(None), SV.state == "archived", SV.published_at.is_(None), SV.archived_at <= old)
        .execution_options(synchronize_session=False)).rowcount
    s.commit()
    _summary(s, "retention.purged", None, **counts)
    s.commit()
    return counts


def rotate_content_keys(store: SqlStore, *, batch_size: int = 200) -> dict[str, int]:
    """Recifra com a chave ativa. Linha que não verifica fica intocada e é contada."""
    s, cipher = store.session, store.cipher
    if s.in_transaction():
        s.commit()
    counts = {"messages": 0, "drafts": 0, "preferences": 0, "unreadable": 0}
    skip: set = set()
    for table, kind in ((CM, "message"), (CD, "draft")):
        while True:
            q = (select(table).where(table.content_state == "present", table.content_key_version != cipher.active)
                 .limit(batch_size).with_for_update())
            rows = [r for r in s.execute(q).scalars().all() if r.id not in skip]
            if not rows:
                break
            for r in rows:
                try:
                    plain = store.unseal(r.content_key_version, r.content_nonce, r.content_ct, r.tenant, kind, r.id)
                except ContentUnavailable:
                    skip.add(r.id)
                    counts["unreadable"] += 1
                    continue
                sealed = store.seal(plain, r.tenant, kind, r.id)
                r.content_key_version, r.content_nonce, r.content_ct = sealed.key_version, sealed.nonce, sealed.ciphertext
                counts["messages" if kind == "message" else "drafts"] += 1
            s.commit()
            if all(r.id in skip for r in rows):
                break
    pskip: set = set()
    while True:
        rows = [r for r in s.execute(select(CP).where(CP.value_key_version != cipher.active)
                                     .limit(batch_size).with_for_update()).scalars().all()
                if (r.tenant, r.sender_ref, r.pref_key) not in pskip]
        if not rows:
            break
        for r in rows:
            oid = f"{r.sender_ref}:{r.pref_key}"
            try:
                plain = store.unseal(r.value_key_version, r.value_nonce, r.value_ct, r.tenant, "preference", oid)
            except ContentUnavailable:
                pskip.add((r.tenant, r.sender_ref, r.pref_key))
                counts["unreadable"] += 1
                continue
            sealed = store.seal(plain, r.tenant, "preference", oid)
            r.value_key_version, r.value_nonce, r.value_ct = sealed.key_version, sealed.nonce, sealed.ciphertext
            counts["preferences"] += 1
        s.commit()
    counts["addresses"] = 0
    askip: set = set()
    while True:
        rows = [r for r in s.execute(select(CA).where(CA.key_version != cipher.active)
                                     .limit(batch_size).with_for_update()).scalars().all()
                if (r.tenant, r.channel, r.account_id, r.sender_ref) not in askip]
        if not rows:
            break
        for r in rows:
            oid = f"{r.channel}:{r.account_id}:{r.sender_ref}"
            try:
                plain = store.unseal(r.key_version, r.nonce, r.ciphertext, r.tenant, "address", oid)
            except ContentUnavailable:
                askip.add((r.tenant, r.channel, r.account_id, r.sender_ref))
                counts["unreadable"] += 1
                continue
            sealed = store.seal(plain, r.tenant, "address", oid)
            r.key_version, r.nonce, r.ciphertext = sealed.key_version, sealed.nonce, sealed.ciphertext
            counts["addresses"] += 1
        s.commit()
    _summary(s, "keys.rotated", None, **counts)
    s.commit()
    return counts


def export_erasure_ledger(session) -> dict:
    """Livro de eliminações para guardar FORA do banco (junto do backup)."""
    rows = session.execute(select(CE).order_by(CE.erased_at)).scalars().all()
    return {"format": LEDGER_FORMAT,
            "exported_at": datetime.now(timezone.utc).isoformat(),
            "entries": [{"tenant": r.tenant, "channel": r.channel, "account_id": r.account_id,
                         "sender_ref": r.sender_ref, "erased_at": _aware(r.erased_at).isoformat()} for r in rows]}


def reapply_erasures(store: SqlStore, ledger: dict | str) -> dict[str, int]:
    """Depois de restaurar: reaplica lápides e apaga conteúdo anterior a elas."""
    if isinstance(ledger, str):
        ledger = json.loads(ledger)
    if ledger.get("format") != LEDGER_FORMAT:
        raise ValueError("connect_erasure_ledger_format_invalid")
    s = store.session
    if s.in_transaction():
        s.commit()
    counts = {"senders": 0, "messages": 0, "drafts": 0, "preferences": 0}
    for e in ledger["entries"]:
        key = (e["tenant"], e["channel"], e["account_id"], e["sender_ref"])
        at = datetime.fromisoformat(e["erased_at"])
        upsert_erasure(s, store.dialect, key, at, None)
        conv = s.execute(select(CC).where(CC.tenant == key[0], CC.channel == key[1], CC.account_id == key[2],
                                          CC.sender_ref == key[3]).with_for_update()).scalar_one_or_none()
        if conv is not None:
            counts["messages"] += s.execute(update(CM).where(
                CM.conversation_id == conv.id, CM.tenant == conv.tenant, CM.content_state == "present",
                CM.at <= at).values(content_state="erased", **_CLEARED)).rowcount
            counts["drafts"] += s.execute(update(CD).where(
                CD.conversation_id == conv.id, CD.tenant == conv.tenant,
                or_(CD.content_state == "present", CD.status == "pending_approval"), CD.created_at <= at,
            ).values(content_state="erased", status=_draft_status_after_erasure(), **_CLEARED)).rowcount
            if conv.erased_at is None or _aware(conv.erased_at) < at:
                conv.erased_at = at
        counts["preferences"] += s.execute(delete(CP).where(
            CP.tenant == key[0], CP.sender_ref == key[3], CP.updated_at <= at)).rowcount
        s.execute(delete(CA).where(CA.tenant == key[0], CA.channel == key[1], CA.account_id == key[2],
                                   CA.sender_ref == key[3], CA.updated_at <= at))
        counts["senders"] += 1
        s.commit()
    _summary(s, "erasure.reapplied", None, **counts)
    s.commit()
    return counts


def _draft_status_after_erasure():
    from sqlalchemy import case
    return case((CD.status == "pending_approval", "discarded"), else_=CD.status)
