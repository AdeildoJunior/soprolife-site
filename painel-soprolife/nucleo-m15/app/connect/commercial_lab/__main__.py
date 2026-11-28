"""Inicialização local explícita do laboratório comercial."""
import argparse
import os

import uvicorn
from sqlalchemy.engine import make_url

from ...config import get_settings
from ...db import build_engine
from ..crypto import keyring_from_settings
from .api import create_app
from .models import install_schema


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, help="Porta local reservada para o laboratório.")
    parser.add_argument("--install", action="store_true", help="Instala o esquema da 07-A e encerra.")
    options = parser.parse_args()
    if not options.install and (options.port is None or not 0 <= options.port <= 65535):
        parser.error("Defina a porta local com --port.")
    raw_url = os.environ.get("M15_COMMERCIAL_LAB_DATABASE_URL")
    if not raw_url:
        parser.error("Defina M15_COMMERCIAL_LAB_DATABASE_URL com o banco descartável.")
    if get_settings().env == "prod":
        parser.error("A aplicação comercial exige ambiente de simulação.")
    url = make_url(raw_url)
    if url.get_backend_name() != "postgresql" or url.host not in {"127.0.0.1", "::1", "localhost"}:
        parser.error("Use o PostgreSQL descartável em loopback.")
    database = build_engine(raw_url)
    try:
        if options.install:
            install_schema(database)
            return
        settings = get_settings()
        if not settings.connect_identity_key or not settings.connect_sim_secret:
            parser.error("Configure as chaves sintéticas do Connect.")
        identity = settings.connect_identity_key.get_secret_value().encode()
        signature = settings.connect_sim_secret.get_secret_value().encode()
        cipher = keyring_from_settings(settings, other_secrets=(identity, signature))
        app = create_app(database, identity_key=identity, signature_key=signature, cipher=cipher)
        uvicorn.run(app, host="127.0.0.1", port=options.port)
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
