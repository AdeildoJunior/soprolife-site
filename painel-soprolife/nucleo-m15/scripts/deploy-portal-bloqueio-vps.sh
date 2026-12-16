#!/usr/bin/env bash
# Release isolada: bloqueio progressivo do portal de resultados.
# Só portal + API interna. Sem Connect, Soprana, Central de Privacidade,
# nginx, units, EnvironmentFile, painel ou fiscal.
#
#   deploy-portal-bloqueio-vps.sh verificar <HEAD revisado>   (só leitura)
#   deploy-portal-bloqueio-vps.sh implantar <HEAD revisado>
#   deploy-portal-bloqueio-vps.sh rollback                    (código; preserva bloqueios)
#   deploy-portal-bloqueio-vps.sh rollback-total              (código + coluna)
#
# Falha depois da primeira mutação volta sozinha ao código anterior. A coluna
# nova fica: o código anterior convive com ela (default no servidor).
set -Eeuo pipefail
umask 077

ACAO="${1:-}"
ALVO="${2:-}"
readonly ANTERIOR=7e40871bf0cecaa22e75fc23707faafb9c0ba1e2
readonly SCHEMA_ANTERIOR=y261209tec
readonly SCHEMA_NOVO=z261214blq
ROOT="${SOPRO_ROOT:-/opt/soprolife/soprolife-site}"
CORE="$ROOT/painel-soprolife/nucleo-m15"
PY="${SOPRO_PY:-/opt/soprolife/venvs/m15/bin/python}"
ENV_FILE="${SOPRO_ENV_INTERNO:-/opt/soprolife/secrets/m15.env}"
BACKUPS="${SOPRO_BACKUPS:-/opt/soprolife/backups}"
UNIT_DIR="${SOPRO_UNIT_DIR:-/etc/systemd/system}"
DB="${SOPRO_DB:-soprolife_m15}"
PORTAL=soprolife-portal-resultados.service
API=soprolife-m15-api.service
PORTAL_URL="${SOPRO_PORTAL_URL:-http://127.0.0.1:8016}"
API_URL="${SOPRO_API_URL:-http://127.0.0.1:8015}"
BORDA="${SOPRO_BORDA:-https://resultados-api.soprolife.com.br}"
BRANCH=painel-soprolife-v01

falhar() { echo "BLOQUEIO: $*" >&2; exit 1; }
git_as() { sudo -u soprolife git -C "$ROOT" "$@"; }
sql() { sudo -u postgres psql -X -v ON_ERROR_STOP=1 -d "$DB" -Atqc "$1"; }
alembic_() { ( set -a; # shellcheck disable=SC1090
  source "$ENV_FILE"; set +a; cd "$CORE"
  PYTHONDONTWRITEBYTECODE=1 sudo -E -u soprolife "$PY" -m alembic "$@" ); }
codigo_http() { curl -s --max-time 10 -o /dev/null -w '%{http_code}' "$@" || true; }
esperar() { # url rótulo
  for _ in $(seq 1 30); do
    [[ "$(codigo_http "$1")" == 200 ]] && { echo "ok  $2"; return 0; }
    sleep "${SOPRO_ESPERA:-1}"
  done
  echo "FALHOU  $2" >&2; return 1
}
links() { sql "SELECT (SELECT count(*) FROM patient_result_accesses WHERE status<>'revogado')||'/'||(SELECT count(*) FROM eeg_result_accesses WHERE status<>'revogado')"; }
permissoes() { # colunas que o papel do portal pode atualizar
  sql "SELECT table_name||'.'||column_name FROM information_schema.column_privileges WHERE grantee='soprolife_portal' AND privilege_type='UPDATE'" | LC_ALL=C sort -u; }
comandos_da_coluna() { # só os dois comandos da coluna nova, lidos do SQL oficial do papel
  awk 'BEGIN { RS=";" } /GRANT UPDATE \(/ && /lockout_level/ { sub(/^[ \t\n]+/, ""); print $0 ";"; n++ } END { exit n != 2 }' \
    "$CORE/scripts/sql/m26-4-portal-db-role.sql"; }
tentativa_invalida() { # base -> código de um link inexistente (não toca paciente)
  codigo_http -X POST -H 'Content-Type: application/json' \
    -d '{"token":"verificacao-de-deploy-inexistente","nascimento":"1900-01-01"}' "$1/p/v1/acesso"; }

preflight() {
  [[ "$ALVO" =~ ^[a-f0-9]{40}$ ]] || falhar "informe o HEAD revisado (40 hex)"
  [[ -z "$(git_as status --porcelain)" ]] || falhar "checkout de produção não está limpo"
  [[ "$(git_as branch --show-current)" == "$BRANCH" ]] || falhar "branch inesperada"
  [[ "$(git_as rev-parse HEAD)" == "$ANTERIOR" ]] || falhar "produção não está em $ANTERIOR"
  git_as fetch --quiet origin "$BRANCH"
  [[ "$(git_as rev-parse "origin/$BRANCH")" == "$ALVO" ]] || falhar "origin/$BRANCH não é o HEAD revisado"
  git_as merge-base --is-ancestor "$ANTERIOR" "$ALVO" || falhar "não é fast-forward"
  local arquivo
  while IFS= read -r arquivo; do
    case "$arquivo" in
      docs/*|painel-soprolife/docs/*|painel-soprolife/nucleo-m15/tests/*) ;;
      painel-soprolife/nucleo-m15/app/cli.py|painel-soprolife/nucleo-m15/app/models.py) ;;
      painel-soprolife/nucleo-m15/app/portal/routes.py|painel-soprolife/nucleo-m15/app/portal/security.py) ;;
      painel-soprolife/nucleo-m15/app/routers/patient_results.py) ;;
      painel-soprolife/nucleo-m15/app/services/eeg_results.py|painel-soprolife/nucleo-m15/app/services/patient_results.py) ;;
      painel-soprolife/nucleo-m15/migrations/versions/z261214blq_resultado_bloqueio_progressivo.py) ;;
      painel-soprolife/nucleo-m15/scripts/sql/m26-4-portal-db-role.sql) ;;
      painel-soprolife/nucleo-m15/scripts/deploy-portal-bloqueio-vps.sh) ;;
      painel-soprolife/nucleo-m15/scripts/recuperacao-portal-resultados.sh) ;;
      *) falhar "arquivo fora do escopo desta release: $arquivo" ;;
    esac
  done < <(git_as diff --name-only "$ANTERIOR" "$ALVO")
  case "$(sql 'SELECT version_num FROM alembic_version')" in
    "$SCHEMA_ANTERIOR") ;;
    "$SCHEMA_NOVO") echo "ok  coluna já existe (reimplantação após rollback de código)" ;;
    *) falhar "esquema inesperado" ;;
  esac
  [[ ! -e "$UNIT_DIR/$PORTAL.d/99-restauracao-pendente.conf" ]] || falhar "há restauração pendente"
  local u
  for u in soprolife-nfse-production-worker soprolife-update-data soprolife-backup-postgres; do
    # oneshot em execução é "activating", não "active"
    case "$(systemctl show -p ActiveState --value "$u.service")" in
      inactive|failed) ;; *) falhar "$u em execução" ;;
    esac
  done
  [[ "$(sql "SELECT count(*) FROM fiscal_issuance_requests WHERE status IN ('authorized','running')")" == 0 ]] \
    || falhar "pedido fiscal em andamento"
  esperar "$API_URL/api/v1/health" "API antes"
  esperar "$PORTAL_URL/p/v1/health" "portal antes"
  echo "ok  preflight: $ANTERIOR -> $ALVO; links vigentes (espirometria/EEG): $(links)"
}

reiniciar() {
  systemctl restart "$API"; esperar "$API_URL/api/v1/health" "API"
  systemctl restart "$PORTAL"; esperar "$PORTAL_URL/p/v1/health" "portal"
}

voltar_codigo() {
  # Procedimento do runbook m15-2; exige checkout limpo, sem `--hard`.
  [[ -z "$(git_as status --porcelain)" ]] || falhar "checkout não está limpo"
  (umask 022; git_as reset --quiet --keep "$ANTERIOR")
  [[ "$(git_as rev-parse HEAD)" == "$ANTERIOR" ]] || falhar "código não voltou"
}

desfazer() {
  (( BASH_SUBSHELL == 0 )) || exit 1   # subshell só propaga; quem desfaz é o principal
  trap - ERR
  echo "FALHA na linha ${1:-?}: voltando ao código anterior" >&2
  voltar_codigo; reiniciar
  echo "Versão anterior no ar. Checkpoint: $CHECKPOINT" >&2
  exit 1
}

[[ $EUID -eq 0 ]] || falhar "execute como root"
cd "$ROOT"
case "$ACAO" in
verificar) preflight; echo "Nada foi alterado." ;;
implantar)
  preflight
  antes="$(links)"
  inicio="$(date '+%Y-%m-%d %H:%M:%S')"
  CHECKPOINT="$BACKUPS/portal-bloqueio-$(date -u +%Y%m%dT%H%M%SZ)"
  install -d -m 0700 "$CHECKPOINT"
  SOPROLIFE_BACKUP_ALLOW_NONINTERACTIVE=1 bash "$CORE/scripts/backup-postgresql-m15.sh" "$CHECKPOINT"
  dump="$(find "$CHECKPOINT" -maxdepth 1 -name '*.dump' -type f)"
  [[ -s "$dump" ]] || falhar "dump ausente"
  pg_restore --file=/dev/null "$dump"
  git_as bundle create - "$BRANCH" >"$CHECKPOINT/repository.bundle"
  printf '%s\n' "$ANTERIOR" >"$CHECKPOINT/HEAD.before"
  sql 'SELECT version_num FROM alembic_version' >"$CHECKPOINT/schema.before"
  permissoes >"$CHECKPOINT/grants.before"
  install -m 0700 "$0" "$CHECKPOINT/rollback.sh"
  ( cd "$CHECKPOINT" && sha256sum -- *.dump repository.bundle >SHA256SUMS && sha256sum --quiet -c SHA256SUMS )
  echo "ok  checkpoint: $CHECKPOINT"

  trap 'desfazer "$LINENO"' ERR
  systemctl stop "$PORTAL"
  (umask 022; git_as merge --quiet --ff-only "$ALVO")
  [[ "$(git_as rev-parse HEAD)" == "$ALVO" ]]
  alembic_ upgrade "$SCHEMA_NOVO"
  [[ "$(sql 'SELECT version_num FROM alembic_version')" == "$SCHEMA_NOVO" ]]
  alembic_ check
  comandos="$(comandos_da_coluna)"
  sql "$comandos"
  # Só a coluna nova pode ter mudado nas permissões do portal.
  { cat "$CHECKPOINT/grants.before"
    printf '%s\n' patient_result_accesses.lockout_level eeg_result_accesses.lockout_level
  } | LC_ALL=C sort -u >"$CHECKPOINT/grants.esperado"
  permissoes >"$CHECKPOINT/grants.after"
  cmp "$CHECKPOINT/grants.esperado" "$CHECKPOINT/grants.after"
  reiniciar
  [[ "$(links)" == "$antes" ]]
  [[ "$(tentativa_invalida "$PORTAL_URL")" == 401 ]]
  [[ "$(codigo_http "$BORDA/p/v1/health")" == 200 ]]
  [[ "$(codigo_http "$BORDA/p/v1/eeg/")" == 200 ]]
  [[ "$(codigo_http "$BORDA/api/v1/health")" == 404 ]]
  erros="$(journalctl -u "$API" -u "$PORTAL" --since "$inicio" -p err --no-pager -q | wc -l)"
  [[ "$erros" == 0 ]] || echo "ATENÇÃO: $erros linha(s) de erro no journal desde $inicio; conferir"
  trap - ERR
  echo "IMPLANTADO $ALVO; esquema $SCHEMA_NOVO; links preservados: $antes; checkpoint: $CHECKPOINT"
  ;;
rollback)
  voltar_codigo; reiniciar
  echo "Código em $ANTERIOR. A coluna lockout_level permanece, sem uso."
  ;;
rollback-total)
  # O downgrade precisa do código novo no disco: só ele conhece a revisão.
  [[ "$(sql 'SELECT version_num FROM alembic_version')" == "$SCHEMA_NOVO" ]] || falhar "esquema inesperado"
  [[ -f "$CORE/migrations/versions/z261214blq_resultado_bloqueio_progressivo.py" ]] || falhar "código novo ausente"
  systemctl stop "$PORTAL"
  alembic_ downgrade "$SCHEMA_ANTERIOR"
  voltar_codigo; reiniciar
  echo "Código em $ANTERIOR e esquema em $SCHEMA_ANTERIOR. Os bloqueios em curso foram perdidos."
  ;;
*) echo "uso: $0 verificar HEAD | implantar HEAD | rollback | rollback-total" >&2; exit 2 ;;
esac
