#!/usr/bin/env bash
# SoproLife — M6 Quality Gate Seguro.
#
# Validação local ÚNICA para rodar antes de qualquer commit/push/deploy.
# 100% offline: sem SSH, sem VPS, sem rede, sem systemctl, sem credenciais,
# sem data-private. Não usa `set -e` (não fecha o terminal do usuário):
# acumula falhas, mostra resumo e retorna exit 0 (tudo OK) ou 1 (falhou).
#
# USO:  bash painel-soprolife/scripts/quality-gate-safe.sh
# Docs: painel-soprolife/docs/m6-quality-gate-safe.md

set -u
cd "$(dirname "$0")/../../" || exit 1

FAILS=0
INICIO=$(date +%s)

secao() { echo; echo "── $* ──"; }

# Executa um check; em falha mostra só o final da saída (sem segredos —
# todos os comandos daqui produzem saída segura por construção).
run() {
  local rotulo="$1"; shift
  printf '  %-55s' "$rotulo"
  local saida
  if saida=$("$@" 2>&1); then
    echo "OK"
  else
    echo "FALHOU"
    FAILS=$((FAILS + 1))
    printf '%s\n' "$saida" | tail -12 | sed 's/^/      | /'
  fi
}

echo "══ SoproLife Quality Gate (seguro/offline) — $(date '+%d/%m/%Y %H:%M') ══"

secao "1/10 Sintaxe JavaScript"
run "node --check js/app.js"                 node --check painel-soprolife/js/app.js
run "node --check js/operational-actions.js" node --check painel-soprolife/js/operational-actions.js
run "node --check js/b2b-actions.js"         node --check painel-soprolife/js/b2b-actions.js
run "node --check js/operational-brain.js"   node --check painel-soprolife/js/operational-brain.js
run "node --check js/daily-briefing.js"      node --check painel-soprolife/js/daily-briefing.js
run "node --check js/today-actions.js"       node --check painel-soprolife/js/today-actions.js
run "node --check js/espirometria-financeiro.js" node --check painel-soprolife/js/espirometria-financeiro.js
run "node --check js/marketing-freshness.js" node --check painel-soprolife/js/marketing-freshness.js
run "node --check js/m15-nucleo.js"          node --check painel-soprolife/js/m15-nucleo.js
run "node --check js/m15-datepicker.js"      node --check painel-soprolife/js/m15-datepicker.js
run "node --check js/m15-security.js"        node --check painel-soprolife/js/m15-security.js
run "node --check js/central-cadastros.js"   node --check painel-soprolife/js/central-cadastros.js
run "node --check js/nfse-prontidao.js"      node --check painel-soprolife/js/nfse-prontidao.js
run "node --check test-m67-browser-e2e.js"   node --check painel-soprolife/scripts/test-m67-browser-e2e.js
run "node --check js/identificacao-assistida.js" node --check painel-soprolife/js/identificacao-assistida.js
run "node --check test-m68-browser-e2e.js"   node --check painel-soprolife/scripts/test-m68-browser-e2e.js
run "node --check life-command-center.js"    node --check painel-soprolife/js/life-command-center.js
run "node --check EEG portal" node --check painel-soprolife/nucleo-m15/app/portal/eeg.js
run "node --check EEG browser E2E" node --check painel-soprolife/scripts/test-fase2a-eeg-browser.mjs
run "bash -n deploy-fase2a-eeg-vps.sh" bash -n painel-soprolife/nucleo-m15/scripts/deploy-fase2a-eeg-vps.sh
run "node --check eeg-operacao.js"           node --check painel-soprolife/js/eeg-operacao.js
run "node --check test-fase1-3-life-browser-e2e.js" node --check painel-soprolife/scripts/test-fase1-3-life-browser-e2e.js
run "node --check js/financeiro-conciliacao.js" node --check painel-soprolife/js/financeiro-conciliacao.js
run "node --check js/connect-inbox.js"       node --check painel-soprolife/js/connect-inbox.js
run "node --check test-connect-inbox-browser.cjs" node --check painel-soprolife/scripts/test-connect-inbox-browser.cjs
run "bash -n connect-local-demo.sh"          bash -n painel-soprolife/scripts/connect-local-demo.sh
run "node --check js/profit-panel.js" node --check painel-soprolife/js/profit-panel.js
run "test-profit-panel (histórico sem zeros inventados)" node painel-soprolife/scripts/test-profit-panel.js
run "node --check js/pastore-settlement.js" node --check painel-soprolife/js/pastore-settlement.js
run "node --check js/crm-workspace.js"       node --check painel-soprolife/js/crm-workspace.js
run "node --check js/report-workflow.js"     node --check painel-soprolife/js/report-workflow.js
run "node --check test-m21-browser-e2e.js"   node --check painel-soprolife/scripts/test-m21-browser-e2e.js
run "node --check test-m22-pastore.js"       node --check painel-soprolife/scripts/test-m22-pastore.js
run "node --check test-m24a-report-workflow.js" node --check painel-soprolife/scripts/test-m24a-report-workflow.js
run "node --check test-m25-18-download-e2e.js" node --check painel-soprolife/scripts/test-m25-18-download-e2e.js
run "node --check test-m24a-browser-e2e.js"  node --check painel-soprolife/scripts/test-m24a-browser-e2e.js
run "node --check test-m25-26-fluxo-espirometria.js" node --check painel-soprolife/scripts/test-m25-26-fluxo-espirometria.js
run "node --check test-m26-20-ipanema-render.js" node --check painel-soprolife/scripts/test-m26-20-ipanema-render.js
run "node --check test-m26-30-ordenacao-termos-busca.js" node --check painel-soprolife/scripts/test-m26-30-ordenacao-termos-busca.js
run "node --check test-m26-34-nfse-agrupada-painel.js" node --check painel-soprolife/scripts/test-m26-34-nfse-agrupada-painel.js
run "node --check test-m26-36c-corretiva-cancelada-painel.js" node --check painel-soprolife/scripts/test-m26-36c-corretiva-cancelada-painel.js

secao "2/10 Testes JS (M4 e M5)"
run "SVG locais e interface sem emojis" node painel-soprolife/scripts/test-ui-icons.js
run "auth bootstrap deny by default" node painel-soprolife/scripts/test-auth-bootstrap.js
run "node --check auth browser regression" node --check painel-soprolife/scripts/test-auth-bootstrap-browser.cjs
run "test-operational-actions (M4)" node painel-soprolife/scripts/test-operational-actions.js
run "test-b2b-actions (M5)"         node painel-soprolife/scripts/test-b2b-actions.js
run "test-operational-brain (M8)"   node painel-soprolife/scripts/test-operational-brain.js
run "test-daily-briefing (M9)"      node painel-soprolife/scripts/test-daily-briefing.js
run "test-today-actions (M10)"      node painel-soprolife/scripts/test-today-actions.js
run "test-espirometria-financeiro (M11)" node painel-soprolife/scripts/test-espirometria-financeiro.js
run "test-entrada-dados-ux (M12.1)"      node painel-soprolife/scripts/test-entrada-dados-ux.js
run "test-m15-ui-calendar (M15.4A)"      node painel-soprolife/scripts/test-m15-ui-calendar.js
run "test-m15-go-live (M15.5A)"          node painel-soprolife/scripts/test-m15-go-live.js
run "test-crm-unificado (M19)"           node painel-soprolife/scripts/test-crm-unificado.js
run "test-m20-atendimento (M20)"         node painel-soprolife/scripts/test-m20-atendimento.js
run "test-m21-auth-crm-nav (M21)"        node painel-soprolife/scripts/test-m21-auth-crm-nav.js
run "test-m22-pastore (M22)"              node painel-soprolife/scripts/test-m22-pastore.js
run "test-m24a-report-workflow (M24A)"     node painel-soprolife/scripts/test-m24a-report-workflow.js
run "test-m23-1-pastore-datepicker (M23.1)" node painel-soprolife/scripts/test-m23-1-pastore-datepicker.js
run "test-m25-26-fluxo-espirometria (M25.26)" node painel-soprolife/scripts/test-m25-26-fluxo-espirometria.js
run "test-m67-nfse-prontidao (M67)"       node painel-soprolife/scripts/test-m67-nfse-prontidao.js
run "test-m68-identificacao-assistida (M68)" node painel-soprolife/scripts/test-m68-identificacao-assistida.js
# Hotfix do telefone internacional: trava a máscara brasileira para fora
# do DDI +55. A regressão real (+1 647 238-6290 → "(16) 47238-6290")
# fica barrada no portão, não só na suíte.
run "test-hotfix-telefone-internacional"  node painel-soprolife/scripts/test-hotfix-telefone-internacional.js

secao "3/10 Sintaxe Python"
run "py_compile generate-saude-operacional" python3 -m py_compile painel-soprolife/scripts/generate-saude-operacional.py
run "py_compile test-saude-operacional"     python3 -m py_compile painel-soprolife/scripts/test-saude-operacional.py
run "py_compile read-financeiro-lancamentos" python3 -m py_compile painel-soprolife/scripts/read-financeiro-lancamentos-adc.py
run "py_compile test-financeiro-summary"    python3 -m py_compile painel-soprolife/scripts/test-financeiro-summary.py

secao "4/10 Testes Python (M3 + M14.2)"
run "test-saude-operacional (M3)" python3 painel-soprolife/scripts/test-saude-operacional.py
run "test-financeiro-summary (M14.2)" python3 painel-soprolife/scripts/test-financeiro-summary.py

secao "5/10 Geração segura da Saúde Operacional"
# Escreve apenas o summary gitignored; sem rede, sem ADC, sem data-private.
run "generate --write --check-access-exit 0" \
  python3 painel-soprolife/scripts/generate-saude-operacional.py --write --check-access-exit 0

secao "6/10 JSONs demo commitáveis + summary de saúde"
run "json.tool saude-operacional.json" \
  python3 -m json.tool painel-soprolife/data/saude-operacional.json
run "json.tool cerebro-operacional.json" \
  python3 -m json.tool painel-soprolife/data/cerebro-operacional.json
run "json.tool briefing-diario.json" \
  python3 -m json.tool painel-soprolife/data/briefing-diario.json
run "json.tool saude-operacional-summary.local.json" \
  python3 -m json.tool painel-soprolife/data/saude-operacional-summary.local.json
# Todos os demos commitáveis de data/ (exclui *.local.json, que são gerados):
DEMO_JSON_FALHOU=0
while IFS= read -r f; do
  if ! python3 -m json.tool "$f" >/dev/null 2>&1; then
    echo "      | JSON inválido: $f"
    DEMO_JSON_FALHOU=1
  fi
done < <(find painel-soprolife/data -maxdepth 1 -name '*.json' ! -name '*.local.json')
printf '  %-55s' "demais demos commitáveis (data/*.json)"
if [ "$DEMO_JSON_FALHOU" -eq 0 ]; then echo "OK"; else echo "FALHOU"; FAILS=$((FAILS + 1)); fi

secao "7/10 check-access.sh (auditoria de segurança completa)"
run "check-access.sh" bash painel-soprolife/scripts/check-access.sh

secao "8/10 M14.3A — contratos, guardas estáticas e reconciliação"
run "test-guardas-estaticas (anti-regressão M14.3A)" python3 painel-soprolife/scripts/test-guardas-estaticas.py
run "test-contratos (fail-closed/patch/idempotência)" node painel-soprolife/scripts/test-contratos.js
run "test-writers-comportamentais (writers REAIS c/ mocks)" node painel-soprolife/scripts/test-writers-comportamentais.js
run "test-normalizacao (datas/IDs/enums)" python3 painel-soprolife/scripts/test-normalizacao.py
run "test-reconciliar-historico (estados/privacidade)" python3 painel-soprolife/scripts/test-reconciliar-historico.py
run "test-manual-abas (manifesto → .gs em dia)" python3 painel-soprolife/scripts/test-manual-abas.py
run "generate-manual-abas --check" python3 painel-soprolife/scripts/generate-manual-abas-gs.py --check

secao "8a/10 M23 — PostgreSQL como fonte operacional exclusiva"
run "data_source_mode --self-test (guarda fail-closed)" \
  python3 painel-soprolife/scripts/data_source_mode.py --self-test
run "test-m23-postgres-only (arquitetura sem Sheets)" \
  python3 painel-soprolife/scripts/test-m23-postgres-only.py
run "json.tool data-source-mode.json" \
  python3 -m json.tool painel-soprolife/core/contracts/data-source-mode.json

run "node --check Central de Parcerias" node --check painel-soprolife/js/partnership-center.js
run "node --check browser Parcerias" node --check painel-soprolife/scripts/test-partnership-center-browser.cjs
run "py_compile Central de Parcerias" python3 -m py_compile painel-soprolife/nucleo-m15/app/services/partnership_center.py painel-soprolife/nucleo-m15/app/routers/partnership_center.py
run "node --check Centro de Comando" node --check painel-soprolife/js/command-center.js
run "node --check teste real Centro de Comando" node --check painel-soprolife/scripts/test-command-center-browser.cjs
run "py_compile Centro de Comando" python3 -m py_compile painel-soprolife/nucleo-m15/app/services/command_center.py painel-soprolife/nucleo-m15/app/services/command_search.py painel-soprolife/nucleo-m15/app/routers/command_center.py

secao "8b/10 M14.3A.1 — contrato de frescor operacional (offline, clock injetado)"
run "py_compile eeg (modalidades/fluxo/storage)" python3 -m py_compile painel-soprolife/nucleo-m15/app/services/eeg_results.py painel-soprolife/nucleo-m15/app/services/eeg_modalidades.py painel-soprolife/nucleo-m15/app/services/eeg_flow.py painel-soprolife/nucleo-m15/app/services/eeg_storage.py painel-soprolife/nucleo-m15/app/routers/eeg.py
run "py_compile freshness_contract"        python3 -m py_compile painel-soprolife/scripts/freshness_contract.py
run "py_compile read-marketing-seo-adc"    python3 -m py_compile painel-soprolife/scripts/read-marketing-seo-adc.py
run "test-freshness-contract (Python)"     python3 painel-soprolife/scripts/test-freshness-contract.py
run "test-marketing-freshness (painel JS)" node painel-soprolife/scripts/test-marketing-freshness.js
run "test-systemd-units (sintaxe + sem segredo)" python3 painel-soprolife/scripts/test-systemd-units.py
run "test-command-center proxy cookie/CSRF (M21)" python3 painel-soprolife/scripts/test_command_center_m15_proxy.py
run "test-safe-launchers (local protegido/legado recusado)" python3 painel-soprolife/scripts/test-safe-launchers.py
run "test-fase1-3/2A casca Life + operação EEG" node painel-soprolife/scripts/test-fase1-3-life-command-center.js
run "test-marketing credencial durável (M21)" python3 painel-soprolife/scripts/test-marketing-credencial.py
run "test-marketing janela 60 dias (SC+GA4)" python3 painel-soprolife/scripts/test-marketing-window.py
run "test-marketing páginas públicas/PII" python3 painel-soprolife/scripts/test-marketing-pages-pii.py
run "test-marketing subtítulo da tendência" node painel-soprolife/scripts/test-marketing-trend-subtitle.js
run "test-m26-20-ipanema-pastore (bloco Pastore Ipanema)" \
  python3 painel-soprolife/scripts/test-m26-20-ipanema-pastore.py
run "test-m26-20-ipanema-render (painel JS)" \
  node painel-soprolife/scripts/test-m26-20-ipanema-render.js
run "test-m26-30-ordenacao-termos-busca (painel JS)" \
  node painel-soprolife/scripts/test-m26-30-ordenacao-termos-busca.js
# M26.34 — o painel da NFS-e agrupada: quem pode compor, total só do backend,
# CPF mascarado e nenhum botão que emita o agrupado.
run "test-m26-34-nfse-agrupada-painel (painel JS)" \
  node painel-soprolife/scripts/test-m26-34-nfse-agrupada-painel.js
# M26.36C — a corretiva cuja devolução foi cancelada: fora das filas ativas,
# contadores vindos do servidor e a linha do histórico nomeada pelo que é.
run "test-m26-36c-corretiva-cancelada-painel (painel JS)" \
  node painel-soprolife/scripts/test-m26-36c-corretiva-cancelada-painel.js
run "bash -n soprolife-operational-refresh"  bash -n painel-soprolife/scripts/soprolife-operational-refresh.sh
run "bash -n install-operational-refresh"    bash -n painel-soprolife/scripts/install-operational-refresh.sh
run "bash -n uninstall-operational-refresh"  bash -n painel-soprolife/scripts/uninstall-operational-refresh.sh
run "json.tool freshness-contract.json" \
  python3 -m json.tool painel-soprolife/core/contracts/freshness-contract.json
run "json.tool manual-abas-status.json" \
  python3 -m json.tool painel-soprolife/core/contracts/manual-abas-status.json

secao "8c/10 M14.3A.2 — Apps Script parity (kit offline de publicação)"
run "py_compile apps_script_parity (lib)" \
  env PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile painel-soprolife/scripts/apps_script_parity.py
run "py_compile generate-apps-script-publication-manifest" \
  env PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile painel-soprolife/scripts/generate-apps-script-publication-manifest.py
run "py_compile compare-apps-script-export" \
  env PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile painel-soprolife/scripts/compare-apps-script-export.py
run "py_compile test-apps-script-parity" \
  env PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile painel-soprolife/scripts/test-apps-script-parity.py
run "bash -n prepare-apps-script-publication-pack" \
  bash -n painel-soprolife/scripts/prepare-apps-script-publication-pack.sh
run "json.tool apps-script-publication-manifest.json" \
  python3 -m json.tool painel-soprolife/core/contracts/apps-script-publication-manifest.json
run "json.tool apps-script-remote-export.schema.json" \
  python3 -m json.tool painel-soprolife/core/contracts/apps-script-remote-export.schema.json
run "manifesto --check (Git → manifesto em dia)" \
  env PYTHONDONTWRITEBYTECODE=1 python3 painel-soprolife/scripts/generate-apps-script-publication-manifest.py --check
run "test-apps-script-parity (gerador+comparador+pacote+fixtures+segredos)" \
  env PYTHONDONTWRITEBYTECODE=1 python3 painel-soprolife/scripts/test-apps-script-parity.py

secao "8d/10 M15.5B — ponte de go-live do deploy (offline, rede mockada)"
run "bash -n deploy-producao-vps.sh" \
  bash -n painel-soprolife/nucleo-m15/scripts/deploy-producao-vps.sh
run "bash -n lib-deploy-hardening.sh" \
  bash -n painel-soprolife/nucleo-m15/scripts/lib-deploy-hardening.sh
run "bash -n lib-go-live-gate.sh" \
  bash -n painel-soprolife/nucleo-m15/scripts/lib-go-live-gate.sh
run "bash -n lib-reports-go-live-gate.sh" \
  bash -n painel-soprolife/nucleo-m15/scripts/lib-reports-go-live-gate.sh
run "py_compile go_live_https_gate" \
  env PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile painel-soprolife/nucleo-m15/scripts/go_live_https_gate.py
run "py_compile reports_go_live_gate" \
  env PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile painel-soprolife/nucleo-m15/scripts/reports_go_live_gate.py
run "test-deploy-hardening (M15.3B)" \
  bash painel-soprolife/nucleo-m15/scripts/test-deploy-hardening.sh
run "test-deploy-go-live (M15.5B shell)" \
  bash painel-soprolife/nucleo-m15/scripts/test-deploy-go-live.sh
run "test_go_live_https_gate (M15.5B Python)" \
  env PYTHONDONTWRITEBYTECODE=1 python3 painel-soprolife/nucleo-m15/scripts/test_go_live_https_gate.py
# M26.21 — prova, no mesmo teste, que o servidor continua fechado para quem não
# tem sessão E que os gates de go-live provam o release sem depender disso.
run "py_compile test_m26_21_go_live_auth_compat" \
  env PYTHONDONTWRITEBYTECODE=1 python3 -m py_compile painel-soprolife/nucleo-m15/scripts/test_m26_21_go_live_auth_compat.py
run "test_m26_21_go_live_auth_compat (M26.21)" \
  env PYTHONDONTWRITEBYTECODE=1 python3 painel-soprolife/nucleo-m15/scripts/test_m26_21_go_live_auth_compat.py

secao "9/10 Git — whitespace e guard rails de staging"
run "git diff --check" git diff --check

STAGED=$(git diff --cached --name-only)
if [ -z "$STAGED" ]; then
  echo "  (nada staged — guard rails de staging sem o que checar)"
else
  # NUNCA commitáveis: data-private, *.local.json e nomes com cara de segredo.
  GUARD_FALHOU=0
  while IFS= read -r f; do
    case "$f" in
      painel-soprolife/data-private/*)
        echo "  FALHOU: staged em data-private/: $f"; GUARD_FALHOU=1 ;;
      *.local.json)
        echo "  FALHOU: *.local.json staged: $f"; GUARD_FALHOU=1 ;;
    esac
    if printf '%s' "$f" | grep -qiE 'token|secret|credentials|application_default'; then
      echo "  FALHOU: nome de arquivo suspeito staged: $f"; GUARD_FALHOU=1
    fi
  done <<< "$STAGED"
  if [ "$GUARD_FALHOU" -eq 0 ]; then
    echo "  OK: nenhum arquivo proibido staged ($(printf '%s\n' "$STAGED" | wc -l) arquivo(s))"
  else
    FAILS=$((FAILS + 1))
    echo "  Use: git restore --staged <arquivo>  para tirar do stage."
  fi
fi

secao "10/10 Arquivos modificados (informativo — não bloqueia)"
_ST=$(git status --short)
if [ -z "$_ST" ]; then
  echo "  working tree limpo"
else
  printf '%s\n' "$_ST" | sed 's/^/  /'
fi

echo
echo "══ RESUMO ══"
DURACAO=$(( $(date +%s) - INICIO ))
if [ "$FAILS" -gt 0 ]; then
  echo "  ✗ QUALITY GATE FALHOU — $FAILS check(s) com problema (${DURACAO}s)."
  echo "  Corrigir ANTES de commit/push/deploy."
  exit 1
fi
echo "  ✓ QUALITY GATE PASSOU — todos os checks OK (${DURACAO}s)."
echo "  Liberado para commit (deploy continua exigindo revisão + fluxo da VPS)."
exit 0
