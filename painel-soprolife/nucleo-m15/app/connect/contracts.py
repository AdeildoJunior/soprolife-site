"""SoproLife Connect — contrato canônico de eventos, mensagens e conversas.

Este módulo é a FRONTEIRA entre canais (WhatsApp, Instagram, chat do site,
simulado) e as regras de negócio. Nada aqui conhece a Meta, o banco ou o
painel: os adaptadores traduzem o formato do provedor para estes tipos, e o
motor (`engine.py`) só trabalha com eles. É o que permite reaproveitar a
camada de canais na Medicaralia trocando apenas o `tenant` e o diretório de
contatos.

Regras de desenho:

- `tenant` é obrigatório em tudo. Não existe conversa, evento ou rascunho
  "sem marca"; o isolamento é por construção, não por filtro opcional.
- O remetente só circula como `sender_ref` (HMAC pseudonimizado) e
  `sender_hint` (máscara de 4 caracteres). O identificador bruto do canal
  (telefone, IGSID) vive apenas em `TransientIdentity`, que o motor usa para
  a consulta de identidade e descarta — nunca é guardado nem serializado.
- Texto recebido é `UntrustedText`: dado de terceiro, jamais instrução.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class Channel(str, Enum):
    WHATSAPP = "whatsapp"
    INSTAGRAM = "instagram"
    WEBCHAT = "webchat"


class EventKind(str, Enum):
    MESSAGE = "message"   # contato -> empresa
    ECHO = "echo"         # empresa -> contato enviado fora do Connect (ex.: Business App)
    STATUS = "status"     # entregue/lido — nunca prova de resposta humana
    SYSTEM = "system"     # eventos de conta; ignorados pela caixa de entrada


class ConversationState(str, Enum):
    NEW = "new"                         # chegou, ainda sem triagem
    TRIAGE = "triage"                   # Soprana classificou e sugeriu rascunho
    AWAITING_HUMAN = "awaiting_human"   # transferida; ninguém assumiu
    HUMAN_ACTIVE = "human_active"       # atendente assumiu
    RESOLVED = "resolved"               # encerrada; nova mensagem reabre
    BLOCKED = "blocked"                 # opt-out / não contatar: nada sai


# Transições permitidas. Qualquer outra é recusada (fail-closed).
TRANSITIONS: dict[ConversationState, frozenset[ConversationState]] = {
    ConversationState.NEW: frozenset({ConversationState.TRIAGE, ConversationState.AWAITING_HUMAN,
                                      ConversationState.BLOCKED}),
    ConversationState.TRIAGE: frozenset({ConversationState.AWAITING_HUMAN, ConversationState.HUMAN_ACTIVE,
                                         ConversationState.RESOLVED, ConversationState.BLOCKED}),
    ConversationState.AWAITING_HUMAN: frozenset({ConversationState.HUMAN_ACTIVE, ConversationState.BLOCKED,
                                                 ConversationState.RESOLVED}),
    ConversationState.HUMAN_ACTIVE: frozenset({ConversationState.AWAITING_HUMAN, ConversationState.RESOLVED,
                                               ConversationState.BLOCKED}),
    ConversationState.RESOLVED: frozenset({ConversationState.NEW, ConversationState.BLOCKED}),
    # Sair de BLOCKED exige novo consentimento registrado no CRM existente;
    # o Connect não oferece transição de desbloqueio.
    ConversationState.BLOCKED: frozenset(),
}


class IdentityStatus(str, Enum):
    UNKNOWN = "unknown"       # nenhum cadastro com esse identificador
    SUGGESTED = "suggested"   # exatamente um cadastro — SUGESTÃO, nunca prova
    AMBIGUOUS = "ambiguous"   # telefone compartilhado: mais de um cadastro
    CONFIRMED = "confirmed"   # só por ação humana explícita


class HandoffReason(str, Enum):
    URGENCY = "urgency_signal"
    CLINICAL = "clinical_question"
    OPT_OUT = "opt_out_requested"
    UNTRUSTED_INSTRUCTION = "untrusted_instruction_detected"
    IDENTITY = "identity_required"
    REQUESTED = "human_requested"
    OPERATOR = "operator_decision"


class DraftStatus(str, Enum):
    PENDING = "pending_approval"
    APPROVED = "approved"
    DISCARDED = "discarded"


@dataclass(frozen=True)
class UntrustedText:
    """Conteúdo de terceiro. Nunca concatenar em prompt/instrução do agente."""
    value: str

    MAX = 2000

    def __post_init__(self):
        if not isinstance(self.value, str):
            raise TypeError("untrusted_text_must_be_str")
        if len(self.value) > self.MAX:
            object.__setattr__(self, "value", self.value[: self.MAX])

    def __repr__(self) -> str:  # nunca vaza conteúdo em log/traceback
        return f"UntrustedText(<{len(self.value)} chars>)"


@dataclass(frozen=True)
class TransientIdentity:
    """Identificador bruto do canal — só em memória, só para a consulta."""
    raw: str = field(repr=False)
    kind: str = "phone"  # phone | igsid | session


# CONNECT-03-A — estado do PROVEDOR de uma mensagem enviada (Cloud API).
# `accepted` = a Graph API aceitou o pedido e devolveu o WAMID (não é envio);
# `sent` / `delivered` / `read` / `failed` chegam só por webhook de status.
PROVIDER_STATUS = ("accepted", "sent", "delivered", "read", "failed")
PROVIDER_RANK = {"accepted": 0, "sent": 1, "delivered": 2, "read": 3}


@dataclass(frozen=True)
class StatusUpdate:
    """Status de uma mensagem enviada pela empresa. Sem conteúdo nem telefone."""
    provider_ref: str               # WAMID
    status: str                     # sent | delivered | read | failed
    at: datetime
    correlation: str | None = None  # biz_opaque_callback_data devolvido pela Meta
    error_code: str | None = None   # código numérico da Meta, como texto


@dataclass(frozen=True)
class InboundEvent:
    tenant: str
    channel: Channel
    account_id: str
    event_key: str          # digest(tenant|canal|conta|id externo) — chave de idempotência
    sender_ref: str         # HMAC estável do remetente
    sender_hint: str        # máscara visual, ex. "•••• 9001"
    kind: EventKind
    content_type: str       # text|image|audio|...; mídia é só ocorrência
    occurred_at: datetime
    text: UntrustedText | None = None
    # CONNECT-03-A
    provider_ref: str | None = None          # WAMID da mensagem (entrada ou eco)
    status: StatusUpdate | None = None       # kind == STATUS
    echo_action: str | None = None           # kind == ECHO: message | revoke | edit
    echo_target: str | None = None           # WAMID original de revoke/edit
    # CONNECT-PRIVACY-02 — id do botão/resposta rápida (só payloads `prv|…` validados pelo adaptador)
    reply_id: str | None = None


@dataclass(frozen=True)
class ParsedInbound:
    event: InboundEvent
    identity: TransientIdentity | None = field(default=None, repr=False)
    # CONNECT-03-A — endereço de RESPOSTA no canal (BSUID preferido; telefone se
    # não houver). Só em memória até o motor cifrar no catálogo de endereços.
    address: TransientIdentity | None = field(default=None, repr=False)
    # Telefone do contato quando a Meta o informou: alimenta o funil existente.
    phone: TransientIdentity | None = field(default=None, repr=False)


@dataclass(frozen=True)
class OutboundMessage:
    tenant: str
    channel: Channel
    account_id: str
    sender_ref: str
    text: str = field(repr=False)
    approved_by: str | None  # ausência de autor só é permitida na autonomia simulada
    conversation_id: str
    # CONNECT-02-C — chave de idempotência do PROVEDOR (id do item do outbox):
    # a mesma chave nunca gera duas entregas num provedor que a respeite.
    idempotency_key: str | None = None
    # CONNECT-03-A — destino aberto do catálogo cifrado (nunca persistido aqui),
    # modelo aprovado (fora da janela) e correlação devolvida nos webhooks.
    recipient: TransientIdentity | None = field(default=None, repr=False)
    template: "TemplateSend | None" = field(default=None, repr=False)
    correlation: str | None = None
    autonomous: bool = False
    # CONNECT-PRIVACY-02 — mensagem interativa do canal (botões/lista); o texto continua o fallback
    interactive: dict | None = field(default=None, repr=False)


@dataclass(frozen=True)
class TemplateSend:
    name: str
    language: str
    params: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class SendResult:
    """Resultado de uma tentativa.

    - `ok`: o provedor aceitou;
    - `retryable`: recusou ANTES de aceitar (ex.: 429/5xx sem aceite) — pode
      tentar de novo com backoff;
    - nenhum dos dois: recusa definitiva (`blocked_reason`).
    Resultado INCERTO (timeout, conexão caída depois do envio) não é um
    `SendResult`: o adaptador levanta `DeliveryUncertain`.
    """
    ok: bool
    provider_ref: str | None = None
    blocked_reason: str | None = None
    retryable: bool = False
    retry_after: float | None = None     # segundos sugeridos pelo provedor (limite de taxa)


class DeliveryUncertain(Exception):
    """Não se sabe se o provedor recebeu. Nunca reenviar às cegas."""

    def __init__(self, code: str = "send_timeout"):
        super().__init__(code)
        self.code = code


# Consulta ao provedor pela chave de idempotência (reconciliação).
LOOKUP_SENT, LOOKUP_ABSENT = "sent", "absent"


@dataclass(frozen=True)
class ChannelAccount:
    """Liga uma conta/número/perfil de canal a UM tenant. Desconhecida = recusa."""
    tenant: str
    channel: Channel
    account_id: str
    adapter: str            # nome do adaptador registrado


@dataclass(frozen=True)
class IdentityLookup:
    status: IdentityStatus
    person_id: str | None = None
    candidates: int = 0
    candidate_ids: tuple[str, ...] = field(default=(), repr=False)
    archived_match: bool = False


@dataclass(frozen=True)
class ContactPolicy:
    """Política de contato lida das entidades EXISTENTES (consents/people)."""
    consent_whatsapp: str = "desconhecido"   # concedido|revogado|desconhecido
    do_not_contact: bool = False
    archived: bool = False
