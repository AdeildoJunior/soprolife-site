"""Inicia apenas o laboratório em loopback e cria seu próprio banco descartável."""

import argparse
from contextlib import contextmanager
import os
import secrets
import subprocess
import sys
from time import monotonic, sleep
from uuid import uuid4

from sqlalchemy import URL, create_engine, text
from sqlalchemy.exc import OperationalError
import uvicorn

from ...config import Settings, get_settings
from . import CORE, Lab
from .http import create_app

IMAGE = "docker.io/library/postgres:16-alpine"


@contextmanager
def disposable_database():
    name = "soprana_homolog_" + uuid4().hex[:12]
    secret = secrets.token_hex(24)
    env = {**os.environ, "POSTGRES_DB": name, "POSTGRES_PASSWORD": secret}
    subprocess.run(["podman", "run", "--pull=never", "--rm", "--detach", "--name", name,
                    "--tmpfs", "/var/lib/postgresql/data:rw", "--env", "POSTGRES_DB", "--env",
                    "POSTGRES_PASSWORD", "-p", "127.0.0.1::5432", IMAGE],
                   env=env, check=True, stdout=subprocess.DEVNULL, timeout=30)
    database = None
    try:
        address = subprocess.check_output(["podman", "port", name, "5432/tcp"], text=True, timeout=5).strip()
        host, port = address.rsplit(":", 1)
        if host != "127.0.0.1":
            raise RuntimeError("O banco descartável precisa escutar somente em loopback.")
        url = URL.create("postgresql+psycopg", username="postgres", password=secret,
                         host=host, port=int(port), database=name, query={"connect_timeout": "2"})
        database = create_engine(url, pool_pre_ping=True)
        deadline = monotonic() + 20
        while True:
            try:
                with database.connect() as db:
                    db.execute(text("SELECT 1"))
                break
            except OperationalError:
                if monotonic() >= deadline:
                    raise RuntimeError("PostgreSQL descartável indisponível.") from None
                sleep(.25)
        migration_env = {**os.environ, "M15_DATABASE_URL": url.render_as_string(hide_password=False)}
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                       cwd=CORE, env=migration_env, check=True, timeout=90)
        yield database
    finally:
        if database is not None:
            database.dispose()
        subprocess.run(["podman", "stop", "--time", "5", name], check=True,
                       stdout=subprocess.DEVNULL, timeout=15)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18925)
    parser.add_argument("--public-origin", help="https://<nó do tailnet>:<porta> atrás da borda TLS da demo")
    args = parser.parse_args()
    # A chave de entrada vem do ambiente (arquivo 0600 da demo), nunca de argv.
    entry_key = os.environ.pop("SOPRANA_LAB_ENTRY_KEY", None)
    if not 1024 <= args.port <= 65535:
        parser.error("porta fora do intervalo permitido")
    for name in tuple(os.environ):
        if name.startswith(("M15_", "WHATSAPP_")):
            del os.environ[name]
    Settings.model_config["env_file"] = None
    get_settings.cache_clear()
    with disposable_database() as database:
        app = create_app(Lab(database), args.port, public_origin=args.public_origin, entry_key=entry_key)
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, limit_concurrency=24,
                    proxy_headers=False)


if __name__ == "__main__":
    main()
