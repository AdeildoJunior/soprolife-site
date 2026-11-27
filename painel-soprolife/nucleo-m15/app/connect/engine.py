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
import uuid

from .adapters import AdapterError, ChannelAdapter
from .contracts import (ChannelAccount, ConversationState as S, DraftStatus, EventKind,
                        HandoffReason, IdentityLookup, IdentityStatus, InboundEvent,
                        OutboundMessage, ParsedInbound, TRANSITIONS, UntrustedText)
from .directory import ContactDirectory
from .soprana import KnowledgeBase, triage

SERVICE_WINDOW = timedelta(hours=24)   # janela de atendimento da Cloud API
MEMORY_KEYS = frozenset({"canal_preferido", "melhor_horario", "unidade_preferida", "idioma"})
MEMORY_MAX = 80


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
    text: UntrustedText | str | None
    expires_at: datetime
    author: str | None = None      # user_id para saída
    provider_ref: str | None = None


@dataclass
class Draft:
    id: str
    text: str
    source: str                    # kb_id@versão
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
        self.seen: set[str] = set()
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
        return c

    def inbox(self, tenant: str) -> list[Conversation]:
        self.purge()
        order = {S.AWAITING_HUMAN: 0, S.TRIAGE: 1, S.NEW: 1, S.HUMAN_ACTIVE: 2, S.BLOCKED: 3, S.RESOLVED: 4}
        rows = [c for c in self.store.conversations.values() if c.tenant == tenant]
        return sorted(rows, key=lambda c: (c.priority != "urgent", order[c.state],
                                           -(c.last_inbound_at or c.created_at).timestamp()))

    # ------------------------------------------------------------ entrada
    def receive(self, channel: str, account_id: str, body: bytes, headers: dict[str, str],
                payload: dict, directory: ContactDirectory) -> dict:
        acc = self.account(channel, account_id)
        adapter = self.adapters[acc.adapter]
        adapter.verify(body, headers)              # bytes originais, antes do parse
        parsed = adapter.parse(payload, acc)
        return self.ingest(parsed, directory)

    def ingest(self, parsed: list[ParsedInbound], directory: ContactDirectory) -> dict:
        result = {"processed": 0, "duplicates": 0, "conversations": []}
        for item in sorted(parsed, key=lambda p: (p.event.sender_ref, p.event.occurred_at)):
            ev = item.event
            if (ev.channel.value, ev.account_id) not in self.accounts:
                raise ConnectError("account_not_registered", 403)
            if ev.event_key in self.store.seen:
                result["duplicates"] += 1
                self.store.duplicates += 1
                continue
            self.store.seen.add(ev.event_key)
            if ev.kind is not EventKind.MESSAGE:
                continue  # status/sistema não movem a caixa de entrada
            c = self._conversation_for(ev)
            if c.identity.status is not IdentityStatus.CONFIRMED and item.identity is not None:
                c.identity = directory.lookup(ev.tenant, item.identity)
            # `item.identity` sai de escopo aqui: o identificador bruto não é guardado.
            c.messages.append(Message(_id(), "in", ev.content_type, ev.occurred_at, ev.text,
                                      ev.occurred_at + self.retention))
            c.last_inbound_at = max(c.last_inbound_at or ev.occurred_at, ev.occurred_at)
            self._trail(c, "message.in", detail=ev.content_type)
            self._triage(c, ev, directory)
            result["processed"] += 1
            if c.id not in result["conversations"]:
                result["conversations"].append(c.id)
        return result

    def _conversation_for(self, ev: InboundEvent) -> Conversation:
        key = (ev.tenant, ev.channel.value, ev.account_id, ev.sender_ref)
        cid = self.store.by_sender.get(key)
        c = self.store.conversations.get(cid) if cid else None
        if c is None:
            c = Conversation(_id(), ev.tenant, ev.channel.value, ev.account_id, ev.sender_ref,
                             ev.sender_hint, created_at=self.clock())
            self.store.conversations[c.id] = c
            self.store.by_sender[key] = c.id
            self._trail(c, "conversation.opened")
        elif c.state is S.RESOLVED:
            self._move(c, S.NEW, detail="reopened_by_inbound")
            c.priority, c.handoff_reason, c.assigned_to = "normal", None, None
        return c

    def _triage(self, c: Conversation, ev: InboundEvent, directory: ContactDirectory):
        if c.state is S.BLOCKED:
            return  # mensagem é registrada, mas nada é sugerido para sair
        t = triage(ev.text, c.tenant, self.kb)
        c.flags.update(t.flags)
        if t.priority == "urgent":
            c.priority = "urgent"
        if t.opt_out:
            self._move(c, S.BLOCKED, detail=HandoffReason.OPT_OUT.value)
            c.handoff_reason = HandoffReason.OPT_OUT
            c.flags.add("registrar_revogacao_no_crm")
            self._discard_pending(c, None)
            return
        if c.state is S.NEW:
            self._move(c, S.TRIAGE, detail=t.intent)
        if t.draft_text and self._outbound_block(c, directory) is None:
            self._discard_pending(c, None)
            c.drafts.append(Draft(_id(), t.draft_text, t.draft_ref))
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
        if c.state is S.BLOCKED:
            raise ConnectError("conversation_blocked")
        if c.state is S.NEW:
            self._move(c, S.TRIAGE, actor, "handoff")
        self._move(c, S.AWAITING_HUMAN, actor, reason.value)
        c.handoff_reason, c.assigned_to = reason, None
        return c

    def assign(self, tenant: str, conversation_id: str, user_id: str) -> Conversation:
        c = self.get(tenant, conversation_id)
        if c.state not in (S.TRIAGE, S.AWAITING_HUMAN, S.HUMAN_ACTIVE):
            raise ConnectError("conversation_not_assignable")
        if c.state is not S.HUMAN_ACTIVE:
            self._move(c, S.HUMAN_ACTIVE, user_id)
        c.assigned_to = user_id
        self._trail(c, "conversation.assigned", user_id)
        return c

    def resolve(self, tenant: str, conversation_id: str, user_id: str) -> Conversation:
        c = self.get(tenant, conversation_id)
        self._move(c, S.RESOLVED, user_id)
        self._discard_pending(c, user_id)
        return c

    def confirm_identity(self, tenant: str, conversation_id: str, person_id: str, user_id: str,
                         directory: ContactDirectory) -> Conversation:
        c = self.get(tenant, conversation_id)
        if not directory.exists(tenant, person_id):
            raise ConnectError("person_not_found", 404)   # nunca cria pessoa
        c.identity = IdentityLookup(IdentityStatus.CONFIRMED, person_id, 1)
        self._trail(c, "identity.confirmed", user_id)
        return c

    def _outbound_block(self, c: Conversation, directory: ContactDirectory) -> str | None:
        if c.state is S.BLOCKED:
            return "conversation_blocked"
        if c.identity.person_id:
            p = directory.policy(c.tenant, c.identity.person_id)
            if p.archived:
                return "person_archived"
            if p.do_not_contact:
                return "do_not_contact"
            if p.consent_whatsapp == "revogado":
                return "consent_revoked"
        if not c.last_inbound_at or self.clock() - c.last_inbound_at > SERVICE_WINDOW:
            return "service_window_closed_template_required"
        return None

    def reply(self, tenant: str, conversation_id: str, text: str, user_id: str,
              directory: ContactDirectory, draft_id: str | None = None) -> Message:
        """Envio por ato humano (texto próprio ou rascunho aprovado)."""
        if not user_id:
            raise ConnectError("human_approval_required", 403)
        c = self.get(tenant, conversation_id)
        if c.state is not S.HUMAN_ACTIVE or c.assigned_to != user_id:
            raise ConnectError("assign_before_reply")
        text = (text or "").strip()
        if not text or len(text) > 1000:
            raise ConnectError("reply_text_invalid", 422)
        block = self._outbound_block(c, directory)
        if block:
            raise ConnectError(block)
        draft = None
        if draft_id:
            draft = next((d for d in c.drafts if d.id == draft_id and d.status is DraftStatus.PENDING), None)
            if draft is None:
                raise ConnectError("draft_not_pending", 404)
        acc = self.account(c.channel, c.account_id)
        out = OutboundMessage(c.tenant, acc.channel, c.account_id, c.sender_ref, text, user_id, c.id)
        sent = self.adapters[acc.adapter].send(out)
        if not sent.ok:
            raise ConnectError(sent.blocked_reason or "send_failed", 503)
        now = self.clock()
        msg = Message(_id(), "out", "text", now, text, now + self.retention, user_id, sent.provider_ref)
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
        value = (value or "").strip()[:MEMORY_MAX]
        self.store.memory.setdefault((tenant, c.sender_ref), {})[key] = (value, self.clock())
        self._trail(c, "memory.set", user_id, key)

    def recall(self, tenant: str, conversation_id: str) -> dict[str, str]:
        c = self.get(tenant, conversation_id)
        return {k: v for k, (v, _) in self.store.memory.get((tenant, c.sender_ref), {}).items()}

    # ------------------------------------------------------------ retenção / exclusão
    def purge(self) -> int:
        now, removed = self.clock(), 0
        for c in self.store.conversations.values():
            for m in c.messages:
                if m.text is not None and m.expires_at <= now:
                    m.text, removed = None, removed + 1
        return removed

    def erase_contact(self, tenant: str, conversation_id: str, user_id: str) -> None:
        """Atende pedido de eliminação: apaga conteúdo e memória, mantém a trilha mínima."""
        c = self.get(tenant, conversation_id)
        for m in c.messages:
            m.text = None
        for d in c.drafts:
            d.text = ""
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
        waits.sort()
        return {"tenant": tenant, "conversations": len(rows), "by_state": by_state,
                "urgent_open": sum(1 for c in rows if c.priority == "urgent"
                                   and c.state not in (S.RESOLVED, S.BLOCKED)),
                "handoffs_by_reason": handoffs,
                "median_first_human_reply_s": waits[len(waits) // 2] if waits else None}


def serialize(c: Conversation, *, detail: bool = False) -> dict:
    """Formato da API/demonstração. Nunca expõe sender_ref completo nem identificador bruto."""
    pending = [d for d in c.drafts if d.status is DraftStatus.PENDING]
    out = {"id": c.id, "tenant": c.tenant, "channel": c.channel, "contact": c.sender_hint,
           "state": c.state.value, "priority": c.priority,
           "identity": c.identity.status.value, "identity_candidates": c.identity.candidates,
           "person_id": c.identity.person_id if c.identity.status is IdentityStatus.CONFIRMED else None,
           "assigned_to": c.assigned_to,
           "handoff_reason": c.handoff_reason.value if c.handoff_reason else None,
           "flags": sorted(c.flags),
           "last_inbound_at": c.last_inbound_at.isoformat() if c.last_inbound_at else None,
           "pending_drafts": len(pending)}
    if detail:
        # Sugestão só para o operador conferir antes de confirmar — nunca prova.
        out["suggested_person_id"] = (c.identity.person_id
                                      if c.identity.status is IdentityStatus.SUGGESTED else None)
        out["messages"] = [{"id": m.id, "direction": m.direction, "content_type": m.content_type,
                            "at": m.at.isoformat(), "author": m.author,
                            "text": (m.text.value if isinstance(m.text, UntrustedText) else m.text),
                            "untrusted": m.direction == "in",
                            "expired": m.text is None} for m in c.messages]
        out["drafts"] = [{"id": d.id, "text": d.text, "source": d.source, "status": d.status.value}
                         for d in c.drafts]
    return out
