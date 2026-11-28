#!/usr/bin/env bash
# CONNECT-02-B — caixa de entrada do SoproLife Connect em ambiente LOCAL e
# SINTÉTICO, para experimentação. Nada aqui toca VPS, Meta, LLM ou dado real.
#
#   M15_TEST_PYTHON=/caminho/do/venv/bin/python \
#     bash painel-soprolife/scripts/connect-local-demo.sh [pasta-de-trabalho]
#
# - banco SQLite descartável na pasta de trabalho (padrão: mktemp);
# - chaves HMAC/conteúdo aleatórias, geradas aqui, num arquivo 0600 dessa pasta;
# - API em 127.0.0.1:${CONNECT_DEMO_API_PORT:-18015} e painel em
#   http://127.0.0.1:${CONNECT_DEMO_PANEL_PORT:-18765}/painel-soprolife/
# - usuários sintéticos: admin/gestor/operacional @connect.local, com a senha
#   em CONNECT_DEMO_SENHA (padrão de demonstração abaixo; só loopback).
# Ctrl-C encerra a API e o proxy. A pasta fica para inspeção; apague à vontade.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$PWD
CORE=$ROOT/painel-soprolife/nucleo-m15
PY=${M15_TEST_PYTHON:?defina M15_TEST_PYTHON com o python do venv do núcleo}
WORK=${1:-$(mktemp -d "${TMPDIR:-/tmp}/connect-demo-XXXXXX")}
mkdir -p "$WORK" && chmod 700 "$WORK"
API_PORT=${CONNECT_DEMO_API_PORT:-18015}
PANEL_PORT=${CONNECT_DEMO_PANEL_PORT:-18765}
SENHA=${CONNECT_DEMO_SENHA:-connect-demo-sintetica-123}

ENVFILE=$WORK/connect-demo.env
if [ ! -f "$ENVFILE" ]; then
  umask 077
  "$PY" - > "$ENVFILE" <<'EOF'
import base64, os, secrets
print("M15_AUTH_SECRET=" + secrets.token_urlsafe(48))
print("M15_CONNECT_SIM_SECRET=" + secrets.token_urlsafe(24))
print("M15_CONNECT_IDENTITY_KEY=" + secrets.token_urlsafe(48))
print("M15_CONNECT_CONTENT_KEYS=v1:" + base64.b64encode(os.urandom(32)).decode())
EOF
fi
set -a; . "$ENVFILE"; set +a
export M15_ENV=dev M15_CONNECT_ENABLED=true M15_CONNECT_CONTENT_KEY_ACTIVE=v1 \
       M15_DATABASE_URL="sqlite:///$WORK/connect-demo.db" M15_API_HOST=127.0.0.1 M15_API_PORT=$API_PORT \
       M15_SESSION_COOKIE_PATH=/painel-soprolife PYTHONDONTWRITEBYTECODE=1 \
       M15_CONNECT_OUTBOX_WORKER=true M15_CONNECT_SOPRANA_KB_SOURCE=published \
       M15_CONNECT_SOPRANA_LLM_PROVIDER=mock

cd "$CORE"
if [ ! -f "$WORK/connect-demo.db" ]; then
  "$(dirname "$PY")/alembic" upgrade head >/dev/null
  for papel in admin gestor operacional medico; do
    M15_NOVA_SENHA=$SENHA "$PY" -m app.cli criar-usuario --email "$papel@connect.local" \
      --nome "Atendente Sintético ($papel)" --papel "$papel" >/dev/null
  done
  # CONNECT-05-B: a base publicada vem ANTES das conversas, para os rascunhos já saírem dela.
  "$PY" scripts/soprana_seed_sintetico.py --autor gestor@connect.local --aprovador admin@connect.local \
    --medico medico@connect.local
  "$PY" scripts/connect_seed_sintetico.py
  "$PY" scripts/connect_seed_cloud_sintetico.py
fi

pids=()
cleanup() { for p in "${pids[@]}"; do kill "$p" 2>/dev/null || true; done; }
trap cleanup EXIT INT TERM
"$PY" -m app.serve > "$WORK/api.log" 2>&1 & pids+=($!)
cd "$ROOT"
SOPROLIFE_PANEL_HOST=127.0.0.1 SOPROLIFE_PANEL_PORT=$PANEL_PORT \
SOPROLIFE_M15_UPSTREAM="http://127.0.0.1:$API_PORT/api/v1" \
  python3 painel-soprolife/scripts/command-center-local-server.py > "$WORK/panel.log" 2>&1 & pids+=($!)

for _ in $(seq 1 100); do
  curl -fsS "http://127.0.0.1:$PANEL_PORT/painel-soprolife/api/m15/health" >/dev/null 2>&1 && break
  sleep 0.2
done
cat <<EOF

SoproLife Connect — demonstração LOCAL com dados fictícios
  URL:     http://127.0.0.1:$PANEL_PORT/painel-soprolife/   (menu: Connect)
  Logins:  operacional@connect.local · gestor@connect.local · admin@connect.local
  Senha:   a de CONNECT_DEMO_SENHA (padrão de demonstração no script)
  Pasta:   $WORK
Respostas são SIMULADAS. Ctrl-C para encerrar.
EOF
wait
