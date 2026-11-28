#!/usr/bin/env bash
# CONNECT-RC-02 — ensaio DESCARTÁVEL de backup, restauração e rollback do Connect.
#
#   M15_TEST_PYTHON=/caminho/do/venv/bin/python bash painel-soprolife/scripts/connect-rc-drill.sh
#
# Sobe um PostgreSQL 16 próprio em contêiner (tmpfs, só loopback, senha aleatória), aplica as
# migrations até o head, semeia conversas SINTÉTICAS e um controle de canal pausado, e então:
#   B1  pg_dump --format=custom + sha256 + pg_restore --list
#   B2  restauração num banco novo: contagem de TODAS as tabelas e alembic_version idênticas
#   B3  livro de eliminações exportado e reaplicado após a restauração
#   RB1 rollback de APLICAÇÃO: o código anterior ao RC-SECURITY (25bd1b4) sobe sobre o schema novo
#       e responde health — mas NÃO conhece os controles de canal (pausa por canal deixa de valer)
#   RB2 rollback de SCHEMA: downgrade recusado enquanto houver controle de canal persistido
# No fim remove o contêiner e as pastas. Nada sai da máquina; nenhum dado real.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT=$PWD
CORE=$ROOT/painel-soprolife/nucleo-m15
PY=${M15_TEST_PYTHON:?defina M15_TEST_PYTHON com o python do venv do núcleo}
TOOL=$(command -v podman || command -v docker) || { echo "precisa de podman ou docker"; exit 2; }
PREV=${CONNECT_DRILL_PREVIOUS:-25bd1b4}
NAME=connect-rc-drill-$$
WORK=$(mktemp -d "${TMPDIR:-/tmp}/connect-rc-drill-XXXXXX"); chmod 700 "$WORK"
umask 077
cleanup() { [ -n "${API_PID:-}" ] && kill "$API_PID" 2>/dev/null || true; "$TOOL" rm -f "$NAME" >/dev/null 2>&1 || true; rm -rf "$WORK"; }
trap cleanup EXIT INT TERM
step() { printf '\n== %s\n' "$*"; }
ok() { printf '   ok: %s\n' "$*"; }

PW=$("$PY" -c "import secrets; print(secrets.token_hex(16))")
PORT=$("$PY" -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
"$TOOL" run -d --name "$NAME" -e POSTGRES_USER=connect -e POSTGRES_DB=connect -e POSTGRES_PASSWORD="$PW" \
  -p "127.0.0.1:$PORT:5432" --tmpfs /var/lib/postgresql/data:rw docker.io/library/postgres:16-alpine >/dev/null
for _ in $(seq 1 60); do "$TOOL" exec "$NAME" pg_isready -U connect >/dev/null 2>&1 && break; sleep 0.5; done; sleep 1
psql() { "$TOOL" exec -i "$NAME" psql -v ON_ERROR_STOP=1 -qAt -U connect "$@"; }
url() { printf 'postgresql+psycopg://connect:%s@127.0.0.1:%s/%s' "$PW" "$PORT" "$1"; }
export M15_ENV=dev PYTHONDONTWRITEBYTECODE=1 M15_CONNECT_ENABLED=true M15_CONNECT_PERSISTENCE=database \
       M15_CONNECT_CONTENT_KEY_ACTIVE=v1
eval "$("$PY" - <<'EOF'
import base64, os, secrets
print("export M15_AUTH_SECRET=" + secrets.token_urlsafe(48))
print("export M15_CONNECT_SIM_SECRET=" + secrets.token_urlsafe(32))
print("export M15_CONNECT_IDENTITY_KEY=" + secrets.token_urlsafe(48))
print("export M15_CONNECT_CONTENT_KEYS=v1:" + base64.b64encode(os.urandom(32)).decode())
EOF
)"
counts() {  # tabela=linhas, ordenado (só contagens; nenhum conteúdo)
  psql -d "$1" -c "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY 1" | while read -r t; do
    printf '%s=%s\n' "$t" "$(psql -d "$1" -c "SELECT count(*) FROM \"$t\"" </dev/null)"; done
}

step "Preparo: migrations até o head, semente sintética, canal pausado"
cd "$CORE"
export M15_DATABASE_URL; M15_DATABASE_URL=$(url connect)
"$(dirname "$PY")/alembic" upgrade head >/dev/null 2>&1
HEAD=$(psql -d connect -c "SELECT version_num FROM alembic_version")
"$PY" scripts/connect_seed_sintetico.py >/dev/null
psql -d connect -c "INSERT INTO connect_channel_controls VALUES ('soprolife','whatsapp','sim-soprolife-wa','paused')"
CONV=$(psql -d connect -c "SELECT count(*) FROM connect_conversations")
ok "head $HEAD; $CONV conversas sintéticas; whatsapp pausado"

step "B1 backup (pg_dump custom + sha256 + pg_restore --list)"
"$TOOL" exec "$NAME" sh -c "pg_dump -U connect -Fc -d connect -f /tmp/connect.dump && pg_restore --list /tmp/connect.dump >/dev/null"
SHA=$("$TOOL" exec "$NAME" sha256sum /tmp/connect.dump | cut -c1-16)
ok "dump válido, sha256 $SHA…"

step "B3a livro de eliminações (exportado fora do banco)"
CID=$(psql -d connect -c "SELECT id FROM connect_conversations WHERE tenant='soprolife' ORDER BY created_at LIMIT 1")
"$PY" - "$CID" <<'EOF'
import sys
from app.config import get_settings
from app.connect import build_simulation
from app.connect.crypto import keyring_from_settings
from app.connect.store import SqlStore
from app.db import get_sessionmaker
s = get_settings()
with get_sessionmaker()() as db:
    engine = build_simulation(s.connect_sim_secret.get_secret_value().encode(),
                              s.connect_identity_key.get_secret_value().encode()).with_store(
        SqlStore(db, keyring_from_settings(s)))
    engine.erase_contact("soprolife", sys.argv[1], None)
EOF
"$PY" -m app.cli connect exportar-eliminacoes "$WORK/ledger.json" >/dev/null
ok "1 eliminação DEPOIS do backup, registrada no livro ($(wc -c < "$WORK/ledger.json") bytes)"

step "B2 restauração num banco novo + B3b reaplicar eliminações"
psql -d connect -c "CREATE DATABASE connect_restore"
"$TOOL" exec "$NAME" pg_restore -U connect -d connect_restore --exit-on-error /tmp/connect.dump
counts connect_restore > "$WORK/restored.txt"
psql -d connect_restore -c "SELECT version_num FROM alembic_version" | grep -qx "$HEAD"
ERASED_BEFORE=$(psql -d connect_restore -c "SELECT count(*) FROM connect_conversations WHERE id='$CID' AND erased_at IS NOT NULL")
M15_DATABASE_URL=$(url connect_restore) "$PY" -m app.cli connect reaplicar-eliminacoes "$WORK/ledger.json" >/dev/null
psql -d connect_restore -c "SELECT count(*) FROM connect_conversations WHERE id='$CID' AND erased_at IS NULL" | grep -qx 0
ok "restaurado com head $HEAD; conversa eliminada depois do backup: $ERASED_BEFORE eliminada no dump, reaplicada pelo livro"
"$TOOL" exec "$NAME" sh -c "createdb -U connect connect_check && pg_restore -U connect -d connect_check --exit-on-error /tmp/connect.dump"
counts connect_check > "$WORK/check.txt"
cmp -s "$WORK/restored.txt" "$WORK/check.txt" || { echo "contagens divergentes"; exit 1; }
ok "duas restaurações do mesmo dump com contagens idênticas em $(wc -l < "$WORK/check.txt") tabelas"

step "RB1 rollback de aplicação: código $PREV sobre o schema $HEAD"
mkdir -p "$WORK/prev" && git -C "$ROOT" archive "$PREV" painel-soprolife/nucleo-m15 | tar -x -C "$WORK/prev"
API_PORT=$("$PY" -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1]); s.close()")
( cd "$WORK/prev/painel-soprolife/nucleo-m15" && M15_DATABASE_URL=$(url connect_restore) M15_API_HOST=127.0.0.1 \
    M15_API_PORT=$API_PORT exec "$PY" -m app.serve ) > "$WORK/prev-api.log" 2>&1 & API_PID=$!
for _ in $(seq 1 100); do curl -fsS "http://127.0.0.1:$API_PORT/api/v1/health" >/dev/null 2>&1 && break; sleep 0.2; done
curl -fsS "http://127.0.0.1:$API_PORT/api/v1/health" | grep -q '"banco":"ok"' \
  || { echo "API anterior não respondeu:"; tail -15 "$WORK/prev-api.log" | cut -c1-200; exit 1; }
PREV_KNOWS=$({ grep -rl "connect_channel_controls" "$WORK/prev/painel-soprolife/nucleo-m15/app" || true; } | wc -l)
kill "$API_PID"; API_PID=
ok "API do $PREV no ar sobre o schema novo (health ok, banco ok)"
[ "$PREV_KNOWS" = "0" ] && ok "ATENÇÃO: o $PREV não lê connect_channel_controls — após rollback, desligar canal por flag (D1/D2), não por modo"

step "RB2 rollback de schema: downgrade com controle de canal persistido"
if M15_DATABASE_URL=$(url connect_restore) "$(dirname "$PY")/alembic" downgrade c271127llm >"$WORK/down.log" 2>&1; then
  echo "downgrade NÃO deveria passar com canal pausado persistido"; exit 1
fi
grep -q "preserve channel controls" "$WORK/down.log"
psql -d connect_restore -c "SELECT version_num FROM alembic_version" | grep -qx "$HEAD"
psql -d connect_restore -c "SELECT mode FROM connect_channel_controls" | grep -qx paused
ok "downgrade recusado; head e pausa preservados"

printf '\nENSAIO CONCLUÍDO — backup, restauração, livro de eliminações e rollback (aplicação e schema).\n'
