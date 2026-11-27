"""Motor do SoproLife Connect: caixa de entrada, estados, handoff e envio aprovado.

Fundação CONNECT-01 — **somente memória de processo**. Não há tabela nova
nem migration: o objetivo desta etapa é fixar contrato e regras. A
persistência (CONNECT-02) substitui `InMemoryStore` por um repositório SQL
com a mesma interface.

Invariantes que o motor garante:

1. Idempotência: o mesmo `event_key` nunca é processado duas vezes.
2. Isolamento: toda leitura exige `tenant`; conversa de outra marca é
   indistinguível de inexistente.
3. Identidade: uma mensagem nunca cria pessoa; correspondência única é só
   sugestão; `CONFIRMED` exige ato humano sobre pessoa existente.
4. Nada sai sem humano: `send` exige `user_id` e aprovação explícita; a
   Soprana só produz rascunho.
5. Bloqueio vence: opt-out, `nao_contatar`, consentimento revogado ou pessoa
   arquivada impedem qualquer saída. Opt-out bloqueia a conversa no ato e
   sinaliza ao operador registrar a revogação no CRM existente.
6. Conteúdo é efêmero: texto recebido expira (`retention`), é truncado,
   nunca entra na trilha de eventos e pode ser apagado por contato.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from statistics import median
import uuid

from .adapters import AdapterError, ChannelAdapter
from .contracts import (ChannelAccount, ConversationState as S, DraftStatus, EventKind,
                        HandoffReason, IdentityLookup, IdentityStatus,
                        OutboundMessage, ParsedInbound, TRANSITIONS, UntrustedText)
from .directory import ContactDirectory
from .soprana import KnowledgeBase, Triage, triage

SERVICE_WINDOW = timedelta(hours=24)   # janela de atendimento da Cloud API
MEMORY_VALUES = {
    "canal_preferido": frozenset({"whatsapp", "instagram", "webchat", "telefone"}),
    "melhor_horario": frozenset({"manhã", "tarde", "noite"}),
    "unidade_preferida": frozenset({"barra", "ipanema", "domiciliar", "zona_norte", "outra", "nao_definido"}),
    "idioma": frozenset({"pt", "pt-br", "en", "es"}),
}
MEMORY_KEYS = frozenset(MEMORY_VALUES)


class ConnectError(Exception):
    def __init__(self, code: str, status: int = 409):
        super().__init__(code)
        self.code = code
        self.status = status


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _id() -> str:
    return str(uuid.uuid4())


@dataclass
class Message:
    id: str
    direction: str                 # in | out
    content_type: str
    at: datetime
    text: UntrustedText | str | None = field(repr=False)
    expires_at: datetime
    author: str | None = None      # user_id para saída
    provider_ref: str | None = None
    reply_key: uuid.UUID | None = field(default=None, repr=False)
    reply_draft_id: str | None = None


@dataclass
class Draft:
    id: str
    text: str = field(repr=False)
    source: str                    # kb_id@versão
    expires_at: datetime
    status: DraftStatus = DraftStatus.PENDING
    decided_by: str | None = None


@dataclass
class Conversation:
    id: str
    tenant: str
    channel: str
    account_id: str
    sender_ref: str
    sender_hint: str
    state: S = S.NEW
    priority: str = "normal"
    identity: IdentityLookup = field(default_factory=lambda: IdentityLookup(IdentityStatus.UNKNOWN))
    observed_identity: IdentityLookup = field(default_factory=lambda: IdentityLookup(IdentityStatus.UNKNOWN),
                                              repr=False)
    assigned_to: str | None = None
    handoff_reason: HandoffReason | None = None
    flags: set[str] = field(default_factory=set)
    messages: list[Message] = field(default_factory=list)
    drafts: list[Draft] = field(default_factory=list)
    created_at: datetime = field(default_factory=_now)
    last_inbound_at: datetime | None = None
    first_human_reply_at: datetime | None = None


@dataclass(frozen=True)
class TrailEvent:
    """Trilha append-only — vocabulário fechado, sem conteúdo nem telefone."""
    at: datetime
    tenant: str
    conversation_id: str
    action: str
    actor: str | None = None
    detail: str | None = None


class InMemoryStore:
    def __init__(self):
        self.conversations: dict[str, Conversation] = {}
        self.by_sender: dict[tuple[str, str, str, str], str] = {}
        self.seen: set[tuple[str, str, str, str]] = set()
        self.memory: dict[tuple[str, str], dict[str, tuple[str, datetime]]] = {}
        self.trail: list[TrailEvent] = []
        self.duplicates = 0


class ConnectEngine:
    def __init__(self, accounts: list[ChannelAccount], adapters: dict[str, ChannelAdapter],
                 kb: KnowledgeBase, *, retention: timedelta = timedelta(hours=24),
                 clock=_now, store: InMemoryStore | None = None):
        self.accounts = {(a.channel.value, a.account_id): a for a in accounts}
        self.adapters = adapters
        self.kb = kb
        self.retention = retention
        self.clock = clock
        self.store = store or InMemoryStore()

    # ------------------------------------------------------------ apoio
    def account(self, channel: str, account_id: str) -> ChannelAccount:
        acc = self.accounts.get((channel, account_id))
        if acc is None:
            raise ConnectError("account_not_registered", 403)
        return acc

    def _trail(self, c: Conversation, action: str, actor: str | None = None, detail: str | None = None):
        self.store.trail.append(TrailEvent(self.clock(), c.tenant, c.id, action, actor, detail))

    def _move(self, c: Conversation, target: S, actor: str | None = None, detail: str | None = None):
        if c.state == target:
            return
        if target not in TRANSITIONS[c.state]:
            raise ConnectError(f"transition_not_allowed:{c.state.value}->{target.value}")
        c.state = target
        self._trail(c, "state." + target.value, actor, detail)

    def get(self, tenant: str, conversation_id: str) -> Conversation:
        c = self.store.conversations.get(conversation_id)
        if c is None or c.tenant != tenant:   # outra marca == inexistente
            raise ConnectError("conversation_not_found", 404)
        self._purge_conversation(c, self.clock())
        return c

    def inbox(self, tenant: str) -> list[Conversation]:
        now = self.clock()
        order = {S.AWAITING_HUMAN: 0, S.TRIAGE: 1, S.NEW: 1, S.HUMAN_ACTIVE: 2, S.BLOCKED: 3, S.RESOLVED: 4}
        rows = [c for c in self.store.conversations.values() if c.tenant == tenant]
        for c in rows:
            self._purge_conversation(c, now)
        return sorted(rows, key=lambda c: (c.priority != "urgent", order[c.state],
                                           -(c.last_inbound_at or c.created_at).timestamp()))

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
        result = {"processed": 0, "duplicates": 0, "conversations": []}
        for item in parsed:
            ev = item.event
            if self.account(ev.channel.value, ev.account_id).tenant != ev.tenant:
                raise ConnectError("account_tenant_mismatch", 403)
        for item in sorted(parsed, key=lambda p: (p.event.sender_ref, p.event.occurred_at)):
            ev = item.event
            event_key = (ev.tenant, ev.channel.value, ev.account_id, ev.event_key)
            if event_key in self.store.seen:
                result["duplicates"] += 1
                self.store.duplicates += 1
                continue
            if ev.kind is not EventKind.MESSAGE:
                self.store.seen.add(event_key)
                continue  # status/sistema não movem a caixa de entrada
            c = self._record_inbound(item, directory)
            self.store.seen.add(event_key)
            result["processed"] += 1
            if c.id not in result["conversations"]:
                result["conversations"].append(c.id)
        return result

    def _record_inbound(self, item: ParsedInbound, directory: ContactDirectory) -> Conversation:
        ev = item.event
        sender_key = (ev.tenant, ev.channel.value, ev.account_id, ev.sender_ref)
        cid = self.store.by_sender.get(sender_key)
        c = self.store.conversations[cid] if cid else None
        stale = bool(c and c.last_inbound_at and ev.occurred_at < c.last_inbound_at)
        observed = c.observed_identity if c else IdentityLookup(IdentityStatus.UNKNOWN)
        identity = c.identity if c else observed
        now = self.clock()
        expires_at = ev.occurred_at + self.retention
        t = triage(ev.text, ev.tenant, self.kb)

        # Consultas precedem cada mutação para permitir reentrega após falha.
        if item.identity is not None and not stale:
            observed = directory.lookup(ev.tenant, item.identity)
            if (identity.status is not IdentityStatus.CONFIRMED or observed.archived_match
                or (observed.status is not IdentityStatus.UNKNOWN
                    and identity.person_id not in observed.candidate_ids)):
                identity = observed
        allow_draft = (
            not stale and not t.opt_out and expires_at > now and bool(t.draft_text)
            and (c is None or c.state not in (S.BLOCKED, S.HUMAN_ACTIVE))
            and now - ev.occurred_at < SERVICE_WINDOW
            and self._contact_block(ev.tenant, identity, observed, directory) is None
        )

        if c is None:
            c = Conversation(_id(), ev.tenant, ev.channel.value, ev.account_id, ev.sender_ref,
                             ev.sender_hint, created_at=now)
            self.store.conversations[c.id] = c
            self.store.by_sender[sender_key] = c.id
            self._trail(c, "conversation.opened")
        elif c.state is S.RESOLVED and not stale:
            self._move(c, S.NEW, detail="reopened_by_inbound")
            c.priority, c.handoff_reason, c.assigned_to = "normal", None, None
        c.identity, c.observed_identity = identity, observed
        c.messages.append(Message(_id(), "in", ev.content_type, ev.occurred_at,
                                  ev.text if expires_at > now else None, expires_at))
        c.last_inbound_at = max(c.last_inbound_at or ev.occurred_at, ev.occurred_at)
        self._trail(c, "message.in", detail=ev.content_type)
        self._apply_triage(c, t, allow_draft, stale, expires_at)
        return c

    def _apply_triage(self, c: Conversation, t: Triage, allow_draft: bool, stale: bool,
                      expires_at: datetime):
        c.flags.update(t.flags)
        if t.priority == "urgent":
            c.priority = "urgent"
        if c.state is S.BLOCKED:
            return
        if t.opt_out:
            self._move(c, S.BLOCKED, detail=HandoffReason.OPT_OUT.value)
            c.handoff_reason = HandoffReason.OPT_OUT
            c.assigned_to = None
            c.flags.add("registrar_revogacao_no_crm")
            self._discard_pending(c, None)
            return
        if stale and (t.handoff is None or c.state is S.RESOLVED):
            return
        if c.state is S.NEW:
            self._move(c, S.TRIAGE, detail=t.intent)
        self._discard_pending(c, None)
        if c.handoff_reason is HandoffReason.URGENCY and t.handoff is not HandoffReason.URGENCY:
            return
        if allow_draft:
            c.drafts.append(Draft(_id(), t.draft_text, t.draft_ref, expires_at))
            self._trail(c, "draft.suggested", detail=t.draft_ref)
        reason = t.handoff
        if reason is None and c.identity.status is IdentityStatus.AMBIGUOUS:
            reason = HandoffReason.IDENTITY
        if reason is not None and c.state is not S.HUMAN_ACTIVE:
            self.handoff(c.tenant, c.id, reason, actor=None)
        elif reason is not None:
            c.handoff_reason = reason

    def _discard_pending(self, c: Conversation, actor: str | None):
        for d in c.drafts:
            if d.status is DraftStatus.PENDING:
                d.status, d.decided_by = DraftStatus.DISCARDED, actor

    # ------------------------------------------------------------ atendimento humano
    def handoff(self, tenant: str, conversation_id: str, reason: HandoffReason, actor: str | None):
        c = self.get(tenant, conversation_id)
        self._require_owner(c, actor)
        if c.state is S.BLOCKED:
            raise ConnectError("conversation_blocked")
        if c.state is S.NEW:
            self._move(c, S.TRIAGE, actor, "handoff")
        self._move(c, S.AWAITING_HUMAN, actor, reason.value)
        if c.handoff_reason is not HandoffReason.URGENCY:
            c.handoff_reason = reason
        c.assigned_to = None
        return c

    def assign(self, tenant: str, conversation_id: str, user_id: str) -> Conversation:
        c = self.get(tenant, conversation_id)
        if c.state not in (S.TRIAGE, S.AWAITING_HUMAN, S.HUMAN_ACTIVE):
            raise ConnectError("conversation_not_assignable")
        self._require_owner(c, user_id)
        if c.state is S.HUMAN_ACTIVE:
            return c
        self._move(c, S.HUMAN_ACTIVE, user_id)
        c.assigned_to = user_id
        self._trail(c, "conversation.assigned", user_id)
        return c

    def resolve(self, tenant: str, conversation_id: str, user_id: str) -> Conversation:
        c = self.get(tenant, conversation_id)
        self._require_owner(c, user_id)
        self._move(c, S.RESOLVED, user_id)
        c.assigned_to = None
        self._discard_pending(c, user_id)
        return c

    def confirm_identity(self, tenant: str, conversation_id: str, person_id: str, user_id: str,
                         directory: ContactDirectory) -> Conversation:
        c = self.get(tenant, conversation_id)
        self._require_owner(c, user_id)
        if not directory.exists(tenant, person_id):
            raise ConnectError("person_not_found", 404)   # nunca cria pessoa
        observed = c.observed_identity
        if observed.status in (IdentityStatus.SUGGESTED, IdentityStatus.AMBIGUOUS):
            if person_id not in observed.candidate_ids:
                raise ConnectError("person_not_candidate", 409)
        c.identity = IdentityLookup(IdentityStatus.CONFIRMED, person_id, 1)
        self._trail(c, "identity.confirmed", user_id)
        return c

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

    def _outbound_block(self, c: Conversation, directory: ContactDirectory) -> str | None:
        if c.state is S.BLOCKED:
            return "conversation_blocked"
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
        c = self.get(tenant, conversation_id)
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
        block = self._outbound_block(c, directory)
        if block:
            raise ConnectError(block)
        draft = None
        if draft_id:
            draft = next((d for d in c.drafts if d.id == draft_id and d.status is DraftStatus.PENDING), None)
            if draft is None:
                raise ConnectError("draft_not_pending", 404)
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
            draft.status, draft.decided_by = DraftStatus.APPROVED, user_id
        self._discard_pending(c, user_id)
        c.first_human_reply_at = c.first_human_reply_at or now
        self._trail(c, "message.out", user_id, draft.source if draft else "human_text")
        return msg

    # ------------------------------------------------------------ memória por contato
    def remember(self, tenant: str, conversation_id: str, key: str, value: str, user_id: str):
        c = self.get(tenant, conversation_id)
        if key not in MEMORY_KEYS:
            raise ConnectError("memory_key_not_allowed", 422)   # nada clínico, nada livre
        value = value.strip().lower()
        if value not in MEMORY_VALUES[key]:
            raise ConnectError("memory_value_not_allowed", 422)
        self.store.memory.setdefault((tenant, c.sender_ref), {})[key] = (value, self.clock() + self.retention)
        self._trail(c, "memory.set", user_id, key)

    def recall(self, tenant: str, conversation_id: str) -> dict[str, str]:
        c = self.get(tenant, conversation_id)
        return {k: v for k, (v, _) in self.store.memory.get((tenant, c.sender_ref), {}).items()}

    # ------------------------------------------------------------ retenção / exclusão
    def purge(self) -> int:
        now = self.clock()
        return sum(self._purge_conversation(c, now) for c in self.store.conversations.values())

    def _purge_conversation(self, c: Conversation, now: datetime) -> int:
        removed = 0
        for m in c.messages:
            if m.text is not None and m.expires_at <= now:
                m.text, removed = None, removed + 1
        for d in c.drafts:
            if d.expires_at <= now:
                d.text = ""
                if d.status is DraftStatus.PENDING:
                    d.status = DraftStatus.DISCARDED
        memory_key = (c.tenant, c.sender_ref)
        if memory_key in self.store.memory:
            live = {k: v for k, v in self.store.memory[memory_key].items() if v[1] > now}
            if live:
                self.store.memory[memory_key] = live
            else:
                self.store.memory.pop(memory_key)
        return removed

    def erase_contact(self, tenant: str, conversation_id: str, user_id: str) -> None:
        """Atende pedido de eliminação: apaga conteúdo e memória, mantém a trilha mínima."""
        c = self.get(tenant, conversation_id)
        for m in c.messages:
            m.text = None
        for d in c.drafts:
            d.text = ""
        self._discard_pending(c, user_id)
        self.store.memory.pop((tenant, c.sender_ref), None)
        self._trail(c, "contact.erased", user_id)

    # ------------------------------------------------------------ métricas
    def metrics(self, tenant: str) -> dict:
        rows = [c for c in self.store.conversations.values() if c.tenant == tenant]
        by_state = {s.value: 0 for s in S}
        handoffs: dict[str, int] = {}
        waits = []
        for c in rows:
            by_state[c.state.value] += 1
            if c.handoff_reason:
                handoffs[c.handoff_reason.value] = handoffs.get(c.handoff_reason.value, 0) + 1
            first_in = next((m.at for m in c.messages if m.direction == "in"), None)
            if first_in and c.first_human_reply_at:
                waits.append((c.first_human_reply_at - first_in).total_seconds())
        return {"tenant": tenant, "conversations": len(rows), "by_state": by_state,
                "urgent_open": sum(1 for c in rows if c.priority == "urgent"
                                   and c.state not in (S.RESOLVED, S.BLOCKED)),
                "handoffs_by_reason": handoffs,
                "median_first_human_reply_s": median(waits) if waits else None}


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
                            "expired": m.text is None} for m in c.messages]
        out["drafts"] = [{"id": d.id, "text": d.text, "source": d.source, "status": d.status.value}
                         for d in c.drafts]
    return out
