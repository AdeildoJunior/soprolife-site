"""Adaptadores de canal do SoproLife Connect.

Contrato (`ChannelAdapter`):

- `verify(body, headers)` autentica os BYTES ORIGINAIS antes de qualquer parse;
- `parse(payload, account)` traduz o formato do provedor para `ParsedInbound`,
  tolerando campos novos e descartando o que não é suportado;
- `send(message)` entrega uma `OutboundMessage` já aprovada por um humano.

Nesta etapa existem dois:

- `SimulatedAdapter` — formato próprio `connect.sim.v1`, assinado por HMAC,
  sem rede. Só aceita identificadores FICTÍCIOS (faixa não discável
  55 21 0000-xxxx e IGSIDs `sim-ig-*`): é a trava que impede uma conversa
  real de entrar na simulação por engano.
- `MetaPendingAdapter` — lugar reservado para WhatsApp Cloud API e Instagram
  Messaging. Recusa verificar, interpretar e enviar até que a ativação da Meta
  seja concluída e revisada (ver `docs/SOPROLIFE_CONNECT.md`). O receptor
  WhatsApp já em produção (`routers/whatsapp.py`) NÃO passa por aqui e segue
  intocado.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import re
from typing import Protocol

from .contracts import (Channel, ChannelAccount, EventKind, InboundEvent, OutboundMessage,
                        ParsedInbound, SendResult, TransientIdentity, UntrustedText)


class AdapterError(Exception):
    """Erro de contrato do canal. `code` é vocabulário fechado, sem conteúdo."""

    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code = code
        self.status = status


class ChannelAdapter(Protocol):
    name: str
    channels: frozenset[Channel]
    can_send: bool

    def verify(self, body: bytes, headers: dict[str, str]) -> None: ...
    def parse(self, payload: dict, account: ChannelAccount) -> list[ParsedInbound]: ...
    def send(self, message: OutboundMessage) -> SendResult: ...


def keyed_digest(key: bytes, purpose: str, value: str) -> str:
    return hmac.new(key, (purpose + "\0" + value).encode(), hashlib.sha256).hexdigest()


SIM_PHONE = re.compile(r"^\+?55210000[0-9]{4}$")
SIM_IGSID = re.compile(r"^sim-ig-[0-9]{4}$")
SIM_SESSION = re.compile(r"^sim-web-[0-9]{4}$")
SIM_TYPES = frozenset({"text", "image", "audio", "document"})
MAX_EVENTS = 50


class SimulatedAdapter:
    """Canal sem rede para desenvolvimento e demonstração."""

    name = "simulated"
    channels = frozenset(Channel)
    can_send = True

    def __init__(self, secret: bytes, identity_key: bytes, clock=None):
        if len(secret) < 16 or len(identity_key) < 32:
            raise AdapterError("simulation_keys_too_short", 503)
        self._secret = secret
        self._identity_key = identity_key
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.sent_count = 0

    # -- autenticação dos bytes originais -------------------------------
    def sign(self, body: bytes) -> str:
        return "sha256=" + hmac.new(self._secret, body, hashlib.sha256).hexdigest()

    def verify(self, body: bytes, headers: dict[str, str]) -> None:
        supplied = {k.lower(): v for k, v in headers.items()}.get("x-connect-signature", "")
        if not re.fullmatch(r"sha256=[0-9a-f]{64}", supplied):
            raise AdapterError("signature_invalid", 403)
        if not hmac.compare_digest(supplied, self.sign(body)):
            raise AdapterError("signature_invalid", 403)

    # -- tradução para o contrato canônico -------------------------------
    def _sender(self, account: ChannelAccount, raw: str) -> tuple[str, str, TransientIdentity]:
        if account.channel is Channel.WHATSAPP:
            if not SIM_PHONE.fullmatch(raw):
                raise AdapterError("simulation_requires_fictitious_identifier", 422)
            digits = raw.lstrip("+")
            ident = TransientIdentity(digits, "phone")
            hint = "•••• " + digits[-4:]
        elif account.channel is Channel.INSTAGRAM:
            if not SIM_IGSID.fullmatch(raw):
                raise AdapterError("simulation_requires_fictitious_identifier", 422)
            ident, hint = TransientIdentity(raw, "igsid"), "IG •••• " + raw[-4:]
        else:
            if not SIM_SESSION.fullmatch(raw):
                raise AdapterError("simulation_requires_fictitious_identifier", 422)
            ident, hint = TransientIdentity(raw, "session"), "Web •••• " + raw[-4:]
        ref = keyed_digest(self._identity_key, "connect-sender-v1",
                           f"{account.tenant}:{account.channel.value}:{account.account_id}:{ident.raw}")
        return ref, hint, ident

    def parse(self, payload: dict, account: ChannelAccount) -> list[ParsedInbound]:
        if not isinstance(payload, dict) or payload.get("object") != "connect.sim.v1":
            raise AdapterError("invalid_object")
        if payload.get("account_id") != account.account_id:
            raise AdapterError("account_not_allowed", 403)
        items = payload.get("events")
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_EVENTS:
            raise AdapterError("invalid_structure")
        now = self._clock()
        out: list[ParsedInbound] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            ext_id, raw, kind = item.get("id"), item.get("from"), item.get("type")
            stamp = item.get("timestamp")
            if not isinstance(ext_id, str) or not 1 <= len(ext_id) <= 128:
                continue
            if not isinstance(raw, str) or not isinstance(kind, str) or kind not in SIM_TYPES:
                continue  # grupos, sistema, status e tipos novos: ignorados
            if isinstance(stamp, bool) or not isinstance(stamp, int):
                continue
            try:
                at = datetime.fromtimestamp(stamp, timezone.utc)
            except (OverflowError, OSError, ValueError):
                continue
            if at > now:
                continue
            ref, hint, ident = self._sender(account, raw)
            text = item.get("text") if kind == "text" else None
            if isinstance(text, str) and any(0xD800 <= ord(char) <= 0xDFFF for char in text):
                raise AdapterError("invalid_text_encoding", 422)
            if any(0xD800 <= ord(char) <= 0xDFFF for char in ext_id):
                raise AdapterError("invalid_event_id", 422)
            out.append(ParsedInbound(InboundEvent(
                tenant=account.tenant, channel=account.channel, account_id=account.account_id,
                event_key=keyed_digest(self._identity_key, "connect-event-v1",
                                       f"{account.tenant}:{account.channel.value}:{account.account_id}:{ext_id}"),
                sender_ref=ref, sender_hint=hint, kind=EventKind.MESSAGE, content_type=kind,
                occurred_at=at, text=UntrustedText(text) if isinstance(text, str) and text.strip() else None,
            ), ident))
        return out

    def send(self, message: OutboundMessage) -> SendResult:
        if not message.approved_by:
            return SendResult(False, blocked_reason="human_approval_required")
        self.sent_count += 1
        return SendResult(True, provider_ref=f"sim-out-{self.sent_count:04d}")


class MetaPendingAdapter:
    """WhatsApp Cloud API / Instagram Messaging: bloqueado até a ativação."""

    name = "meta_pending"
    channels = frozenset({Channel.WHATSAPP, Channel.INSTAGRAM})
    can_send = False
    blocked_reason = "meta_activation_pending"

    def verify(self, body: bytes, headers: dict[str, str]) -> None:
        raise AdapterError(self.blocked_reason, 503)

    def parse(self, payload: dict, account: ChannelAccount) -> list[ParsedInbound]:
        raise AdapterError(self.blocked_reason, 503)

    def send(self, message: OutboundMessage) -> SendResult:
        return SendResult(False, blocked_reason=self.blocked_reason)
