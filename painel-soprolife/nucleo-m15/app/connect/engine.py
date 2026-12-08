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
6. Entrega por outbox (CONNECT-02-C): a resposta aprovada vira, na MESMA
   transação, uma mensagem e um item de entrega. O envio acontece depois,
   sob a trava da conversa, com idempotência obrigatória (cliente →
   `reply_key`; provedor → id da entrega), tentativas com backoff, lease
   que sobrevive a reinício e resultado incerto que nunca é reenviado às
   cegas: primeiro consulta o provedor, e sem resposta a decisão é humana.
7. Conteúdo é efêmero: texto recebido expira (`retention`), é truncado,
   nunca entra na trilha, é cifrado no repositório SQL e pode ser eliminado
   por contato — a lápide impede que reapareça em reentrega ou restauração.
"""
from __future__ import annotations

import base64
import binascii
import copy
import dataclasses
from datetime import datetime, timedelta, timezone
import json
import re
from statistics import median
import uuid

from .adapters import AdapterError, ChannelAdapter
from .channel_controls import QuotaExceeded
from .send_guard import SendGuardLost, hold, require_send_lock
from .contracts import (LOOKUP_ABSENT, LOOKUP_SENT, PROVIDER_RANK, ChannelAccount, ConversationState as S,
                        DeliveryUncertain, DraftStatus, EventKind, HandoffReason, IdentityLookup, IdentityStatus,
                        OutboundMessage, ParsedInbound, TRANSITIONS, UntrustedText)
from .directory import ContactDirectory
from .soprana import KnowledgeBase, Triage, triage
from .templates import TemplateError, TemplateRegistry, decode_spec, encode_spec
from .store import (Conversation, Delivery, Draft, InMemoryStore, Message, QueueKey, TrailEvent, _due,
                    queue_sort)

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
                         "consent_revoked", "service_window_closed_template_required", "sender_suppressed",
                         "draft_knowledge_stale", "draft_knowledge_unverifiable", "draft_knowledge_ref_invalid"})
_RETRIES = 3
PAGE_MAX = 50
QUEUE_FILTERS = {
    "channel": frozenset({"whatsapp", "instagram", "webchat"}),
    # `open` e `waiting` são os grupos dos indicadores clicáveis.
    "state": frozenset(st.value for st in S) | {"open", "waiting"},
    "priority": frozenset({"normal", "urgent"}),
    "assigned": frozenset({"me", "none"}),
    "unread": frozenset({"1"}),
}
SEARCH_MAX = 60
# CONNECT-02-C — outbox.
OUTBOX_MAX_ATTEMPTS = 5                  # por ciclo automático; o humano pode abrir outro ciclo
OUTBOX_BACKOFF_BASE = timedelta(seconds=5)
OUTBOX_BACKOFF_CAP = timedelta(minutes=5)
OUTBOX_LEASE = timedelta(seconds=60)     # "sending" além disso = processo caiu no meio do envio
RECONCILE_MAX = 3                        # consultas sem resposta antes de pedir decisão humana
OUTBOX_OPEN = ("queued", "retry_wait", "failed", "uncertain")   # canceláveis


# CONNECT-03-A — endereço de resposta (BSUID/telefone cifrado) vale até isto
# depois da última mensagem do contato: cobre a janela de 24 h e o retorno por
# modelo aprovado; depois disso só uma nova mensagem do contato o restaura.
ADDRESS_RETENTION = timedelta(days=30)
# CONNECT-03-B — status que chegou antes de casar com uma entrega fica
# guardado (sem PII) até isto; o recibo do evento vive mais que isso.
STATUS_PARK_TTL = MAX_EVENT_AGE
# Status do provedor que PROVAM que a mensagem saiu.
PROOF_OF_SEND = frozenset({"sent", "delivered", "read"})


# CONNECT-03-B — o lease precisa cobrir com folga o pior tempo de um envio
# real (prazo total de transporte); senão outro despachante
# veria o item "abandonado" enquanto a resposta ainda pode chegar.
def _lease_covers_transport() -> None:
    from .cloud_api import TOTAL_TIMEOUT_S
    from .graph_http import HttpGraphTransport  # noqa: F401 — o cliente usa timeouts ≤ TOTAL_TIMEOUT_S
    if OUTBOX_LEASE.total_seconds() < 3 * (TOTAL_TIMEOUT_S + 5):
        raise RuntimeError("connect_outbox_lease_shorter_than_transport_timeout")


_lease_covers_transport()


# SECURITY-01 — portão de TRANSPORTE. Entre a autorização (claim) e o envio não pode mudar
# consentimento, opt-out, eliminação, janela, identidade nem persona. O portão abre uma transação
# própria, trava conversa (FOR UPDATE) → pessoa/vínculo (FOR SHARE), RECONFERE tudo e segura as
# travas ATÉ o adaptador voltar; quem revoga/elimina/altera espera o envio terminar.
# Limites de duração (PostgreSQL): esperar trava por no máximo SEND_LOCK_TIMEOUT_MS (senão o item
# volta para retry, sem enviar) e a sessão é derrubada pelo servidor se ficar ociosa em transação por
# mais que SEND_HOLD_LIMIT_S (processo travado nunca segura a trava indefinidamente).
SEND_LOCK_TIMEOUT_MS = 3000


def send_hold_limit_s() -> int:
    from .cloud_api import TOTAL_TIMEOUT_S
    return int(TOTAL_TIMEOUT_S) + 5


def limit_lock_duration(session) -> None:
    """Aplica os dois limites na transação corrente (só PostgreSQL)."""
    from sqlalchemy import text
    session.execute(text(f"SET LOCAL lock_timeout = '{SEND_LOCK_TIMEOUT_MS}ms'"))
    session.execute(text(f"SET LOCAL idle_in_transaction_session_timeout = '{send_hold_limit_s()}s'"))


def _lock_busy(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", exc)
    return getattr(orig, "sqlstate", None) == "55P03" or "lock timeout" in str(orig).lower()


def backoff(n: int) -> timedelta:
    """Atraso exponencial determinístico: 5 s, 10 s, 20 s … até 5 min."""
    return min(OUTBOX_BACKOFF_BASE * (2 ** max(n - 1, 0)), OUTBOX_BACKOFF_CAP)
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
                 clock=_now, store=None, templates: TemplateRegistry | None = None,
                 address_retention: timedelta = ADDRESS_RETENTION):
        self.accounts = {(a.channel.value, a.account_id): a for a in accounts}
        self.adapters = adapters
        self.kb = kb
        self.templates = templates or TemplateRegistry.from_file()
        self.address_retention = address_retention
        self.retention = retention
        self.clock = clock
        self.store = store or InMemoryStore()

    def with_store(self, store) -> "ConnectEngine":
        """Mesmas contas, adaptadores e base; outro repositório (ex.: sessão da requisição)."""
        bound = copy.copy(self)
        bound.store = store
        return bound

    # CONNECT-05-B — base PUBLICADA da Soprana Intelligence nos rascunhos (atrás de flag).
    knowledge = None
    channel_controls = None
    autonomy = None
    privacy = None          # CONNECT-PRIVACY-02: PrivacyHook (desligado = comportamento anterior)

    def with_knowledge(self, knowledge) -> "ConnectEngine":
        bound = copy.copy(self)
        bound.knowledge = knowledge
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
            if actor:
                tx.mark_read(tenant, c.id, actor, self.clock())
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
                   limit: int = 30, query: str | None = None, directory: ContactDirectory | None = None,
                   **filters) -> dict:
        """Fila paginada por cursor, com filtros fechados e contagens compactas.

        `query` (CONNECT-02-C) procura por final do telefone mascarado ou por
        nome/código de cadastro ELEGÍVEL da marca — e, por nome/código, só
        acha conversa cuja identidade foi CONFIRMADA por humano. O termo nunca
        é gravado nem auditado.
        """
        clean = {}
        for key, value in filters.items():
            if value in (None, ""):
                continue
            if key not in QUEUE_FILTERS or value not in QUEUE_FILTERS[key]:
                raise ConnectError("connect_filter_invalid", 422)
            clean[key] = value
        term = (query or "").strip()
        if term:
            if len(term) > SEARCH_MAX or any(0xD800 <= ord(ch) <= 0xDFFF for ch in term):
                raise ConnectError("connect_search_invalid", 422)
            digits = re.sub(r"[^0-9]", "", term)
            hint = digits[-4:] if len(digits) >= 2 and re.fullmatch(r"[0-9 •.\-]+", term) else ""
            people = tuple(directory.search(tenant, term)) if directory is not None and len(term) >= 2 else ()
            clean["search"] = (hint, people)
        position = decode_cursor(cursor)
        limit = max(1, min(int(limit), PAGE_MAX))
        now = self.clock()

        def op(tx):
            rows, nxt = tx.page(tenant, clean, position, limit, user_id)
            for c in rows:
                self._purge_conversation(c, now)
            return rows, nxt, tx.counts(tenant, user_id), tx.extras(tenant, [c.id for c in rows], user_id)
        rows, nxt, counts, extras = self._run(op, readonly=True)
        return {"rows": rows, "next_cursor": encode_cursor(nxt), "counts": counts, "extras": extras}

    def inbox_previews(self, tenant: str, rows: list[Conversation]) -> dict[str, dict]:
        """CONNECT-UX-FINAL — prévia da última mensagem para a fila (só com `connect_inbox_preview`).

        Autorizada por conversa: nada de texto em conversa bloqueada ou sensível (urgência, dúvida
        clínica, instrução suspeita), mídia, conteúdo expirado/eliminado/ilegível. Uma linha, até
        80 caracteres, com sequências longas de dígitos mascaradas (documento, telefone, código).
        Sempre diz QUEM escreveu por último: contato, atendente, Soprana (aprovada) ou app Business.
        """
        last = self._run(lambda tx: tx.last_messages(tenant, rows), readonly=True)
        out = {}
        for c in rows:
            m = last.get(c.id)
            if m is None:
                continue
            item = {"direction": m.direction, "by": _author_kind(m, getattr(m, "autonomous", False)),
                    "at": m.at.isoformat(), "text": None,
                    "hidden": None}
            if c.state is S.BLOCKED:
                item["hidden"] = "blocked"
            elif c.handoff_reason in PREVIEW_SENSITIVE:
                item["hidden"] = "sensitive"
            elif m.content_type != "text":
                item["hidden"] = "media"
            elif m.cleared or m.unreadable or m.text is None:
                item["hidden"] = "unavailable"
            else:
                raw = m.text.value if isinstance(m.text, UntrustedText) else m.text
                if m.direction == "out" and decode_spec(raw):
                    item["hidden"] = "template"
                else:
                    item["text"] = preview_text(raw)
            out[c.id] = item
        return out

    def stamp(self, tenant: str, conversation_id: str) -> int:
        """Versão do agregado: muda a cada mensagem, rascunho, estado ou entrega. Sem conteúdo nem trilha."""
        version = self._run(lambda tx: tx.stamp(tenant, conversation_id), readonly=True)
        if version is None:
            raise ConnectError("conversation_not_found", 404)
        return version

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
        adapter = self.adapters[self.account(c.channel, c.account_id).adapter]
        templates = []
        if block == "service_window_closed_template_required" and getattr(adapter, "needs_address", False):
            # Fora da janela: só modelo aprovado — e só se o restante do contato permitir.
            other = self._run(lambda tx: self._outbound_block(tx, c, directory, template=True), readonly=True)
            if other is None:
                templates = [{"name": t.name, "language": t.language, "params": t.params, "preview": t.body}
                             for t in self.templates.usable(c.tenant)]
        return {"identity": identity.status.value, "person": person, "candidates": candidates,
                "templates": templates,
                "policy": policy, "suppressed": suppressed, "archived_match": c.observed_identity.archived_match,
                "reply_allowed": block is None, "reply_block": block,
                "service_window_closes_at": closes.isoformat() if closes else None}

    # ------------------------------------------------------------ entrada
    def receive(self, channel: str, account_id: str, body: bytes, headers: dict[str, str],
                directory: ContactDirectory, *, sink=None, admission=None) -> dict:
        """Autentica os bytes, interpreta e grava. `sink(parsed)` roda DEPOIS do commit
        (ex.: ponte para o funil existente); falha nele não desfaz o que já foi gravado,
        e a reentrega do provedor é absorvida pela idempotência dos dois lados."""
        acc = self.account(channel, account_id)
        adapter = self.adapters[acc.adapter]
        adapter.verify(body, headers)
        if admission is not None:
            admission()
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError, UnicodeDecodeError):
            raise AdapterError("connect_invalid_json") from None
        parsed = adapter.parse(payload, acc)
        result = self.ingest(parsed, directory)
        if sink is not None:
            result["bridge"] = sink(parsed)
        return result

    def ingest(self, parsed: list[ParsedInbound], directory: ContactDirectory) -> dict:
        for item in parsed:
            ev = item.event
            if self.account(ev.channel.value, ev.account_id).tenant != ev.tenant:
                raise ConnectError("account_tenant_mismatch", 403)
        # Ordem determinística = ordem de travas estável entre lotes concorrentes.
        ordered = sorted(parsed, key=lambda p: (p.event.sender_ref, p.event.occurred_at, p.event.event_key))

        def op(tx):
            if self.channel_controls is not None:
                ordered_accounts = sorted({(p.event.channel.value, p.event.account_id) for p in ordered})
                for channel, account_id in ordered_accounts:
                    if self.channel_controls.mode(tx.s, self.account(channel, account_id), lock=True) == "paused":
                        raise ConnectError("connect_channel_paused", 503)
            result = {"processed": 0, "duplicates": 0, "ignored": 0, "statuses": 0, "echoes": 0, "unmatched": 0,
                      "parked": 0, "conversations": []}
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
                if ev.kind is EventKind.STATUS:
                    key = "statuses" if self._apply_status(tx, ev, now) else "parked"
                    result[key] += 1
                    continue
                if ev.kind is EventKind.ECHO:
                    key = "echoes" if self._record_echo(tx, ev, now) else "unmatched"
                    result[key] += 1
                    continue
                if ev.kind is not EventKind.MESSAGE:
                    continue  # sistema não move a caixa de entrada
                c = self._record_inbound(tx, item, directory, now)
                result["processed"] += 1
                if c.id not in result["conversations"]:
                    result["conversations"].append(c.id)
            for extra in ("statuses", "echoes", "unmatched", "parked"):   # só aparecem quando houver
                if not result[extra]:
                    del result[extra]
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
        erased_at = tx.erasure(key)
        contact_block = self._contact_block(ev.tenant, identity, observed, directory)
        # CONNECT-05-E — ELEGIBILIDADE antes de consultar a base (e, portanto, antes de
        # montar qualquer prompt): supressão, lápide de eliminação, validade do conteúdo,
        # janela de 24 h, estado da conversa e política de contato. Inelegível ⇒ a base
        # nem é consultada. A triagem fixa (urgência, clínica, opt-out, instrução, humano)
        # já decidiu acima com os textos de segurança.
        base_ok = (
            not stale and not t.opt_out and not suppressed and expires_at > now
            and not (erased_at is not None and ev.occurred_at <= erased_at)
            and c.state not in (S.BLOCKED, S.HUMAN_ACTIVE)
            and now - ev.occurred_at < SERVICE_WINDOW
        )
        eligible = base_ok and contact_block is None
        knowledge_score, knowledge_gap = None, False
        if (self.autonomy is None and self.knowledge is not None and ev.text is not None
                and t.handoff is None and not t.opt_out):
            found = None
            if eligible:
                # Só a mensagem atual; histórico não vai ao compositor (privacidade por construção).
                found = self.knowledge.suggest(ev.tenant, ev.text.value, t.topics)
            if found is not None:
                t = dataclasses.replace(t, draft_text=found.text, draft_ref=found.ref, draft_facts=found.facts)
                knowledge_score = found.score
            else:
                t = dataclasses.replace(t, draft_text=None, draft_ref=None)
                knowledge_gap = eligible
        allow_draft = eligible and bool(t.draft_text)

        if created:
            self._trail(tx, c, "conversation.opened")
        elif c.state is S.RESOLVED and not stale:
            repeated = False
            if self.autonomy is not None:
                from .autonomy import repeat_resolution
                repeated = repeat_resolution(c, ev, t)
            if not repeated:
                self._move(c, S.NEW, detail="reopened_by_inbound", tx=tx)
                c.flags.discard("autonomy_confirmed")
                c.priority, c.handoff_reason, c.assigned_to = "normal", None, None
        c.identity, c.observed_identity = identity, observed

        text, cleared = ev.text, None
        if ev.text is not None and erased_at is not None and ev.occurred_at <= erased_at:
            text, cleared = None, "erased"      # reentrega atrasada não ressuscita conteúdo
        elif ev.text is not None and expires_at <= now:
            text, cleared = None, "expired"
        c.messages.append(Message(_id(), "in", ev.content_type, ev.occurred_at, text, expires_at,
                                  provider_ref=ev.provider_ref, cleared=cleared))
        self._remember_address(tx, key, item, erased_at, stale)
        c.first_inbound_at = min(c.first_inbound_at or ev.occurred_at, ev.occurred_at)
        c.last_inbound_at = max(c.last_inbound_at or ev.occurred_at, ev.occurred_at)
        self._trail(tx, c, "message.in", detail=ev.content_type)
        if suppressed and c.state is not S.BLOCKED:
            self._block_opt_out(tx, c, key, now)
            return c
        if self.privacy is not None and not stale:
            # CONNECT-PRIVACY-02 — prompts de privacidade são NEUTROS (como a pergunta de identidade):
            # podem ir a telefone compartilhado; demais bloqueios de contato continuam valendo.
            neutral_ok = base_ok and contact_block in (None, "identity_required")
            if self.privacy.on_inbound(self, tx, c, ev, t, eligible=neutral_ok, expires_at=expires_at,
                                       now=now, directory=directory):
                return c
        if knowledge_gap:
            self._trail(tx, c, "knowledge.gap", detail=t.intent)
        if self.autonomy is None:
            self._apply_triage(tx, c, t, allow_draft, stale, expires_at, now, score=knowledge_score)
        else:
            from .autonomy import on_inbound
            on_inbound(self, tx, c, ev, t, eligible, stale, expires_at, now)
        return c

    def _remember_address(self, tx, key, item: ParsedInbound, erased_at, stale: bool) -> None:
        """Endereço de resposta cifrado. Reentrega velha nunca restaura endereço eliminado."""
        ev = item.event
        adapter = self.adapters[self.account(ev.channel.value, ev.account_id).adapter]
        if item.address is None or not getattr(adapter, "needs_address", False) or stale:
            return
        if (erased_at is not None and ev.occurred_at <= erased_at) or tx.suppressed(key):
            return
        tx.address_set(key, item.address, ev.occurred_at + self.address_retention, self.clock())

    # ------------------------------------------------------------ Cloud API: status e ecos
    def _apply_status(self, tx, ev, now: datetime) -> bool:
        """Webhook de status: casa por correlação (id da entrega) ou WAMID; fora de ordem e duplicata são inócuos."""
        st = ev.status
        hit = tx.delivery_locate(ev.tenant, ev.account_id, st.correlation, st.provider_ref)
        if hit and not tx.conversation_try_lock(ev.tenant, hit[0]) and tx.delivery_in_flight(hit[1]):
            # INTEGRATION-04 — a conversa está presa (portão de transporte: o provedor manda `sent`
            # antes da resposta HTTP). Esperar seguraria o webhook até o limite de retenção. Estaciona
            # sob a trava consultiva da entrega; `settle` a toma antes de reaplicar (`status_take`).
            # Se a conversa soltou enquanto esperávamos a trava consultiva, segue o caminho normal.
            # Presa por outro motivo (entrega já gravada): espera como antes — ninguém reaplicaria.
            tx.status_lock(hit[1])
            if not tx.conversation_try_lock(ev.tenant, hit[0]):
                tx.status_park(ev.tenant, ev.account_id, st, now, now + STATUS_PARK_TTL)
                return False
        c = tx.get(ev.tenant, hit[0]) if hit else None
        d = next((x for x in c.deliveries if x.id == hit[1]), None) if c else None
        if d is None or c.account_id != ev.account_id or c.channel != ev.channel.value:
            # CONNECT-03-B — chegou antes de a entrega ter o WAMID (e sem a nossa
            # correlação): guarda e aplica quando casar; nunca descarta em silêncio.
            tx.status_park(ev.tenant, ev.account_id, st, now, now + STATUS_PARK_TTL)
            return False
        self._status_to(tx, c, d, st, now)
        self._replay_parked(tx, c, d, now)
        return True

    def _replay_parked(self, tx, c: Conversation, d: Delivery, now: datetime) -> None:
        for parked in tx.status_take(c.tenant, c.account_id, d.provider_ref, d.id, now):
            self._status_to(tx, c, d, parked, now)
            self._trail(tx, c, "outbox.status_replayed", None, parked.status)

    def _status_to(self, tx, c: Conversation, d: Delivery, st, now: datetime) -> bool:
        if d.provider_ref and d.provider_ref != st.provider_ref:
            # Mesma entrega, outra mensagem: um reenvio decidido por humano também chegou.
            self._trail(tx, c, "outbox.duplicate_detected", None, st.status)
            return True
        current = d.provider_status
        if st.status == "failed":
            if current in ("delivered", "read"):
                return True                       # falha atrasada não desmente entrega
        elif current != "failed" and PROVIDER_RANK.get(current, -1) >= PROVIDER_RANK[st.status]:
            return True                           # duplicata ou fora de ordem (read antes de delivered)
        d.provider_status, d.provider_status_at = st.status, st.at
        if st.status == "failed":
            from .cloud_api import classify_error
            code = int(st.error_code) if st.error_code and st.error_code.isdigit() else None
            d.provider_error = classify_error(code, http_status=200)[0] if code is not None else "provider_failed"
        else:
            d.provider_error = None
        msg = next((m for m in c.messages if m.id == d.message_id), None)
        if d.state == "cancelled":
            self._trail(tx, c, "outbox.late_status", None, st.status)
            return True
        if st.status in PROOF_OF_SEND and d.state != "sent":
            # Prova de envio vinda da Meta: resolve incerteza/falha sem reenviar.
            d.state, d.provider_ref, d.sent_at = "sent", st.provider_ref, d.sent_at or now
            d.next_attempt_at, d.lease_until, d.last_error = None, None, None
            if msg is not None:
                msg.provider_ref = st.provider_ref
            self._trail(tx, c, "outbox.confirmed_by_status", None, st.status)
            return True
        if st.status == "failed" and d.state in ("sending", "uncertain", "retry_wait", "queued"):
            d.state, d.provider_ref = "failed", d.provider_ref or st.provider_ref
            d.next_attempt_at, d.lease_until, d.last_error = None, None, d.provider_error
            if msg is not None:
                msg.provider_ref = st.provider_ref
        self._trail(tx, c, "outbox.status", None, st.status)
        if d.autonomy is not None and st.status == "failed" and current != "failed":
            from .autonomy import delivery_handoff
            delivery_handoff(self, tx, c)
        return True

    def _record_echo(self, tx, ev, now: datetime) -> bool:
        """Resposta humana feita no app WhatsApp Business (coexistência): espelho, nunca envio."""
        key = (ev.tenant, ev.channel.value, ev.account_id, ev.sender_ref)
        c = tx.find_for_sender(key)
        if c is None:
            return False      # eco sem conversa: nunca abre conversa nem cria pessoa
        self._purge_conversation(c, now)
        if ev.echo_action == "revoke":
            target = next((m for m in c.messages if m.provider_ref == ev.echo_target and m.direction == "out"), None)
            if target is not None and target.cleared is None:
                target.text, target.cleared, target.unreadable = None, "erased", False
                self._trail(tx, c, "message.echo_revoked")
            return True
        if ev.echo_action == "edit":
            return True       # edição no app: o espelho mantém o original (sem reescrita de conteúdo)
        if any(m.provider_ref == ev.provider_ref for m in c.messages) or any(
                d.provider_ref == ev.provider_ref for d in c.deliveries):
            return True       # já espelhado, ou é uma mensagem do próprio Connect
        erased_at = tx.erasure(key)
        expires_at = ev.occurred_at + self.retention
        text, cleared = ev.text, None
        if text is not None and erased_at is not None and ev.occurred_at <= erased_at:
            text, cleared = None, "erased"
        elif text is not None and expires_at <= now:
            text, cleared = None, "expired"
        if isinstance(text, UntrustedText):
            text = text.value
        c.messages.append(Message(_id(), "out", ev.content_type, ev.occurred_at, text, expires_at, None,
                                  ev.provider_ref, cleared=cleared))
        c.flags.add("respondido_no_app")
        c.first_human_reply_at = c.first_human_reply_at or ev.occurred_at
        self._discard_pending(c, None, now)       # sugestão da Soprana ficou velha
        self._trail(tx, c, "message.echo", None, ev.content_type)
        if self.autonomy is not None and c.last_inbound_at and ev.occurred_at >= c.last_inbound_at:
            from .autonomy import human_echo
            human_echo(self, tx, c)
        return True

    def _block_opt_out(self, tx, c: Conversation, key, now: datetime):
        self._move(c, S.BLOCKED, detail=HandoffReason.OPT_OUT.value, tx=tx)
        c.handoff_reason = HandoffReason.OPT_OUT
        c.assigned_to = None
        c.flags.add("registrar_revogacao_no_crm")
        self._discard_pending(c, None, now)
        self._cancel_open(tx, c, HandoffReason.OPT_OUT.value, None, now)
        tx.address_delete(key)
        if tx.suppress(key, HandoffReason.OPT_OUT.value, now):
            self._trail(tx, c, "optout.suppressed", detail=HandoffReason.OPT_OUT.value)

    def _apply_triage(self, tx, c: Conversation, t: Triage, allow_draft: bool, stale: bool,
                      expires_at: datetime, now: datetime, score: float | None = None):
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
            c.drafts.append(Draft(_id(), t.draft_text, t.draft_ref, expires_at, created_at=now, facts=t.draft_facts))
            # Fonte e relevância na trilha (métricas sem conteúdo): "kb:valores@2:3.41".
            self._trail(tx, c, "draft.suggested", detail=t.draft_ref + (f":{score:.2f}" if score is not None else ""))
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
            if self.privacy is not None:
                self.privacy.link(tx, c, person_id, user_id, directory)   # escolhas do canal → pessoa
                self._trail(tx, c, "privacy.linked", user_id)
            return c
        return self._run(op)

    def ask_identity(self, tenant: str, conversation_id: str, user_id: str, directory: ContactDirectory,
                     reply_key: uuid.UUID | None) -> Message:
        """CONNECT-UX-FINAL — telefone COMPARTILHADO: pergunta NEUTRA de identificação, por ato humano.

        Única saída permitida antes de escolher a pessoa: texto FIXO do sistema, que não cita nome,
        cadastro, exame nem quantas pessoas usam o número. Todos os outros bloqueios continuam
        valendo (opt-out, supressão, cadastro arquivado, janela de 24 h) e, por cautela, qualquer
        candidato com "não contatar", consentimento revogado ou arquivado também recusa.
        """
        if not user_id:
            raise ConnectError("human_approval_required", 403)
        if reply_key is None:
            raise ConnectError("idempotency_key_required", 428)

        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            if c.state is S.BLOCKED:
                raise ConnectError("conversation_blocked")
            if c.state is not S.HUMAN_ACTIVE or c.assigned_to != user_id:
                raise ConnectError("assign_before_reply")
            if c.identity.status is not IdentityStatus.AMBIGUOUS:
                raise ConnectError("identity_question_not_needed", 409)
            previous = next((m for m in reversed(c.messages) if m.reply_key == reply_key
                             and m.author == user_id), None)
            if previous is not None:
                if previous.text != IDENTITY_QUESTION:
                    raise ConnectError("reply_key_conflict")
                return previous, None
            block = self._question_block(tx, c, directory)
            if block:
                raise ConnectError(block)
            self._trail(tx, c, "identity.question", user_id)
            msg = self._queue_out(tx, c, IDENTITY_QUESTION, user_id, reply_key)
            return msg, next((x for x in c.deliveries if x.message_id == msg.id), None)
        msg, d = self._run(op)
        if d is not None and d.state == "queued":
            self.dispatch(tenant, conversation_id, d.id, directory)
        return msg

    def _question_block(self, tx, c: Conversation, directory: ContactDirectory) -> str | None:
        """Bloqueios da pergunta neutra: os de sempre, menos `identity_required` — e, no lugar
        dele, a política de TODOS os candidatos e a janela de 24 h."""
        block = self._outbound_block(tx, c, directory)
        if block != "identity_required":
            return block
        for pid in c.observed_identity.candidate_ids:
            p = directory.policy(c.tenant, pid)
            if p.archived:
                return "person_archived"
            if p.do_not_contact:
                return "do_not_contact"
            if p.consent_whatsapp == "revogado":
                return "consent_revoked"
        return self._window_block(c)

    def _message_block(self, tx, c: Conversation, directory: ContactDirectory, msg, *,
                       template: bool = False, neutral: bool = False) -> str | None:
        """Bloqueio na hora de ENTREGAR: a pergunta neutra segue a própria regra; o resto, a geral."""
        if (not template and msg is not None and (msg.text == IDENTITY_QUESTION or neutral)
                and c.identity.status is IdentityStatus.AMBIGUOUS):
            return self._question_block(tx, c, directory)
        block = self._outbound_block(tx, c, directory, template=template)
        if block is None and template and self.privacy is not None and msg is not None:
            # CONNECT-PRIVACY-02 — modelo com finalidade (lembretes/marketing) exige consentimento vigente.
            spec = decode_spec(msg.text)
            if spec is not None:
                purpose = self.templates.purpose(c.tenant, spec.name, spec.language)
                block = self.privacy.template_block(tx, c, purpose, directory)
        return block

    def _window_block(self, c: Conversation) -> str | None:
        if not c.last_inbound_at or self.clock() - c.last_inbound_at >= SERVICE_WINDOW:
            return "service_window_closed_template_required"
        return None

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

    def _outbound_block(self, tx, c: Conversation, directory: ContactDirectory, *,
                        template: bool = False) -> str | None:
        if c.state is S.BLOCKED:
            return "conversation_blocked"
        if tx.suppressed(_sender_key(c)):
            return "sender_suppressed"
        block = self._contact_block(c.tenant, c.identity, c.observed_identity, directory)
        if block:
            return block
        if template:          # modelo aprovado é justamente o que vale fora da janela
            return None
        if not c.last_inbound_at or self.clock() - c.last_inbound_at >= SERVICE_WINDOW:
            return "service_window_closed_template_required"
        return None

    def reply(self, tenant: str, conversation_id: str, text: str | None, user_id: str,
              directory: ContactDirectory, draft_id: str | None = None,
              reply_key: uuid.UUID | None = None, corrects_draft_id: str | None = None) -> Message:
        """Resposta por ato humano (texto próprio ou rascunho aprovado).

        Grava mensagem + entrega na mesma transação e então tenta entregar
        uma vez (`dispatch`). Falha, incerteza e reinício são tratados pelo
        outbox; a chamada nunca reenvia por conta própria.
        """
        if not user_id:
            raise ConnectError("human_approval_required", 403)
        if reply_key is None:
            raise ConnectError("idempotency_key_required", 428)

        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            try:
                msg = self._reply(tx, c, text, user_id, directory, draft_id, reply_key, corrects_draft_id)
            except ConnectError as exc:
                if exc.code in BLOCK_CODES:
                    raise _Refused(exc, c, user_id) from None
                raise
            d = next((x for x in c.deliveries if x.message_id == msg.id), None)
            return msg, d
        try:
            msg, d = self._run(op)
        except _Refused as refused:
            c = refused.c
            self._run(lambda tx: self._trail(tx, c, "reply.blocked", refused.actor, refused.error.code))
            raise refused.error from None
        if d is not None and d.state == "queued":
            self.dispatch(tenant, conversation_id, d.id, directory)
        return msg

    def delivery(self, tenant: str, conversation_id: str, message_id: str) -> Delivery | None:
        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            return next((d for d in c.deliveries if d.message_id == message_id), None)
        return self._run(op, readonly=True)

    def _reply(self, tx, c: Conversation, text, user_id, directory, draft_id, reply_key,
               corrects_draft_id: str | None = None) -> Message:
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
        if corrects_draft_id:
            # CONNECT-05-B — correção humana de uma sugestão: o texto do atendente
            # sai; a sugestão fica registrada como CORRIGIDA (sinal de aprendizado,
            # sem conteúdo na trilha). Texto igual ao da sugestão = aprovação normal.
            if draft_id:
                raise ConnectError("draft_correction_conflict", 422)
            target = next((d for d in c.drafts if d.id == corrects_draft_id and d.status is DraftStatus.PENDING), None)
            if target is None:
                raise ConnectError("draft_not_pending", 404)
            if (text or "").strip() == (target.text or ""):
                draft_id = target.id
            else:
                block = self._outbound_block(tx, c, directory)
                if block:
                    raise ConnectError(block)
                clean = (text or "").strip()
                if not clean or len(clean) > 1000 or any(0xD800 <= ord(char) <= 0xDFFF for char in clean):
                    raise ConnectError("reply_text_invalid", 422)
                target.status, target.decided_by, target.decided_at = DraftStatus.DISCARDED, user_id, self.clock()
                self._trail(tx, c, "draft.corrected", user_id, target.source)
                return self._queue_out(tx, c, clean, user_id, reply_key)
        draft = None
        if draft_id:
            draft = next((d for d in c.drafts if d.id == draft_id and d.status is DraftStatus.PENDING), None)
            if draft is None:
                raise ConnectError("draft_not_pending", 404)
            if draft.unreadable or not draft.text:
                raise ConnectError("draft_content_unavailable", 409)
            if text is not None and text.strip() != draft.text:
                raise ConnectError("draft_text_mismatch", 422)
            reason = self._knowledge_block(c, draft, draft.text)
            if reason:
                # Rascunho da base publicada: artigo e fatos conferidos NO ATO da
                # aprovação (e de novo antes de cada despacho, em `_claim`).
                raise ConnectError(reason, 409)
            text = draft.text
        text = (text or "").strip()
        if not text or len(text) > 1000 or any(0xD800 <= ord(char) <= 0xDFFF for char in text):
            raise ConnectError("reply_text_invalid", 422)
        return self._queue_out(tx, c, text, user_id, reply_key, draft_id=draft_id, draft=draft)

    def _knowledge_block(self, c: Conversation, draft, text) -> str | None:
        """CONNECT-05-C — rascunho da base: mesma versão de artigo e de cada fato, mesmo texto.
        Base desligada depois da sugestão também recusa (não há como verificar)."""
        if draft is None or not (draft.source or "").startswith("kb:"):
            return None
        if self.knowledge is None:
            return "draft_knowledge_unverifiable"
        return self.knowledge.revalidate(c.tenant, draft.source, text, draft.facts)

    def _queue_out(self, tx, c: Conversation, text: str, user_id: str, reply_key, *, draft_id=None, draft=None,
                   template_ref: str | None = None) -> Message:
        acc = self.account(c.channel, c.account_id)
        adapter = self.adapters[acc.adapter]
        if not adapter.can_send:   # canal sem envio (Meta pendente): nem entra no outbox
            raise ConnectError(getattr(adapter, "blocked_reason", None) or "send_failed", 503)
        now = self.clock()
        msg = Message(_id(), "out", "text", now, text, now + self.retention, user_id, None, reply_key, draft_id)
        c.messages.append(msg)
        c.deliveries.append(Delivery(_id(), msg.id, user_id, now, now, template_ref=template_ref))
        if draft:
            draft.status, draft.decided_by, draft.decided_at = DraftStatus.APPROVED, user_id, now
        self._discard_pending(c, user_id, now)
        c.first_human_reply_at = c.first_human_reply_at or now
        if template_ref:
            self._trail(tx, c, "message.template", user_id, template_ref)
        else:
            self._trail(tx, c, "message.out", user_id, draft.source if draft else "human_text")
        self._trail(tx, c, "outbox.queued", user_id)
        return msg

    def reply_template(self, tenant: str, conversation_id: str, name: str, language: str, params,
                       user_id: str, directory: ContactDirectory, reply_key: uuid.UUID | None = None) -> Message:
        """Fora da janela de 24 h: só modelo APROVADO, por ato humano, pela mesma fila de entrega."""
        if not user_id:
            raise ConnectError("human_approval_required", 403)
        if reply_key is None:
            raise ConnectError("idempotency_key_required", 428)
        try:
            spec = self.templates.prepare(tenant, name, language, params)
        except TemplateError as exc:
            raise ConnectError(exc.code, 422) from None
        encoded = encode_spec(spec)

        def op(tx):
            c = self._get(tx, tenant, conversation_id)
            try:
                if c.state is S.BLOCKED:
                    raise ConnectError("conversation_blocked")
                if c.state is not S.HUMAN_ACTIVE or c.assigned_to != user_id:
                    raise ConnectError("assign_before_reply")
                previous = next((m for m in reversed(c.messages) if m.reply_key == reply_key
                                 and m.author == user_id), None)
                if previous is not None:
                    if previous.text != encoded:
                        raise ConnectError("reply_key_conflict")
                    return previous, None
                if not getattr(self.adapters[self.account(c.channel, c.account_id).adapter], "needs_address", False):
                    raise ConnectError("template_channel_unsupported", 422)
                block = self._outbound_block(tx, c, directory, template=True)
                if block is None and self.privacy is not None:   # CONNECT-PRIVACY-02: finalidade do modelo
                    block = self.privacy.template_block(tx, c, self.templates.purpose(tenant, name, language),
                                                        directory)
                if block:
                    raise ConnectError(block)
                msg = self._queue_out(tx, c, encoded, user_id, reply_key, template_ref=spec.name)
            except ConnectError as exc:
                if exc.code in BLOCK_CODES:
                    raise _Refused(exc, c, user_id) from None
                raise
            return msg, next((x for x in c.deliveries if x.message_id == msg.id), None)
        try:
            msg, d = self._run(op)
        except _Refused as refused:
            c = refused.c
            self._run(lambda tx: self._trail(tx, c, "reply.blocked", refused.actor, refused.error.code))
            raise refused.error from None
        if d is not None and d.state == "queued":
            self.dispatch(tenant, conversation_id, d.id, directory)
        return msg

    # ------------------------------------------------------------ outbox
    def _cancel_open(self, tx, c: Conversation, code: str, actor: str | None, now: datetime) -> None:
        for d in c.deliveries:
            if d.state in OUTBOX_OPEN:
                d.state, d.last_error, d.next_attempt_at, d.lease_until = "cancelled", code, None, None
                self._trail(tx, c, "outbox.cancelled", actor, code)

    def _find(self, tx, tenant: str, conversation_id: str, delivery_id: str):
        c = tx.get(tenant, conversation_id)
        if c is None:
            return None, None
        self._purge_conversation(c, self.clock())
        return c, next((d for d in c.deliveries if d.id == delivery_id), None)

    def _claim(self, tx, tenant: str, conversation_id: str, delivery_id: str, directory: ContactDirectory):
        """Sob a trava da conversa: decide o que fazer com UM item vencido."""
        now = self.clock()
        c, d = self._find(tx, tenant, conversation_id, delivery_id)
        if d is None or not _due(d, now):
            return None
        if d.state == "sending":           # lease vencido: o processo caiu no meio do envio
            self._replay_parked(tx, c, d, now)
            if d.state != "sending":
                return None
            d.state, d.last_error, d.lease_until = "uncertain", "lease_expired", None
            d.reconcile_attempts, d.next_attempt_at = 0, now
            self._trail(tx, c, "outbox.uncertain", None, "lease_expired")
            return ("lookup", d.attempts)
        if d.state == "uncertain":
            return ("lookup", d.attempts)
        if self.channel_controls is not None:
            account = self.account(c.channel, c.account_id)
            if self.channel_controls.mode(tx.s, account) != "active":
                d.next_attempt_at = now + timedelta(minutes=1)
                return None
        msg = next((m for m in c.messages if m.id == d.message_id), None)
        spec = decode_spec(msg.text) if (d.template_ref and msg is not None) else None
        privacy_grant = bool(d.autonomy and d.autonomy.get("privacy"))
        block = self._message_block(tx, c, directory, msg, template=spec is not None, neutral=privacy_grant)
        if block is None and (msg is None or msg.cleared or msg.unreadable or not msg.text
                              or (d.template_ref and spec is None)):
            block = "content_unavailable"
        guard = None
        autonomy_permit = None
        if block is None and msg is not None and msg.reply_draft_id:
            # CONNECT-05-C — antes de CADA tentativa (1ª, retry automático ou reenvio
            # humano): a resposta da base ainda é a mesma? Senão, nova revisão humana.
            draft = next((x for x in c.drafts if x.id == msg.reply_draft_id), None)
            if draft is not None:
                block = self._knowledge_block(c, draft, msg.text)
                if block is None and (draft.source or "").startswith("kb:"):
                    # CONNECT-05-E — e de novo NO transporte, com a base travada (ver dispatch).
                    guard = (c.tenant, draft.source, msg.text, draft.facts)
        if block is None and privacy_grant:
            block, autonomy_permit = self._privacy_authorize(tx, c, d, msg, directory)
        elif block is None and d.autonomy is not None:
            from .autonomy import authorize
            block, autonomy_permit = authorize(self, tx, c, d, msg)
            ref = d.autonomy["ref"]
            if block is None and ref.startswith("kb:"):
                if self.knowledge is None or not hasattr(self.knowledge, "send_guard"):
                    block = "draft_knowledge_unverifiable"
                else:
                    guard = (c.tenant, ref, msg.text, d.autonomy["facts"])
                    block = self.knowledge.revalidate(*guard)
        acc = self.account(c.channel, c.account_id)
        adapter = self.adapters[acc.adapter]
        recipient = None
        if block is None and getattr(adapter, "needs_address", False):
            recipient = tx.address_get(_sender_key(c), now)
            if recipient is None:
                block = "recipient_unavailable"
        if block is not None:              # bloqueio vence também na hora de entregar
            d.state, d.last_error, d.next_attempt_at = "cancelled", block, None
            self._trail(tx, c, "outbox.cancelled", None, block)
            if d.autonomy is not None:
                from .autonomy import delivery_handoff
                delivery_handoff(self, tx, c)
            return None
        d.state, d.attempts, d.lease_until, d.next_attempt_at = "sending", d.attempts + 1, now + OUTBOX_LEASE, None
        text = self.templates.render(c.tenant, spec) if spec else msg.text
        out = OutboundMessage(c.tenant, acc.channel, c.account_id, c.sender_ref, text, d.author, c.id,
                              idempotency_key=d.id, recipient=recipient, template=spec, correlation=d.id,
                              autonomous=d.autonomy is not None,
                              interactive=self.privacy.interactive(c, autonomy_permit)
                              if privacy_grant and self.privacy is not None else None)
        return ("send", d.attempts, acc.adapter, out, guard, autonomy_permit)

    def _settle(self, tx, tenant, conversation_id, delivery_id, attempt, outcome, code, ref=None,
                retry_after: float | None = None):
        """Grava o resultado da tentativa `attempt` — se ninguém já decidiu por ela."""
        now = self.clock()
        c, d = self._find(tx, tenant, conversation_id, delivery_id)
        if d is None or d.state not in ("sending", "uncertain") or d.attempts != attempt:
            return d.state if d else None
        d.lease_until = None
        if outcome == "ok":
            d.state, d.provider_ref, d.sent_at, d.next_attempt_at, d.last_error = "sent", ref, now, None, None
            d.provider_status = d.provider_status or "accepted"
            if ref:
                self._replay_parked(tx, c, d, now)       # status que chegou antes da resposta HTTP
            msg = next((m for m in c.messages if m.id == d.message_id), None)
            if msg is not None:
                msg.provider_ref = ref
            self._trail(tx, c, "outbox.sent", None, code)
        elif outcome == "retry" and d.attempts % OUTBOX_MAX_ATTEMPTS:
            wait = max(backoff(d.attempts), timedelta(seconds=retry_after or 0))
            d.state, d.last_error, d.next_attempt_at = "retry_wait", code, now + min(wait, OUTBOX_BACKOFF_CAP * 12)
            self._trail(tx, c, "outbox.retry", None, code)
        elif outcome == "defer":
            d.state, d.last_error, d.next_attempt_at = "retry_wait", code, now + timedelta(minutes=1)
            self._trail(tx, c, "outbox.retry", None, code)
        elif outcome in ("retry", "fail"):
            d.state, d.next_attempt_at = "failed", None
            d.last_error = "attempts_exhausted" if outcome == "retry" else code
            self._trail(tx, c, "outbox.failed", None, d.last_error)
        elif outcome == "cancel":          # CONNECT-05-E — base mudou na hora do transporte
            d.state, d.last_error, d.next_attempt_at = "cancelled", code, None
            self._trail(tx, c, "outbox.cancelled", None, code)
        elif outcome == "uncertain":
            d.state, d.last_error, d.reconcile_attempts, d.next_attempt_at = "uncertain", code, 0, now
            self._trail(tx, c, "outbox.uncertain", None, code)
            self._replay_parked(tx, c, d, now)
        elif outcome == "unknown":         # consulta sem resposta
            d.reconcile_attempts += 1
            if d.reconcile_attempts >= RECONCILE_MAX:
                d.last_error, d.next_attempt_at = "needs_human", None
            else:
                d.next_attempt_at = now + backoff(d.reconcile_attempts)
        if d.autonomy is not None and (d.state in ("failed", "cancelled")
                                       or (d.state == "uncertain" and d.next_attempt_at is None)):
            from .autonomy import delivery_handoff
            delivery_handoff(self, tx, c)
        return d.state

    # CLOSURE-01 — caixa do chat do site lida da outbox persistida (itens `sent`).
    WEBCHAT_MAILBOX = 50

    def webchat_mailbox(self, account_id: str, session: str, *, after: str | None = None,
                        ack: tuple[str, ...] = ()) -> list[dict]:
        """Respostas já entregues a ESTA sessão (marca/conta/sessão → uma conversa).

        Persistente e multiprocesso (lê `connect_outbox` + texto cifrado da mensagem). `ack`
        confirma recebimento: `provider_status` vai a `delivered` (nunca regride). Conteúdo
        expirado/eliminado some sozinho, pela retenção da própria mensagem.
        """
        acc = self.account("webchat", account_id)
        adapter = self.adapters[acc.adapter]
        key = (acc.tenant, acc.channel.value, acc.account_id, adapter.sender_ref(acc.tenant, acc.account_id, session))
        acks = set(ack)

        def op(tx):
            c = tx.find_for_sender(key)
            if c is None:
                return []
            msgs = {m.id: m for m in c.messages}
            sent = sorted((d for d in c.deliveries if d.state == "sent" and d.provider_ref),
                          key=lambda d: (d.sent_at or d.created_at, d.id))
            out = []
            for d in sent:
                if d.provider_ref in acks and d.provider_status in (None, "accepted", "sent"):
                    d.provider_status, d.provider_status_at = "delivered", tx.now
                m = msgs.get(d.message_id)
                if m is None or m.cleared or m.unreadable or not m.text:
                    continue
                out.append({"id": d.provider_ref, "text": str(m.text)[:2000],
                            "at": (d.sent_at or d.created_at).isoformat(),
                            "received": d.provider_status in ("delivered", "read")})
            ids = [x["id"] for x in out]
            if after in ids:
                out = out[ids.index(after) + 1:]
            return out[-self.WEBCHAT_MAILBOX:]
        return self._run(op, readonly=not acks)

    def dispatch(self, tenant: str, conversation_id: str, delivery_id: str,
                 directory: ContactDirectory) -> str | None:
        """Uma passada sobre um item: reivindica, envia FORA da transação do outbox, grava o resultado."""
        claim = self._run(lambda tx: self._claim(tx, tenant, conversation_id, delivery_id, directory))
        if claim is None:
            return None
        settle = lambda *a, **k: self._run(lambda tx: self._settle(tx, tenant, conversation_id, delivery_id,  # noqa: E731
                                                                   *a, **k))
        attempt = claim[1]
        if claim[0] != "send":
            return self._reconcile(tenant, conversation_id, delivery_id, attempt, settle)
        _, _, adapter_name, out, guard, autonomy_permit = claim
        # SECURITY-01 — o envio acontece DENTRO do portão de transporte (contato, consentimento,
        # eliminação, janela) e, para rascunho da base, também dentro da guarda editorial (05-E:
        # artigos, fatos, unidades e agora a PERSONA). O resultado só é gravado DEPOIS de soltar as
        # travas: `settle` trava a conversa noutra sessão e esperaria a si mesmo.
        with self._transport_gate(out, attempt, directory) as gate:
            if gate == "send_guard_busy":
                result = ("retry", gate, None, None)
            elif gate == "connect_channel_paused":
                result = ("defer", gate, None, None)
            elif gate:
                result = ("cancel", gate, None, None)
            elif guard is not None and hasattr(self.knowledge, "send_guard"):
                with self.knowledge.send_guard(*guard) as reason:
                    result = (("retry" if reason == "send_guard_busy" else "cancel"), reason, None, None) \
                        if reason else self._send(adapter_name, out, autonomy_permit=autonomy_permit)
            else:
                result = self._send(adapter_name, out, autonomy_permit=autonomy_permit)
        outcome, code, ref, retry_after = result
        state = settle(attempt, outcome, code, ref, retry_after=retry_after)
        if state != "uncertain":
            return state
        return self._reconcile(tenant, conversation_id, delivery_id, attempt, settle)

    def _send(self, adapter_name, out, *, autonomy_permit=None) -> tuple:
        """Chama o adaptador e devolve (resultado, código, ref, retry_after) — sem gravar nada."""
        if self.channel_controls is not None:
            from sqlalchemy.exc import SQLAlchemyError
            try:
                self.channel_controls.take_send(self.account(out.channel.value, out.account_id), out.sender_ref)
            except QuotaExceeded:
                return ("defer", "connect_send_rate_limited", None, None)
            except SQLAlchemyError:
                return ("defer", "connect_send_controls_unavailable", None, None)
        if out.autonomous and not getattr(autonomy_permit, "privacy", False):
            from sqlalchemy.exc import SQLAlchemyError
            try:
                self.autonomy.take_autonomy(out.tenant, out.channel.value, autonomy_permit.limit,
                                            autonomy_permit.urgent)
            except QuotaExceeded:
                return ("cancel", "autonomy_rate_limited", None, None)
            except SQLAlchemyError:
                return ("defer", "autonomy_quota_unavailable", None, None)
            block = autonomy_permit.time_block(self.clock())
            if block:
                return ("cancel", block, None, None)
        try:
            require_send_lock()
            res = self.adapters[adapter_name].send(out)
        except SendGuardLost:
            return ("retry", "send_guard_lost_before_send", None, None)
        except DeliveryUncertain as exc:
            return ("uncertain", exc.code, None, None)
        except Exception:              # não se sabe se saiu: nunca presumir que não
            return ("uncertain", "send_exception", None, None)
        if res.ok:
            return ("ok", None, res.provider_ref, None)
        return ("retry" if res.retryable else "fail", res.blocked_reason or "send_failed", None, res.retry_after)

    def _gate_check(self, tx, out, attempt, directory) -> str | None:
        """Reconfere, sob trava, TUDO que autoriza a saída deste item nesta tentativa."""
        if self.channel_controls is not None:
            # A admissão de webhook segue a mesma ordem: conta → conversa → pessoa.
            account = self.account(out.channel.value, out.account_id)
            if self.channel_controls.mode(tx.s, account, lock=True) != "active":
                return "connect_channel_paused"
        c = tx.get(out.tenant, out.conversation_id)        # SqlStore: FOR UPDATE na conversa
        if c is None:
            return "conversation_not_found"
        d = next((x for x in c.deliveries if x.id == out.idempotency_key), None)
        if d is None or d.state != "sending" or d.attempts != attempt:
            return "delivery_superseded"                   # cancelada/eliminada/reivindicada por outro
        msg = next((m for m in c.messages if m.id == d.message_id), None)
        if msg is None or msg.cleared or msg.unreadable or not msg.text:
            return "content_unavailable"
        if out.autonomous != (d.autonomy is not None):
            return "delivery_superseded"
        privacy_grant = bool(d.autonomy and d.autonomy.get("privacy"))
        if out.autonomous and privacy_grant:
            block, _ = self._privacy_authorize(tx, c, d, msg, directory)
            if block or msg.text != out.text:
                return block or "delivery_superseded"
        elif out.autonomous:
            from .autonomy import authorize
            block, _ = authorize(self, tx, c, d, msg, lock=True)
            if block or msg.text != out.text:
                return block or "delivery_superseded"
        person = c.identity.person_id if c.identity else None
        if person and hasattr(directory, "lock_policy"):
            directory.lock_policy(c.tenant, person)          # pessoa/vínculo FOR SHARE (após a conversa)
        if (msg.text == IDENTITY_QUESTION and c.identity.status is IdentityStatus.AMBIGUOUS
                and hasattr(directory, "lock_policy")):
            for candidate in c.observed_identity.candidate_ids:   # pergunta neutra: todos os candidatos
                directory.lock_policy(c.tenant, candidate)
        spec = decode_spec(msg.text) if d.template_ref else None
        block = self._message_block(tx, c, directory, msg, template=spec is not None, neutral=privacy_grant)
        if block:
            return block
        if spec:
            try:
                self.templates.prepare(c.tenant, spec.name, spec.language, spec.params)
            except TemplateError as exc:
                return exc.code
        adapter = self.adapters[self.account(c.channel, c.account_id).adapter]
        if getattr(adapter, "needs_address", False) and tx.address_get(_sender_key(c), self.clock()) is None:
            return "recipient_unavailable"
        return None

    def _privacy_authorize(self, tx, c, d, msg, directory):
        if self.privacy is None:
            return "privacy_disabled", None
        return self.privacy.authorize(self, tx, c, d, msg, directory)

    def _transport_gate(self, out, attempt, directory):
        from contextlib import contextmanager

        @contextmanager
        def gate():
            store = self.store
            if getattr(store, "persistence", None) != "database" or store.dialect != "postgresql":
                # Memória/SQLite (testes e demo): reconfere numa transação curta; o processo/arquivo
                # já serializa as escritas da simulação.
                yield self._run(lambda tx: self._gate_check(tx, out, attempt, directory), readonly=True)
                return
            from sqlalchemy import text
            from sqlalchemy.engine import Connection
            from sqlalchemy.exc import DBAPIError
            from sqlalchemy.orm import Session
            from .directory import CoreDirectory
            from .store import SqlStore
            bind = store.session.get_bind()
            if isinstance(bind, Connection):
                # Transação EXTERNA do chamador (ex.: aplicação comercial 07-A, que já trava a conversa):
                # o portão usa a MESMA transação — as travas valem até o commit externo, que acontece
                # depois do transporte. Limites aplicados só durante o portão e restaurados em seguida.
                prev = bind.execute(text("SELECT current_setting('lock_timeout'), "
                                         "current_setting('idle_in_transaction_session_timeout')")).one()
                limit_lock_duration(bind)
                gd = CoreDirectory(store.session) if isinstance(directory, CoreDirectory) else directory
                try:
                    try:
                        reason = self._run(lambda tx: self._gate_check(tx, out, attempt, gd))
                    except DBAPIError as exc:
                        if not _lock_busy(exc):
                            raise
                        reason = "send_guard_busy"
                    with hold(bind):
                        yield reason
                finally:
                    if not bind.invalidated:
                        bind.execute(text("SELECT set_config('lock_timeout', :a, true), "
                                          "set_config('idle_in_transaction_session_timeout', :b, true)"),
                                     {"a": prev[0], "b": prev[1]})
                return
            state = {"yielded": False, "body_error": False}
            with Session(bind=bind) as s:
                own = SqlStore(s, store.cipher, receipt_retention=store.receipt_retention,
                               metadata_retention=store.metadata_retention)
                gd = CoreDirectory(s) if isinstance(directory, CoreDirectory) else directory
                try:
                    with own.transaction(now=self.clock(), readonly=True) as tx:
                        limit_lock_duration(s)
                        reason = self._gate_check(tx, out, attempt, gd)
                        state["yielded"] = True
                        try:
                            if reason is None:
                                with hold(s.connection()):
                                    yield None
                            else:
                                yield reason
                        except BaseException:
                            state["body_error"] = True
                            raise
                except DBAPIError as exc:
                    if not state["yielded"] and (_lock_busy(exc) or exc.connection_invalidated):
                        yield "send_guard_busy"
                    elif not state["yielded"] or state["body_error"]:
                        raise
                    # Se o encerramento caiu depois do transporte, o resultado ainda pode ser gravado.
        return gate()

    def _reconcile(self, tenant, conversation_id, delivery_id, attempt, settle) -> str | None:
        """Resultado incerto: pergunta ao provedor pela chave de idempotência. Sem resposta, não reenvia."""
        def read(tx):
            c, d = self._find(tx, tenant, conversation_id, delivery_id)
            if d is None:
                return None, None
            if d.state == "uncertain" and d.attempts == attempt:
                self._replay_parked(tx, c, d, self.clock())
                if d.state == "uncertain":
                    return self.account(c.channel, c.account_id).adapter, d.state
            return None, d.state
        adapter_name, state = self._run(read)
        if adapter_name is None:
            return state
        adapter = self.adapters[adapter_name]
        try:
            found = adapter.lookup(delivery_id) if hasattr(adapter, "lookup") else None
        except Exception:
            found = None

        def record(tx):
            c, d = self._find(tx, tenant, conversation_id, delivery_id)
            if d is None or d.state != "uncertain" or d.attempts != attempt:
                return d.state if d else None
            now = self.clock()
            self._replay_parked(tx, c, d, now)
            if d.state != "uncertain":
                return d.state
            if found and found[0] == LOOKUP_SENT:
                self._trail(tx, c, "outbox.reconciled", None, "found_sent")
                return self._settle(tx, tenant, conversation_id, delivery_id, attempt, "ok", "reconciled", found[1])
            if found and found[0] == LOOKUP_ABSENT:   # o provedor PROVOU que não chegou: reenvio seguro
                self._trail(tx, c, "outbox.reconciled", None, "proved_absent")
                return self._settle(tx, tenant, conversation_id, delivery_id, attempt, "retry", "proved_absent")
            return self._settle(tx, tenant, conversation_id, delivery_id, attempt, "unknown", None)
        return self._run(record)

    def dispatch_due(self, directory: ContactDirectory, *, limit: int = 20) -> dict[str, int]:
        """Despachante: vencidos, lease expirado (reinício) e incertos a reconciliar."""
        due = self._run(lambda tx: tx.outbox_due(self.clock(), limit), readonly=True)
        out: dict[str, int] = {}
        for tenant, cid, did in due:
            try:
                state = self.dispatch(tenant, cid, did, directory)
            except Exception:              # um item não derruba a passada; o próximo ciclo tenta de novo
                state = "error"
            key = state or "skipped"
            out[key] = out.get(key, 0) + 1
        return out

    def retry_delivery(self, tenant: str, conversation_id: str, delivery_id: str, user_id: str,
                       directory: ContactDirectory) -> str | None:
        """Decisão humana sobre falha ou incerteza: reenviar COM A MESMA chave de idempotência."""
        def op(tx):
            c, d = self._find(tx, tenant, conversation_id, delivery_id)
            if c is None:
                raise ConnectError("conversation_not_found", 404)
            if c.state is not S.HUMAN_ACTIVE or c.assigned_to != user_id:
                raise ConnectError("assign_before_reply")
            if d is None or d.state not in ("failed", "uncertain") or d.autonomy is not None:
                raise ConnectError("delivery_not_retryable")
            self._replay_parked(tx, c, d, self.clock())
            if d.state == "sent":
                return d.state
            adapter = self.adapters[self.account(c.channel, c.account_id).adapter]
            if d.state == "uncertain" and getattr(adapter, "simulated", True) is False:
                raise ConnectError("delivery_requires_provider_confirmation")
            block = self._message_block(tx, c, directory,
                                        next((m for m in c.messages if m.id == d.message_id), None),
                                        template=bool(d.template_ref))
            if block:
                raise ConnectError(block)
            action = "outbox.resend_confirmed" if d.state == "uncertain" else "outbox.retry"
            # Ciclo novo de tentativas: o limite é contado módulo OUTBOX_MAX_ATTEMPTS.
            d.state, d.next_attempt_at, d.last_error, d.reconcile_attempts = "retry_wait", self.clock(), None, 0
            self._trail(tx, c, action, user_id, "human_decision")
        return self._run(op) or self.dispatch(tenant, conversation_id, delivery_id, directory)

    def cancel_delivery(self, tenant: str, conversation_id: str, delivery_id: str, user_id: str) -> None:
        def op(tx):
            c, d = self._find(tx, tenant, conversation_id, delivery_id)
            if c is None:
                raise ConnectError("conversation_not_found", 404)
            # Quem cancela: o responsável pela conversa ativa; fora de atendimento, quem escreveu.
            owner = c.assigned_to if c.state is S.HUMAN_ACTIVE else (d.author if d else None)
            if owner != user_id:
                raise ConnectError("assign_before_reply")
            if d is None or d.state not in OUTBOX_OPEN:
                raise ConnectError("delivery_not_cancellable")
            d.state, d.last_error, d.next_attempt_at = "cancelled", "human_cancel", None
            self._trail(tx, c, "outbox.cancelled", user_id, "human_cancel")
        self._run(op)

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
            counts = {"messages": 0, "drafts": 0, "preferences": 0, "pending_statuses": tx.status_purge(now)}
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
            self._cancel_open(tx, c, "erased", user_id, now)
            tx.prefs_delete(tenant, c.sender_ref)
            tx.address_delete(_sender_key(c))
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


def _delivery(d: Delivery | None) -> dict | None:
    if d is None:
        return None
    return {"id": d.id, "state": d.state, "attempts": d.attempts, "error": d.last_error,
            "next_attempt_at": d.next_attempt_at.isoformat() if d.next_attempt_at else None,
            "sent_at": d.sent_at.isoformat() if d.sent_at else None,
            # CONNECT-03-A — aceito / enviado / entregue / lido / falhou, segundo o provedor.
            "provider_status": d.provider_status, "provider_error": d.provider_error,
            "provider_status_at": d.provider_status_at.isoformat() if d.provider_status_at else None,
            "template": d.template_ref,
            "retryable": d.autonomy is None and d.state in ("failed", "uncertain"),
            "needs_human": (d.state == "failed" or (d.state == "uncertain" and d.next_attempt_at is None)
                            or d.provider_status == "failed")}


# CONNECT-UX-FINAL — pergunta NEUTRA para telefone compartilhado: texto fixo do sistema, sem
# nome, cadastro, exame ou número de pessoas. Alterar exige revisão (é a única saída antes da escolha).
IDENTITY_QUESTION = ("Olá! Para continuarmos o atendimento com segurança, poderia nos informar o nome "
                     "completo e a data de nascimento da pessoa que será atendida?")
PREVIEW_SENSITIVE = frozenset({HandoffReason.URGENCY, HandoffReason.CLINICAL, HandoffReason.UNTRUSTED_INSTRUCTION})
PREVIEW_MAX = 80
_LONG_DIGITS = re.compile(r"\d[\d .\-/]{4,}\d")


def preview_text(text: str) -> str:
    """Uma linha, até PREVIEW_MAX caracteres, sem sequência longa de dígitos (documento, telefone)."""
    line = " ".join(str(text).split())
    line = _LONG_DIGITS.sub("•••", line)
    return line if len(line) <= PREVIEW_MAX else line[:PREVIEW_MAX - 1].rstrip() + "…"


def _author_kind(m: Message, autonomous: bool = False) -> str:
    """Quem escreveu: contato, atendente, Soprana (rascunho aprovado por humano), Soprana automática
    (autonomia simulada, entrega com autorização de autonomia) ou app Business."""
    if m.direction == "in":
        return "contact"
    if autonomous:
        return "soprana_auto"
    if m.author is None:
        return "business_app"
    return "soprana" if m.reply_draft_id else "human"


def _text_of(m: Message, d: Delivery | None, tenant: str, templates) -> str | None:
    text = m.text.value if isinstance(m.text, UntrustedText) else m.text
    if d is not None and d.template_ref and templates is not None:
        spec = decode_spec(text)
        return templates.render(tenant, spec) if spec else None
    return text


def _origin(m: Message, d: Delivery | None) -> str:
    if d is not None and d.autonomy is not None:
        return "soprana"
    return "business_app" if m.direction == "out" and m.author is None else "connect"


def serialize(c: Conversation, *, detail: bool = False, identity_visible: bool = True,
              extras: dict | None = None, person: dict | None = None, kb: KnowledgeBase | None = None,
              templates: TemplateRegistry | None = None, knowledge: dict | None = None) -> dict:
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
           "pending_drafts": len(pending), "stamp": c.version}
    if extras is not None:
        out["unread"] = extras.get("unread", 0)
        out["delivery_attention"] = extras.get("attention", 0)
    if person is not None:
        out["person"] = person
    if detail:
        by_msg = {d.message_id: d for d in c.deliveries}
        # Sugestão só para o operador conferir antes de confirmar — nunca prova.
        out["suggested_person_id"] = (identity.person_id
                                      if identity.status is IdentityStatus.SUGGESTED else None)
        out["messages"] = [{"id": m.id, "direction": m.direction, "content_type": m.content_type,
                            "at": m.at.isoformat(), "author": m.author,
                            "by": _author_kind(m, getattr(by_msg.get(m.id), "autonomy", None) is not None),
                            # Eco do app WhatsApp Business: resposta humana feita fora do Connect.
                            "origin": _origin(m, by_msg.get(m.id)),
                            "text": _text_of(m, by_msg.get(m.id), c.tenant, templates),
                            "untrusted": m.direction == "in",
                            "expired": m.text is None,
                            "content": _content_state(m),
                            "delivery": _delivery(by_msg.get(m.id)) if m.direction == "out" else None}
                           for m in c.messages]
        knowledge = knowledge or {}
        out["drafts"] = [{"id": d.id, "text": d.text, "source": d.source, "status": d.status.value,
                          "intent": (kb.intent_of(d.source) if kb else None)
                          or (knowledge.get(d.source) or {}).get("category"),
                          # CONNECT-05-B — de onde veio a sugestão (base publicada): título, versão, fonte, fatos.
                          "knowledge": knowledge.get(d.source),
                          # CONNECT-05-D — rascunho redigido por LLM (qual provedor), fundamentado na base.
                          "assisted": next((x[4:] for x in (d.facts or ()) if str(x).startswith("llm:")), None),
                          "content": _content_state(d)} for d in c.drafts]
    return out
