#!/usr/bin/env bash
# CONNECT-INTEGRATION-02/RC-02 — demonstração LOCAL UNIFICADA e SINTÉTICA:
# WhatsApp (simulação + Cloud API simulada), Instagram Direct e chat dos sites
# (laboratório 08-B), Pix de laboratório (painel, exceções e workers controlados;
# CONNECT-INTEGRATION-03), Soprana com base publicada e redação assistida (provedor
# `mock`), e a aplicação comercial 07-A (CRM, agenda e recuperação) — tudo sobre
# um PostgreSQL EFÊMERO em contêiner (tmpfs, só loopback). Nada toca VPS, Meta,
# LLM real, contas reais ou dados reais; produção continua bloqueada.
#
#   M15_TEST_PYTHON=/caminho/do/venv/bin/python \
#     bash painel-soprolife/scripts/connect-unified-demo.sh [pasta-de-trabalho]
#
# Portas (loopback): API ${CONNECT_DEMO_API_PORT:-18016}, painel ${CONNECT_DEMO_PANEL_PORT:-18766},
# comercial ${CONNECT_DEMO_COMMERCIAL_PORT:-18017}, PostgreSQL ${CONNECT_DEMO_PG_PORT:-55450}.
# Ctrl-C encerra os processos E remove o contêiner do banco.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$PWD
CORE=$ROOT/painel-soprolife/nucleo-m15
PY=${M15_TEST_PYTHON:?defina M15_TEST_PYTHON com o python do venv do núcleo}
WORK=${1:-$(mktemp -d "${TMPDIR:-/tmp}/connect-unified-XXXXXX")}
mkdir -p "$WORK" && chmod 700 "$WORK"
API_PORT=${CONNECT_DEMO_API_PORT:-18016}
PANEL_PORT=${CONNECT_DEMO_PANEL_PORT:-18766}
COMMERCIAL_PORT=${CONNECT_DEMO_COMMERCIAL_PORT:-18017}
PG_PORT=${CONNECT_DEMO_PG_PORT:-55450}
# CONNECT-UX-FINAL — nome configurável: uma 2ª instância (desenvolvimento) não derruba o banco da demo no ar.
PG_NAME=${CONNECT_DEMO_PG_NAME:-connect-unified-demo-pg}
# RC-02 — acesso privado: senha aleatória por execução, gravada só na pasta 0700 da demo
# (ou a definida em CONNECT_DEMO_SENHA). Tudo escuta em 127.0.0.1: só este computador acessa.
SENHA=${CONNECT_DEMO_SENHA:-}
TOOL=$(command -v podman || command -v docker) || { echo "precisa de podman ou docker"; exit 2; }

umask 077
ENVFILE=$WORK/connect-demo.env
if [ ! -f "$ENVFILE" ]; then
  "$PY" - > "$ENVFILE" <<'EOF'
import base64, os, secrets
print("M15_AUTH_SECRET=" + secrets.token_urlsafe(48))
print("M15_CONNECT_SIM_SECRET=" + secrets.token_urlsafe(32))
print("M15_CONNECT_IDENTITY_KEY=" + secrets.token_urlsafe(48))
print("M15_CONNECT_CONTENT_KEYS=v1:" + base64.b64encode(os.urandom(32)).decode())
print("DEMO_PG_PASSWORD=" + secrets.token_hex(16))
print("M15_PIX_LAB_SIGNING_KEY=" + secrets.token_urlsafe(48))
EOF
fi
set -a; . "$ENVFILE"; set +a
if [ -z "$SENHA" ]; then
  [ -f "$WORK/senha-demo.txt" ] || "$PY" -c "import secrets; print(secrets.token_urlsafe(18))" > "$WORK/senha-demo.txt"
  SENHA=$(cat "$WORK/senha-demo.txt")
fi
DB_URL="postgresql+psycopg://connect:${DEMO_PG_PASSWORD}@127.0.0.1:${PG_PORT}/connect"
PIX_URL="postgresql+psycopg://connect:${DEMO_PG_PASSWORD}@127.0.0.1:${PG_PORT}/pix_lab_demo"

pids=()
cleanup() {
  for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done
  "$TOOL" rm -f "$PG_NAME" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM
"$TOOL" rm -f "$PG_NAME" >/dev/null 2>&1 || true
"$TOOL" run -d --name "$PG_NAME" -e POSTGRES_USER=connect -e POSTGRES_DB=connect \
  -e POSTGRES_PASSWORD="$DEMO_PG_PASSWORD" -p "127.0.0.1:$PG_PORT:5432" \
  --tmpfs /var/lib/postgresql/data:rw docker.io/library/postgres:16-alpine >/dev/null
for _ in $(seq 1 60); do "$TOOL" exec "$PG_NAME" pg_isready -U connect >/dev/null 2>&1 && break; sleep 0.5; done
sleep 1

export M15_ENV=dev M15_CONNECT_ENABLED=true M15_CONNECT_CONTENT_KEY_ACTIVE=v1 \
       M15_CONNECT_PERSISTENCE=database M15_DATABASE_URL="$DB_URL" \
       M15_API_HOST=127.0.0.1 M15_API_PORT=$API_PORT \
       M15_SESSION_COOKIE_PATH=/painel-soprolife PYTHONDONTWRITEBYTECODE=1 \
       M15_CONNECT_OUTBOX_WORKER=true M15_CONNECT_SOPRANA_KB_SOURCE=published \
       M15_CONNECT_SOPRANA_LLM_PROVIDER=mock M15_CONNECT_OMNICHANNEL_LAB=true \
       M15_COMMERCIAL_LAB_DATABASE_URL="$DB_URL" \
       M15_CONNECT_PIX_LAB=true M15_PIX_LAB_DATABASE_URL="$PIX_URL" M15_PIX_LAB_WORKERS=true \
       M15_CONNECT_RC_CONTROLS=true \
       M15_CONNECT_INBOX_PREVIEW=true M15_CONNECT_SOPRANA_AUTONOMY=true \
       M15_CONNECT_PRIVACY_ONBOARDING=true M15_CONNECT_SOPRANA_COPILOT_INTERPRETER=mock \
       M15_CONNECT_WEBCHAT_WIDGET=true M15_CONNECT_SOPRANA_LLM_PAUSE_FILE="$WORK/soprana-llm.PAUSADO" \
       M15_CONNECT_WEBCHAT_DEMO_ORIGINS="http://127.0.0.1:$PANEL_PORT,http://localhost:$PANEL_PORT${CONNECT_DEMO_WEBCHAT_ORIGIN:+,$CONNECT_DEMO_WEBCHAT_ORIGIN}"
# PILOT-FINAL-01 — Instagram e chat do site pelos adaptadores REAIS (transporte simulado): o
# chat do site abre em /painel-soprolife/connect-chat-demo.html; a IA tem pausa imediata (arquivo).
# SOPRANA-OPERATIONAL-01 — copiloto com intérprete mock (consumo por finalidade visível; nada externo).
# CONNECT-PRIVACY-03 — primeiro atendimento com privacidade ligado na demo (simulação; recusado em prod).
# CONNECT-UX-FINAL — prévia da fila LIGADA só na demo sintética (em produção é decisão do controlador).
# CONSOLIDATION — autonomia restrita disponível na demo (nasce PAUSADA por canal; admin ativa na Soprana).
# CONNECT-DEMO-MOBILE — servida por HTTPS (Tailscale Serve): cookie de sessão com Secure.
[ "${CONNECT_DEMO_HTTPS:-0}" = "1" ] && export M15_SESSION_COOKIE_SECURE=true

cd "$CORE"
"$(dirname "$PY")/alembic" upgrade head >/dev/null
"$TOOL" exec -i "$PG_NAME" psql -q -U connect -d connect < app/connect/omnichannel_lab/schema.sql
"$PY" -m app.connect.commercial_lab --install
# CONNECT-RC-02 — controles de canal do RC ligados: conta sem linha = pausada; a demo abre as
# contas sintéticas (o painel "Saúde operacional" mostra o modo de cada uma).
"$PY" scripts/connect_rc_channels_sintetico.py active
for papel in admin gestor operacional medico; do
  M15_NOVA_SENHA=$SENHA "$PY" -m app.cli criar-usuario --email "$papel@connect.local" \
    --nome "Atendente Sintético ($papel)" --papel "$papel" >/dev/null
done
"$PY" scripts/soprana_seed_sintetico.py --autor gestor@connect.local --aprovador admin@connect.local \
  --medico medico@connect.local
"$PY" scripts/connect_seed_sintetico.py
"$PY" scripts/connect_seed_cloud_sintetico.py
"$PY" scripts/connect_seed_omnichannel_sintetico.py
"$PY" scripts/connect_seed_comercial_sintetico.py
# CONNECT-INTEGRATION-03 — Pix de laboratório: banco PRÓPRIO pix_lab_demo (mesmo contêiner).
"$TOOL" exec "$PG_NAME" psql -q -U connect -d connect -c "CREATE DATABASE pix_lab_demo" >/dev/null
M15_DATABASE_URL="$PIX_URL" "$(dirname "$PY")/alembic" upgrade head >/dev/null
"$PY" scripts/pix_lab_seed_sintetico.py --preparador operacional@connect.local --aprovador gestor@connect.local

"$PY" -m app.serve > "$WORK/api.log" 2>&1 & pids+=($!)
"$PY" -m app.connect.commercial_lab --port "$COMMERCIAL_PORT" > "$WORK/commercial.log" 2>&1 & pids+=($!)
# Laço do worker Pix: nasce PAUSADO (o painel retoma); um executor por vez.
"$PY" -m app.pix_lab.worker --loop --interval 15 > "$WORK/pix-worker.log" 2>&1 & pids+=($!)
cd "$ROOT"
SOPROLIFE_PANEL_HOST=127.0.0.1 SOPROLIFE_PANEL_PORT=$PANEL_PORT \
SOPROLIFE_M15_UPSTREAM="http://127.0.0.1:$API_PORT/api/v1" \
  python3 painel-soprolife/scripts/command-center-local-server.py > "$WORK/panel.log" 2>&1 & pids+=($!)
for _ in $(seq 1 100); do
  curl -fsS "http://127.0.0.1:$PANEL_PORT/painel-soprolife/api/m15/health" >/dev/null 2>&1 && break
  sleep 0.2
done
cat <<EOF

SoproLife Connect — demonstração UNIFICADA, LOCAL e SINTÉTICA
  Painel:     http://127.0.0.1:$PANEL_PORT/painel-soprolife/   (Connect · Soprana Intelligence)
  Comercial:  http://127.0.0.1:$COMMERCIAL_PORT/   (API 07-A; exige token de operador)
  Canais:     WhatsApp (simulado), Instagram Direct e chat dos sites (adaptadores reais, transporte simulado)
  Chat site:  http://127.0.0.1:$PANEL_PORT/painel-soprolife/connect-chat-demo.html   (widget de teste)
  Integrações: Connect · Saúde operacional › Integrações (estado, pendências, pausa da IA)
  Governança: Connect · Privacidade › Decisões institucionais (rascunho + aprovação humana)
  Soprana:    base publicada + redação assistida (provedor mock; nada externo)
  Pix (lab):  Connect · Pix · laboratório — exceções, aprovação por outra pessoa, workers pausados (PSP simulado, NÃO PAGÁVEL)
  Saúde:      Connect · Saúde operacional — estado real, alertas com runbook e ensaio de alertas SIMULADOS (gestor/admin)
  Logins:     operacional · gestor · admin · medico  @connect.local
  Senha:      cat $WORK/senha-demo.txt   (aleatória desta execução; ou a de CONNECT_DEMO_SENHA)
  Acesso:     só por este computador (127.0.0.1); nenhuma porta exposta na rede
  Banco:      PostgreSQL efêmero $PG_NAME em 127.0.0.1:$PG_PORT (removido ao sair)
  Pasta:      $WORK
Respostas e disparos são SIMULADOS. Ctrl-C para encerrar.
EOF
wait
