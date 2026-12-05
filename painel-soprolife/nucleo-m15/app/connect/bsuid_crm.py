"""CONNECT-03-B — preparação para contatos só com BSUID no CRM (nada é gravado no CRM).

Contexto (doc oficial Meta): o usuário pode adotar username e ocultar o
telefone; aí o webhook traz só o BSUID. O CRM e o funil legados identificam
por TELEFONE (`person_contacts`, `whatsapp_intakes`). Portanto:

1. Contato só com BSUID NUNCA cria pessoa, contato, lead ou intake — nem
   identidade "provisória" ou fictícia. Ele fica como conversa
   `identity=unknown` no Connect até um humano confirmar uma pessoa EXISTENTE
   (`/conversations/{id}/identity`), como qualquer outra conversa.
2. A ponte do funil (`funnel_bridge`) pula esses eventos e os CONTA
   (`bsuid_only`), para a operação ver o tamanho do buraco antes de decidir.
3. Quando o CRM puder guardar o vínculo, ele guardará só a referência
   pseudonimizada abaixo (HMAC com chave própria do CRM, escopo = conta
   WhatsApp), nunca o BSUID em claro, e só depois de confirmação humana.
   Até lá, esta função é usada apenas para decidir o contrato.

Mudar a regra 1 exige decisão escrita (LGPD: dado novo de identificação).
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac
import re

_BSUID = re.compile(r"^[A-Z]{2,3}(\.ENT)?\.[0-9]{6,30}$|^SIM\.[0-9]{4,20}$")


@dataclass(frozen=True)
class BsuidLinkProposal:
    """O que um vínculo futuro levaria ao CRM: referência opaca + quem confirmou."""
    person_id: str
    bsuid_ref: str
    confirmed_by: str


def crm_bsuid_ref(crm_key: bytes, waba_id: str, bsuid: str) -> str:
    if len(crm_key) < 32 or not _BSUID.fullmatch(bsuid or "") or not re.fullmatch(r"[0-9]{1,40}", waba_id or ""):
        raise ValueError("crm_bsuid_ref_invalid")
    return hmac.new(crm_key, f"crm-bsuid-v1\0{waba_id}\0{bsuid}".encode(), hashlib.sha256).hexdigest()


def propose_link(crm_key: bytes, waba_id: str, bsuid: str, person_id: str, confirmed_by: str) -> BsuidLinkProposal:
    """Só monta a proposta; não grava. Exige pessoa EXISTENTE e humano que confirmou."""
    if not person_id or not confirmed_by:
        raise ValueError("crm_bsuid_link_requires_human_and_person")
    return BsuidLinkProposal(person_id, crm_bsuid_ref(crm_key, waba_id, bsuid), confirmed_by)
