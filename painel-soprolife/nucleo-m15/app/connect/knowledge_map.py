"""CONNECT-SOPRANA-KNOWLEDGE — prontidão de conhecimento, contas e capacidades (só leitura).

Três peças, todas sem rede, sem segredo e sem autoridade de liberação:

1. `transition(settings)` — as três contas (teste Meta, 7192, 1775) lado a lado:
   configurada ou não, código do problema, liberada pelo build ou não, e se
   são INDEPENDENTES (WABA, phone_number_id e número exibido distintos). A
   etapa ativa continua vindo de `M15_CONNECT_WHATSAPP_CLOUD_STAGE`; trocar de
   etapa é só trocar essa variável — cada conta tem variáveis próprias, então
   nenhuma herda identificadores da outra.
2. `history_window(onboarded_at, now)` — a janela ÚNICA de 24 h da
   coexistência para pedir o histórico oficial (erros 2593107/2593108 depois
   dela). Diz o estado, o prazo e o que ainda bloqueia; nunca pede nada à Meta.
3. `CAPABILITIES` — o que a Soprana pode fazer em cada módulo do Centro de
   Comando, reaproveitando rotas, MCP, papéis e aprovações que já existem.
   Nada aqui cria rota de escrita: "rascunho" sempre passa por humano.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .activation import AUTHORIZED_UP_TO, ORDER
from .cloud_config import E164, _DIGITS, PILOT_STAGE, TEST_STAGE, _secret
from .coexistence import HISTORY_IMPORT_ENABLED

PROD_STAGE = "production_1775"
_SUFFIX = {PILOT_STAGE: "7192", PROD_STAGE: "1775"}
HISTORY_WINDOW = timedelta(hours=24)
HISTORY_CLOSING = timedelta(hours=6)


def _ids(s, stage):
    if stage == TEST_STAGE:
        return s.connect_cloud_test_waba_id, s.connect_cloud_test_phone_number_id, s.connect_cloud_test_display_phone
    if stage == PILOT_STAGE:
        return (s.connect_cloud_pilot_waba_id, s.connect_cloud_pilot_phone_number_id,
                _secret(s.connect_cloud_pilot_display_phone))
    return s.connect_cloud_prod_waba_id, s.connect_cloud_prod_phone_number_id, _secret(s.connect_cloud_prod_display_phone)


def _problem(stage, ids):
    if not any(ids):
        return "account_not_configured"
    if not all(ids):
        return "account_config_incomplete"
    waba, pnid, display = ids
    if not (_DIGITS.fullmatch(waba) and _DIGITS.fullmatch(pnid) and E164.fullmatch(display.lstrip("+"))):
        return "account_ids_invalid"
    if stage in _SUFFIX and not display.endswith(_SUFFIX[stage]):
        return "account_number_mismatch"
    return None


def transition(settings) -> dict:
    """Só códigos e booleanos: nenhum identificador sai daqui."""
    stages = (TEST_STAGE, PILOT_STAGE, PROD_STAGE)
    ids = {st: _ids(settings, st) for st in stages}
    limit = ORDER.index(AUTHORIZED_UP_TO)
    accounts, seen = [], {}
    for st in stages:
        problem = _problem(st, ids[st])
        if problem is None:
            for part, value in zip(("waba", "phone_number_id", "display"), ids[st]):
                other = seen.setdefault((part, value.lstrip("+")), st)
                # Teste Meta pode viver na WABA de teste do mesmo app; número nunca é compartilhado.
                if other != st and not (part == "waba" and TEST_STAGE in (st, other)):
                    problem = "account_not_independent"
        accounts.append({"stage": st, "configured": problem is None, "problem": problem,
                         "build_authorized": ORDER.index(st) <= limit})
    return {"active_stage": settings.connect_whatsapp_cloud_stage, "authorized_up_to": AUTHORIZED_UP_TO,
            "accounts": accounts,
            "independent": not any(a["problem"] == "account_not_independent" for a in accounts),
            "switch": "M15_CONNECT_WHATSAPP_CLOUD_STAGE + reinício; cada conta tem variáveis próprias"}


def history_window(onboarded_at: datetime | None, now: datetime | None = None, *, requested: bool = False) -> dict:
    now = now or datetime.now(timezone.utc)
    blocks = []
    if not HISTORY_IMPORT_ENABLED:
        blocks.append("coexistence_history_import_not_authorized")
    if ORDER.index(AUTHORIZED_UP_TO) < ORDER.index(PILOT_STAGE):
        blocks.append("pilot_stage_not_authorized")
    if onboarded_at is None:
        return {"state": "not_onboarded", "deadline": None, "remaining_minutes": None, "blocks": blocks,
                "ready_to_request": False}
    if onboarded_at.tzinfo is None:
        onboarded_at = onboarded_at.replace(tzinfo=timezone.utc)
    deadline = onboarded_at + HISTORY_WINDOW
    left = deadline - now
    if requested:
        state = "requested"
    elif left <= timedelta(0):
        state = "expired"
        blocks.append("history_window_expired_requires_new_onboarding")
    elif left <= HISTORY_CLOSING:
        state = "closing"
    else:
        state = "open"
    return {"state": state, "deadline": deadline.isoformat(),
            "remaining_minutes": max(0, int(left.total_seconds() // 60)), "blocks": blocks,
            "ready_to_request": state in ("open", "closing") and not blocks}


@dataclass(frozen=True)
class Capability:
    module: str
    label: str
    routes: tuple[str, ...]        # rotas EXISTENTES reaproveitadas (prefixo /api/v1)
    role: str                      # papel mínimo já aplicado pela rota
    soprana: str                   # consulta | rascunho | nunca
    approval: str                  # quem aprova o que sai
    data: str                      # agregado | institucional | pessoal | clinico | financeiro
    mcp: str | None = None         # ferramenta do MCP local read-only, se houver
    gap: str | None = None


CAPABILITIES: tuple[Capability, ...] = (
    Capability("connect", "Atendimento (Connect)", ("/connect/inbox", "/connect/metrics"), "operacional",
               "rascunho", "atendente que assumiu a conversa", "pessoal", "connect_metrics"),
    Capability("soprana", "Soprana Intelligence", ("/connect/soprana/overview", "/connect/soprana/facts"),
               "operacional", "consulta", "revisor (médico no clínico) + publicação", "institucional",
               "soprana_public_knowledge"),
    Capability("autonomia", "Autonomia restrita", ("/connect/autonomy/metrics",), "gestor", "rascunho",
               "admin define a política; nasce pausada", "agregado"),
    Capability("crm", "CRM e funil", ("/crm/kpis", "/funil/contatos", "/funil/metricas"), "operacional",
               "consulta", "vínculo de identidade só por ato humano", "pessoal"),
    Capability("agenda", "Agenda canônica", ("/funil/contatos", "/consultas"), "operacional", "rascunho",
               "atendente agenda/remarca na conversa", "pessoal",
               gap="sem ferramenta MCP: leitura de vagas segue só pelo painel"),
    Capability("pessoas", "Cadastro de pessoas", ("/pessoas", "/identidade/candidatos"), "operacional",
               "consulta", "mensagem nunca cria pessoa", "pessoal"),
    Capability("parcerias", "Parcerias e unidades", ("/parcerias/central", "/unidades"), "gestor", "consulta",
               "fatos verificados publicados", "institucional"),
    Capability("espirometria", "Espirometria (operação)", ("/espirometrias/municipios-atendimento",),
               "operacional", "consulta", "fato publicado de municípios atendidos", "institucional"),
    Capability("laudos", "Laudos e assinatura", ("/laudos/estatisticas",), "medico", "nunca",
               "somente médica; Soprana transfere", "clinico"),
    Capability("eeg", "EEGLife", ("/eeg/modalidades", "/eeg/locais"), "operacional", "consulta",
               "can_access_eeg + fatos publicados", "institucional"),
    Capability("financeiro", "Financeiro, repasses e lucro", ("/financeiro/lucro/painel", "/lancamentos"),
               "gestor", "nunca", "fora do atendimento; valores só pelo painel", "financeiro"),
    Capability("pix", "Pix (laboratório)", ("/connect/status",), "admin", "nunca",
               "PSP real bloqueado; cobrança só por humano", "financeiro"),
    Capability("fiscal", "Fiscal / NFS-e", ("/fiscal/status",), "gestor", "nunca", "emissão humana", "financeiro"),
    Capability("marketing", "Marketing & SEO", ("/marketing/refresh-status",), "gestor", "consulta",
               "conteúdo público revisado", "agregado"),
    Capability("comando", "Painel geral e pendências", ("/comando/resumo", "/comando/pendencias"), "leitura",
               "consulta", "somente leitura", "agregado", "system_status"),
    Capability("auditoria", "Auditoria", ("/auditoria",), "admin", "nunca", "trilha sem conteúdo", "agregado"),
)

# Garantias de LGPD que valem para todo o mapa (minimização e aprendizado supervisionado).
PRINCIPLES = (
    "Soprana só consulta o que o papel do usuário já pode ver; não há credencial própria.",
    "Conteúdo de conversa nunca vira conhecimento: proposta é escrita do zero, revisada e apagada ao decidir.",
    "Histórico importado entra lido, sem Soprana, sem rascunho e sem alimentar aprendizado ou funil.",
    "Clínico, financeiro e fiscal: a Soprana transfere; nenhum valor ou laudo sai pela conversa.",
    "MCP local é read-only, loopback e limitado por marca; não expõe pacientes nem finanças.",
)


def capabilities() -> dict:
    from .copilot import TOOLS
    return {"contexts": {
                "externo": "Atendimento a contatos: só conhecimento publicado e os modos desta tabela.",
                "interno": "Copiloto do funcionário: ferramentas abaixo, com as permissões de quem está logado; "
                           "nada é gravado sem confirmação humana."},
            "copilot_tools": [{"name": t.name, "module": t.module, "kind": t.kind, "role": t.role} for t in TOOLS],
            "modules": [{**c.__dict__, "routes": list(c.routes)} for c in CAPABILITIES],
            "principles": list(PRINCIPLES),
            "gaps": [{"module": c.module, "gap": c.gap} for c in CAPABILITIES if c.gap]}


def readiness(settings, now: datetime | None = None) -> dict:
    return {"transition": transition(settings),
            "history_window": history_window(settings.connect_coexistence_onboarded_at, now),
            "capabilities": capabilities()}
