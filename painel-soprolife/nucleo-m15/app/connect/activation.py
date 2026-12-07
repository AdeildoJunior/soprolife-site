"""CONNECT-03-A — sequência de ativação do WhatsApp Cloud API (fail-closed).

A ordem é fixa e cada etapa só pode ser liberada por decisão humana registrada
(nova etapa de código + revisão). NESTE build só `simulated` está autorizada:
qualquer outra recusa a montagem do motor, então configurar o número da
Meta por variável de ambiente não liga nada.

1. `meta_test_number` — número de teste da Meta (sandbox do app; só envia a
   até 5 destinatários verificados no painel do app). Prova o contrato real
   de webhook, assinatura, status e erros sem tocar número da empresa.
2. `pilot_business_7192` — piloto no WhatsApp Business final 7192, em
   coexistência (o app continua no celular; ecos chegam por
   `smb_message_echoes`). Exige onboarding por parceiro (Tech Provider /
   Solution Partner) — elegibilidade NÃO presumida.
3. `production_1775` — produção no WhatsApp do Faustino, final 1775. Só depois
   do piloto aprovado, com política de armazenamento escrita, modelos
   aprovados, cobrança configurada e o receptor legado desligado para esse
   número (um único caminho de webhook por número).

Nenhuma etapa conecta, migra ou altera número: isso é feito por humano na
Meta. O código só RECUSA o que não foi liberado.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Stage:
    name: str
    label: str
    requires: tuple[str, ...]
    rollback: tuple[str, ...] = ()


STAGES: tuple[Stage, ...] = (
    Stage("simulated", "Transporte HTTP simulado (sem rede, sem Meta)", (),
          ("M15_CONNECT_ENABLED=false (padrão) desliga tudo; nada externo a desfazer",)),
    Stage("meta_test_number", "Número de teste da Meta", (
        "app Meta com caso de uso WhatsApp, em modo desenvolvimento",
        "token de usuário do sistema fora do Git, de argv e de log",
        "callback HTTPS público com X-Hub-Signature-256 validado",
        "destinatários de teste verificados no painel do app",
        "revisão humana desta etapa e do relatório da anterior",
        "M15_CONNECT_CLOUD_TRANSPORT=graph_http e configuração do número de teste validada (cloud_config)",
        "AUTHORIZED_UP_TO = 'meta_test_number' numa etapa de código revisada",
    ), (
        "M15_CONNECT_CLOUD_TRANSPORT=simulated e reiniciar a API (o cliente real deixa de existir)",
        "remover a assinatura do callback no painel do app Meta (ação humana)",
        "revogar o token de usuário do sistema se houver suspeita de exposição",
        "entregas 'uncertain' ficam para decisão humana; nada é reenviado sozinho",
    )),
    Stage("pilot_business_7192", "Piloto no WhatsApp Business final 7192 (coexistência)", (
        "onboarding de coexistência por Tech Provider/Solution Partner confirmado na Meta",
        "política escrita de armazenamento de conteúdo e de histórico",
        "assinatura de webhooks só de messages e smb_message_echoes",
        "receptor legado e Connect sem dupla entrada para o mesmo número",
        "modelos utility aprovados no WhatsApp Manager e registrados",
    ), (
        "desligar o transporte real (simulated) e reiniciar a API",
        "o app WhatsApp Business continua funcionando no celular (coexistência não depende do Connect)",
        "offboarding da coexistência só por decisão humana na Meta; o histórico nunca foi importado",
        "receptor legado segue disponível como caminho único de metadados",
    )),
    Stage("production_1775", "Produção no WhatsApp do Faustino, final 1775", (
        "piloto 7192 aprovado por escrito",
        "método de pagamento e limites de mensagens conferidos",
        "M15_CONNECT_ENABLED em produção autorizado por escrito",
        "plano de rollback e desligamento do caminho legado do número",
    ), (
        "desligar o transporte real e reapontar o webhook para o receptor legado (ação humana na Meta)",
        "manter o outbox: entregas pendentes não somem e não são reenviadas sem humano",
        "M15_CONNECT_ENABLED=false em produção se o problema for no Connect",
    )),
)
ORDER = tuple(s.name for s in STAGES)
# Até onde ESTE build vai. Avançar exige mudar esta constante numa etapa revisada.
AUTHORIZED_UP_TO = "meta_test_number"


class ActivationRefused(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def assert_stage(stage: str, *, env: str) -> Stage:
    if stage not in ORDER:
        raise ActivationRefused("cloud_stage_unknown")
    if env == "prod":
        raise ActivationRefused("cloud_refused_in_prod")
    if ORDER.index(stage) > ORDER.index(AUTHORIZED_UP_TO):
        raise ActivationRefused("cloud_stage_not_authorized")
    return STAGES[ORDER.index(stage)]


def plan() -> list[dict]:
    limit = ORDER.index(AUTHORIZED_UP_TO)
    return [{"stage": s.name, "label": s.label, "authorized": i <= limit, "requires": list(s.requires),
             "rollback": list(s.rollback)} for i, s in enumerate(STAGES)]
