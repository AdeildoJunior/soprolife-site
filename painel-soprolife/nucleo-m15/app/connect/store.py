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


def _now() -> datetime:
    return datetime.now(timezone.utc)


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


class StoreConflict(Exception):
    """Versão da linha mudou entre leitura e escrita — a operação é refeita."""


# Vocabulário fechado da trilha. O que não estiver aqui não vai para audit_logs.
TRAIL_ACTIONS = frozenset({
    "conversation.opened", "conversation.assigned", "message.in", "message.out",
    "draft.suggested", "draft.discarded", "memory.set", "identity.confirmed",
    "contact.erased", "content.viewed", "optout.suppressed", "reply.blocked",
    "retention.purged", "erasure.reapplied", "keys.rotated",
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
        self.duplicates = 0
        self._lock = threading.RLock()
        self._depth = 0

    _STATE = ("conversations", "by_sender", "seen", "memory", "suppressions", "erasures", "trail", "duplicates")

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
                msnap[m.id] = m.content_state
                c.messages.append(msg)
        for d in self.s.execute(select(ConnectDraft).where(
                ConnectDraft.conversation_id == c.id, ConnectDraft.tenant == c.tenant,
        ).order_by(ConnectDraft.created_at, ConnectDraft.id)).scalars():
            draft = Draft(d.id, "", d.kb_ref, _aware(d.expires_at), DraftStatus(d.status), d.decided_by,
                          _aware(d.created_at), _aware(d.decided_at))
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
        if content:
            self.loaded[c.id] = c
            self.snap[c.id] = {"fields": self._conv_fields(c), "version": c.version,
                               "messages": msnap, "drafts": dsnap}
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
            for m in c.messages:
                prev = snap["messages"].get(m.id)
                if prev is None:
                    self.s.execute(CM.__table__.insert().values(
                        id=m.id, conversation_id=c.id, tenant=c.tenant, direction=m.direction,
                        content_type=m.content_type, at=m.at, expires_at=m.expires_at, author_id=m.author,
                        provider_ref=m.provider_ref, reply_key=str(m.reply_key) if m.reply_key else None,
                        reply_draft_id=m.reply_draft_id,
                        **self._content(m.text, m.cleared, c.tenant, "message", m.id)))
                elif prev == "present" and m.cleared:
                    self.s.execute(update(CM).where(CM.id == m.id, CM.tenant == c.tenant)
                                   .values(**self._content(None, m.cleared, c.tenant, "message", m.id)))
            for d in c.drafts:
                prev = snap["drafts"].get(d.id)
                if prev is None:
                    self.s.execute(CD.__table__.insert().values(
                        id=d.id, conversation_id=c.id, tenant=c.tenant, kb_ref=d.source, status=d.status.value,
                        decided_by=d.decided_by, decided_at=d.decided_at, created_at=d.created_at or now,
                        expires_at=d.expires_at, **self._content(d.text, d.cleared, c.tenant, "draft", d.id)))
                    continue
                values = {}
                if (d.status.value, d.decided_by) != prev[1:]:
                    values.update(status=d.status.value, decided_by=d.decided_by, decided_at=d.decided_at or now)
                if prev[0] == "present" and d.cleared:
                    values.update(self._content(None, d.cleared, c.tenant, "draft", d.id))
                if values:
                    self.s.execute(update(CD).where(CD.id == d.id, CD.tenant == c.tenant).values(**values))
            if fields != snap["fields"]:
                result = self.s.execute(update(CC).where(
                    CC.id == c.id, CC.tenant == c.tenant, CC.version == snap["version"],
                ).values(**fields, updated_at=now, version=snap["version"] + 1))
                if result.rowcount != 1:
                    raise StoreConflict()
                c.version = snap["version"] + 1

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
