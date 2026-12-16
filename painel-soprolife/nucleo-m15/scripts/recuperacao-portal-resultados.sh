#!/usr/bin/env bash
# Trava obrigatória do portal de resultados em toda restauração do banco.
#
# Um backup antigo devolve como válidos links já revogados. Por isso o portal
# fica impedido de ligar (inclusive após reboot ou `systemctl restart`) desde
# ANTES da restauração até TODOS os links e sessões anteriores caírem e o banco
# que o portal realmente usa ser conferido. Qualquer falha mantém a trava.
#
#   sudo ./recuperacao-portal-resultados.sh bloquear
#   ... restauração humana do banco (runbook m15-2, seção Rollback) ...
#   sudo ./recuperacao-portal-resultados.sh liberar EMAIL-DE-QUEM-EXECUTA
#   sudo ./recuperacao-portal-resultados.sh estado
#
# Este script não restaura banco e não reemite link: a equipe reemite por
# paciente, pelo painel, só DEPOIS de `liberar` (repetir `liberar` derruba
# também o que já tiver sido reemitido).
set -Eeuo pipefail
umask 077

ACAO="${1:-}"
EMAIL="${2:-}"
CORE="${SOPRO_CORE:-/opt/soprolife/soprolife-site/painel-soprolife/nucleo-m15}"
PY="${SOPRO_PY:-/opt/soprolife/venvs/m15/bin/python}"
ENV_INTERNO="${SOPRO_ENV_INTERNO:-/opt/soprolife/secrets/m15.env}"
ENV_PORTAL="${SOPRO_ENV_PORTAL:-/opt/soprolife/secrets/m26-4-portal.env}"
UNIT=soprolife-portal-resultados.service
TRAVA="${SOPRO_UNIT_DIR:-/etc/systemd/system}/$UNIT.d/99-restauracao-pendente.conf"
SAUDE="${SOPRO_PORTAL_HEALTH:-http://127.0.0.1:8016/p/v1/health}"

falhar() { echo "ERRO: $*" >&2; exit 1; }
com_env() {
  ( set -a; # shellcheck disable=SC1090
    source "$ENV_INTERNO"; set +a
    cd "$CORE"; PYTHONDONTWRITEBYTECODE=1 sudo -E -u soprolife "$@" )
}
portal_ativo() { systemctl is-active --quiet "$UNIT"; }

travar() {
  install -d -m 0755 "$(dirname "$TRAVA")"
  # A asserção exige que ESTE arquivo não exista: enquanto ele existir, o
  # systemd recusa ligar o portal, por qualquer caminho.
  printf '[Unit]\nAssertPathExists=!%s\n' "$TRAVA" >"$TRAVA"
  chmod 0644 "$TRAVA"
  systemctl daemon-reload
  systemctl stop "$UNIT"
  ! portal_ativo || falhar "o portal continua ativo; não restaure o banco"
}

[[ $EUID -eq 0 ]] || falhar "execute como root (sudo)"
case "$ACAO" in
estado)
  if [[ -e "$TRAVA" ]]; then echo "TRAVADO: restauração pendente"; else echo "sem trava"; fi
  if portal_ativo; then echo "portal: ativo"; else echo "portal: parado"; fi
  ;;
bloquear)
  travar
  echo "TRAVADO: portal parado e impedido de ligar. Pode restaurar o banco."
  ;;
liberar)
  [[ -n "$EMAIL" ]] || falhar "informe o e-mail de quem executa"
  [[ -f "$TRAVA" ]] || falhar "não há trava: rode 'bloquear' ANTES de restaurar"
  ! portal_ativo || falhar "o portal está ativo com a trava posta; rode 'bloquear'"
  trap 'echo "PORTAL CONTINUA TRAVADO: a proteção não foi concluída." >&2' EXIT

  echo "1/4 esquema do banco restaurado"
  com_env "$PY" -m alembic upgrade head
  com_env "$PY" -m alembic check

  echo "2/4 revogação de todos os links e sessões anteriores"
  com_env "$PY" -m app.cli portal-invalidar-restauracao \
    --usuario "$EMAIL" --executar

  echo "3/4 conferência no banco e com o papel que o PORTAL usa"
  # Só a URL: o arquivo do portal é formato systemd e o shell estragaria as
  # aspas das outras linhas. Vai por ambiente, nunca por argumento.
  PORTAL_DB_URL="$(sed -n 's/^M15_DATABASE_URL=//p' "$ENV_PORTAL" | tail -1)"
  [[ -n "$PORTAL_DB_URL" ]] || falhar "URL do banco ausente no ambiente do portal"
  export PORTAL_DB_URL
  com_env "$PY" - <<'PY'
import os
from sqlalchemy import create_engine, text

falhas = []
with create_engine(os.environ["PORTAL_DB_URL"].strip("'\"")).connect() as db:
    for prefixo in ("patient", "eeg"):
        acessos, sessoes = f"{prefixo}_result_accesses", f"{prefixo}_result_sessions"
        if n := db.scalar(text(f"SELECT count(*) FROM {acessos} WHERE status <> 'revogado'")):
            falhas.append(f"{acessos}: {n} link(s) ainda vigente(s)")
        if n := db.scalar(text(f"SELECT count(*) FROM {sessoes} WHERE revoked_at IS NULL")):
            falhas.append(f"{sessoes}: {n} sessão(ões) ainda aberta(s)")
        if not db.scalar(text(
                f"SELECT has_column_privilege('{acessos}', 'lockout_level', 'UPDATE')")):
            falhas.append(f"{acessos}: falta GRANT UPDATE (lockout_level) ao papel do portal")
if falhas:
    raise SystemExit("REPROVADO: " + "; ".join(falhas))
print("OK: nenhum link vigente, nenhuma sessão aberta, permissões presentes")
PY

  unset PORTAL_DB_URL

  echo "4/4 religando o portal"
  rm -f -- "$TRAVA"
  systemctl daemon-reload
  pronto=0
  if systemctl start "$UNIT"; then
    for _ in 1 2 3 4 5 6 7 8 9 10; do
      if curl -fsS --max-time 3 "$SAUDE" >/dev/null 2>&1; then pronto=1; break; fi
      sleep "${SOPRO_ESPERA:-2}"
    done
  fi
  if (( ! pronto )); then travar; falhar "o portal não respondeu; trava recolocada"; fi
  trap - EXIT
  echo "LIBERADO: portal no ar. Reemita os links por paciente, pelo painel."
  ;;
*) echo "uso: $0 bloquear | liberar EMAIL | estado" >&2; exit 2 ;;
esac
