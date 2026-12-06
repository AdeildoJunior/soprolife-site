"""SoproLife Connect — repositórios com unidade de trabalho (CONNECT-02-A).

O motor (`engine.py`) não toca mais em dicionários: toda operação abre
`store.transaction()` e conversa com o repositório por uma interface pequena.

- `InMemoryStore` — demonstração e testes de unidade. Serializa por RLock e
  desfaz a operação inteira em caso de erro (cópia profunda do estado).
- `SqlStore` — PostgreSQL (alvo) ou SQLite (testes). Uma transação por
  operação: recibo do evento, mutação da conversa e auditoria canônica
  (`audit_logs`) entram no mesmo commit. Deduplicação por `INSERT … ON
  CONFLICT DO NOTHING`; conversa por remetente criada com o mesmo padrão e
  travada com `SELECT … FOR UPDATE`; `version` da linha confere a escrita.
  Conteúdo só existe cifrado (`crypto.ContentCipher`).

Nenhum dos dois guarda telefone, nome ou identificador bruto do canal.
"""
from __future__ import annotations

from contextlib import contextmanager
import copy
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import re
import threading
import uuid

from .contracts import (ConversationState as S, DraftStatus, HandoffReason, IdentityLookup,
                        IdentityStatus, UntrustedText)
from .crypto import ContentCipher, ContentUnavailable, Sealed


def _id() -> str:
    return str(uuid.uuid4())


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None or dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=timezone.utc)   # SQLite devolve datetime ingênuo


# ------------------------------------------------------------------ agregado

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
    cleared: str | None = None     # expired | erased — conteúdo removido
    unreadable: bool = False       # cifra não verificou: conteúdo indisponível


@dataclass
class Draft:
    id: str
    text: str = field(repr=False)
    source: str                    # kb_id@versão
    expires_at: datetime
    status: DraftStatus = DraftStatus.PENDING
    decided_by: str | None = None
    created_at: datetime | None = None
    decided_at: datetime | None = None
    cleared: str | None = None
    unreadable: bool = False
    facts: tuple[str, ...] | None = None   # CONNECT-05-C — versões exatas dos fatos (`slug@vN`), sem conteúdo


def _now() -> datetime:
    return datetime.now(timezone.utc)


# CONNECT-02-C — outbox transacional. A entrega pertence ao agregado da
# conversa: nasce na MESMA transação da mensagem aprovada pelo humano e só
# muda sob a trava da conversa, então dois despachantes nunca enviam o mesmo
# item. Estados:
#   queued → sending → sent
#                    ↘ retry_wait → sending …       (falha transitória, backoff)
#                    ↘ failed                       (definitiva ou tentativas esgotadas)
#                    ↘ uncertain → (consulta) sent | retry_wait | humano decide
#   queued/retry_wait/uncertain/failed → cancelled  (bloqueio, eliminação ou humano)
OUTBOX_STATES = ("queued", "sending", "retry_wait", "sent", "failed", "uncertain", "cancelled")
OUTBOX_ATTENTION = ("failed", "uncertain")
# CONNECT-03-A — falha informada pelo PROVEDOR depois do aceite (webhook
# `failed`) também pede atenção, mesmo com a entrega já `sent` (terminal).
PROVIDER_ATTENTION = "failed"


@dataclass
class Delivery:
    id: str                        # também é a chave de idempotência no provedor
    message_id: str
    author: str | None
    created_at: datetime
    next_attempt_at: datetime | None
    state: str = "queued"
    attempts: int = 0
    lease_until: datetime | None = None
    last_error: str | None = None  # código de catálogo fechado, nunca texto livre
    provider_ref: str | None = None
    reconcile_attempts: int = 0
    updated_at: datetime | None = None
    sent_at: datetime | None = None
    # CONNECT-03-A — o que o provedor disse DEPOIS do aceite (webhooks de status).
    provider_status: str | None = None      # accepted | sent | delivered | read | failed
    provider_status_at: datetime | None = None
    provider_error: str | None = None       # código interno (catálogo fechado)
    template_ref: str | None = None         # nome do modelo aprovado (fora da janela)
    autonomy: dict | None = None            # autorização simulada sem texto nem identidade

    @property
    def attention(self) -> bool:
        return self.state in OUTBOX_ATTENTION or self.provider_status == PROVIDER_ATTENTION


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
    deliveries: list[Delivery] = field(default_factory=list)
    created_at: datetime = field(default_factory=_now)
    first_inbound_at: datetime | None = None
    last_inbound_at: datetime | None = None
    first_human_reply_at: datetime | None = None
    erased_at: datetime | None = None
    version: int = 1


@dataclass(frozen=True)
class TrailEvent:
    """Trilha append-only — vocabulário fechado, sem conteúdo nem telefone."""
    at: datetime
    tenant: str
    conversation_id: str | None
    action: str
    actor: str | None = None
    detail: str | None = None
    channel: str | None = None
    state: str | None = None


SenderKey = tuple[str, str, str, str]   # tenant, canal, conta, sender_ref

# Ordem da fila (CONNECT-02-B): urgente primeiro, depois estado, depois a
# atividade mais recente; `id` desempata. É a mesma ordem nos dois repositórios
# e é a chave do cursor de paginação.
STATE_RANK = {S.AWAITING_HUMAN: 0, S.TRIAGE: 1, S.NEW: 1, S.HUMAN_ACTIVE: 2, S.BLOCKED: 3, S.RESOLVED: 4}
QueueKey = tuple[int, int, datetime, str]


def queue_key(c: "Conversation") -> QueueKey:
    # Urgência só antecipa conversa ABERTA: encerrada/bloqueada segue seu estado.
    urgent_open = c.priority == "urgent" and c.state not in (S.RESOLVED, S.BLOCKED)
    return (0 if urgent_open else 1, STATE_RANK[c.state], c.last_inbound_at or c.created_at, c.id)


def queue_sort(c: "Conversation"):
    """Chave de ORDENAÇÃO equivalente ao ORDER BY do SQL (atividade mais recente primeiro)."""
    u, rank, ts, cid = queue_key(c)
    return (u, rank, -ts.timestamp(), cid)


def _after(key: QueueKey, cursor: QueueKey) -> bool:
    u, s_, ts, cid = key
    cu, cs, cts, ccid = cursor
    return (u, s_) > (cu, cs) or ((u, s_) == (cu, cs) and (ts < cts or (ts == cts and cid > ccid)))


# Estados agregados usados pelos indicadores clicáveis (CONNECT-02-C).
STATE_GROUPS = {
    "open": tuple(st.value for st in S if st not in (S.RESOLVED, S.BLOCKED)),
    "waiting": (S.NEW.value, S.TRIAGE.value, S.AWAITING_HUMAN.value),
}


def _state_values(value: str) -> tuple[str, ...]:
    return STATE_GROUPS.get(value, (value,))


def unread_count(c: "Conversation", read_at: datetime | None) -> int:
    return sum(1 for m in c.messages if m.direction == "in" and (read_at is None or m.at > read_at))


def _matches(c: "Conversation", filters: dict, user_id: str | None, read_at=None) -> bool:
    if filters.get("channel") and c.channel != filters["channel"]:
        return False
    if filters.get("state") and c.state.value not in _state_values(filters["state"]):
        return False
    if filters.get("unread") and not unread_count(c, read_at):
        return False
    if "search" in filters:
        hint, people = filters["search"]
        by_hint = bool(hint) and c.sender_hint.endswith(hint)
        by_person = c.identity.status is IdentityStatus.CONFIRMED and c.identity.person_id in people
        if not (by_hint or by_person):
            return False
    if filters.get("priority") and c.priority != filters["priority"]:
        return False
    assigned = filters.get("assigned")
    if assigned == "me" and c.assigned_to != user_id:
        return False
    if assigned == "none" and c.assigned_to is not None:
        return False
    return True


def count_rows(rows, user_id: str | None) -> dict:
    """rows = (estado, prioridade, responsável, canal, n). Só contagens, nada de conteúdo."""
    out = {"total": 0, "by_state": {st.value: 0 for st in S}, "urgent_open": 0, "unassigned_waiting": 0,
           "mine_active": 0, "by_channel": {}}
    closed = (S.RESOLVED.value, S.BLOCKED.value)
    for state, priority, assigned, channel, n in rows:
        out["total"] += n
        out["by_state"][state] += n
        out["by_channel"][channel] = out["by_channel"].get(channel, 0) + n
        if priority == "urgent" and state not in closed:
            out["urgent_open"] += n
        if state in (S.AWAITING_HUMAN.value, S.TRIAGE.value, S.NEW.value) and assigned is None:
            out["unassigned_waiting"] += n
        if state == S.HUMAN_ACTIVE.value and user_id and assigned == user_id:
            out["mine_active"] += n
    return out


class StoreConflict(Exception):
    """Versão da linha mudou entre leitura e escrita — a operação é refeita."""


# Vocabulário fechado da trilha. O que não estiver aqui não vai para audit_logs.
TRAIL_ACTIONS = frozenset({
    "conversation.opened", "conversation.assigned", "message.in", "message.out",
    "draft.suggested", "draft.discarded", "memory.set", "identity.confirmed", "identity.question",
    "contact.erased", "content.viewed", "optout.suppressed", "reply.blocked",
    "retention.purged", "erasure.reapplied", "keys.rotated",
    # CONNECT-02-C — ciclo de vida da entrega (outbox).
    "outbox.queued", "outbox.sent", "outbox.retry", "outbox.failed", "outbox.uncertain",
    "outbox.reconciled", "outbox.cancelled", "outbox.resend_confirmed",
    # CONNECT-03-A — Cloud API: status do provedor, ecos do app e modelos.
    "outbox.status", "outbox.confirmed_by_status", "outbox.late_status", "outbox.duplicate_detected",
    "message.echo", "message.echo_revoked", "message.template",
    # CONNECT-03-B — status antecipado aplicado depois.
    "outbox.status_replayed",
    # CONNECT-05-B — base publicada no atendimento: lacuna e correção humana.
    "knowledge.gap", "draft.corrected",
    "autonomy.queued", "autonomy.assisted", "autonomy.handoff", "autonomy.resolved", "autonomy.suppressed", "autonomy.not_understood",
    # CONNECT-PRIVACY-02 — primeiro atendimento (só códigos; nunca conteúdo).
    "privacy.queued", "privacy.recorded", "privacy.held", "privacy.linked", "privacy.optout_recorded",
    *(f"state.{s.value}" for s in S),
})
_DETAIL = re.compile(r"^[a-z0-9_.@:\-]{1,80}$")


def check_trail(ev: TrailEvent) -> None:
    if ev.action not in TRAIL_ACTIONS:
        raise ValueError("connect_trail_action_not_allowed")
    if ev.detail is not None and not _DETAIL.fullmatch(ev.detail):
        raise ValueError("connect_trail_detail_not_allowed")


# ------------------------------------------------------------------ memória

class InMemoryStore:
    """Estado de processo. Reiniciar apaga tudo — só demonstração e unidade."""

    persistence = "process_memory"

    def __init__(self):
        self.conversations: dict[str, Conversation] = {}
        self.by_sender: dict[SenderKey, str] = {}
        self.seen: set[tuple[str, str, str, str]] = set()
        self.memory: dict[tuple[str, str], dict[str, tuple[str, datetime]]] = {}
        self.suppressions: dict[SenderKey, str] = {}
        self.erasures: dict[SenderKey, datetime] = {}
        self.trail: list[TrailEvent] = []
        self.reads: dict[tuple[str, str], datetime] = {}
        # CONNECT-03-A — endereço de resposta por remetente (só no processo).
        self.addresses: dict[SenderKey, tuple[str, str, datetime]] = {}
        # CONNECT-03-B — status que chegaram antes da entrega casar (sem PII).
        self.pending_statuses: dict[tuple[str, str, str, str], tuple] = {}
        self.duplicates = 0
        self._lock = threading.RLock()
        self._depth = 0

    _STATE = ("conversations", "by_sender", "seen", "memory", "suppressions", "erasures", "trail", "duplicates",
              "reads", "addresses", "pending_statuses")

    @contextmanager
    def transaction(self, now: datetime | None = None, readonly: bool = False):
        with self._lock:
            if self._depth:
                self._depth += 1
                try:
                    yield self
                finally:
                    self._depth -= 1
                return
            snapshot = {k: copy.deepcopy(getattr(self, k)) for k in self._STATE}
            self._depth = 1
            try:
                yield self
                # Qualquer mudança no agregado muda a versão: é o carimbo que a
                # atualização automática da tela compara.
                before = snapshot["conversations"]
                for cid, c in self.conversations.items():
                    old = before.get(cid)
                    if old is not None and old != c:
                        c.version = old.version + 1
            except BaseException:
                self._restore(snapshot)
                raise
            finally:
                self._depth = 0

    def _restore(self, snapshot: dict) -> None:
        # Desfaz a operação. Conversas que já existiam são restauradas NO
        # MESMO objeto, para que referências vivas vejam o estado anterior.
        for k, v in snapshot.items():
            current = getattr(self, k)
            if current == v:
                continue
            if k != "conversations":
                setattr(self, k, v)
                continue
            restored = {}
            for cid, before in v.items():
                live = current.get(cid)
                if live is None:
                    restored[cid] = before
                else:
                    if live != before:
                        live.__dict__.update(before.__dict__)
                    restored[cid] = live
            self.conversations = restored

    def is_retryable(self, exc: BaseException) -> bool:
        return False

    # -- leitura/escrita de conversa
    def get(self, tenant: str, conversation_id: str, *, content: bool = True) -> Conversation | None:
        c = self.conversations.get(conversation_id)
        return c if c is not None and c.tenant == tenant else None

    def list(self, tenant: str, limit: int = 500) -> list[Conversation]:
        return [c for c in self.conversations.values() if c.tenant == tenant][:limit]

    def page(self, tenant: str, filters: dict, cursor: QueueKey | None, limit: int,
             user_id: str | None) -> tuple[list[Conversation], QueueKey | None]:
        rows = sorted((c for c in self.conversations.values()
                       if c.tenant == tenant
                       and _matches(c, filters, user_id, self.reads.get((c.id, user_id)))), key=queue_sort)
        if cursor is not None:
            rows = [c for c in rows if _after(queue_key(c), cursor)]
        more = len(rows) > limit
        rows = rows[:limit]
        return rows, (queue_key(rows[-1]) if more else None)

    def counts(self, tenant: str, user_id: str | None) -> dict:
        rows = [c for c in self.conversations.values() if c.tenant == tenant]
        out = count_rows([(c.state.value, c.priority, c.assigned_to, c.channel, 1) for c in rows], user_id)
        out["unread"] = sum(1 for c in rows if unread_count(c, self.reads.get((c.id, user_id))))
        out["delivery_attention"] = sum(1 for c in rows if any(d.attention for d in c.deliveries))
        return out

    def last_messages(self, tenant: str, convs: list[Conversation]) -> dict[str, Message]:
        """CONNECT-UX-FINAL — última mensagem de cada conversa da página (prévia da fila)."""
        out = {}
        for c in convs:
            live = self.get(tenant, c.id)
            if live is not None and live.messages:
                m = live.messages[-1]
                m.autonomous = any(d.message_id == m.id and d.autonomy is not None for d in live.deliveries)
                out[c.id] = m
        return out

    def extras(self, tenant: str, ids: list[str], user_id: str | None) -> dict[str, dict]:
        out = {}
        for cid in ids:
            c = self.get(tenant, cid)
            if c is not None:
                out[cid] = {"unread": unread_count(c, self.reads.get((cid, user_id))),
                            "attention": sum(1 for d in c.deliveries if d.attention)}
        return out

    def mark_read(self, tenant: str, conversation_id: str, user_id: str, at: datetime) -> None:
        if self.get(tenant, conversation_id) is not None:
            key = (conversation_id, user_id)
            self.reads[key] = max(at, self.reads.get(key, at))

    def stamp(self, tenant: str, conversation_id: str) -> int | None:
        c = self.get(tenant, conversation_id)
        return c.version if c is not None else None

    def outbox_due(self, now: datetime, limit: int) -> list[tuple[str, str, str]]:
        due = []
        for c in self.conversations.values():
            for d in c.deliveries:
                if _due(d, now):
                    due.append((d.next_attempt_at or d.lease_until, c.tenant, c.id, d.id))
        return [x[1:] for x in sorted(due)[:limit]]

    def find_for_sender(self, key: SenderKey) -> Conversation | None:
        cid = self.by_sender.get(key)
        return self.conversations.get(cid) if cid else None

    def delivery_locate(self, tenant: str, account_id: str, correlation: str | None,
                        provider_ref: str) -> tuple[str, str] | None:
        """(conversa, entrega) pela correlação devolvida (id da entrega) ou pelo WAMID."""
        for c in self.conversations.values():
            if c.tenant != tenant or c.account_id != account_id:
                continue
            for d in c.deliveries:
                if (correlation and d.id == correlation) or d.provider_ref == provider_ref:
                    return c.id, d.id
        return None

    # -- endereço de resposta
    def address_get(self, key: SenderKey, now: datetime):
        from .contracts import TransientIdentity
        hit = self.addresses.get(key)
        if hit is None or hit[2] <= now:
            self.addresses.pop(key, None)
            return None
        return TransientIdentity(hit[1], hit[0])

    def address_set(self, key: SenderKey, ident, expires_at: datetime, now: datetime) -> None:
        self.addresses[key] = (ident.kind, ident.raw, expires_at)

    def address_delete(self, key: SenderKey) -> None:
        self.addresses.pop(key, None)

    # -- status antecipados (CONNECT-03-B)
    def conversation_try_lock(self, tenant: str, conversation_id: str) -> bool:
        return True                    # memória: transação única, nada fica preso

    def status_lock(self, delivery_id: str) -> None:
        return None

    def delivery_in_flight(self, delivery_id: str) -> bool:
        return False

    def status_park(self, tenant: str, account_id: str, st, now: datetime, expires_at: datetime) -> bool:
        k = (tenant, account_id, st.provider_ref, st.status)
        if k in self.pending_statuses:
            return False
        self.pending_statuses[k] = (st, expires_at)
        return True

    def status_take(self, tenant: str, account_id: str, provider_ref: str | None, correlation: str | None,
                    now: datetime) -> list:
        out = []
        for k, (st, exp) in list(self.pending_statuses.items()):
            if k[0] != tenant or k[1] != account_id or exp <= now:
                continue
            if (provider_ref and st.provider_ref == provider_ref) or (correlation and st.correlation == correlation):
                out.append(st)
                del self.pending_statuses[k]
        return sorted(out, key=lambda x: x.at)

    def status_purge(self, now: datetime) -> int:
        old = [k for k, (_, exp) in self.pending_statuses.items() if exp <= now]
        for k in old:
            del self.pending_statuses[k]
        return len(old)

    def open_for_sender(self, key: SenderKey, hint: str, now: datetime) -> tuple[Conversation, bool]:
        cid = self.by_sender.get(key)
        if cid:
            return self.conversations[cid], False
        c = Conversation(_id(), key[0], key[1], key[2], key[3], hint, created_at=now)
        self.conversations[c.id] = c
        self.by_sender[key] = c.id
        return c, True

    # -- eventos, bloqueios, lápides
    def reserve_event(self, tenant, channel, account_id, event_key, kind, now) -> bool:
        k = (tenant, channel, account_id, event_key)
        if k in self.seen:
            self.duplicates += 1
            return False
        self.seen.add(k)
        return True

    def suppressed(self, key: SenderKey) -> bool:
        return key in self.suppressions

    def suppress(self, key: SenderKey, reason: str, now: datetime) -> bool:
        if key in self.suppressions:
            return False
        self.suppressions[key] = reason
        return True

    def erasure(self, key: SenderKey) -> datetime | None:
        return self.erasures.get(key)

    def record_erasure(self, key: SenderKey, at: datetime, actor: str | None) -> None:
        self.erasures[key] = max(at, self.erasures.get(key, at))

    # -- preferências
    def prefs_get(self, tenant: str, sender_ref: str, now: datetime) -> dict[str, str]:
        live = {k: v for k, v in self.memory.get((tenant, sender_ref), {}).items() if v[1] > now}
        if live:
            self.memory[(tenant, sender_ref)] = live
        else:
            self.memory.pop((tenant, sender_ref), None)
        return {k: v for k, (v, _) in live.items()}

    def prefs_set(self, tenant, sender_ref, key, value, expires_at, actor, now) -> None:
        self.memory.setdefault((tenant, sender_ref), {})[key] = (value, expires_at)

    def prefs_delete(self, tenant: str, sender_ref: str) -> None:
        self.memory.pop((tenant, sender_ref), None)

    def trail_add(self, ev: TrailEvent) -> None:
        check_trail(ev)
        self.trail.append(ev)


def _due(d: Delivery, now: datetime) -> bool:
    if d.state in ("queued", "retry_wait", "uncertain"):
        return d.next_attempt_at is not None and d.next_attempt_at <= now
    return d.state == "sending" and d.lease_until is not None and d.lease_until <= now


# ------------------------------------------------------------------ SQL

_SQLITE_LOCK = threading.RLock()   # SQLite não tem FOR UPDATE: serializa no processo


def _is_retryable_db_error(exc: BaseException) -> bool:
    from sqlalchemy.exc import DBAPIError
    if isinstance(exc, StoreConflict):
        return True
    if isinstance(exc, DBAPIError):
        code = getattr(getattr(exc, "orig", None), "sqlstate", None)
        return code in ("40001", "40P01")   # serialization_failure, deadlock_detected
    return False


class SqlStore:
    persistence = "database"

    def __init__(self, session, cipher: ContentCipher, *,
                 receipt_retention: timedelta = timedelta(days=30),
                 metadata_retention: timedelta = timedelta(days=30)):
        from ..config import get_settings
        if get_settings().env == "prod":
            # Segunda trava, independente do portão da rota.
            raise PermissionError("connect_persistence_refused_in_prod")
        self.session = session
        self.cipher = cipher
        self.receipt_retention = receipt_retention
        self.metadata_retention = metadata_retention
        self._tx: _SqlTx | None = None

    @property
    def dialect(self) -> str:
        return self.session.get_bind().dialect.name

    def is_retryable(self, exc: BaseException) -> bool:
        return _is_retryable_db_error(exc)

    @contextmanager
    def transaction(self, now: datetime | None = None, readonly: bool = False):
        if self._tx is not None:
            yield self._tx
            return
        if self.session.in_transaction():
            # Leituras anteriores (autenticação) são encerradas ANTES da trava:
            # a unidade de trabalho começa limpa e, no SQLite, nenhuma sessão
            # espera a trava segurando um lock compartilhado do arquivo.
            self.session.commit()
        lock = _SQLITE_LOCK if self.dialect == "sqlite" else None
        if lock:
            lock.acquire()
        try:
            tx = _SqlTx(self)
            tx.now = now or _now()
            self._tx = tx
            try:
                yield tx
                if readonly:
                    self.session.rollback()
                else:
                    tx.flush()
                    self.session.commit()
            except BaseException:
                self.session.rollback()
                raise
            finally:
                self._tx = None
        finally:
            if lock:
                lock.release()

    # -- utilitários de cifra
    def seal(self, text: str, tenant: str, kind: str, object_id: str) -> Sealed:
        return self.cipher.seal(text, tenant=tenant, kind=kind, object_id=object_id)

    def unseal(self, version, nonce, ct, tenant, kind, object_id) -> str:
        return self.cipher.open(Sealed(version, bytes(nonce), bytes(ct)), tenant=tenant, kind=kind,
                                object_id=object_id)


def _insert(dialect: str, table):
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(table)


class _SqlTx:
    """Uma unidade de trabalho. Agregados carregados são gravados no `flush`."""

    def __init__(self, store: SqlStore):
        self.store = store
        self.s = store.session
        self.loaded: dict[str, Conversation] = {}
        self.snap: dict[str, dict] = {}
        self.now = None

    # -- mapeamento
    @staticmethod
    def _conv_fields(c: Conversation) -> dict:
        return {
            "state": c.state.value, "priority": c.priority,
            "identity_status": c.identity.status.value, "identity_person_id": c.identity.person_id,
            "identity_candidates": c.identity.candidates,
            "observed_status": c.observed_identity.status.value,
            "observed_person_id": c.observed_identity.person_id,
            "observed_candidates": c.observed_identity.candidates,
            "observed_candidate_ids": list(c.observed_identity.candidate_ids) or None,
            "observed_archived": c.observed_identity.archived_match,
            "assigned_to": c.assigned_to,
            "handoff_reason": c.handoff_reason.value if c.handoff_reason else None,
            "flags": sorted(c.flags) or None,
            "first_inbound_at": c.first_inbound_at, "last_inbound_at": c.last_inbound_at,
            "first_human_reply_at": c.first_human_reply_at, "erased_at": c.erased_at,
        }

    def _to_conversation(self, row, *, content: bool) -> Conversation:
        from ..models import ConnectDraft, ConnectMessage
        from sqlalchemy import select
        c = Conversation(
            row.id, row.tenant, row.channel, row.account_id, row.sender_ref, row.sender_hint,
            state=S(row.state), priority=row.priority,
            identity=IdentityLookup(IdentityStatus(row.identity_status), row.identity_person_id,
                                    row.identity_candidates),
            observed_identity=IdentityLookup(IdentityStatus(row.observed_status), row.observed_person_id,
                                             row.observed_candidates, tuple(row.observed_candidate_ids or ()),
                                             bool(row.observed_archived)),
            assigned_to=row.assigned_to,
            handoff_reason=HandoffReason(row.handoff_reason) if row.handoff_reason else None,
            flags=set(row.flags or ()), created_at=_aware(row.created_at),
            first_inbound_at=_aware(row.first_inbound_at), last_inbound_at=_aware(row.last_inbound_at),
            first_human_reply_at=_aware(row.first_human_reply_at), erased_at=_aware(row.erased_at),
            version=row.version,
        )
        erased_at = self.erasure((c.tenant, c.channel, c.account_id, c.sender_ref))
        msnap, dsnap = {}, {}
        if content:
            for m in self.s.execute(select(ConnectMessage).where(
                    ConnectMessage.conversation_id == c.id, ConnectMessage.tenant == c.tenant,
            ).order_by(ConnectMessage.at, ConnectMessage.id)).scalars():
                msg = Message(m.id, m.direction, m.content_type, _aware(m.at), None, _aware(m.expires_at),
                              m.author_id, m.provider_ref, uuid.UUID(m.reply_key) if m.reply_key else None,
                              m.reply_draft_id)
                if m.content_state != "present":
                    msg.cleared = m.content_state
                elif erased_at and msg.at <= erased_at:
                    msg.cleared = "erased"      # lápide vence linha restaurada
                elif msg.expires_at <= self.now:
                    msg.cleared = "expired"
                else:
                    try:
                        text = self.store.unseal(m.content_key_version, m.content_nonce, m.content_ct,
                                                 c.tenant, "message", m.id)
                        msg.text = UntrustedText(text) if m.direction == "in" else text
                    except ContentUnavailable:
                        msg.unreadable = True
                msnap[m.id] = (m.content_state, m.provider_ref)
                c.messages.append(msg)
        for d in self.s.execute(select(ConnectDraft).where(
                ConnectDraft.conversation_id == c.id, ConnectDraft.tenant == c.tenant,
        ).order_by(ConnectDraft.created_at, ConnectDraft.id)).scalars():
            draft = Draft(d.id, "", d.kb_ref, _aware(d.expires_at), DraftStatus(d.status), d.decided_by,
                          _aware(d.created_at), _aware(d.decided_at),
                          facts=tuple(d.knowledge_facts) if d.knowledge_facts is not None else None)
            if d.content_state != "present":
                draft.cleared = d.content_state
            elif erased_at and draft.created_at <= erased_at:
                draft.cleared = "erased"
            elif content and draft.expires_at > self.now:
                try:
                    draft.text = self.store.unseal(d.content_key_version, d.content_nonce, d.content_ct,
                                                   c.tenant, "draft", d.id)
                except ContentUnavailable:
                    draft.unreadable = True
            dsnap[d.id] = (d.content_state, d.status, d.decided_by)
            c.drafts.append(draft)
        osnap = {}
        if content:
            from ..models import ConnectOutbox as CO
            for o in self.s.execute(select(CO).where(CO.conversation_id == c.id, CO.tenant == c.tenant)
                                    .order_by(CO.created_at, CO.id)).scalars():
                d = Delivery(o.id, o.message_id, o.author_id, _aware(o.created_at), _aware(o.next_attempt_at),
                             o.state, o.attempts, _aware(o.lease_until), o.last_error, o.provider_ref,
                             o.reconcile_attempts, _aware(o.updated_at), _aware(o.sent_at),
                             o.provider_status, _aware(o.provider_status_at), o.provider_error, o.template_ref,
                             o.autonomy)
                osnap[d.id] = copy.copy(d)
                c.deliveries.append(d)
            self.loaded[c.id] = c
            self.snap[c.id] = {"fields": self._conv_fields(c), "version": c.version,
                               "messages": msnap, "drafts": dsnap, "deliveries": osnap}
        return c

    # -- interface do repositório
    def get(self, tenant: str, conversation_id: str, *, content: bool = True) -> Conversation | None:
        from sqlalchemy import select
        from ..models import ConnectConversation as CC
        if conversation_id in self.loaded:
            c = self.loaded[conversation_id]
            return c if c.tenant == tenant else None
        q = select(CC).where(CC.id == conversation_id, CC.tenant == tenant)
        if content:
            q = q.with_for_update()
        row = self.s.execute(q).scalar_one_or_none()
        return self._to_conversation(row, content=content) if row is not None else None

    def list(self, tenant: str, limit: int = 500) -> list[Conversation]:
        from sqlalchemy import select
        from ..models import ConnectConversation as CC
        rows = self.s.execute(select(CC).where(CC.tenant == tenant)
                              .order_by(CC.last_inbound_at.desc(), CC.id).limit(limit)).scalars().all()
        return [self._to_conversation(r, content=False) for r in rows]

    def page(self, tenant: str, filters: dict, cursor: QueueKey | None, limit: int,
             user_id: str | None) -> tuple[list[Conversation], QueueKey | None]:
        """Fila paginada por cursor (keyset): estável sob inserções concorrentes."""
        from sqlalchemy import and_, case, func, or_, select
        from ..models import ConnectConversation as CC
        u = case((and_(CC.priority == "urgent", CC.state.notin_((S.RESOLVED.value, S.BLOCKED.value))), 0), else_=1)
        rank = case(*((CC.state == st.value, r) for st, r in STATE_RANK.items()), else_=9)
        ts = func.coalesce(CC.last_inbound_at, CC.created_at)
        q = select(CC).where(CC.tenant == tenant)
        if filters.get("channel"):
            q = q.where(CC.channel == filters["channel"])
        if filters.get("state"):
            q = q.where(CC.state.in_(_state_values(filters["state"])))
        if filters.get("unread"):
            q = q.where(self._unread_exists(user_id))
        if "search" in filters:
            hint, people = filters["search"]
            cond = []
            if hint:
                cond.append(CC.sender_hint.like("%" + hint))
            if people:
                cond.append(and_(CC.identity_status == IdentityStatus.CONFIRMED.value,
                                 CC.identity_person_id.in_(list(people))))
            q = q.where(or_(*cond) if cond else False)
        if filters.get("priority"):
            q = q.where(CC.priority == filters["priority"])
        if filters.get("assigned") == "me":
            q = q.where(CC.assigned_to == user_id)
        elif filters.get("assigned") == "none":
            q = q.where(CC.assigned_to.is_(None))
        if cursor is not None:
            cu, cs, cts, cid = cursor
            q = q.where(or_(u > cu, and_(u == cu, rank > cs), and_(u == cu, rank == cs, ts < cts),
                            and_(u == cu, rank == cs, ts == cts, CC.id > cid)))
        rows = self.s.execute(q.order_by(u, rank, ts.desc(), CC.id).limit(limit + 1)).scalars().all()
        more = len(rows) > limit
        out = [self._to_conversation(r, content=False) for r in rows[:limit]]
        return out, (queue_key(out[-1]) if more else None)

    def counts(self, tenant: str, user_id: str | None) -> dict:
        from sqlalchemy import exists, func, select
        from ..models import ConnectConversation as CC, ConnectOutbox as CO
        cols = (CC.state, CC.priority, CC.assigned_to, CC.channel)
        out = count_rows(self.s.execute(select(*cols, func.count()).where(CC.tenant == tenant)
                                        .group_by(*cols)).all(), user_id)
        out["unread"] = self.s.scalar(select(func.count()).select_from(CC).where(
            CC.tenant == tenant, self._unread_exists(user_id)))
        out["delivery_attention"] = self.s.scalar(select(func.count()).select_from(CC).where(
            CC.tenant == tenant, exists().where(CO.conversation_id == CC.id, CO.tenant == CC.tenant,
                                                self._attention(CO))))
        return out

    @staticmethod
    def _attention(CO):
        from sqlalchemy import or_
        return or_(CO.state.in_(OUTBOX_ATTENTION), CO.provider_status == PROVIDER_ATTENTION)

    @staticmethod
    def _unread_exists(user_id: str | None):
        from sqlalchemy import exists, or_, select
        from ..models import ConnectConversation as CC, ConnectMessage as CM, ConnectReadMark as R
        mark = (select(R.read_at).where(R.conversation_id == CC.id, R.user_id == user_id)
                .correlate(CC).scalar_subquery())
        return exists().where(CM.conversation_id == CC.id, CM.tenant == CC.tenant, CM.direction == "in",
                              or_(mark.is_(None), CM.at > mark))

    def last_messages(self, tenant: str, convs: list[Conversation]) -> dict[str, Message]:
        """CONNECT-UX-FINAL — última mensagem de cada conversa da página (prévia da fila).

        Uma consulta só (janela por conversa); mesmas regras de conteúdo de `_to_conversation`:
        estado do conteúdo, lápide de eliminação, expiração e verificação da cifra.
        """
        from sqlalchemy import func, select
        from ..models import ConnectMessage as CM
        if not convs:
            return {}
        by_id = {c.id: c for c in convs}
        rn = func.row_number().over(partition_by=CM.conversation_id,
                                    order_by=(CM.at.desc(), CM.id.desc())).label("rn")
        sub = select(CM.id, rn).where(CM.tenant == tenant, CM.conversation_id.in_(list(by_id))).subquery()
        rows = self.s.execute(select(CM).join(sub, sub.c.id == CM.id).where(sub.c.rn == 1)).scalars().all()
        from ..models import ConnectOutbox as CO
        auto = set(self.s.scalars(select(CO.message_id).where(
            CO.tenant == tenant, CO.message_id.in_([m.id for m in rows]), CO.autonomy.is_not(None))))
        out = {}
        for m in rows:
            c = by_id[m.conversation_id]
            msg = Message(m.id, m.direction, m.content_type, _aware(m.at), None, _aware(m.expires_at),
                          m.author_id, m.provider_ref, None, m.reply_draft_id)
            msg.autonomous = m.id in auto
            erased_at = self.erasure((c.tenant, c.channel, c.account_id, c.sender_ref))
            if m.content_state != "present":
                msg.cleared = m.content_state
            elif erased_at and msg.at <= erased_at:
                msg.cleared = "erased"
            elif msg.expires_at <= self.now:
                msg.cleared = "expired"
            elif m.content_type == "text":
                try:
                    text = self.store.unseal(m.content_key_version, m.content_nonce, m.content_ct,
                                             c.tenant, "message", m.id)
                    msg.text = UntrustedText(text) if m.direction == "in" else text
                except ContentUnavailable:
                    msg.unreadable = True
            out[m.conversation_id] = msg
        return out

    def extras(self, tenant: str, ids: list[str], user_id: str | None) -> dict[str, dict]:
        """Não lidas e entregas que pedem atenção, só para a página exibida."""
        from sqlalchemy import func, or_, select
        from ..models import ConnectMessage as CM, ConnectOutbox as CO, ConnectReadMark as R
        if not ids:
            return {}
        out = {cid: {"unread": 0, "attention": 0} for cid in ids}
        q = (select(CM.conversation_id, func.count()).select_from(CM)
             .outerjoin(R, (R.conversation_id == CM.conversation_id) & (R.user_id == user_id))
             .where(CM.tenant == tenant, CM.conversation_id.in_(ids), CM.direction == "in",
                    or_(R.read_at.is_(None), CM.at > R.read_at))
             .group_by(CM.conversation_id))
        for cid, n in self.s.execute(q):
            out[cid]["unread"] = n
        for cid, n in self.s.execute(select(CO.conversation_id, func.count()).where(
                CO.tenant == tenant, CO.conversation_id.in_(ids), self._attention(CO))
                .group_by(CO.conversation_id)):
            out[cid]["attention"] = n
        return out

    def mark_read(self, tenant: str, conversation_id: str, user_id: str, at: datetime) -> None:
        from ..models import ConnectReadMark as R
        stmt = _insert(self.store.dialect, R.__table__).values(
            conversation_id=conversation_id, tenant=tenant, user_id=user_id, read_at=at)
        self.s.execute(stmt.on_conflict_do_update(
            index_elements=["conversation_id", "user_id"], set_={"read_at": stmt.excluded.read_at},
            where=R.__table__.c.read_at < stmt.excluded.read_at))

    def stamp(self, tenant: str, conversation_id: str) -> int | None:
        from sqlalchemy import select
        from ..models import ConnectConversation as CC
        return self.s.execute(select(CC.version).where(CC.id == conversation_id, CC.tenant == tenant)
                              ).scalar_one_or_none()

    def outbox_due(self, now: datetime, limit: int) -> list[tuple[str, str, str]]:
        """Candidatos (sem trava): a decisão é refeita sob a trava da conversa."""
        from sqlalchemy import and_, case, func, or_, select
        from ..models import ConnectOutbox as CO
        when = func.coalesce(CO.next_attempt_at, CO.lease_until)
        rows = self.s.execute(select(CO.tenant, CO.conversation_id, CO.id).where(or_(
            and_(CO.state.in_(("queued", "retry_wait", "uncertain")), CO.next_attempt_at <= now),
            and_(CO.state == "sending", CO.lease_until <= now),
        )).order_by(case((CO.autonomy["intent"].as_string() == "urgencia", 0), else_=1),
                    when, CO.id).limit(limit)).all()
        return [tuple(r) for r in rows]

    def find_for_sender(self, key: SenderKey) -> Conversation | None:
        from sqlalchemy import select
        from ..models import ConnectConversation as CC
        tenant, channel, account_id, sender_ref = key
        row = self.s.execute(select(CC).where(
            CC.tenant == tenant, CC.channel == channel, CC.account_id == account_id, CC.sender_ref == sender_ref,
        ).with_for_update()).scalar_one_or_none()
        if row is None:
            return None
        return self.loaded.get(row.id) or self._to_conversation(row, content=True)

    def delivery_locate(self, tenant: str, account_id: str, correlation: str | None,
                        provider_ref: str) -> tuple[str, str] | None:
        from sqlalchemy import or_, select
        from ..models import ConnectConversation as CC, ConnectOutbox as CO
        match = [CO.provider_ref == provider_ref]
        if correlation:
            match.append(CO.id == correlation)
        row = self.s.execute(select(CO.conversation_id, CO.id).join(
            CC, (CC.id == CO.conversation_id) & (CC.tenant == CO.tenant)).where(
            CO.tenant == tenant, CC.account_id == account_id, or_(*match)).order_by(CO.created_at).limit(1)).first()
        return (row[0], row[1]) if row else None

    # -- endereço de resposta (cifrado; AAD amarra marca + remetente)
    @staticmethod
    def _addr_oid(key: SenderKey) -> str:
        return f"{key[1]}:{key[2]}:{key[3]}"

    def address_get(self, key: SenderKey, now: datetime):
        from sqlalchemy import select
        from ..models import ConnectChannelAddress as A
        from .contracts import TransientIdentity
        row = self.s.execute(select(A).where(A.tenant == key[0], A.channel == key[1], A.account_id == key[2],
                                             A.sender_ref == key[3], A.expires_at > now)).scalar_one_or_none()
        if row is None:
            return None
        try:
            raw = self.store.unseal(row.key_version, row.nonce, row.ciphertext, key[0], "address",
                                    self._addr_oid(key))
        except ContentUnavailable:
            return None
        return TransientIdentity(raw, row.kind)

    def address_set(self, key: SenderKey, ident, expires_at: datetime, now: datetime) -> None:
        from ..models import ConnectChannelAddress as A
        sealed = self.store.seal(ident.raw, key[0], "address", self._addr_oid(key))
        values = dict(kind=ident.kind, key_version=sealed.key_version, nonce=sealed.nonce,
                      ciphertext=sealed.ciphertext, updated_at=now, expires_at=expires_at)
        stmt = _insert(self.store.dialect, A.__table__).values(tenant=key[0], channel=key[1], account_id=key[2],
                                                                sender_ref=key[3], **values)
        self.s.execute(stmt.on_conflict_do_update(index_elements=["tenant", "channel", "account_id", "sender_ref"],
                                                  set_=values))

    def conversation_try_lock(self, tenant: str, conversation_id: str) -> bool:
        """INTEGRATION-04 — trava a conversa SEM esperar. Falso = alguém a segura (ex.: o portão de
        transporte durante um envio). SQLite não tem SKIP LOCKED: lá a transação já é exclusiva."""
        if self.store.dialect != "postgresql":
            return True
        from sqlalchemy import select
        from ..models import ConnectConversation as CC
        if conversation_id in self.loaded:
            return True
        row = self.s.execute(select(CC.id).where(CC.id == conversation_id, CC.tenant == tenant)
                             .with_for_update(skip_locked=True)).scalar_one_or_none()
        return row is not None

    def delivery_in_flight(self, delivery_id: str) -> bool:
        """Leitura SEM trava: a entrega está no transporte (`sending`)?"""
        from sqlalchemy import select
        from ..models import ConnectOutbox as CO
        return self.s.execute(select(CO.state).where(CO.id == delivery_id)).scalar_one_or_none() == "sending"

    def status_lock(self, delivery_id: str) -> None:
        """Serializa estacionar × aplicar status da MESMA entrega (trava consultiva da transação)."""
        if self.store.dialect != "postgresql" or not delivery_id:
            return
        from sqlalchemy import text
        self.s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": "connect-status:" + delivery_id})

    def status_park(self, tenant: str, account_id: str, st, now: datetime, expires_at: datetime) -> bool:
        from ..models import ConnectPendingStatus as P
        stmt = _insert(self.store.dialect, P.__table__).values(
            tenant=tenant, account_id=account_id, provider_ref=st.provider_ref, status=st.status,
            status_at=st.at, correlation=st.correlation, error_code=st.error_code, received_at=now,
            expires_at=expires_at,
        ).on_conflict_do_nothing(index_elements=["tenant", "account_id", "provider_ref", "status"]
                                 ).returning(P.status)
        return self.s.execute(stmt).scalar_one_or_none() is not None

    def status_take(self, tenant: str, account_id: str, provider_ref: str | None, correlation: str | None,
                    now: datetime) -> list:
        from sqlalchemy import delete, or_, select
        from ..models import ConnectPendingStatus as P
        from .contracts import StatusUpdate
        match = []
        if provider_ref:
            match.append(P.provider_ref == provider_ref)
        if correlation:
            match.append(P.correlation == correlation)
        if not match:
            return []
        self.status_lock(correlation)      # espera quem estiver estacionando status desta entrega
        where = (P.tenant == tenant, P.account_id == account_id, P.expires_at > now, or_(*match))
        rows = self.s.execute(select(P).where(*where).with_for_update()).scalars().all()
        out = [StatusUpdate(r.provider_ref, r.status, _aware(r.status_at), r.correlation, r.error_code)
               for r in rows]
        if rows:
            self.s.execute(delete(P).where(*where).execution_options(synchronize_session=False))
        return sorted(out, key=lambda x: x.at)

    def status_purge(self, now: datetime) -> int:
        from sqlalchemy import delete
        from ..models import ConnectPendingStatus as P
        return self.s.execute(delete(P).where(P.expires_at <= now)
                              .execution_options(synchronize_session=False)).rowcount

    def address_delete(self, key: SenderKey) -> None:
        from sqlalchemy import delete
        from ..models import ConnectChannelAddress as A
        self.s.execute(delete(A).where(A.tenant == key[0], A.channel == key[1], A.account_id == key[2],
                                       A.sender_ref == key[3]))

    def open_for_sender(self, key: SenderKey, hint: str, now: datetime) -> tuple[Conversation, bool]:
        from sqlalchemy import select
        from ..models import ConnectConversation as CC
        tenant, channel, account_id, sender_ref = key
        new_id = _id()
        stmt = _insert(self.store.dialect, CC.__table__).values(
            id=new_id, tenant=tenant, channel=channel, account_id=account_id, sender_ref=sender_ref,
            sender_hint=hint, state=S.NEW.value, priority="normal", identity_status="unknown",
            identity_candidates=0, observed_status="unknown", observed_candidates=0,
            observed_archived=False, created_at=now, updated_at=now, version=1,
        ).on_conflict_do_nothing(index_elements=["tenant", "channel", "account_id", "sender_ref"])
        self.s.execute(stmt)
        row = self.s.execute(select(CC).where(
            CC.tenant == tenant, CC.channel == channel, CC.account_id == account_id, CC.sender_ref == sender_ref,
        ).with_for_update()).scalar_one()
        if row.id in self.loaded:
            return self.loaded[row.id], False
        return self._to_conversation(row, content=True), row.id == new_id

    def reserve_event(self, tenant, channel, account_id, event_key, kind, now) -> bool:
        from ..models import ConnectEventReceipt as R
        stmt = _insert(self.store.dialect, R.__table__).values(
            tenant=tenant, channel=channel, account_id=account_id, event_key=event_key, kind=kind,
            received_at=now, expires_at=now + self.store.receipt_retention,
        ).on_conflict_do_nothing(index_elements=["tenant", "channel", "account_id", "event_key"]).returning(R.event_key)
        # RETURNING, não rowcount: o psycopg 3 devolve -1 para INSERT … ON CONFLICT.
        return self.s.execute(stmt).scalar_one_or_none() is not None

    def suppressed(self, key: SenderKey) -> bool:
        from ..models import ConnectSuppression
        return self.s.get(ConnectSuppression, key) is not None

    def suppress(self, key: SenderKey, reason: str, now: datetime) -> bool:
        from ..models import ConnectSuppression as X
        stmt = _insert(self.store.dialect, X.__table__).values(
            tenant=key[0], channel=key[1], account_id=key[2], sender_ref=key[3], reason=reason, created_at=now,
        ).on_conflict_do_nothing(index_elements=["tenant", "channel", "account_id", "sender_ref"]).returning(X.reason)
        return self.s.execute(stmt).scalar_one_or_none() is not None

    def erasure(self, key: SenderKey) -> datetime | None:
        from sqlalchemy import select
        from ..models import ConnectErasure as E
        at = self.s.execute(select(E.erased_at).where(
            E.tenant == key[0], E.channel == key[1], E.account_id == key[2], E.sender_ref == key[3],
        )).scalar_one_or_none()
        return _aware(at)

    def record_erasure(self, key: SenderKey, at: datetime, actor: str | None) -> None:
        upsert_erasure(self.s, self.store.dialect, key, at, actor)

    def prefs_get(self, tenant: str, sender_ref: str, now: datetime) -> dict[str, str]:
        from sqlalchemy import select
        from ..models import ConnectPreference as P
        out = {}
        for p in self.s.execute(select(P).where(P.tenant == tenant, P.sender_ref == sender_ref,
                                                P.expires_at > now)).scalars():
            try:
                out[p.pref_key] = self.store.unseal(p.value_key_version, p.value_nonce, p.value_ct, tenant,
                                                    "preference", f"{sender_ref}:{p.pref_key}")
            except ContentUnavailable:
                continue
        return out

    def prefs_set(self, tenant, sender_ref, key, value, expires_at, actor, now) -> None:
        from ..models import ConnectPreference as P
        sealed = self.store.seal(value, tenant, "preference", f"{sender_ref}:{key}")
        values = dict(value_key_version=sealed.key_version, value_nonce=sealed.nonce, value_ct=sealed.ciphertext,
                      updated_by=actor, updated_at=now, expires_at=expires_at)
        stmt = _insert(self.store.dialect, P.__table__).values(tenant=tenant, sender_ref=sender_ref, pref_key=key,
                                                                **values)
        self.s.execute(stmt.on_conflict_do_update(index_elements=["tenant", "sender_ref", "pref_key"], set_=values))

    def prefs_delete(self, tenant: str, sender_ref: str) -> None:
        from sqlalchemy import delete
        from ..models import ConnectPreference as P
        self.s.execute(delete(P).where(P.tenant == tenant, P.sender_ref == sender_ref))

    def trail_add(self, ev: TrailEvent) -> None:
        from ..audit import audit
        check_trail(ev)
        details = {"marca": ev.tenant}
        if ev.channel:
            details["canal"] = ev.channel
        if ev.state:
            details["estado"] = ev.state
        if ev.detail:
            details["contexto"] = ev.detail
        audit(self.s, "connect." + ev.action, entidade="connect_conversation" if ev.conversation_id else "connect",
              entidade_id=ev.conversation_id, user_id=ev.actor, detalhes=details)

    # -- gravação do agregado
    def flush(self) -> None:
        from sqlalchemy import update
        from ..models import ConnectConversation as CC, ConnectDraft as CD, ConnectMessage as CM
        now = self.now
        for cid, c in self.loaded.items():
            snap = self.snap[cid]
            fields = self._conv_fields(c)
            touched = False
            for m in c.messages:
                prev = snap["messages"].get(m.id)
                if prev is None:
                    touched = True
                    self.s.execute(CM.__table__.insert().values(
                        id=m.id, conversation_id=c.id, tenant=c.tenant, direction=m.direction,
                        content_type=m.content_type, at=m.at, expires_at=m.expires_at, author_id=m.author,
                        provider_ref=m.provider_ref, reply_key=str(m.reply_key) if m.reply_key else None,
                        reply_draft_id=m.reply_draft_id,
                        **self._content(m.text, m.cleared, c.tenant, "message", m.id)))
                    continue
                values = {}
                if prev[0] == "present" and m.cleared:
                    values.update(self._content(None, m.cleared, c.tenant, "message", m.id))
                if m.provider_ref != prev[1]:
                    values["provider_ref"] = m.provider_ref
                if values:
                    touched = True
                    self.s.execute(update(CM).where(CM.id == m.id, CM.tenant == c.tenant).values(**values))
            for d in c.drafts:
                prev = snap["drafts"].get(d.id)
                if prev is None:
                    touched = True
                    self.s.execute(CD.__table__.insert().values(
                        id=d.id, conversation_id=c.id, tenant=c.tenant, kb_ref=d.source, status=d.status.value,
                        knowledge_facts=list(d.facts) if d.facts is not None else None,
                        decided_by=d.decided_by, decided_at=d.decided_at, created_at=d.created_at or now,
                        expires_at=d.expires_at, **self._content(d.text, d.cleared, c.tenant, "draft", d.id)))
                    continue
                values = {}
                if (d.status.value, d.decided_by) != prev[1:]:
                    values.update(status=d.status.value, decided_by=d.decided_by, decided_at=d.decided_at or now)
                if prev[0] == "present" and d.cleared:
                    values.update(self._content(None, d.cleared, c.tenant, "draft", d.id))
                if values:
                    touched = True
                    self.s.execute(update(CD).where(CD.id == d.id, CD.tenant == c.tenant).values(**values))
            touched = self._flush_deliveries(c, snap["deliveries"], now) or touched
            # Mudança em qualquer parte do agregado muda a versão (carimbo da tela).
            if fields != snap["fields"] or touched:
                result = self.s.execute(update(CC).where(
                    CC.id == c.id, CC.tenant == c.tenant, CC.version == snap["version"],
                ).values(**fields, updated_at=now, version=snap["version"] + 1))
                if result.rowcount != 1:
                    raise StoreConflict()
                c.version = snap["version"] + 1

    def _flush_deliveries(self, c: Conversation, before: dict, now: datetime) -> bool:
        from sqlalchemy import update
        from ..models import ConnectOutbox as CO
        touched = False
        for d in c.deliveries:
            values = dict(state=d.state, attempts=d.attempts, next_attempt_at=d.next_attempt_at,
                          lease_until=d.lease_until, last_error=d.last_error, provider_ref=d.provider_ref,
                          reconcile_attempts=d.reconcile_attempts, sent_at=d.sent_at, updated_at=now,
                          provider_status=d.provider_status, provider_status_at=d.provider_status_at,
                          provider_error=d.provider_error)
            prev = before.get(d.id)
            if prev is None:
                self.s.execute(CO.__table__.insert().values(
                    id=d.id, tenant=c.tenant, conversation_id=c.id, message_id=d.message_id, author_id=d.author,
                    created_at=d.created_at, template_ref=d.template_ref, autonomy=d.autonomy, **values))
                touched = True
            elif prev != d:
                self.s.execute(update(CO).where(CO.id == d.id, CO.tenant == c.tenant).values(**values))
                touched = True
            d.updated_at = d.updated_at if prev == d else now
        return touched

    def _content(self, text, cleared, tenant, kind, object_id) -> dict:
        value = text.value if isinstance(text, UntrustedText) else text
        if cleared or not value:
            return dict(content_state=cleared or "absent", content_key_version=None, content_nonce=None,
                        content_ct=None)
        sealed = self.store.seal(value, tenant, kind, object_id)
        return dict(content_state="present", content_key_version=sealed.key_version, content_nonce=sealed.nonce,
                    content_ct=sealed.ciphertext)


def upsert_erasure(session, dialect: str, key: SenderKey, at: datetime, actor: str | None) -> None:
    from ..models import ConnectErasure as E
    stmt = _insert(dialect, E.__table__).values(tenant=key[0], channel=key[1], account_id=key[2],
                                                 sender_ref=key[3], erased_at=at, erased_by=actor)
    session.execute(stmt.on_conflict_do_update(
        index_elements=["tenant", "channel", "account_id", "sender_ref"],
        set_={"erased_at": stmt.excluded.erased_at, "erased_by": stmt.excluded.erased_by},
        where=E.__table__.c.erased_at < stmt.excluded.erased_at,
    ))
