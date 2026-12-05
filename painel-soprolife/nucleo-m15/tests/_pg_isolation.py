"""Banco PostgreSQL PRÓPRIO por módulo de teste, no servidor descartável de teste.

Módulos que fazem `DROP SCHEMA`, `downgrade base` ou deixam evidência (que
as guardas de downgrade recusam apagar) não podem dividir o banco de
`M15_TEST_POSTGRES_URL` com outros módulos: a ordem da suíte passaria a
decidir o resultado. Aqui cada módulo cria um banco de nome único e o
derruba no fim. Só toca o servidor indicado para TESTE.
"""
from __future__ import annotations

from contextlib import contextmanager
import uuid

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


@contextmanager
def isolated_database(base_url: str, prefix: str):
    url = make_url(base_url)
    assert url.get_backend_name() == "postgresql", "isolamento só para PostgreSQL de teste"
    name = f"{prefix}_{uuid.uuid4().hex[:12]}"
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    try:
        yield url.set(database=name).render_as_string(hide_password=False)
    finally:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()
