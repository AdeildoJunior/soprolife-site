"""CONNECT-03-A — sequência de ativação do WhatsApp Cloud API (fail-closed).

A ordem é fixa e cada etapa só pode ser liberada por decisão humana registrada
(nova etapa de código + revisão). NESTE build só `simulated` está autorizada:
qualquer outra recusa a montagem do motor, então configurar o número da
Meta por variável de ambiente não liga nada.

1. `meta_test_number` — número de teste da Meta (sandbox do app; só envia a
   até 5 destinatários verificados no painel do app). Prova o contrato real
   de webhook, assinatura, status e erros sem tocar número da empresa.
2. `official_homologation_1775` — homologação ASSISTIDA do número oficial
   +55 21 99890-1775 (único número empresarial do Connect), em coexistência
   com o WhatsApp Business convencional (o app continua no celular; ecos
   chegam por `smb_message_echoes`). Só testadores autorizados (lista
   fechada), atendimento humano, pausa imediata e fallback para o app.
   Elegibilidade da coexistência NÃO presumida: confirmada pela Meta.
3. `production_1775` — operação gradual no mesmo número oficial. Só depois da
   homologação assistida aprovada por escrito, com política de armazenamento,
   modelos aprovados, cobrança configurada e um único caminho de webhook.

Decisão de 07/12/2026: o piloto intermediário no WhatsApp pessoal final 7192
foi ELIMINADO. Não existe etapa nem variável para ele.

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
    Stage("official_homologation_1775", "Homologação assistida do número oficial +55 21 99890-1775", (
        "elegibilidade da coexistência do 1775 confirmada pela Meta (Tech Provider/Solution Partner)",
        "autorização específica e escrita para registrar/conectar o 1775 na Cloud API",
        "lista fechada de testadores autorizados (1 a 5), fora do Git",
        "atendimento só humano; autonomia da Soprana desligada",
        "pausa imediata do canal ensaiada e fallback para o app WhatsApp Business",
        "política escrita de armazenamento de conteúdo e de histórico",
        "assinatura de webhooks só de messages e smb_message_echoes",
        "receptor legado e Connect sem dupla entrada para o mesmo número",
        "modelos utility aprovados no WhatsApp Manager e registrados",
    ), (
        "pausar o canal (controles do RC) — efeito imediato, nada sai",
        "desligar o transporte real (simulated) e reiniciar a API",
        "o app WhatsApp Business continua funcionando no celular (coexistência não depende do Connect)",
        "offboarding da coexistência só por decisão humana na Meta; o histórico nunca foi importado",
        "receptor legado segue disponível como caminho único de metadados",
    )),
    Stage("production_1775", "Operação gradual no número oficial +55 21 99890-1775", (
        "homologação assistida do 1775 aprovada por escrito",
        "autonomia automática continua desligada (exige decisão própria)",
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
