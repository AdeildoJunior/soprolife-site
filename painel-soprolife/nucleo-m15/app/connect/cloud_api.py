"""CONNECT-03-A — adaptador oficial WhatsApp Cloud API (transporte HTTP SIMULADO).

Contrato confirmado na documentação oficial da Meta (consultada pelos MCPs
oficiais em 27/11/2026, Graph API v27.0):

- Envio: `POST /{versão}/{PHONE_NUMBER_ID}/messages`. A resposta 200 só diz
  que o pedido foi ACEITO e devolve o WAMID (`messages[0].id`); envio,
  entrega, leitura e falha chegam DEPOIS, por webhook `messages` (`statuses`).
- `biz_opaque_callback_data`: string do remetente devolvida nos webhooks de
  status daquela mensagem. Usamos o id da entrega do outbox — é como um
  resultado incerto (timeout) se resolve sem reenviar.
- NÃO há chave de idempotência nem consulta de mensagem pela NOSSA chave na
  Cloud API (a de idempotência documentada é da Marketing API). A Message
  History API consulta por id de histórico/WAMID, que não temos quando a
  resposta se perdeu. Portanto `lookup()` responde "não sei" e um resultado
  incerto só sai de incerto por webhook com a nossa correlação ou por
  decisão humana — nunca por reenvio automático.
- Webhooks: `X-Hub-Signature-256` = HMAC-SHA256 do corpo com o app secret;
  reentrega por até 7 dias, com DUPLICATAS e sem ordem garantida; até 3 MB;
  lote de até 1000 atualizações. "read" pode chegar sem "delivered".
- Usuário: identificar pelo BSUID (`user_id`, `from_user_id`,
  `recipient_user_id`); o telefone pode vir omitido. Resposta vai em `to`
  (telefone) ou `recipient` (BSUID).
- Janela: texto livre só até 24 h depois da última mensagem do contato
  (erro 131047 fora dela); fora, só modelo aprovado.
- Erros: decidir por `code` (não por título nem subcódigo); `is_transient`.

Travas desta etapa:

- só `SimulatedGraph` como transporte (sem cliente HTTP real no código);
- só identificadores FICTÍCIOS: telefone 55 21 0000-xxxx e BSUID `SIM.<dígitos>`;
- etapa de ativação conferida em `activation.assert_stage` (só `simulated`).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import threading
from typing import Protocol

from .adapters import AdapterError, SIM_PHONE, keyed_digest
from .coexistence import DEFERRED_FIELDS
from .contracts import (Channel, ChannelAccount, DeliveryUncertain, EventKind, InboundEvent, OutboundMessage,
                        ParsedInbound, SendResult, StatusUpdate, TransientIdentity, UntrustedText)

GRAPH_VERSION = "v27.0"
CONNECT_TIMEOUT_S = 3.0
TOTAL_TIMEOUT_S = 10.0
MAX_EVENTS = 100
SIM_BSUID = re.compile(r"^SIM\.[0-9]{4,20}$")
WAMID = re.compile(r"^wamid\.[A-Za-z0-9+/=_\-]{8,240}$")
_DIGITS = re.compile(r"^[0-9]{1,40}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_STAMP = re.compile(r"^[0-9]{1,10}$")
INBOUND_TYPES = frozenset({"text", "image", "audio", "video", "document", "sticker"})
REPLY_TYPES = frozenset({"button", "interactive"})       # resposta de botão/lista: só o rótulo
STATUSES = frozenset({"sent", "delivered", "read", "failed"})
ECHO_TYPES = INBOUND_TYPES | {"revoke", "edit"}
_EPOCH_MIN = datetime(2020, 1, 1, tzinfo=timezone.utc)
E164 = re.compile(r"^[1-9][0-9]{7,14}$")
BSUID = re.compile(r"^[A-Z]{2,3}(\.ENT)?\.[0-9]{6,30}$")
MAX_TEST_RECIPIENTS = 5                    # limite do número de teste da Meta
# CONNECT-03-B — erro de credencial/conta/pagamento PARA o envio por um tempo:
# repetir só queima tentativas e pode agravar a restrição na Meta.
HALT_CODES = frozenset({"graph_auth_failed", "graph_account_restricted", "graph_payment_issue"})
HALT_FOR = timedelta(minutes=15)

# Classificação por `code` (doc "WhatsApp error codes"). Fora da tabela: falha definitiva.
RETRYABLE = {
    4: "graph_app_rate_limited", 80007: "graph_account_rate_limited",
    130429: "graph_throughput_limited", 131056: "graph_pair_rate_limited",
    1: "graph_server_error", 2: "graph_service_unavailable", 131000: "graph_unknown_error",
    131016: "graph_service_unavailable", 133004: "graph_service_unavailable",
    131057: "graph_account_maintenance", 2494100: "graph_account_maintenance",
}
DEFINITIVE = {
    131047: "service_window_closed_template_required",
    131026: "recipient_unreachable", 131021: "recipient_is_sender",
    130403: "recipient_blocked_by_business", 131050: "recipient_marketing_opt_out",
    131049: "graph_ecosystem_limit",
    0: "graph_auth_failed", 3: "graph_auth_failed", 10: "graph_auth_failed", 190: "graph_auth_failed",
    131005: "graph_auth_failed",
    368: "graph_account_restricted", 130497: "graph_account_restricted", 131031: "graph_account_restricted",
    131048: "graph_account_restricted", 131064: "graph_account_restricted", 131045: "graph_account_restricted",
    131037: "graph_account_restricted", 133010: "graph_account_restricted", 33: "graph_account_restricted",
    131042: "graph_payment_issue",
    132000: "template_rejected", 132001: "template_rejected", 132005: "template_rejected",
    132007: "template_rejected", 132012: "template_rejected", 132015: "template_rejected",
    132016: "template_rejected", 131063: "template_rejected", 132068: "template_rejected",
    132069: "template_rejected",
    100: "graph_request_invalid", 131008: "graph_request_invalid", 131009: "graph_request_invalid",
    131051: "graph_request_invalid", 131053: "graph_request_invalid", 135000: "graph_request_invalid",
    131062: "graph_request_invalid",
}


def classify_error(code: int | None, *, http_status: int, transient: bool = False) -> tuple[str, bool]:
    """(código interno, pode tentar de novo?)."""
    if code in RETRYABLE:
        return RETRYABLE[code], True
    if code is not None and 200 <= code <= 299:
        return "graph_auth_failed", False
    if code in DEFINITIVE:
        return DEFINITIVE[code], False
    if transient:
        return "graph_transient_error", True
    if http_status == 429:
        return "graph_throughput_limited", True
    return "graph_error_unknown", False


# ------------------------------------------------------------------ transporte

@dataclass(frozen=True)
class GraphResponse:
    status: int
    body: dict | None
    headers: dict[str, str] = field(default_factory=dict)


class TransportNotSent(Exception):
    """O pedido comprovadamente não saiu (conexão recusada, DNS): pode tentar de novo."""


class TransportUncertain(Exception):
    """Pedido escrito e resposta perdida (timeout, conexão caída): não se sabe se a Meta aceitou."""


class GraphTransport(Protocol):
    simulated: bool

    def post_json(self, path: str, payload: dict, *, token: str, timeout: tuple[float, float]) -> GraphResponse: ...


# Falhas do "Meta" simulado, uma por pedido (nomes = o que o teste quer provar).
GRAPH_FAULTS = frozenset({
    "rate_limit",          # 429 / 130429 com Retry-After
    "pair_rate_limit",     # 400 / 131056 (mesmo destinatário em pouco tempo)
    "service_unavailable", # 503 / code 2, is_transient
    "bad_gateway",         # 502 sem JSON (proxy): não se sabe se aceitou
    "window_closed",       # 400 / 131047
    "auth_expired",        # 401 / 190
    "invalid_param",       # 400 / 131009
    "template_paused",     # 400 / 132015
    "connection_refused",  # não saiu
    "timeout_before",      # timeout; a Meta NÃO recebeu
    "timeout_after",       # timeout; a Meta ACEITOU (status chega por webhook)
    "accepted_then_failed",# aceita; depois webhook failed/131026
})
_FAULT_RESPONSES = {
    "rate_limit": (429, 130429, "Rate limit hit", False, {"retry-after": "30"}),
    "pair_rate_limit": (400, 131056, "(Business Account, Consumer Account) pair rate limit hit", False, {}),
    "service_unavailable": (503, 2, "Service temporarily unavailable", True, {}),
    "window_closed": (400, 131047, "Re-engagement message", False, {}),
    "auth_expired": (401, 190, "Access token has expired", False, {}),
    "invalid_param": (400, 131009, "Parameter value is not valid", False, {}),
    "template_paused": (400, 132015, "Template is paused", False, {}),
}


@dataclass
class _Accepted:
    wamid: str
    phone_number_id: str
    to: str | None = field(repr=False)
    recipient: str | None = field(repr=False)
    correlation: str | None
    fail_with: int | None = None
    emitted: list[str] = field(default_factory=list)


class SimulatedGraph:
    """Graph API de mentira, em memória. Nunca abre socket.

    Guarda os pedidos aceitos para emitir os webhooks de status que a Meta
    mandaria (`status_payloads`). Pedidos que "deram timeout antes" não deixam
    rastro, como na Meta real.
    """

    simulated = True

    def __init__(self, token: str = "sim-token"):
        self._token = token
        self._lock = threading.Lock()
        self.faults: list[str] = []
        self.accepted: dict[str, _Accepted] = {}
        # Como a Meta real, o simulador conhece o telefone por trás de um BSUID
        # (aprendido das mensagens recebidas) e o informa nos status em
        # `recipient_id`; quem adotou username e ocultou o telefone não entra aqui.
        self._phones: dict[str, str] = {}
        self.requests = 0
        self._seq = 0

    def observe_user(self, bsuid: str, phone: str) -> None:
        with self._lock:
            self._phones[bsuid] = phone

    def inject_faults(self, faults: list[str]) -> None:
        if len(faults) > 10 or any(f not in GRAPH_FAULTS for f in faults):
            raise AdapterError("simulation_fault_invalid", 422)
        with self._lock:
            self.faults.extend(faults)

    def _error(self, status, code, message, transient, headers) -> GraphResponse:
        body = {"error": {"message": f"(#{code}) {message}", "type": "OAuthException", "code": code,
                          "error_data": {"messaging_product": "whatsapp", "details": message},
                          "fbtrace_id": "SIMtrace"}}
        if transient:
            body["error"]["is_transient"] = True
        return GraphResponse(status, body, headers)

    def post_json(self, path: str, payload: dict, *, token: str, timeout: tuple[float, float]) -> GraphResponse:
        m = re.fullmatch(r"/v[0-9]{2}\.0/([0-9]{1,40})/messages", path)
        with self._lock:
            from .send_guard import require_send_lock
            require_send_lock()
            self.requests += 1
            fault = self.faults.pop(0) if self.faults else None
            if fault == "connection_refused":
                raise TransportNotSent("connection_refused")
            if fault == "timeout_before":
                raise TransportUncertain("timeout")
            if not hmac.compare_digest(token.encode(), self._token.encode()):
                return self._error(401, 190, "Invalid OAuth access token", False, {})
            if m is None or payload.get("messaging_product") != "whatsapp":
                return self._error(400, 100, "Invalid parameter", False, {})
            if fault in _FAULT_RESPONSES:
                return self._error(*_FAULT_RESPONSES[fault])
            if fault == "bad_gateway":
                return GraphResponse(502, None, {})
            to, recipient = payload.get("to"), payload.get("recipient")
            if not (to or recipient) or payload.get("type") not in ("text", "template", "interactive"):
                return self._error(400, 100, "The parameter to is required.", False, {})
            self._seq += 1
            self.last_type = payload.get("type")     # PRIVACY-02: prova de que botões saem como interactive
            wamid = f"wamid.SIM{self._seq:010d}AAA="
            self.accepted[wamid] = _Accepted(wamid, m.group(1), to, recipient,
                                             payload.get("biz_opaque_callback_data"),
                                             131026 if fault == "accepted_then_failed" else None)
            if fault == "timeout_after":
                raise TransportUncertain("timeout")
            contact = {"input": to or recipient}
            contact.update({"wa_id": to.lstrip("+")} if to else {"user_id": recipient})
            return GraphResponse(200, {"messaging_product": "whatsapp", "contacts": [contact],
                                       "messages": [{"id": wamid}]}, {})

    def status_payloads(self, numbers: dict[str, "CloudNumber"], *, upto: str = "read",
                        clock=None) -> list[dict]:
        """Webhooks de status pendentes, como a Meta mandaria (um por mensagem/etapa)."""
        order = ["sent", "delivered", "read"]
        now = int((clock or (lambda: datetime.now(timezone.utc)))().timestamp())
        out = []
        with self._lock:
            for acc in self.accepted.values():
                steps = ["failed"] if acc.fail_with else order[:order.index(upto) + 1]
                for step in steps:
                    if step in acc.emitted:
                        continue
                    acc.emitted.append(step)
                    num = numbers[acc.phone_number_id]
                    to = acc.to or (self._phones.get(acc.recipient) if acc.recipient else None)
                    out.append(status_payload(num, acc.wamid, step, now, to=to, recipient=acc.recipient,
                                              correlation=acc.correlation, error_code=acc.fail_with))
        return out


# ------------------------------------------------------------------ webhooks (formato oficial)

@dataclass(frozen=True)
class CloudNumber:
    """Um número da Cloud API ligado a UMA marca. Só IDs técnicos fictícios nesta etapa."""
    tenant: str
    waba_id: str
    phone_number_id: str
    display_phone_number: str
    stage: str = "simulated"


def _envelope(num: CloudNumber, field_name: str, value: dict) -> dict:
    return {"object": "whatsapp_business_account", "entry": [{"id": num.waba_id, "changes": [{
        "value": {"messaging_product": "whatsapp",
                  "metadata": {"display_phone_number": num.display_phone_number,
                               "phone_number_id": num.phone_number_id}, **value},
        "field": field_name}]}]}


def inbound_payload(num: CloudNumber, wamid: str, ts: int, *, phone: str | None = None,
                    bsuid: str | None = None, text: str | None = None, kind: str = "text") -> dict:
    contact = {"profile": {"name": "Contato Sintético"}}
    msg = {"id": wamid, "timestamp": str(ts), "type": kind}
    if phone:
        contact["wa_id"] = phone
        msg["from"] = phone
    if bsuid:
        contact["user_id"] = bsuid
        msg["from_user_id"] = bsuid
    if kind == "text":
        msg["text"] = {"body": text or ""}
    elif kind in INBOUND_TYPES:
        msg[kind] = {"id": "1234567890", "mime_type": "application/octet-stream"}
    return _envelope(num, "messages", {"contacts": [contact], "messages": [msg]})


def status_payload(num: CloudNumber, wamid: str, status: str, ts: int, *, to: str | None = None,
                   recipient: str | None = None, correlation: str | None = None,
                   error_code: int | None = None) -> dict:
    st = {"id": wamid, "status": status, "timestamp": str(ts)}
    if to:
        st["recipient_id"] = to.lstrip("+")
    if recipient:
        st["recipient_user_id"] = recipient
    if correlation:
        st["biz_opaque_callback_data"] = correlation
    if status == "failed":
        st["errors"] = [{"code": error_code or 131000, "title": "Falha simulada",
                         "message": "Falha simulada", "error_data": {"details": "Falha simulada"}}]
    elif status in ("sent", "delivered"):
        st["pricing"] = {"billable": True, "pricing_model": "PMP", "type": "free_customer_service",
                         "category": "service"}
    return _envelope(num, "messages", {"statuses": [st]})


def echo_payload(num: CloudNumber, wamid: str, ts: int, *, to: str | None = None, bsuid: str | None = None,
                 text: str | None = None, kind: str = "text", target: str | None = None) -> dict:
    contact = {}
    echo = {"from": num.display_phone_number, "id": wamid, "timestamp": str(ts), "type": kind}
    if to:
        contact["wa_id"] = to
        echo["to"] = to
    if bsuid:
        contact["user_id"] = bsuid
        echo["to_user_id"] = bsuid
    if kind == "text":
        echo["text"] = {"body": text or ""}
    elif kind in ("revoke", "edit"):
        echo[kind] = {"original_message_id": target}
    return _envelope(num, "smb_message_echoes", {"contacts": [contact], "message_echoes": [echo]})


def history_payload(num: CloudNumber, *, phase: int = 0, chunk: int = 1, progress: int = 10) -> dict:
    return _envelope(num, "history", {"history": [{"metadata": {"phase": phase, "chunk_order": chunk,
                                                                "progress": progress}, "threads": []}]})


# ------------------------------------------------------------------ adaptador

class CloudApiAdapter:
    """WhatsApp Cloud API. Mesma interface do `SimulatedAdapter` + endereço de resposta."""

    name = "whatsapp_cloud"
    channels = frozenset({Channel.WHATSAPP})
    can_send = True
    needs_address = True

    def __init__(self, *, app_secret: bytes, verify_token: str, identity_key: bytes,
                 numbers: list[CloudNumber], transport: GraphTransport, access_token: str,
                 graph_version: str = GRAPH_VERSION, env: str = "dev", clock=None,
                 allowed_recipients: frozenset[str] = frozenset()):
        from .activation import assert_stage
        from .graph_http import HttpGraphTransport
        if len(app_secret) < 16 or len(identity_key) < 32 or len(verify_token) < 16:
            raise AdapterError("cloud_keys_too_short", 503)
        stages = {n.stage for n in numbers}
        if len(stages) != 1:
            raise AdapterError("cloud_stages_mixed", 503)
        self.stage = stages.pop()
        for n in numbers:
            assert_stage(n.stage, env=env)       # neste build só `simulated` passa
        simulated = isinstance(transport, SimulatedGraph)
        real = isinstance(transport, HttpGraphTransport)
        # Simulado só com etapa simulada; cliente real só com etapa real autorizada.
        if not ((self.stage == "simulated" and simulated) or (self.stage != "simulated" and real)):
            raise AdapterError("cloud_transport_not_authorized", 503)
        if not re.fullmatch(r"v[0-9]{2}\.0", graph_version):
            raise AdapterError("cloud_graph_version_invalid", 503)
        for n in numbers:
            if not (_DIGITS.fullmatch(n.waba_id) and _DIGITS.fullmatch(n.phone_number_id)):
                raise AdapterError("cloud_number_invalid", 503)
            if self.stage == "simulated" and not SIM_PHONE.fullmatch(n.display_phone_number):
                raise AdapterError("cloud_number_not_fictitious", 503)
            if self.stage != "simulated" and not E164.fullmatch(n.display_phone_number):
                raise AdapterError("cloud_number_invalid", 503)
        if self.stage in ("meta_test_number", "official_homologation_1775"):
            if not 1 <= len(allowed_recipients) <= MAX_TEST_RECIPIENTS or any(
                    not (E164.fullmatch(r) or BSUID.fullmatch(r)) for r in allowed_recipients):
                raise AdapterError("cloud_test_recipients_invalid", 503)
        self._allowed = frozenset(allowed_recipients)
        self.env = env
        self._halted_until: datetime | None = None
        self._secret = app_secret
        self._verify_token = verify_token
        self._identity_key = identity_key
        self.numbers = {n.phone_number_id: n for n in numbers}
        self.transport = transport
        self._token = access_token
        self.graph_version = graph_version
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def __repr__(self) -> str:
        return f"CloudApiAdapter(numbers={len(self.numbers)}, stage={self.stage})"

    @property
    def simulated(self) -> bool:
        return self.stage == "simulated"

    # -- autenticação --------------------------------------------------
    def sign(self, body: bytes) -> str:
        """Assinatura que a Meta enviaria (só para simulação e testes)."""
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

    def verify_subscription(self, mode: str | None, token: str | None, challenge: str | None) -> str:
        if (mode != "subscribe" or not token or not challenge
                or not hmac.compare_digest(token.encode(), self._verify_token.encode())
                or not re.fullmatch(r"[0-9A-Za-z_\-]{1,128}", challenge)):
            raise AdapterError("subscription_verification_failed", 403)
        return challenge

    # -- tradução --------------------------------------------------------
    def _check_fictitious(self, phone: str | None, bsuid: str | None) -> None:
        if phone is not None and not SIM_PHONE.fullmatch(phone):
            raise AdapterError("simulation_requires_fictitious_identifier", 422)
        if bsuid is not None and not SIM_BSUID.fullmatch(bsuid):
            raise AdapterError("simulation_requires_fictitious_identifier", 422)

    def _authorized(self, phone: str | None, bsuid: str | None) -> bool:
        """Etapa do número de teste: só os destinatários autorizados (telefone ou BSUID)."""
        return bool((phone and phone in self._allowed) or (bsuid and bsuid in self._allowed))

    def _who(self, account: ChannelAccount, phone: str | None, bsuid: str | None):
        """sender_ref pelo BSUID quando houver (a Meta pode omitir o telefone)."""
        phone = phone.lstrip("+") if isinstance(phone, str) and phone else None
        bsuid = bsuid if isinstance(bsuid, str) and bsuid else None
        if self.simulated:
            self._check_fictitious(phone, bsuid)
        elif self.stage in ("meta_test_number", "official_homologation_1775") and not self._authorized(phone, bsuid):
            return None     # fora da lista de teste: descartado sem guardar nada
        if (phone and not E164.fullmatch(phone)) or (bsuid and not self.simulated and not BSUID.fullmatch(bsuid)):
            return None
        if bsuid:
            basis, hint = "bsuid:" + bsuid, ("•••• " + phone[-4:]) if phone else "WA •••• " + bsuid[-4:]
        elif phone:
            basis, hint = phone, "•••• " + phone[-4:]
        else:
            return None
        ref = keyed_digest(self._identity_key, "connect-sender-v1",
                           f"{account.tenant}:{account.channel.value}:{account.account_id}:{basis}")
        address = TransientIdentity(bsuid, "bsuid") if bsuid else TransientIdentity(phone, "phone")
        return ref, hint, address, (TransientIdentity(phone, "phone") if phone else None)

    def _at(self, stamp) -> datetime | None:
        if isinstance(stamp, bool) or not isinstance(stamp, (str, int)) or not _STAMP.fullmatch(str(stamp)):
            return None
        try:
            at = datetime.fromtimestamp(int(stamp), timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
        return at if _EPOCH_MIN <= at <= self._clock() else None

    def _key(self, account: ChannelAccount, ext: str) -> str:
        return keyed_digest(self._identity_key, "connect-event-v1",
                            f"{account.tenant}:{account.channel.value}:{account.account_id}:{ext}")

    @staticmethod
    def _items(value, limit: int) -> list:
        if value is None:
            return []
        if not isinstance(value, list) or len(value) > limit:
            raise AdapterError("invalid_structure")
        return value

    @staticmethod
    def _group(node: dict) -> bool:
        return node.get("recipient_type") == "group" or bool(node.get("group_id"))

    def parse(self, payload: dict, account: ChannelAccount) -> list[ParsedInbound]:
        if not isinstance(payload, dict) or payload.get("object") != "whatsapp_business_account":
            raise AdapterError("invalid_object")
        num = self.numbers.get(account.account_id)
        if num is None or num.tenant != account.tenant:
            raise AdapterError("account_not_allowed", 403)
        out: list[ParsedInbound] = []
        for entry in self._items(payload.get("entry"), 20):
            if not isinstance(entry, dict):
                raise AdapterError("invalid_structure")
            if entry.get("id") != num.waba_id:
                raise AdapterError("account_not_allowed", 403)
            for change in self._items(entry.get("changes"), 20):
                if not isinstance(change, dict):
                    raise AdapterError("invalid_structure")
                fname = change.get("field")
                if fname in DEFERRED_FIELDS:
                    continue   # coexistência: reconhecido e descartado sem percorrer (ver coexistence.py)
                if fname not in ("messages", "smb_message_echoes"):
                    continue   # template_status, account_update etc.: não movem a caixa de entrada
                value = change.get("value")
                if not isinstance(value, dict) or value.get("messaging_product") != "whatsapp":
                    raise AdapterError("invalid_structure")
                meta = value.get("metadata")
                if not isinstance(meta, dict) or meta.get("phone_number_id") != num.phone_number_id:
                    raise AdapterError("account_not_allowed", 403)
                if fname == "messages":
                    out.extend(self._messages(value, account))
                    out.extend(self._statuses(value, account))
                else:
                    out.extend(self._echoes(value, account, num))
                if len(out) > MAX_EVENTS:
                    raise AdapterError("too_many_events", 413)
        return out

    def _messages(self, value: dict, account: ChannelAccount) -> list[ParsedInbound]:
        out = []
        for msg in self._items(value.get("messages"), MAX_EVENTS):
            if not isinstance(msg, dict) or self._group(msg) or self._group(value):
                continue
            wamid, kind = msg.get("id"), msg.get("type")
            at = self._at(msg.get("timestamp"))
            if not isinstance(wamid, str) or not WAMID.fullmatch(wamid) or at is None or not isinstance(kind, str):
                continue
            who = self._who(account, msg.get("from"), msg.get("from_user_id"))
            if who is None:
                continue
            ref, hint, address, phone = who
            if phone is not None and address.kind == "bsuid" and self.simulated:
                self.transport.observe_user(address.raw, phone.raw)
            text, ctype, reply_id = None, kind, None
            if kind == "text":
                body = (msg.get("text") or {}).get("body") if isinstance(msg.get("text"), dict) else None
                text = body if isinstance(body, str) else None
            elif kind in REPLY_TYPES:
                node = msg.get(kind) if isinstance(msg.get(kind), dict) else {}
                label = node.get("text") or next((v.get("title") for v in node.values()
                                                  if isinstance(v, dict) and isinstance(v.get("title"), str)), None)
                text, ctype = (label if isinstance(label, str) else None), "text"
                # PRIVACY-02 — id do botão: só o formato fechado `prv|…` atravessa; o resto é descartado.
                from .privacy import is_payload
                rid = node.get("payload") if kind == "button" else next(
                    (v.get("id") for v in node.values() if isinstance(v, dict) and "id" in v), None)
                reply_id = rid if is_payload(rid) else None
            elif kind not in INBOUND_TYPES:
                ctype = "unsupported"   # localização, contato, reação, pedido, sistema…
            if isinstance(text, str) and any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
                raise AdapterError("invalid_text_encoding", 422)
            out.append(ParsedInbound(InboundEvent(
                tenant=account.tenant, channel=account.channel, account_id=account.account_id,
                event_key=self._key(account, wamid), sender_ref=ref, sender_hint=hint, kind=EventKind.MESSAGE,
                content_type=ctype, occurred_at=at,
                text=UntrustedText(text) if isinstance(text, str) and text.strip() else None,
                provider_ref=wamid, reply_id=reply_id), phone, address=address, phone=phone))
        return out

    def _statuses(self, value: dict, account: ChannelAccount) -> list[ParsedInbound]:
        out = []
        for st in self._items(value.get("statuses"), MAX_EVENTS):
            if not isinstance(st, dict) or self._group(st):
                continue
            wamid, status = st.get("id"), st.get("status")
            at = self._at(st.get("timestamp"))
            if (not isinstance(wamid, str) or not WAMID.fullmatch(wamid) or status not in STATUSES
                    or at is None):
                continue     # "played" e status de grupo não interessam à caixa de entrada
            corr = st.get("biz_opaque_callback_data")
            corr = corr if isinstance(corr, str) and _UUID.fullmatch(corr) else None
            code = None
            errors = st.get("errors")
            if status == "failed" and isinstance(errors, list) and errors and isinstance(errors[0], dict):
                c = errors[0].get("code")
                code = str(c) if isinstance(c, int) and not isinstance(c, bool) and 0 <= c < 10 ** 9 else None
            who = self._who(account, st.get("recipient_id"), st.get("recipient_user_id"))
            ref, hint, phone = (who[0], who[1], who[3]) if who else ("", "", None)
            out.append(ParsedInbound(InboundEvent(
                tenant=account.tenant, channel=account.channel, account_id=account.account_id,
                event_key=self._key(account, f"{wamid}:{status}"), sender_ref=ref, sender_hint=hint,
                kind=EventKind.STATUS, content_type="status", occurred_at=at, provider_ref=wamid,
                status=StatusUpdate(wamid, status, at, corr, code)), None, phone=phone))
        return out

    def _echoes(self, value: dict, account: ChannelAccount, num: CloudNumber) -> list[ParsedInbound]:
        out = []
        for echo in self._items(value.get("message_echoes"), MAX_EVENTS):
            if not isinstance(echo, dict) or self._group(echo):
                continue
            if str(echo.get("from", "")).lstrip("+") != num.display_phone_number.lstrip("+"):
                continue     # eco que não saiu deste número da empresa
            wamid, kind = echo.get("id"), echo.get("type")
            at = self._at(echo.get("timestamp"))
            if (not isinstance(wamid, str) or not WAMID.fullmatch(wamid) or at is None
                    or not isinstance(kind, str)):
                continue
            who = self._who(account, echo.get("to"), echo.get("to_user_id"))
            if who is None:
                continue
            ref, hint, _address, phone = who
            action, target, text, ctype = "message", None, None, kind
            if kind in ("revoke", "edit"):
                node = echo.get(kind) if isinstance(echo.get(kind), dict) else {}
                target = node.get("original_message_id")
                if not isinstance(target, str) or not WAMID.fullmatch(target):
                    continue
                action, ctype = kind, "text"
            elif kind == "text":
                body = (echo.get("text") or {}).get("body") if isinstance(echo.get("text"), dict) else None
                text = body if isinstance(body, str) else None
            elif kind not in INBOUND_TYPES:
                ctype = "unsupported"
            if isinstance(text, str) and any(0xD800 <= ord(ch) <= 0xDFFF for ch in text):
                raise AdapterError("invalid_text_encoding", 422)
            out.append(ParsedInbound(InboundEvent(
                tenant=account.tenant, channel=account.channel, account_id=account.account_id,
                event_key=self._key(account, "echo:" + wamid), sender_ref=ref, sender_hint=hint,
                kind=EventKind.ECHO, content_type=ctype, occurred_at=at,
                text=UntrustedText(text) if isinstance(text, str) and text.strip() else None,
                provider_ref=wamid, echo_action=action, echo_target=target), None, phone=phone))
        return out

    # -- envio -----------------------------------------------------------
    def build_payload(self, message: OutboundMessage) -> dict:
        r = message.recipient
        payload: dict = {"messaging_product": "whatsapp", "recipient_type": "individual"}
        if r.kind == "phone":
            payload["to"] = "+" + r.raw.lstrip("+")     # DDI explícito (sem "+" a Meta prefixa o do número)
        else:
            payload["recipient"] = r.raw
        if message.template is not None:
            t = message.template
            payload.update(type="template", template={"name": t.name, "language": {"code": t.language}})
            if t.params:
                payload["template"]["components"] = [{"type": "body", "parameters": [
                    {"type": "text", "text": p} for p in t.params]}]
        elif (getattr(message, "interactive", None) or {}).get("type") == "interactive":
            payload.update(type="interactive", interactive=message.interactive["interactive"])
        else:
            payload.update(type="text", text={"preview_url": False, "body": message.text})
        if message.correlation:
            payload["biz_opaque_callback_data"] = message.correlation
        return payload

    def send(self, message: OutboundMessage) -> SendResult:
        from .activation import assert_stage
        if bool(message.approved_by) == message.autonomous or (
            message.autonomous and (not self.simulated or type(self.transport) is not SimulatedGraph)
        ):
            return SendResult(False, blocked_reason="human_approval_required")
        if message.autonomous:
            from .send_guard import require_send_lock
            require_send_lock(required=True)
        num = self.numbers.get(message.account_id)
        if num is None or num.tenant != message.tenant or message.channel != Channel.WHATSAPP:
            return SendResult(False, blocked_reason="account_not_registered")
        assert_stage(num.stage, env=self.env)
        r = message.recipient
        if r is None or r.kind not in ("phone", "bsuid"):
            return SendResult(False, blocked_reason="recipient_unavailable")
        phone, bsuid = (r.raw.lstrip("+"), None) if r.kind == "phone" else (None, r.raw)
        if self.simulated:
            try:
                self._check_fictitious(phone, bsuid)
            except AdapterError:
                return SendResult(False, blocked_reason="recipient_not_fictitious")
        elif self.stage in ("meta_test_number", "official_homologation_1775") and not self._authorized(phone, bsuid):
            return SendResult(False, blocked_reason="recipient_not_authorized")
        now = self._clock()
        if self._halted_until and now < self._halted_until:
            # Não chama a Meta: a última resposta foi de credencial/conta/pagamento.
            return SendResult(False, blocked_reason="graph_halted", retryable=True,
                              retry_after=(self._halted_until - now).total_seconds())
        path = f"/{self.graph_version}/{num.phone_number_id}/messages"
        try:
            resp = self.transport.post_json(path, self.build_payload(message), token=self._token,
                                            timeout=(CONNECT_TIMEOUT_S, TOTAL_TIMEOUT_S))
        except TransportNotSent:
            return SendResult(False, blocked_reason="graph_unreachable", retryable=True)
        except TransportUncertain as exc:
            code = str(exc)
            raise DeliveryUncertain(code if code in {"send_guard_lost", "graph_total_timeout"} else "graph_timeout") from None
        result = self._result(resp)
        if result.blocked_reason in HALT_CODES:
            self._halted_until = self._clock() + HALT_FOR
        return result

    @staticmethod
    def _result(resp: GraphResponse) -> SendResult:
        body = resp.body if isinstance(resp.body, dict) else None
        if resp.status == 200 and body is not None:
            msgs = body.get("messages")
            wamid = msgs[0].get("id") if isinstance(msgs, list) and msgs and isinstance(msgs[0], dict) else None
            if isinstance(wamid, str) and WAMID.fullmatch(wamid):
                return SendResult(True, provider_ref=wamid)
            raise DeliveryUncertain("graph_response_invalid")
        err = body.get("error") if body else None
        if not isinstance(err, dict):
            if resp.status >= 500:
                raise DeliveryUncertain("graph_gateway_error")   # sem erro da Graph: não se sabe
            code, retry = classify_error(None, http_status=resp.status)
            return SendResult(False, blocked_reason=code, retryable=retry)
        raw = err.get("code")
        code_num = raw if isinstance(raw, int) and not isinstance(raw, bool) else None
        code, retry = classify_error(code_num, http_status=resp.status, transient=err.get("is_transient") is True)
        after = None
        ra = {k.lower(): v for k, v in (resp.headers or {}).items()}.get("retry-after")
        if isinstance(ra, str) and re.fullmatch(r"[0-9]{1,4}", ra):
            after = float(min(int(ra), 3600))
        return SendResult(False, blocked_reason=code, retryable=retry, retry_after=after)

    def lookup(self, idempotency_key: str):
        """A Cloud API não consulta pela nossa chave: sempre "não sei" (ver docstring do módulo)."""
        return None

    # -- simulação: o "Meta" emite os webhooks de status pendentes ---------
    def simulated_status_webhooks(self, *, upto: str = "read") -> list[tuple[str, bytes, dict[str, str]]]:
        if not self.simulated:
            raise AdapterError("simulation_only", 404)
        out = []
        for payload in self.transport.status_payloads(self.numbers, upto=upto, clock=self._clock):
            body = json.dumps(payload, separators=(",", ":")).encode()
            pnid = payload["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"]
            out.append((pnid, body, {"X-Hub-Signature-256": self.sign(body), "Content-Type": "application/json"}))
        return out
