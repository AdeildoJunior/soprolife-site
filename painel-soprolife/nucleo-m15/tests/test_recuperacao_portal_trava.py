"""Trava do portal na restauração: o script real, com systemctl/sudo/curl dublados.

O banco é PostgreSQL descartável (M15_TEST_POSTGRES_URL); dados sintéticos.
`unshare -r` dá o EUID 0 que o script exige, sem privilégio nenhum na máquina.
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import create_engine, text

from tests.test_nfse_migrations import config, postgres_url  # noqa: F401

CORE = Path(__file__).resolve().parents[1]
SCRIPT = CORE / "scripts/recuperacao-portal-resultados.sh"
EMAIL = "teste-restauracao@example.invalid"
pytestmark = pytest.mark.skipif(
    not os.environ.get("M15_TEST_POSTGRES_URL") or not shutil.which("unshare"),
    reason="PostgreSQL descartável ou unshare indisponível")

# Dublê: respeita a asserção do drop-in, como o systemd.
SYSTEMCTL = """#!/usr/bin/env bash
T="$SOPRO_UNIT_DIR/soprolife-portal-resultados.service.d/99-restauracao-pendente.conf"
case "$1" in
  is-active) [[ -e "$ESTADO/ativo" ]] ;;
  stop) rm -f "$ESTADO/ativo" ;;
  start|restart) [[ ! -e "$T" ]] || exit 1; touch "$ESTADO/ativo"; echo ligou >>"$ESTADO/historico" ;;
  daemon-reload) ;;
  *) exit 9 ;;
esac
"""
SUDO = '#!/usr/bin/env bash\n[[ "$1 $2 $3" == "-E -u soprolife" ]] || exit 9\nshift 3; exec "$@"\n'
CURL = '#!/usr/bin/env bash\n[[ -e "$ESTADO/ativo" && ! -e "$ESTADO/doente" ]]\n'


@pytest.fixture()
def ambiente(tmp_path, postgres_url):  # noqa: F811
    command.upgrade(config(postgres_url), "head")
    engine = create_engine(postgres_url)
    with engine.begin() as db:
        db.execute(text(
            "INSERT INTO users (id, email, nome, password_hash, ativo, created_at, updated_at) "
            "VALUES ('u-teste', :e, 'TESTE', 'x', true, now(), now())"), {"e": EMAIL})
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for nome, corpo in (("systemctl", SYSTEMCTL), ("sudo", SUDO), ("curl", CURL)):
        (bin_ / nome).write_text(corpo)
        (bin_ / nome).chmod(0o755)
    estado = tmp_path / "estado"
    estado.mkdir()
    (estado / "ativo").touch()
    interno, portal = tmp_path / "m15.env", tmp_path / "portal.env"
    interno.write_text(f"M15_ENV=dev\nM15_DATABASE_URL='{postgres_url}'\n")
    # Formato systemd, com aspas que o shell estragaria.
    portal.write_text(f'M15_DATABASE_URL={postgres_url}\nM15_PORTAL_CORS_ORIGINS=["https://x.invalid"]\n')
    env = {**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "ESTADO": str(estado),
           "SOPRO_CORE": str(CORE), "SOPRO_PY": sys.executable, "SOPRO_ESPERA": "0",
           "SOPRO_UNIT_DIR": str(tmp_path / "units"),
           "SOPRO_ENV_INTERNO": str(interno), "SOPRO_ENV_PORTAL": str(portal)}

    def rodar(*args):
        return subprocess.run(["unshare", "-r", "bash", str(SCRIPT), *args],
                              env=env, capture_output=True, text=True, timeout=120)
    trava = tmp_path / "units/soprolife-portal-resultados.service.d/99-restauracao-pendente.conf"
    yield rodar, trava, estado, engine, portal
    engine.dispose()


def _ativo(estado):
    return (estado / "ativo").exists()


def test_liberar_exige_bloquear_antes(ambiente):
    rodar, trava, estado, *_ = ambiente
    (estado / "ativo").unlink()
    r = rodar("liberar", EMAIL)
    assert r.returncode == 1 and "bloquear" in r.stderr and not _ativo(estado)


def test_fluxo_completo_so_libera_no_fim(ambiente):
    rodar, trava, estado, *_ = ambiente
    r = rodar("bloquear")
    assert r.returncode == 0, r.stderr
    assert trava.exists() and not _ativo(estado)
    r = rodar("liberar", EMAIL)
    assert r.returncode == 0, r.stdout + r.stderr
    assert '"dry_run": false' in r.stdout and "LIBERADO" in r.stdout
    assert not trava.exists() and _ativo(estado)


@pytest.mark.parametrize("falha", ["usuario", "banco_portal", "saude"])
def test_qualquer_falha_mantem_a_trava(ambiente, falha):
    rodar, trava, estado, engine, portal = ambiente
    assert rodar("bloquear").returncode == 0
    email = EMAIL
    if falha == "usuario":
        email = "ninguem@example.invalid"
    elif falha == "banco_portal":
        portal.write_text("M15_DATABASE_URL=postgresql+psycopg://x:x@127.0.0.1:1/nada\n")
    else:
        (estado / "doente").touch()
    r = rodar("liberar", email)
    assert r.returncode != 0 and "CONTINUA TRAVADO" in r.stderr
    assert trava.exists() and not _ativo(estado)
