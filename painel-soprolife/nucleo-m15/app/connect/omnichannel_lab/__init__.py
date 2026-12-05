"""CONNECT-08-A. Simulador local de processo único, sem transporte externo."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hmac
import json
import re
import secrets
from threading import RLock

from ..adapters import keyed_digest
from ..contracts import (Channel, EventKind, InboundEvent, OutboundMessage, ParsedInbound,
                         SendResult, TransientIdentity, UntrustedText)


class Refused(ValueError):
    """Código estável, sem conteúdo da conversa."""


# Contas e origens reservadas às fixtures; a marca nunca vem do visitante.
SITES = {"https://soprolife.example": "soprolife", "https://eeglife.example": "eeglife"}
PROFILES = {"900000000000001": "soprolife", "900000000000002": "eeglife"}
MID = re.compile(r"[A-Za-z0-9_.:=+-]{1,160}")


@dataclass
class Session:
    tenant: str
    account: str
    csrf: str = field(repr=False)
    expires: datetime
    subject: str = field(repr=False)
    replies: list = field(default_factory=list, repr=False)


class ChannelCodec:
    def __init__(self, identity_key, app_secret, clock):
        if min(len(identity_key), len(app_secret)) < 32 or identity_key == app_secret:
            raise Refused("invalid_keys")
        self.key, self.secret, self.clock = identity_key, app_secret, clock

    def _digest(self, purpose, *parts):
        return keyed_digest(self.key, purpose, json.dumps(parts, separators=(",", ":")))

    def canonical(self, channel, account, tenant, raw, mid, body, at, reply=None):
        if not isinstance(mid, str) or not MID.fullmatch(mid):
            raise Refused("invalid_message_id")
        if not isinstance(body, str) or not body.strip() or len(body) > UntrustedText.MAX:
            raise Refused("invalid_text")
        if not isinstance(raw, str) or not 1 <= len(raw) <= 128:
            raise Refused("invalid_sender")
        sender = self._digest("sender", tenant, channel.value, account, raw)
        scope = (tenant, channel, account, sender)
        event_key = self._digest("event", *scope, mid)
        identity = TransientIdentity(raw, "igsid" if channel == Channel.INSTAGRAM else "session")
        from ..privacy import is_payload   # PRIVACY-02: só `prv|…` atravessa como id de botão
        event = InboundEvent(tenant, channel, account, event_key, sender, "contato do canal",
                             EventKind.MESSAGE, "text", at, UntrustedText(body),
                             reply_id=reply if is_payload(reply) else None)
        return ParsedInbound(event, identity)

    def instagram_items(self, raw_body, signature):
        if len(raw_body) > 65536:
            raise Refused("body_too_large")
        expected = "sha256=" + hmac.digest(self.secret, raw_body, "sha256").hex()
        if not isinstance(signature, str) or not signature.isascii() or not hmac.compare_digest(expected, signature):
            raise Refused("invalid_signature")
        data = json.loads(raw_body)
        if data.get("object") != "instagram":
            raise Refused("invalid_object")
        # A entrada é validada antes de consumir recibos do lote.
        items = []
        for entry in data["entry"]:
            account = entry["id"]
            if account not in PROFILES:
                raise Refused("unknown_account")
            for item in entry.get("messaging", []):
                message = item.get("message", {})
                if message.get("is_echo") or "text" not in message:
                    continue
                if item["recipient"]["id"] != account:
                    raise Refused("wrong_recipient")
                at = datetime.fromtimestamp(item["timestamp"] / 1000, tz=self.clock().tzinfo)
                if at > self.clock() or self.clock() - at >= timedelta(days=1):
                    raise Refused("outside_window")
                quick = message.get("quick_reply") if isinstance(message.get("quick_reply"), dict) else {}
                items.append((Channel.INSTAGRAM, account, PROFILES[account], item["sender"]["id"],
                              message["mid"], message["text"], at, quick.get("payload")))
        return items


class Lab(ChannelCodec):
    def __init__(self, identity_key, app_secret, clock):
        super().__init__(identity_key, app_secret, clock)
        self.sessions, self.windows, self.receipts, self.consent = {}, {}, {}, {}
        self.latest, self.sent = {}, {}
        self.lock = RLock()

    def _limit(self, key, maximum):
        now = self.clock()
        self.windows = {k: v for k, v in self.windows.items() if v[0] > now}
        until, used = self.windows.get(key, (now + timedelta(minutes=1), 0))
        if used >= maximum:
            raise Refused("rate_limited")
        self.windows[key] = (until, used + 1)

    def _event(self, channel, account, tenant, raw, mid, body, at, reply=None):
        parsed = self.canonical(channel, account, tenant, raw, mid, body, at, reply)
        event_key = parsed.event.event_key
        scope = (tenant, channel, account, parsed.event.sender_ref)
        if event_key in self.receipts:
            return None
        if len(self.receipts) >= 4096:
            raise Refused("lab_capacity")
        self._limit(("inbox", tenant, channel, account), 120)
        self._limit(("sender", *scope), 8)
        self.receipts[event_key] = True
        self.latest[scope] = max(at, self.latest.get(scope, at))
        if body.strip().casefold() in {"parar", "sair", "stop", "cancelar"}:
            self.consent[scope] = False
        return parsed

    def instagram(self, raw_body, signature):
        items = self.instagram_items(raw_body, signature)
        with self.lock:
            # A entrega ao chamador é atômica mesmo se o último item exceder a cota.
            before = tuple(d.copy() for d in (self.receipts, self.latest, self.consent, self.windows))
            try:
                return [e for args in items if (e := self._event(*args)) is not None]
            except Exception:
                self.receipts, self.latest, self.consent, self.windows = before
                raise

    def open_chat(self, origin, peer_key, *, consent):
        if origin not in SITES or consent is not True:
            raise Refused("session_denied")
        with self.lock:
            self._limit(("site", origin), 60)
            self._limit(("open", origin, self._digest("peer", peer_key)), 4)
            self.sessions = {k: s for k, s in self.sessions.items() if s.expires > self.clock()}
            if len(self.sessions) >= 256:
                raise Refused("lab_capacity")
            token, csrf, subject = (secrets.token_urlsafe(32) for _ in range(3))
            self.sessions[self._digest("cookie", token)] = Session(
                SITES[origin], origin, csrf, self.clock() + timedelta(minutes=30), subject)
            return token, csrf

    def _session(self, origin, token, csrf):
        s = self.sessions.get(self._digest("cookie", token))
        if not s or s.account != origin or self.clock() >= s.expires or not secrets.compare_digest(s.csrf, csrf):
            raise Refused("invalid_session")
        return s

    def chat(self, origin, token, csrf, mid, text):
        with self.lock:
            s = self._session(origin, token, csrf)
            return self._event(Channel.WEBCHAT, origin, s.tenant, s.subject, mid, text, self.clock())

    def poll(self, origin, token, csrf, after=0):
        """Cursor local da sessão; repetir uma leitura não perde a resposta."""
        with self.lock:
            s = self._session(origin, token, csrf)
            self._limit(("poll", origin, s.subject), 30)
            if type(after) is not int or not 0 <= after <= len(s.replies):
                raise Refused("invalid_cursor")
            page = s.replies[after:after + 20]
            return after + len(page), tuple(page)

    def close_chat(self, origin, token, csrf):
        with self.lock:
            s = self._session(origin, token, csrf)
            sender = self._digest("sender", s.tenant, "webchat", origin, s.subject)
            self.latest.pop((s.tenant, Channel.WEBCHAT, origin, sender), None)
            del self.sessions[self._digest("cookie", token)]

    def send(self, message: OutboundMessage) -> SendResult:
        """Aceite simulado do item já aprovado na caixa. Nenhuma chamada HTTP."""
        scope = (message.tenant, message.channel, message.account_id, message.sender_ref)
        with self.lock:
            if not message.approved_by or not message.idempotency_key or not 0 < len(message.text.strip()) <= 2000:
                return SendResult(False, blocked_reason="approval_required")
            key = (*scope, message.idempotency_key)
            if key in self.sent:
                return self.sent[key]
            now = self.clock()
            if scope not in self.latest or self.consent.get(scope) is False:
                return SendResult(False, blocked_reason="reply_denied")
            if message.channel == Channel.INSTAGRAM:
                if now >= self.latest[scope] + timedelta(hours=24):
                    return SendResult(False, blocked_reason="window_closed")
            else:
                session = next((s for s in self.sessions.values() if s.account == message.account_id
                                and s.tenant == message.tenant and s.expires > now and
                                self._digest("sender", s.tenant, "webchat", s.account, s.subject)
                                == message.sender_ref), None)
                if session is None:
                    return SendResult(False, blocked_reason="session_closed")
            try:
                self._limit(("out", *scope), 8)
            except Refused:
                return SendResult(False, blocked_reason="rate_limited", retryable=True, retry_after=60)
            if len(self.sent) >= 4096:
                return SendResult(False, blocked_reason="lab_capacity")
            result = SendResult(True, provider_ref="sim-" + self._digest("out", *key))
            if message.channel == Channel.WEBCHAT:
                session.replies.append(message.text)
            self.sent[key] = result
            return result
