"""PILOT-FINAL-01 — adaptadores reais de Instagram Messaging e do chat do site.

Mesmo contrato do `CloudApiAdapter` (WhatsApp): `verify` autentica os BYTES
originais, `parse` traduz o formato oficial para `ParsedInbound`, `send` só
entrega mensagem aprovada por humano. Idempotência pelo id externo (`mid` do
Instagram, id do evento do widget) e isolamento por marca: cada conta é ligada
a um único tenant e o payload precisa casar com ela.

Ativação por canal, fail-closed, igual à do WhatsApp (`activation.py`):

    simulated     transporte sem rede; só identificadores FICTÍCIOS
    homologation  conta/perfil de TESTE; só testadores autorizados (≤ 5)
    production    exige etapa de código revisada (nunca por variável)

`CHANNEL_AUTHORIZED_UP_TO` diz até onde ESTE build vai. Configurar conta real
por variável de ambiente não liga nada enquanto a constante não mudar.

Instagram (Messenger Platform for Instagram, payload oficial):

    {"object": "instagram", "entry": [{"id": "<IG_ID>", "time": ms,
      "messaging": [{"sender": {"id": IGSID}, "recipient": {"id": IG_ID},
                     "timestamp": ms, "message": {"mid": "...", "text": "..."}}]}]}

`is_echo` = enviado pela empresa (app Instagram/Inbox) → ECHO; `read` → STATUS
lido; reações, `postback` sem payload `prv|…`, apagadas e não suportadas viram
ocorrência sem texto. Envio: `POST /{ver}/{IG_ID}/messages`
`{"recipient": {"id": IGSID}, "message": {"text": ...}}`.

Chat do site: o widget pede uma sessão (`issue_session`), recebe um token
HMAC com validade curta e envia `connect.webchat.v1` com o token em
`X-Connect-Session`. Sem token válido, sem `Origin` autorizado ou com sessão
diferente da do corpo: recusa antes do parse. A resposta aprovada fica numa
caixa de saída por sessão que o widget consulta (sem push, sem rede).
"""
from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets

from .adapters import AdapterError, keyed_digest
from .cloud_api import (CONNECT_TIMEOUT_S, GRAPH_VERSION, HALT_CODES, HALT_FOR, TOTAL_TIMEOUT_S, GraphResponse,
                        SimulatedGraph, TransportNotSent, TransportUncertain, classify_error)
from .contracts import (Channel, ChannelAccount, DeliveryUncertain, EventKind, InboundEvent, OutboundMessage,
                        ParsedInbound, SendResult, StatusUpdate, TransientIdentity, UntrustedText)

CHANNEL_STAGES = ("simulated", "homologation", "production")
# Até onde ESTE build vai, por canal. Avançar exige mudar a constante numa etapa revisada.
CHANNEL_AUTHORIZED_UP_TO = {"instagram": "simulated", "webchat": "simulated"}
MAX_TESTERS = 5
MAX_EVENTS = 100
IG_ID = re.compile(r"^[0-9]{5,40}$")
SIM_IGSID = re.compile(r"^9000000[0-9]{6}$")          # faixa fictícia usada nas fixtures
IG_MID = re.compile(r"^[A-Za-z0-9_\-:.=+/]{8,300}$")
WEB_SESSION = re.compile(r"^ws-[0-9a-f]{24}$")
WEB_EVENT = re.compile(r"^[A-Za-z0-9_\-]{8,64}$")
TENANT = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_EPOCH_MIN = datetime(2020, 1, 1, tzinfo=timezone.utc)
SESSION_TTL = timedelta(hours=12)


class ChannelStageRefused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def assert_channel_stage(channel: str, stage: str, *, env: str) -> str:
    if channel not in CHANNEL_AUTHORIZED_UP_TO or stage not in CHANNEL_STAGES:
        raise ChannelStageRefused("channel_stage_unknown")
    if stage != "simulated" and env == "prod":
        raise ChannelStageRefused("channel_refused_in_prod")
    if CHANNEL_STAGES.index(stage) > CHANNEL_STAGES.index(CHANNEL_AUTHORIZED_UP_TO[channel]):
        raise ChannelStageRefused("channel_stage_not_authorized")
    return stage


def channel_plan() -> list[dict]:
    return [{"channel": ch, "authorized_up_to": up, "stages": [
        {"stage": st, "authorized": CHANNEL_STAGES.index(st) <= CHANNEL_STAGES.index(up)} for st in CHANNEL_STAGES]}
        for ch, up in CHANNEL_AUTHORIZED_UP_TO.items()]


def _surrogates(text: str) -> bool:
    return any(0xD800 <= ord(ch) <= 0xDFFF for ch in text)


def _items(value, limit: int) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise AdapterError("invalid_structure")
    if len(value) > limit:
        raise AdapterError("too_many_events", 413)
    return value


# ------------------------------------------------------------------ Instagram
@dataclass(frozen=True)
class IgAccount:
    tenant: str
    ig_id: str              # IG professional account id (recipient.id nos webhooks)
    stage: str = "simulated"


class InstagramAdapter:
    name = "instagram_graph"
    channels = frozenset({Channel.INSTAGRAM})
    can_send = True
    needs_address = True

    def __init__(self, *, app_secret: bytes, verify_token: str, identity_key: bytes, accounts: list[IgAccount],
                 transport, access_token: str, env: str = "dev", clock=None,
                 testers: frozenset[str] = frozenset(), graph_version: str = GRAPH_VERSION):
        from .graph_http import HttpGraphTransport
        if len(app_secret) < 16 or len(identity_key) < 32 or len(verify_token) < 16:
            raise AdapterError("instagram_keys_too_short", 503)
        stages = {a.stage for a in accounts}
        if len(stages) != 1:
            raise AdapterError("instagram_stages_mixed", 503)
        self.stage = stages.pop()
        try:
            assert_channel_stage("instagram", self.stage, env=env)
        except ChannelStageRefused as exc:
            raise AdapterError(exc.code, 503) from None
        simulated = isinstance(transport, SimulatedGraph)
        if not ((self.stage == "simulated" and simulated)
                or (self.stage != "simulated" and isinstance(transport, HttpGraphTransport))):
            raise AdapterError("instagram_transport_not_authorized", 503)
        if any(not IG_ID.fullmatch(a.ig_id) or not TENANT.fullmatch(a.tenant) for a in accounts):
            raise AdapterError("instagram_account_invalid", 503)
        if self.stage == "homologation" and (not 1 <= len(testers) <= MAX_TESTERS
                                             or any(not IG_ID.fullmatch(t) for t in testers)):
            raise AdapterError("instagram_testers_invalid", 503)
        self._secret, self._verify_token, self._identity_key = app_secret, verify_token, identity_key
        self._testers = frozenset(testers)
        self.accounts = {a.ig_id: a for a in accounts}
        self.transport, self._token, self.graph_version, self.env = transport, access_token, graph_version, env
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._halted_until: datetime | None = None
        self.last_ok_at: datetime | None = None

    def __repr__(self) -> str:
        return f"InstagramAdapter(accounts={len(self.accounts)}, stage={self.stage})"

    @property
    def simulated(self) -> bool:
        return self.stage == "simulated"

    def sign(self, body: bytes) -> str:
        if not self.simulated:
            raise AdapterError("simulation_only", 404)
        return "sha256=" + hmac.new(self._secret, body, hashlib.sha256).hexdigest()

    def verify(self, body: bytes, headers: dict[str, str]) -> None:
        supplied = {k.lower(): v for k, v in headers.items()}.get("x-hub-signature-256", "")
        if not re.fullmatch(r"sha256=[0-9a-fA-F]{64}", supplied):
            raise AdapterError("signature_invalid", 403)
        expected = hmac.new(self._secret, body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied[7:].lower(), expected):
            raise AdapterError("signature_invalid", 403)

    def verify_subscription(self, mode, token, challenge) -> str:
        if (mode != "subscribe" or not token or not challenge
                or not hmac.compare_digest(str(token).encode(), self._verify_token.encode())
                or not re.fullmatch(r"[0-9A-Za-z_\-]{1,128}", str(challenge))):
            raise AdapterError("subscription_verification_failed", 403)
        return challenge

    def _at(self, ms) -> datetime | None:
        if isinstance(ms, bool) or not isinstance(ms, int) or not 0 < ms < 10 ** 14:
            return None
        at = datetime.fromtimestamp(ms / 1000, timezone.utc)
        return at if _EPOCH_MIN <= at <= self._clock() + timedelta(seconds=5) else None

    def _contact(self, account: ChannelAccount, igsid):
        if not isinstance(igsid, str) or not IG_ID.fullmatch(igsid):
            return None
        if self.simulated and not SIM_IGSID.fullmatch(igsid):
            raise AdapterError("simulation_requires_fictitious_identifier", 422)
        if self.stage == "homologation" and igsid not in self._testers:
            return None          # fora da lista de testadores: descartado sem guardar nada
        ref = keyed_digest(self._identity_key, "connect-sender-v1",
                           f"{account.tenant}:{account.channel.value}:{account.account_id}:igsid:{igsid}")
        return ref, "IG •••• " + igsid[-4:], TransientIdentity(igsid, "igsid")

    def _key(self, account: ChannelAccount, ext: str) -> str:
        return keyed_digest(self._identity_key, "connect-event-v1",
                            f"{account.tenant}:{account.channel.value}:{account.account_id}:{ext}")

    def parse(self, payload: dict, account: ChannelAccount) -> list[ParsedInbound]:
        if not isinstance(payload, dict) or payload.get("object") != "instagram":
            raise AdapterError("invalid_object")
        acc = self.accounts.get(account.account_id)
        if acc is None or acc.tenant != account.tenant:
            raise AdapterError("account_not_allowed", 403)
        out: list[ParsedInbound] = []
        for entry in _items(payload.get("entry"), 20):
            if not isinstance(entry, dict):
                raise AdapterError("invalid_structure")
            if entry.get("id") != acc.ig_id:
                raise AdapterError("account_not_allowed", 403)
            for ev in _items(entry.get("messaging"), MAX_EVENTS):
                if isinstance(ev, dict):
                    item = self._event(ev, account, acc)
                    if item is not None:
                        out.append(item)
            # `changes` (comentários, menções) não movem a caixa de entrada.
            if len(out) > MAX_EVENTS:
                raise AdapterError("too_many_events", 413)
        return out

    def _event(self, ev: dict, account: ChannelAccount, acc: IgAccount) -> ParsedInbound | None:
        sender = (ev.get("sender") or {}).get("id") if isinstance(ev.get("sender"), dict) else None
        recipient = (ev.get("recipient") or {}).get("id") if isinstance(ev.get("recipient"), dict) else None
        at = self._at(ev.get("timestamp"))
        if at is None:
            return None
        msg = ev.get("message") if isinstance(ev.get("message"), dict) else None
        if isinstance(ev.get("read"), dict):
            mid = ev["read"].get("mid")
            if sender == acc.ig_id or not isinstance(mid, str) or not IG_MID.fullmatch(mid):
                return None
            who = self._contact(account, sender)
            ref, hint = (who[0], who[1]) if who else ("", "")
            return ParsedInbound(InboundEvent(
                tenant=account.tenant, channel=account.channel, account_id=account.account_id,
                event_key=self._key(account, f"{mid}:read"), sender_ref=ref, sender_hint=hint,
                kind=EventKind.STATUS, content_type="status", occurred_at=at, provider_ref=mid,
                status=StatusUpdate(mid, "read", at)))
        if msg is None and not isinstance(ev.get("postback"), dict) and not isinstance(ev.get("reaction"), dict):
            return None          # optins, referral, handover e campos novos: ignorados
        echo = bool(msg and msg.get("is_echo") is True)
        if echo:
            if sender != acc.ig_id:
                return None
            contact = recipient
        else:
            if recipient != acc.ig_id or sender == acc.ig_id:
                return None
            contact = sender
        who = self._contact(account, contact)
        if who is None:
            return None
        ref, hint, address = who
        text, ctype, reply_id = None, "text", None
        from .privacy import is_payload
        if msg is not None:
            mid = msg.get("mid")
            if msg.get("is_deleted") is True:
                return None      # apagada pelo contato: nada a guardar
            if msg.get("is_unsupported") is True:
                ctype = "unsupported"
            elif isinstance(msg.get("text"), str):
                text = msg["text"]
                qr = msg.get("quick_reply")
                rid = qr.get("payload") if isinstance(qr, dict) else None
                reply_id = rid if is_payload(rid) else None
            elif isinstance(msg.get("attachments"), list) and msg["attachments"]:
                first = msg["attachments"][0] if isinstance(msg["attachments"][0], dict) else {}
                kind = first.get("type")
                ctype = kind if kind in ("image", "audio", "video", "file") else "unsupported"
                if ctype == "file":
                    ctype = "document"
            else:
                ctype = "unsupported"
        elif isinstance(ev.get("postback"), dict):
            pb = ev["postback"]
            mid = pb.get("mid")
            text = pb.get("title") if isinstance(pb.get("title"), str) else None
            reply_id = pb.get("payload") if is_payload(pb.get("payload")) else None
        else:
            mid = (ev["reaction"].get("mid") or "") + ":reaction:" + str(ev.get("timestamp"))
            ctype = "unsupported"
        if not isinstance(mid, str) or not IG_MID.fullmatch(mid.split(":reaction:")[0] or "x"):
            return None
        if isinstance(text, str) and _surrogates(text):
            raise AdapterError("invalid_text_encoding", 422)
        body = UntrustedText(text) if isinstance(text, str) and text.strip() else None
        if echo:
            return ParsedInbound(InboundEvent(
                tenant=account.tenant, channel=account.channel, account_id=account.account_id,
                event_key=self._key(account, "echo:" + mid), sender_ref=ref, sender_hint=hint,
                kind=EventKind.ECHO, content_type=ctype, occurred_at=at, text=body, provider_ref=mid,
                echo_action="message"))
        return ParsedInbound(InboundEvent(
            tenant=account.tenant, channel=account.channel, account_id=account.account_id,
            event_key=self._key(account, mid), sender_ref=ref, sender_hint=hint, kind=EventKind.MESSAGE,
            content_type=ctype, occurred_at=at, text=body, provider_ref=mid, reply_id=reply_id),
            address, address=address)

    def build_payload(self, message: OutboundMessage) -> dict:
        payload = {"recipient": {"id": message.recipient.raw}, "messaging_type": "RESPONSE",
                   "message": {"text": message.text[:1000]}}
        return payload

    def send(self, message: OutboundMessage) -> SendResult:
        if bool(message.approved_by) == message.autonomous or (
                message.autonomous and (not self.simulated or type(self.transport) is not SimulatedGraph)):
            return SendResult(False, blocked_reason="human_approval_required")
        if message.autonomous:
            from .send_guard import require_send_lock
            require_send_lock(required=True)
        acc = self.accounts.get(message.account_id)
        if acc is None or acc.tenant != message.tenant or message.channel != Channel.INSTAGRAM:
            return SendResult(False, blocked_reason="account_not_registered")
        try:
            assert_channel_stage("instagram", acc.stage, env=self.env)
        except ChannelStageRefused as exc:
            return SendResult(False, blocked_reason=exc.code)
        if message.template is not None:
            return SendResult(False, blocked_reason="instagram_templates_unsupported")
        r = message.recipient
        if r is None or r.kind != "igsid" or not IG_ID.fullmatch(r.raw):
            return SendResult(False, blocked_reason="recipient_unavailable")
        if self.simulated and not SIM_IGSID.fullmatch(r.raw):
            return SendResult(False, blocked_reason="recipient_not_fictitious")
        if self.stage == "homologation" and r.raw not in self._testers:
            return SendResult(False, blocked_reason="recipient_not_authorized")
        now = self._clock()
        if self._halted_until and now < self._halted_until:
            return SendResult(False, blocked_reason="graph_halted", retryable=True,
                              retry_after=(self._halted_until - now).total_seconds())
        try:
            resp = self.transport.post_json(f"/{self.graph_version}/{acc.ig_id}/messages",
                                            self.build_payload(message), token=self._token,
                                            timeout=(CONNECT_TIMEOUT_S, TOTAL_TIMEOUT_S))
        except TransportNotSent:
            return SendResult(False, blocked_reason="graph_unreachable", retryable=True)
        except TransportUncertain:
            raise DeliveryUncertain("graph_timeout") from None
        result = self._result(resp)
        if result.blocked_reason in HALT_CODES:
            self._halted_until = self._clock() + HALT_FOR
        if result.ok:
            self.last_ok_at = now
        return result

    @staticmethod
    def _result(resp: GraphResponse) -> SendResult:
        body = resp.body if isinstance(resp.body, dict) else None
        if resp.status == 200 and body is not None:
            mid = body.get("message_id")
            if isinstance(mid, str) and IG_MID.fullmatch(mid):
                return SendResult(True, provider_ref=mid)
            raise DeliveryUncertain("graph_response_invalid")
        err = body.get("error") if body else None
        if not isinstance(err, dict):
            if resp.status >= 500:
                raise DeliveryUncertain("graph_gateway_error")
            code, retry = classify_error(None, http_status=resp.status)
            return SendResult(False, blocked_reason=code, retryable=retry)
        raw = err.get("code")
        code, retry = classify_error(raw if isinstance(raw, int) and not isinstance(raw, bool) else None,
                                     http_status=resp.status, transient=err.get("is_transient") is True)
        return SendResult(False, blocked_reason=code, retryable=retry)

    def lookup(self, idempotency_key: str):
        return None              # a Graph não consulta pela nossa chave: "não sei"


class SimulatedInstagramGraph(SimulatedGraph):
    """`SimulatedGraph` que responde no formato do Instagram (`message_id`)."""

    def post_json(self, path, payload, *, token, timeout):
        m = re.fullmatch(r"/v[0-9]{2}\.0/([0-9]{5,40})/messages", path)
        with self._lock:
            from .send_guard import require_send_lock
            require_send_lock()
            self.requests += 1
            fault = self.faults.pop(0) if self.faults else None
            if fault == "connection_refused":
                raise TransportNotSent("connection_refused")
            if fault in ("timeout_before", "timeout_after"):
                raise TransportUncertain("timeout")
            if not hmac.compare_digest(token.encode(), self._token.encode()):
                return self._error(401, 190, "Invalid OAuth access token", False, {})
            rid = (payload.get("recipient") or {}).get("id") if isinstance(payload.get("recipient"), dict) else None
            if m is None or not rid or not isinstance(payload.get("message"), dict):
                return self._error(400, 100, "Invalid parameter", False, {})
            if fault == "rate_limit":
                return self._error(429, 4, "Application request limit reached", True, {"Retry-After": "30"})
            self._seq += 1
            return GraphResponse(200, {"recipient_id": rid, "message_id": f"aWdfZAG1sim{self._seq:010d}"}, {})


def ig_inbound(ig_id: str, igsid: str, mid: str, ms: int, *, text: str | None = "Olá", echo: bool = False,
               attachment: str | None = None, quick_reply: str | None = None) -> dict:
    """Fixture no formato oficial (sintética)."""
    msg: dict = {"mid": mid}
    if text is not None:
        msg["text"] = text
    if attachment:
        msg["attachments"] = [{"type": attachment, "payload": {"url": "https://example.invalid/x"}}]
    if quick_reply:
        msg["quick_reply"] = {"payload": quick_reply}
    if echo:
        msg["is_echo"] = True
    sender, recipient = (ig_id, igsid) if echo else (igsid, ig_id)
    return {"object": "instagram", "entry": [{"id": ig_id, "time": ms, "messaging": [
        {"sender": {"id": sender}, "recipient": {"id": recipient}, "timestamp": ms, "message": msg}]}]}


def ig_read(ig_id: str, igsid: str, mid: str, ms: int) -> dict:
    return {"object": "instagram", "entry": [{"id": ig_id, "time": ms, "messaging": [
        {"sender": {"id": igsid}, "recipient": {"id": ig_id}, "timestamp": ms, "read": {"mid": mid}}]}]}


# ------------------------------------------------------------------ chat do site
@dataclass(frozen=True)
class WebchatSite:
    tenant: str
    origins: tuple[str, ...]          # https://soprolife.com.br etc. (simulado: http://127.0.0.1:*)
    stage: str = "simulated"

    @property
    def account_id(self) -> str:
        return "web-" + self.tenant


class WebchatAdapter:
    name = "webchat"
    channels = frozenset({Channel.WEBCHAT})
    can_send = True
    needs_address = True
    MAILBOX = 50

    def __init__(self, *, session_key: bytes, identity_key: bytes, sites: list[WebchatSite], env: str = "dev",
                 clock=None, testers: frozenset[str] = frozenset()):
        if len(session_key) < 32 or len(identity_key) < 32:
            raise AdapterError("webchat_keys_too_short", 503)
        stages = {s.stage for s in sites}
        if len(stages) != 1:
            raise AdapterError("webchat_stages_mixed", 503)
        self.stage = stages.pop()
        try:
            assert_channel_stage("webchat", self.stage, env=env)
        except ChannelStageRefused as exc:
            raise AdapterError(exc.code, 503) from None
        for s in sites:
            if not TENANT.fullmatch(s.tenant) or not s.origins or any(
                    not re.fullmatch(r"https://[a-z0-9.-]{3,253}(:[0-9]{2,5})?", o)
                    and not (self.stage == "simulated" and re.fullmatch(r"https?://(127\.0\.0\.1|localhost|[0-9.]+)(:[0-9]{2,5})?", o))
                    for o in s.origins):
                raise AdapterError("webchat_site_invalid", 503)
        if self.stage == "homologation" and (not 1 <= len(testers) <= MAX_TESTERS):
            raise AdapterError("webchat_testers_invalid", 503)
        self._key, self._identity_key, self.env = session_key, identity_key, env
        self._testers = frozenset(testers)      # códigos de convite dos testadores
        self.sites = {s.account_id: s for s in sites}
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._mailbox: OrderedDict[str, deque] = OrderedDict()
        self._delivered: dict[str, str] = {}
        self._n = 0
        self.last_ok_at: datetime | None = None

    def __repr__(self) -> str:
        return f"WebchatAdapter(sites={len(self.sites)}, stage={self.stage})"

    @property
    def simulated(self) -> bool:
        return self.stage == "simulated"

    # -- sessão ---------------------------------------------------------
    def _mac(self, account_id: str, session: str, exp: int) -> str:
        return hmac.new(self._key, f"webchat-v1\0{account_id}\0{session}\0{exp}".encode(), hashlib.sha256).hexdigest()

    def origin_allowed(self, account_id: str, origin: str | None) -> bool:
        site = self.sites.get(account_id)
        if site is None or not origin:
            return False
        if self.simulated:
            return origin in site.origins or bool(re.fullmatch(r"https?://(127\.0\.0\.1|localhost)(:[0-9]{2,5})?", origin))
        return origin in site.origins

    def issue_session(self, account_id: str, origin: str | None, invite: str | None = None) -> dict:
        if not self.origin_allowed(account_id, origin):
            raise AdapterError("webchat_origin_not_allowed", 403)
        if self.stage == "homologation" and (not invite or invite not in self._testers):
            raise AdapterError("webchat_invite_required", 403)
        session = "ws-" + secrets.token_hex(12)
        exp = int((self._clock() + SESSION_TTL).timestamp())
        return {"session": session, "token": f"{session}.{exp}.{self._mac(account_id, session, exp)}",
                "expires_at": exp}

    def session_of(self, account_id: str, token: str | None) -> str:
        parts = (token or "").split(".")
        if len(parts) != 3 or not WEB_SESSION.fullmatch(parts[0]) or not re.fullmatch(r"[0-9]{9,11}", parts[1]):
            raise AdapterError("webchat_session_invalid", 403)
        session, exp = parts[0], int(parts[1])
        if not hmac.compare_digest(parts[2], self._mac(account_id, session, exp)):
            raise AdapterError("webchat_session_invalid", 403)
        if exp < self._clock().timestamp():
            raise AdapterError("webchat_session_expired", 403)
        return session

    def verify(self, body: bytes, headers: dict[str, str]) -> None:
        h = {k.lower(): v for k, v in headers.items()}
        try:
            payload = json.loads(body)
        except (ValueError, RecursionError, UnicodeDecodeError):
            raise AdapterError("connect_invalid_json") from None
        account_id = payload.get("account_id") if isinstance(payload, dict) else None
        if not isinstance(account_id, str) or account_id not in self.sites:
            raise AdapterError("account_not_allowed", 403)
        if not self.origin_allowed(account_id, h.get("origin")):
            raise AdapterError("webchat_origin_not_allowed", 403)
        if self.session_of(account_id, h.get("x-connect-session")) != payload.get("session"):
            raise AdapterError("webchat_session_mismatch", 403)

    def parse(self, payload: dict, account: ChannelAccount) -> list[ParsedInbound]:
        if not isinstance(payload, dict) or payload.get("object") != "connect.webchat.v1":
            raise AdapterError("invalid_object")
        site = self.sites.get(account.account_id)
        if site is None or site.tenant != account.tenant or payload.get("account_id") != account.account_id:
            raise AdapterError("account_not_allowed", 403)
        session = payload.get("session")
        if not isinstance(session, str) or not WEB_SESSION.fullmatch(session):
            raise AdapterError("invalid_structure")
        ref = keyed_digest(self._identity_key, "connect-sender-v1",
                           f"{account.tenant}:{account.channel.value}:{account.account_id}:{session}")
        address = TransientIdentity(session, "session")
        out = []
        now = self._clock()
        for item in _items(payload.get("events"), 20):
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            ext, text, stamp = item.get("id"), item.get("text"), item.get("timestamp")
            if not isinstance(ext, str) or not WEB_EVENT.fullmatch(ext) or not isinstance(text, str):
                continue
            if isinstance(stamp, bool) or not isinstance(stamp, int):
                continue
            try:
                at = datetime.fromtimestamp(stamp, timezone.utc)
            except (OverflowError, OSError, ValueError):
                continue
            if not now - timedelta(minutes=10) <= at <= now:
                at = now                 # relógio do navegador não é confiável
            if _surrogates(text):
                raise AdapterError("invalid_text_encoding", 422)
            from .privacy import is_payload
            rid = item.get("reply_id")
            out.append(ParsedInbound(InboundEvent(
                tenant=account.tenant, channel=account.channel, account_id=account.account_id,
                event_key=keyed_digest(self._identity_key, "connect-event-v1",
                                       f"{account.tenant}:webchat:{account.account_id}:{session}:{ext}"),
                sender_ref=ref, sender_hint="Web •••• " + session[-4:], kind=EventKind.MESSAGE,
                content_type="text", occurred_at=at, text=UntrustedText(text) if text.strip() else None,
                reply_id=rid if is_payload(rid) else None), address, address=address))
        return out

    # -- saída: caixa por sessão consultada pelo widget ------------------
    def send(self, message: OutboundMessage) -> SendResult:
        if bool(message.approved_by) == message.autonomous or (message.autonomous and not self.simulated):
            return SendResult(False, blocked_reason="human_approval_required")
        if message.autonomous:
            from .send_guard import require_send_lock
            require_send_lock(required=True)
        site = self.sites.get(message.account_id)
        if site is None or site.tenant != message.tenant or message.channel != Channel.WEBCHAT:
            return SendResult(False, blocked_reason="account_not_registered")
        try:
            assert_channel_stage("webchat", site.stage, env=self.env)
        except ChannelStageRefused as exc:
            return SendResult(False, blocked_reason=exc.code)
        r = message.recipient
        if r is None or r.kind != "session" or not WEB_SESSION.fullmatch(r.raw):
            return SendResult(False, blocked_reason="recipient_unavailable")
        if message.template is not None:
            return SendResult(False, blocked_reason="webchat_templates_unsupported")
        key = message.idempotency_key
        if key and key in self._delivered:
            return SendResult(True, provider_ref=self._delivered[key])
        self._n += 1
        ref = f"web-out-{self._n:06d}"
        box = self._mailbox.setdefault(message.account_id + "/" + r.raw, deque(maxlen=self.MAILBOX))
        box.append({"id": ref, "text": message.text[:2000], "at": self._clock().isoformat()})
        while len(self._mailbox) > 5000:
            self._mailbox.popitem(last=False)
        if key:
            self._delivered[key] = ref
        self.last_ok_at = self._clock()
        return SendResult(True, provider_ref=ref)

    def pull(self, account_id: str, token: str | None, origin: str | None, after: str | None = None) -> list[dict]:
        if not self.origin_allowed(account_id, origin):
            raise AdapterError("webchat_origin_not_allowed", 403)
        session = self.session_of(account_id, token)
        box = list(self._mailbox.get(account_id + "/" + session, ()))
        if after:
            ids = [m["id"] for m in box]
            box = box[ids.index(after) + 1:] if after in ids else box
        return box

    def lookup(self, idempotency_key: str):
        from .contracts import LOOKUP_SENT
        ref = self._delivered.get(idempotency_key)
        return (LOOKUP_SENT, ref) if ref else None
