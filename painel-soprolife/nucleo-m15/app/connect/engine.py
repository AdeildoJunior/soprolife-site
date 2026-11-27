"""Motor do SoproLife Connect: caixa de entrada, estados, handoff e envio aprovado.

CONNECT-02-A — o motor não guarda estado. Toda operação pública roda numa
unidade de trabalho do repositório (`store.py`):

- `InMemoryStore` para demonstração e testes de unidade;
- `SqlStore` para a persistência (PostgreSQL isolado, SQLite nos testes),
  com recibo do evento, mutação, supressão e auditoria canônica no mesmo
  commit, e retry automático em conflito de versão/deadlock.

Invariantes que o motor garante:

1. Idempotência: o mesmo `event_key` nunca é processado duas vezes, nem após
   reinício; reentrega depois de rollback é processada.
2. Isolamento: toda leitura exige `tenant`; conversa de outra marca é
   indistinguível de inexistente.
3. Identidade: uma mensagem nunca cria pessoa; correspondência única é só
   sugestão; `CONFIRMED` exige ato humano sobre pessoa existente.
4. Nada sai sem humano: `send` exige `user_id` e aprovação explícita; a
   Soprana só produz rascunho.
5. Bloqueio vence: opt-out vira supressão persistente por remetente/conta,
   que sobrevive a eliminação e expurgo; `nao_contatar`, consentimento
   revogado ou pessoa arquivada impedem qualquer saída.
6. Conteúdo é efêmero: texto recebido expira (`retention`), é truncado,
   nunca entra na trilha, é cifrado no repositório SQL e pode ser eliminado
   por contato — a lápide impede que reapareça em reentrega ou restauração.
"""
from __future__ import annotations

import base64
import binascii
import copy
from datetime import datetime, timedelta, timezone
import json
import re
from statistics import median
import uuid

from .adapters import AdapterError, ChannelAdapter
from .contracts import (ChannelAccount, ConversationState as S, DraftStatus, EventKind,
                        HandoffReason, IdentityLookup, IdentityStatus,
                        OutboundMessage, ParsedInbound, TRANSITIONS, UntrustedText)
from .directory import ContactDirectory
from .soprana import KnowledgeBase, Triage, triage
from .store import Conversation, Draft, InMemoryStore, Message, QueueKey, TrailEvent, queue_sort

__all__ = ["ConnectEngine", "ConnectError", "Conversation", "Draft", "Message", "TrailEvent",
           "InMemoryStore", "MEMORY_KEYS", "serialize"]

SERVICE_WINDOW = timedelta(hours=24)   # janela de atendimento da Cloud API
# Evento mais antigo que isto é ignorado: o recibo de deduplicação vive mais
# que isso (receipt_retention >= 2x), então um evento cujo recibo já foi
# expurgado nunca é reaplicado.
MAX_EVENT_AGE = timedelta(days=7)
MEMORY_VALUES = {
    "canal_preferido": frozenset({"whatsapp", "instagram", "webchat", "telefone"}),
    "melhor_horario": frozenset({"manhã", "tarde", "noite"}),
    "unidade_preferida": frozenset({"barra", "ipanema", "domiciliar", "zona_norte", "outra", "nao_definido"}),
    "idioma": frozenset({"pt", "pt-br", "en", "es"}),
}
MEMORY_KEYS = frozenset(MEMORY_VALUES)
# Recusas de saída que entram na trilha (em transação própria, pois a da
# operação é desfeita).
BLOCK_CODES = frozenset({"conversation_blocked", "person_archived", "identity_required", "do_not_contact",
                         "consent_revoked", "service_window_closed_template_required", "sender_suppressed"})
_RETRIES = 3
PAGE_MAX = 50
QUEUE_FILTERS = {
    "channel": frozenset({"whatsapp", "instagram", "webchat"}),
    "state": frozenset(st.value for st in S),
    "priority": frozenset({"normal", "urgent"}),
    "assigned": frozenset({"me", "none"}),
}
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def encode_cursor(key: QueueKey | None) -> str | None:
    if key is None:
        return None
    u, rank, ts, cid = key
    raw = json.dumps([u, rank, ts.astimezone(timezone.utc).isoformat(), cid], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def decode_cursor(value: str | None) -> QueueKey | None:
    """Cursor opaco e estritamente validado. Só posiciona dentro da fila da marca."""
    if not value:
        return None
    try:
        if len(value) > 200:
            raise ValueError
        raw = json.loads(base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)))
        u, rank, ts, cid = raw
        when = datetime.fromisoformat(ts)
        if (u not in (0, 1) or not isinstance(rank, int) or not 0 <= rank <= 9 or when.tzinfo is None
                or not isinstance(cid, str) or not _UUID.fullmatch(cid)):
            raise ValueError
        return (u, rank, when, cid)
    except (ValueError, TypeError, binascii.Error, UnicodeDecodeError, RecursionError):
        raise ConnectError("connect_cursor_invalid", 400) from None


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


class _Refused(Exception):
    def __init__(self, error: ConnectError, c: Conversation, actor: str):
        self.error, self.c, self.actor = error, c, actor


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id() -> str:
    return str(uuid.uuid4())


def _sender_key(c: Conversation) -> tuple[str, str, str, str]:
    return (c.tenant, c.channel, c.account_id, c.sender_ref)


class ConnectEngine:
    def __init__(self, accounts: list[ChannelAccount], adapters: dict[str, ChannelAdapter],
                 kb: KnowledgeBase, *, retention: timedelta = timedelta(hours=24),
                 clock=_now, store=None):
        self.accounts = {(a.channel.value, a.account_id): a for a in accounts}
        self.adapters = adapters
        self.kb = kb
        self.retention = retention
        self.clock = clock
        self.store = store or InMemoryStore()

    def with_store(self, store) -> "ConnectEngine":
        """Mesmas contas, adaptadores e base; outro repositório (ex.: sessão da requisição)."""
        bound = copy.copy(self)
        bound.store = store
        return bound

    # ------------------------------------------------------------ apoio
    def _run(self, fn, *, readonly: bool = False):
        for attempt in range(_RETRIES):
            try:
                with self.store.transaction(now=self.clock(), readonly=readonly) as tx:
                    return fn(tx)
            except Exception as exc:
                if attempt + 1 < _RETRIES and self.store.is_retryable(exc):
                    continue
                raise

    def account(self, channel: str, account_id: str) -> ChannelAccount:
        acc = self.accounts.get((channel, account_id))
        if acc is None:
            raise ConnectError("account_not_registered", 403)
        return acc

    def _trail(self, tx, c: Conversation | None, action: str, actor: str | None = None,
               detail: str | None = None, *, tenant: str | None = None):
        tx.trail_add(TrailEvent(self.clock(), c.tenant if c else tenant, c.id if c else None, action, actor,
                                detail, c.channel if c else None, c.state.value if c else None))

    def _move(self, c: Conversation, target: S, actor: str | None = None, detail: str | None = None, tx=None):
        if c.state == target:
            return
        if target not in TRANSITIONS[c.state]:
            raise ConnectError(f"transition_not_allowed:{c.state.value}->{target.value}")
        c.state = target
        if tx is not None:
            self._trail(tx, c, "state." + target.value, actor, detail)

    def _get(self, tx, tenant: str, conversation_id: str) -> Conversation:
        c = tx.get(tenant, conversation_id)
        if c is None:   # outra marca == inexistente
            raise ConnectError("conversation_not_found", 404)
        self._purge_conversation(c, self.clock())
        return c

    def get(self, tenant: str, conversation_id: str) -> Conversation:
        return self._run(lambda tx: self._get(tx, tenant, conversation_id))

    def open(self, tenant: str, conversation_id: str, actor: str | None) -> tuple[Conversation, dict[str, str]]:
        """Detalhe com conteúdo: registra a abertura na trilha oficial."""
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            self._trail(tx, c, "content.viewed", actor)
            return c, tx.prefs_get(tenant, c.sender_ref, self.clock())
        return self._run(op)

    def inbox(self, tenant: str) -> list[Conversation]:
        now = self.clock()

        def op(tx):
            rows = tx.list(tenant)
            for c in rows:
                self._purge_conversation(c, now)
            return rows
        return sorted(self._run(op, readonly=True), key=queue_sort)

    def inbox_page(self, tenant: str, *, user_id: str | None = None, cursor: str | None = None,
                   limit: int = 30, **filters) -> dict:
        """Fila paginada por cursor, com filtros fechados e contagens compactas."""
        clean = {}
        for key, value in filters.items():
            if value in (None, ""):
                continue
            if key not in QUEUE_FILTERS or value not in QUEUE_FILTERS[key]:
                raise ConnectError("connect_filter_invalid", 422)
            clean[key] = value
        position = decode_cursor(cursor)
        limit = max(1, min(int(limit), PAGE_MAX))
        now = self.clock()

        def op(tx):
            rows, nxt = tx.page(tenant, clean, position, limit, user_id)
            for c in rows:
                self._purge_conversation(c, now)
            return rows, nxt, tx.counts(tenant, user_id)
        rows, nxt, counts = self._run(op, readonly=True)
        return {"rows": rows, "next_cursor": encode_cursor(nxt), "counts": counts}

    def contact_context(self, tenant: str, c: Conversation, directory: ContactDirectory,
                        *, identity_visible: bool = True) -> dict:
        """O que o atendente precisa ver antes de responder: identidade, consentimento e bloqueios.

        Só IDs técnicos, código público e nome de cadastros ELEGÍVEIS da marca
        (mesma regra de `directory.exists`), nunca telefone completo.
        """
        def op(tx):
            block = self._outbound_block(tx, c, directory)
            return block, tx.suppressed(_sender_key(c))
        block, suppressed = self._run(op, readonly=True)
        identity = c.identity if identity_visible else IdentityLookup(IdentityStatus.UNKNOWN)
        person = policy = None
        candidates: list[dict] = []
        if identity.person_id and identity.status in (IdentityStatus.CONFIRMED, IdentityStatus.SUGGESTED):
            found = directory.describe(tenant, [identity.person_id])
            person = found[0] if found else None
            if person:
                p = directory.policy(tenant, identity.person_id)
                policy = {"consent_whatsapp": p.consent_whatsapp, "do_not_contact": p.do_not_contact,
                          "archived": p.archived}
        elif identity.status is IdentityStatus.AMBIGUOUS:
            candidates = directory.describe(tenant, list(c.observed_identity.candidate_ids))
        closes = c.last_inbound_at + SERVICE_WINDOW if c.last_inbound_at else None
        return {"identity": identity.status.value, "person": person, "candidates": candidates,
                "policy": policy, "suppressed": suppressed, "archived_match": c.observed_identity.archived_match,
                "reply_allowed": block is None, "reply_block": block,
                "service_window_closes_at": closes.isoformat() if closes else None}

    # ------------------------------------------------------------ entrada
    def receive(self, channel: str, account_id: str, body: bytes, headers: dict[str, str],
                directory: ContactDirectory) -> dict:
        acc = self.account(channel, account_id)
        adapter = self.adapters[acc.adapter]
        adapter.verify(body, headers)
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            raise AdapterError("connect_invalid_json") from None
        parsed = adapter.parse(payload, acc)
        return self.ingest(parsed, directory)

    def ingest(self, parsed: list[ParsedInbound], directory: ContactDirectory) -> dict:
        for item in parsed:
            ev = item.event
            if self.account(ev.channel.value, ev.account_id).tenant != ev.tenant:
                raise ConnectError("account_tenant_mismatch", 403)
        # Ordem determinística = ordem de travas estável entre lotes concorrentes.
        ordered = sorted(parsed, key=lambda p: (p.event.sender_ref, p.event.occurred_at, p.event.event_key))

        def op(tx):
            result = {"processed": 0, "duplicates": 0, "ignored": 0, "conversations": []}
            now = self.clock()
            for item in ordered:
                ev = item.event
                if now - ev.occurred_at > MAX_EVENT_AGE:
                    result["ignored"] += 1
                    continue
                if not tx.reserve_event(ev.tenant, ev.channel.value, ev.account_id, ev.event_key,
                                        ev.kind.value, now):
                    result["duplicates"] += 1
                    continue
                if ev.kind is not EventKind.MESSAGE:
                    continue  # status/sistema não movem a caixa de entrada
                c = self._record_inbound(tx, item, directory, now)
                result["processed"] += 1
                if c.id not in result["conversations"]:
                    result["conversations"].append(c.id)
            return result
        return self._run(op)

    def _record_inbound(self, tx, item: ParsedInbound, directory: ContactDirectory, now: datetime) -> Conversation:
        ev = item.event
        key = (ev.tenant, ev.channel.value, ev.account_id, ev.sender_ref)
        c, created = tx.open_for_sender(key, ev.sender_hint, now)
        self._purge_conversation(c, now)
        stale = bool(not created and c.last_inbound_at and ev.occurred_at < c.last_inbound_at)
        observed, identity = c.observed_identity, c.identity
        expires_at = ev.occurred_at + self.retention
        t = triage(ev.text, ev.tenant, self.kb)

        if item.identity is not None and not stale:
            observed = directory.lookup(ev.tenant, item.identity)
            if (identity.status is not IdentityStatus.CONFIRMED or observed.archived_match
                or (observed.status is not IdentityStatus.UNKNOWN
                    and identity.person_id not in observed.candidate_ids)):
                identity = observed
        suppressed = tx.suppressed(key)
        allow_draft = (
            not stale and not t.opt_out and not suppressed and expires_at > now and bool(t.draft_text)
            and c.state not in (S.BLOCKED, S.HUMAN_ACTIVE)
            and now - ev.occurred_at < SERVICE_WINDOW
            and self._contact_block(ev.tenant, identity, observed, directory) is None
        )

        if created:
            self._trail(tx, c, "conversation.opened")
        elif c.state is S.RESOLVED and not stale:
            self._move(c, S.NEW, detail="reopened_by_inbound", tx=tx)
            c.priority, c.handoff_reason, c.assigned_to = "normal", None, None
        c.identity, c.observed_identity = identity, observed

        erased_at = tx.erasure(key)
        text, cleared = ev.text, None
        if ev.text is not None and erased_at is not None and ev.occurred_at <= erased_at:
            text, cleared = None, "erased"      # reentrega atrasada não ressuscita conteúdo
        elif ev.text is not None and expires_at <= now:
            text, cleared = None, "expired"
        c.messages.append(Message(_id(), "in", ev.content_type, ev.occurred_at, text, expires_at, cleared=cleared))
        c.first_inbound_at = min(c.first_inbound_at or ev.occurred_at, ev.occurred_at)
        c.last_inbound_at = max(c.last_inbound_at or ev.occurred_at, ev.occurred_at)
        self._trail(tx, c, "message.in", detail=ev.content_type)
        if suppressed and c.state is not S.BLOCKED:
            self._block_opt_out(tx, c, key, now)
            return c
        self._apply_triage(tx, c, t, allow_draft, stale, expires_at, now)
        return c

    def _block_opt_out(self, tx, c: Conversation, key, now: datetime):
        self._move(c, S.BLOCKED, detail=HandoffReason.OPT_OUT.value, tx=tx)
        c.handoff_reason = HandoffReason.OPT_OUT
        c.assigned_to = None
        c.flags.add("registrar_revogacao_no_crm")
        self._discard_pending(c, None, now)
        if tx.suppress(key, HandoffReason.OPT_OUT.value, now):
            self._trail(tx, c, "optout.suppressed", detail=HandoffReason.OPT_OUT.value)

    def _apply_triage(self, tx, c: Conversation, t: Triage, allow_draft: bool, stale: bool,
                      expires_at: datetime, now: datetime):
        c.flags.update(t.flags)
        if t.priority == "urgent":
            c.priority = "urgent"
        if c.state is S.BLOCKED:
            return
        if t.opt_out:
            self._block_opt_out(tx, c, _sender_key(c), now)
            return
        if stale and (t.handoff is None or c.state is S.RESOLVED):
            return
        if c.state is S.NEW:
            self._move(c, S.TRIAGE, detail=t.intent, tx=tx)
        self._discard_pending(c, None, now)
        if c.handoff_reason is HandoffReason.URGENCY and t.handoff is not HandoffReason.URGENCY:
            return
        if allow_draft:
            c.drafts.append(Draft(_id(), t.draft_text, t.draft_ref, expires_at, created_at=now))
            self._trail(tx, c, "draft.suggested", detail=t.draft_ref)
        reason = t.handoff
        if reason is None and c.identity.status is IdentityStatus.AMBIGUOUS:
            reason = HandoffReason.IDENTITY
        if reason is not None and c.state is not S.HUMAN_ACTIVE:
            self._handoff(tx, c, reason, actor=None)
        elif reason is not None:
            c.handoff_reason = reason

    def _discard_pending(self, c: Conversation, actor: str | None, now: datetime | None = None):
        for d in c.drafts:
            if d.status is DraftStatus.PENDING:
                d.status, d.decided_by, d.decided_at = DraftStatus.DISCARDED, actor, now or self.clock()

    # ------------------------------------------------------------ atendimento humano
    def _handoff(self, tx, c: Conversation, reason: HandoffReason, actor: str | None) -> Conversation:
        self._require_owner(c, actor)
        if c.state is S.BLOCKED:
            raise ConnectError("conversation_blocked")
        if c.state is S.NEW:
            self._move(c, S.TRIAGE, actor, "handoff", tx=tx)
        self._move(c, S.AWAITING_HUMAN, actor, reason.value, tx=tx)
        if c.handoff_reason is not HandoffReason.URGENCY:
            c.handoff_reason = reason
        c.assigned_to = None
        return c

    def handoff(self, tenant: str, conversation_id: str, reason: HandoffReason, actor: str | None):
        return self._run(lambda tx: self._handoff(tx, self._get(tx, tenant, conversation_id), reason, actor))

    def assign(self, tenant: str, conversation_id: str, user_id: str) -> Conversation:
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            if c.state not in (S.TRIAGE, S.AWAITING_HUMAN, S.HUMAN_ACTIVE):
                raise ConnectError("conversation_not_assignable")
            self._require_owner(c, user_id)
            if c.state is S.HUMAN_ACTIVE:
                return c
            c.assigned_to = user_id
            self._move(c, S.HUMAN_ACTIVE, user_id, tx=tx)
            self._trail(tx, c, "conversation.assigned", user_id)
            return c
        return self._run(op)

    def resolve(self, tenant: str, conversation_id: str, user_id: str) -> Conversation:
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            self._require_owner(c, user_id)
            self._move(c, S.RESOLVED, user_id, tx=tx)
            c.assigned_to = None
            self._discard_pending(c, user_id)
            return c
        return self._run(op)

    def discard_draft(self, tenant: str, conversation_id: str, draft_id: str, user_id: str) -> Conversation:
        """Recusa humana de um rascunho da Soprana."""
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            self._require_owner(c, user_id)
            d = next((d for d in c.drafts if d.id == draft_id and d.status is DraftStatus.PENDING), None)
            if d is None:
                raise ConnectError("draft_not_pending", 404)
            d.status, d.decided_by, d.decided_at = DraftStatus.DISCARDED, user_id, self.clock()
            self._trail(tx, c, "draft.discarded", user_id, d.source)
            return c
        return self._run(op)

    def confirm_identity(self, tenant: str, conversation_id: str, person_id: str, user_id: str,
                         directory: ContactDirectory) -> Conversation:
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            self._require_owner(c, user_id)
            if not directory.exists(tenant, person_id):
                raise ConnectError("person_not_found", 404)   # nunca cria pessoa
            observed = c.observed_identity
            if observed.status in (IdentityStatus.SUGGESTED, IdentityStatus.AMBIGUOUS):
                if person_id not in observed.candidate_ids:
                    raise ConnectError("person_not_candidate", 409)
            c.identity = IdentityLookup(IdentityStatus.CONFIRMED, person_id, 1)
            self._trail(tx, c, "identity.confirmed", user_id)
            return c
        return self._run(op)

    def _require_owner(self, c: Conversation, actor: str | None) -> None:
        if c.state is S.HUMAN_ACTIVE and c.assigned_to != actor:
            raise ConnectError("conversation_already_assigned")

    def _contact_block(self, tenant: str, identity: IdentityLookup, observed: IdentityLookup,
                       directory: ContactDirectory) -> str | None:
        if observed.archived_match:
            return "person_archived"
        if identity.status is IdentityStatus.AMBIGUOUS:
            return "identity_required"
        if identity.person_id:
            p = directory.policy(tenant, identity.person_id)
            if p.archived:
                return "person_archived"
            if p.do_not_contact:
                return "do_not_contact"
            if p.consent_whatsapp == "revogado":
                return "consent_revoked"
        return None

    def _outbound_block(self, tx, c: Conversation, directory: ContactDirectory) -> str | None:
        if c.state is S.BLOCKED:
            return "conversation_blocked"
        if tx.suppressed(_sender_key(c)):
            return "sender_suppressed"
        block = self._contact_block(c.tenant, c.identity, c.observed_identity, directory)
        if block:
            return block
        if not c.last_inbound_at or self.clock() - c.last_inbound_at >= SERVICE_WINDOW:
            return "service_window_closed_template_required"
        return None

    def reply(self, tenant: str, conversation_id: str, text: str | None, user_id: str,
              directory: ContactDirectory, draft_id: str | None = None,
              reply_key: uuid.UUID | None = None) -> Message:
        """Envio por ato humano (texto próprio ou rascunho aprovado)."""
        if not user_id:
            raise ConnectError("human_approval_required", 403)

        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            try:
                return self._reply(tx, c, text, user_id, directory, draft_id, reply_key)
            except ConnectError as exc:
                if exc.code in BLOCK_CODES:
                    raise _Refused(exc, c, user_id) from None
                raise
        try:
            return self._run(op)
        except _Refused as refused:
            c = refused.c
            self._run(lambda tx: self._trail(tx, c, "reply.blocked", refused.actor, refused.error.code))
            raise refused.error from None

    def _reply(self, tx, c: Conversation, text, user_id, directory, draft_id, reply_key) -> Message:
        if c.state is S.BLOCKED:
            raise ConnectError("conversation_blocked")
        if c.state is not S.HUMAN_ACTIVE or c.assigned_to != user_id:
            raise ConnectError("assign_before_reply")
        if reply_key is not None:
            previous = next((m for m in reversed(c.messages) if m.reply_key == reply_key
                             and m.author == user_id), None)
            if previous is not None:
                if (previous.text is None or draft_id != previous.reply_draft_id
                    or ((text is not None or draft_id is None) and (text or "").strip() != previous.text)):
                    raise ConnectError("reply_key_conflict")
                return previous
        block = self._outbound_block(tx, c, directory)
        if block:
            raise ConnectError(block)
        draft = None
        if draft_id:
            draft = next((d for d in c.drafts if d.id == draft_id and d.status is DraftStatus.PENDING), None)
            if draft is None:
                raise ConnectError("draft_not_pending", 404)
            if draft.unreadable or not draft.text:
                raise ConnectError("draft_content_unavailable", 409)
            if text is not None and text.strip() != draft.text:
                raise ConnectError("draft_text_mismatch", 422)
            text = draft.text
        text = (text or "").strip()
        if not text or len(text) > 1000 or any(0xD800 <= ord(char) <= 0xDFFF for char in text):
            raise ConnectError("reply_text_invalid", 422)
        acc = self.account(c.channel, c.account_id)
        out = OutboundMessage(c.tenant, acc.channel, c.account_id, c.sender_ref, text, user_id, c.id)
        sent = self.adapters[acc.adapter].send(out)
        if not sent.ok:
            raise ConnectError(sent.blocked_reason or "send_failed", 503)
        now = self.clock()
        msg = Message(_id(), "out", "text", now, text, now + self.retention, user_id, sent.provider_ref,
                      reply_key, draft_id)
        c.messages.append(msg)
        if draft:
            draft.status, draft.decided_by, draft.decided_at = DraftStatus.APPROVED, user_id, now
        self._discard_pending(c, user_id, now)
        c.first_human_reply_at = c.first_human_reply_at or now
        self._trail(tx, c, "message.out", user_id, draft.source if draft else "human_text")
        return msg

    # ------------------------------------------------------------ memória por contato
    def remember(self, tenant: str, conversation_id: str, key: str, value: str, user_id: str):
        if key not in MEMORY_KEYS:
            raise ConnectError("memory_key_not_allowed", 422)   # nada clínico, nada livre
        value = value.strip().lower()
        if value not in MEMORY_VALUES[key]:
            raise ConnectError("memory_value_not_allowed", 422)

        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            now = self.clock()
            tx.prefs_set(tenant, c.sender_ref, key, value, now + self.retention, user_id, now)
            self._trail(tx, c, "memory.set", user_id, key)
        self._run(op)

    def recall(self, tenant: str, conversation_id: str) -> dict[str, str]:
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            return tx.prefs_get(tenant, c.sender_ref, self.clock())
        return self._run(op)

    # ------------------------------------------------------------ retenção / exclusão
    def purge(self, *, batch_size: int = 500) -> dict[str, int]:
        """Expurgo por relógio. Idempotente; contagens por classe de dado."""
        now = self.clock()
        if hasattr(self.store, "cipher"):
            from .maintenance import purge_expired
            return purge_expired(self.store, now, batch_size=batch_size)

        def op(tx):
            counts = {"messages": 0, "drafts": 0, "preferences": 0}
            for c in tx.conversations.values():
                before = sum(1 for d in c.drafts if d.cleared)
                counts["messages"] += self._purge_conversation(c, now)
                counts["drafts"] += sum(1 for d in c.drafts if d.cleared) - before
            for key in list(tx.memory):
                before = len(tx.memory[key])
                counts["preferences"] += before - len(tx.prefs_get(key[0], key[1], now))
            return counts
        return self._run(op)

    def _purge_conversation(self, c: Conversation, now: datetime) -> int:
        removed = 0
        for m in c.messages:
            if m.cleared is None and (m.text is not None or m.unreadable) and m.expires_at <= now:
                m.text, m.cleared, m.unreadable, removed = None, "expired", False, removed + 1
        for d in c.drafts:
            if d.cleared is None and d.expires_at <= now:
                d.text, d.cleared, d.unreadable = "", "expired", False
            if d.cleared:
                d.text = ""
                if d.status is DraftStatus.PENDING:
                    d.status, d.decided_at = DraftStatus.DISCARDED, now
        return removed

    def erase_contact(self, tenant: str, conversation_id: str, user_id: str) -> None:
        """Atende pedido de eliminação: apaga conteúdo e preferências, mantém a trilha mínima.

        A lápide (remetente + instante) faz qualquer conteúdo anterior àquele
        instante continuar eliminado: reentrega atrasada, retry e linha trazida
        por restauração (`maintenance.reapply_erasures`).
        """
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            now = self.clock()
            for m in c.messages:
                if m.cleared != "erased":
                    m.text, m.cleared, m.unreadable = None, "erased", False
            for d in c.drafts:
                d.text, d.cleared, d.unreadable = "", "erased", False
            self._discard_pending(c, user_id, now)
            tx.prefs_delete(tenant, c.sender_ref)
            tx.record_erasure(_sender_key(c), now, user_id)
            c.erased_at = now
            self._trail(tx, c, "contact.erased", user_id)
        self._run(op)

    # ------------------------------------------------------------ métricas
    def metrics(self, tenant: str) -> dict:
        rows = self._run(lambda tx: tx.list(tenant), readonly=True)
        by_state = {s.value: 0 for s in S}
        handoffs: dict[str, int] = {}
        waits = []
        for c in rows:
            by_state[c.state.value] += 1
            if c.handoff_reason:
                handoffs[c.handoff_reason.value] = handoffs.get(c.handoff_reason.value, 0) + 1
            if c.first_inbound_at and c.first_human_reply_at:
                waits.append((c.first_human_reply_at - c.first_inbound_at).total_seconds())
        return {"tenant": tenant, "conversations": len(rows), "by_state": by_state,
                "urgent_open": sum(1 for c in rows if c.priority == "urgent"
                                   and c.state not in (S.RESOLVED, S.BLOCKED)),
                "handoffs_by_reason": handoffs,
                "median_first_human_reply_s": median(waits) if waits else None}


def _content_state(item) -> str:
    if item.unreadable:
        return "unavailable"
    if item.cleared:
        return item.cleared
    return "present" if item.text else "absent"


def serialize(c: Conversation, *, detail: bool = False, identity_visible: bool = True) -> dict:
    """Formato da API/demonstração. Nunca expõe sender_ref completo nem identificador bruto."""
    pending = [d for d in c.drafts if d.status is DraftStatus.PENDING]
    identity = c.identity if identity_visible else IdentityLookup(IdentityStatus.UNKNOWN)
    out = {"id": c.id, "tenant": c.tenant, "channel": c.channel, "contact": c.sender_hint,
           "state": c.state.value, "priority": c.priority,
           "identity": identity.status.value, "identity_candidates": identity.candidates,
           "person_id": identity.person_id if identity.status is IdentityStatus.CONFIRMED else None,
           "assigned_to": c.assigned_to,
           "handoff_reason": c.handoff_reason.value if c.handoff_reason else None,
           "flags": sorted(c.flags),
           "last_inbound_at": c.last_inbound_at.isoformat() if c.last_inbound_at else None,
           "pending_drafts": len(pending)}
    if detail:
        # Sugestão só para o operador conferir antes de confirmar — nunca prova.
        out["suggested_person_id"] = (identity.person_id
                                      if identity.status is IdentityStatus.SUGGESTED else None)
        out["messages"] = [{"id": m.id, "direction": m.direction, "content_type": m.content_type,
                            "at": m.at.isoformat(), "author": m.author,
                            "text": (m.text.value if isinstance(m.text, UntrustedText) else m.text),
                            "untrusted": m.direction == "in",
                            "expired": m.text is None,
                            "content": _content_state(m)} for m in c.messages]
        out["drafts"] = [{"id": d.id, "text": d.text, "source": d.source, "status": d.status.value,
                          "content": _content_state(d)} for d in c.drafts]
    return out
