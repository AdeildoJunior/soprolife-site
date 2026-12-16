"""Bloqueio progressivo (z261214blq) em PostgreSQL REAL e descartável, com o papel restrito do portal.

Só roda com M15_TEST_POSTGRES_URL apontando para um servidor de TESTE (localhost). Cada teste cria e
apaga o próprio banco (fixture `postgres_url`). Dados sintéticos.
"""
import os
import threading
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.db import get_db
from app.models import EegResultAccess, RESULTADO_MAX_TENTATIVAS, RESULTADO_NIVEL_TRAVA
from app.services import patient_results as prs

from .test_fase2a_eeg_portal import link, login, portal_config, ready, storage  # noqa: F401
from .test_nfse_migrations import config, postgres_url  # noqa: F401

URL = os.environ.get("M15_TEST_POSTGRES_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="PostgreSQL descartável não configurado")
ERRADA = "1991-04-12"


@pytest.fixture()
def engine(postgres_url):
    url = make_url(postgres_url)
    assert url.host in {"127.0.0.1", "localhost"} and "test" in url.database
    command.upgrade(config(postgres_url), "head")
    eng = create_engine(url)
    yield eng
    eng.dispose()


def _papel_restrito(engine):
    role = "blq_portal_" + uuid4().hex[:8]
    with engine.begin() as conn:
        conn.execute(text(f"CREATE ROLE {role} LOGIN PASSWORD 'synthetic-restricted-test'"))
        conn.execute(text(f"GRANT CONNECT ON DATABASE {engine.url.database} TO {role}"))
        conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
        conn.execute(text(f"GRANT SELECT (id, nome_completo, data_nascimento, arquivado) ON people TO {role}"))
        conn.execute(text(f"GRANT INSERT (ts_utc, request_id, user_id, acao, entidade, entidade_id, detalhes), "
                          f"SELECT (id) ON audit_logs TO {role}"))
        conn.execute(text(f"GRANT USAGE ON SEQUENCE audit_logs_id_seq TO {role}"))
        sql = (Path(__file__).parents[1] / "scripts/sql/m26-4-portal-db-role.sql").read_text()
        sql = sql.split("-- BEGIN FASE2A_EEG_PORTAL_GRANTS", 1)[1]
        sql = "\n".join(l for l in sql.splitlines() if not l.startswith("\\"))
        conn.exec_driver_sql(sql.replace("soprolife_portal", role))
    return create_engine(engine.url.set(username=role, password="synthetic-restricted-test"))


def _portal(restricted):
    from app.portal.main import create_portal_app
    app = create_portal_app()
    factory = sessionmaker(bind=restricted, expire_on_commit=False)

    def session():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = session
    return app


def _limpar_ip():
    from app.portal.security import limitador
    limitador.limpar()


def _passar_resfriamento(engine, token):
    with engine.begin() as conn:
        conn.execute(text("UPDATE eeg_result_accesses SET locked_until = now() - interval '1 second' "
                          "WHERE token_sha256 = :h"), {"h": prs.token_digest(token)})


def _nivel(engine, token):
    with engine.connect() as conn:
        return conn.execute(text("SELECT lockout_level, failed_attempts FROM eeg_result_accesses "
                                 "WHERE token_sha256 = :h"), {"h": prs.token_digest(token)}).one()


def test_fluxo_completo_com_papel_restrito_real(client, auth, engine):
    restricted = _papel_restrito(engine)
    try:
        exam = ready(client, auth)
        token = link(client, auth, exam)
        with TestClient(_portal(restricted)) as portal:
            for nivel in range(1, RESULTADO_NIVEL_TRAVA + 1):
                for _ in range(RESULTADO_MAX_TENTATIVAS):
                    _limpar_ip()
                    assert login(portal, token, ERRADA).status_code == 401
                _limpar_ip()
                assert login(portal, token).status_code == 429  # GRANT de lockout_level funcionou
                assert _nivel(engine, token)[0] == nivel
                _passar_resfriamento(engine, token)
            _limpar_ip()
            assert login(portal, token).status_code == 429  # travado mesmo após o resfriamento
            novo = link(client, auth, exam, renovar=True)  # reemissão auditada pela equipe
            _limpar_ip()
            assert login(portal, novo).status_code == 200
            assert _nivel(engine, novo) == (0, 0)
            # Revogação: o link deixa de abrir (410) com o papel restrito.
            with engine.begin() as conn:
                conn.execute(text("UPDATE eeg_result_accesses SET status='revogado', revoked_at=now(), "
                                  "revoked_motivo='pedido_exclusao_titular' WHERE token_sha256=:h"),
                             {"h": prs.token_digest(novo)})
            _limpar_ip()
            assert login(portal, novo).status_code == 410
    finally:
        restricted.dispose()


def test_concorrencia_real_nao_ultrapassa_a_janela(client, auth, engine):
    restricted = _papel_restrito(engine)
    try:
        exam = ready(client, auth)
        token = link(client, auth, exam)
        # Uma conexão por thread (sem pool), para que todas cheguem juntas à mesma linha.
        from sqlalchemy.pool import NullPool
        sem_pool = create_engine(restricted.url, poolclass=NullPool)
        factory = sessionmaker(bind=sem_pool, expire_on_commit=False)
        with factory() as db:
            acesso_id = prs.find_by_token(db, token).id
        barreira, resultados = threading.Barrier(24), []

        def tentar():
            with factory() as db:
                acesso = db.get(EegResultAccess, acesso_id)
                barreira.wait()
                ok = prs.reserve_attempt(db, acesso)
                db.commit()
                resultados.append(ok)
        threads = [threading.Thread(target=tentar) for _ in range(24)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert len(resultados) == 24
        assert sum(resultados) == RESULTADO_MAX_TENTATIVAS
        assert _nivel(engine, token)[1] == RESULTADO_MAX_TENTATIVAS
        sem_pool.dispose()
    finally:
        restricted.dispose()


def _linha_sintetica(conn, tabela):
    """Linha mínima (FKs desligadas só nesta sessão de superusuário) para simular um link já emitido."""
    cols = conn.execute(text(
        "SELECT column_name, data_type FROM information_schema.columns WHERE table_name=:t "
        "AND is_nullable='NO' AND column_default IS NULL"), {"t": tabela}).all()
    valores = {}
    for nome, tipo in cols:
        if nome == "status":
            valores[nome] = "disponivel"
        elif "int" in tipo:
            valores[nome] = 1 if nome == "generation" else 0
        elif "timestamp" in tipo:
            valores[nome] = None
        else:
            valores[nome] = uuid4().hex if nome != "id" else str(uuid4())
    partes = ", ".join(f":{k}" if v is not None else "now() + interval '30 days'" for k, v in valores.items())
    conn.execute(text("SET session_replication_role = replica"))
    conn.execute(text(f"INSERT INTO {tabela} ({', '.join(valores)}) VALUES ({partes})"),
                 {k: v for k, v in valores.items() if v is not None})
    conn.execute(text("SET session_replication_role = origin"))
    return valores["id"]


def test_links_preexistentes_upgrade_e_rollback(postgres_url):
    cfg = config(postgres_url)
    command.upgrade(cfg, "y261209tec")
    eng = create_engine(postgres_url)
    try:
        with eng.begin() as conn:
            ids = {t: _linha_sintetica(conn, t) for t in ("patient_result_accesses", "eeg_result_accesses")}
        command.upgrade(cfg, "head")
        with eng.connect() as conn:
            for tabela, rid in ids.items():
                assert conn.execute(text(f"SELECT lockout_level FROM {tabela} WHERE id=:i"), {"i": rid}).scalar() == 0
            with pytest.raises(Exception, match="check"):
                conn.execute(text("UPDATE patient_result_accesses SET lockout_level=-1"))
        command.downgrade(cfg, "y261209tec")
        with eng.connect() as conn:
            for tabela, rid in ids.items():
                assert conn.execute(text(f"SELECT count(*) FROM {tabela} WHERE id=:i"), {"i": rid}).scalar() == 1
                assert conn.execute(text("SELECT count(*) FROM information_schema.columns WHERE table_name=:t "
                                         "AND column_name='lockout_level'"), {"t": tabela}).scalar() == 0
        command.upgrade(cfg, "head")  # reaplicável depois do rollback
    finally:
        eng.dispose()


# ------------------------------------------------------------ espirometria

from .test_m26_4_portal_resultados import _entrar, _token, caso_a, caso_b, portal_ligado  # noqa: E402


@pytest.fixture()
def papel_completo(engine):
    """O SQL de produção INTEIRO (não só o trecho EEG), num papel descartável."""
    role = "blq_portal_" + uuid4().hex[:8]
    sql = (Path(__file__).parents[1] / "scripts/sql/m26-4-portal-db-role.sql").read_text()
    sql = "\n".join(l for l in sql.splitlines() if not l.startswith("\\") and not l.lstrip().startswith("--"))
    sql = (sql.replace("DATABASE soprolife_m15", f"DATABASE {engine.url.database}")
           .replace("soprolife_portal", role).replace(":senha", "'synthetic-restricted-test'"))
    with engine.begin() as conn:
        conn.exec_driver_sql(sql)
    restrito = create_engine(engine.url.set(username=role, password="synthetic-restricted-test"))
    yield restrito
    restrito.dispose()
    with engine.begin() as conn:
        conn.exec_driver_sql(f"DROP OWNED BY {role}; DROP ROLE {role}")


@pytest.mark.usefixtures("portal_ligado")
def test_espirometria_com_papel_restrito_real(client, auth, db, engine, caso_a, caso_b, papel_completo):  # noqa: F811
    doc = caso_a["document_id"]
    token, outro = _token(db, doc), _token(db, caso_b["document_id"])
    db.commit()
    with TestClient(_portal(papel_completo), base_url="https://resultados-api.teste.local") as portal:
        for nivel in range(1, RESULTADO_NIVEL_TRAVA + 1):
            for _ in range(RESULTADO_MAX_TENTATIVAS):
                _limpar_ip()
                assert _entrar(portal, token, nascimento="1980-01-01").status_code == 401
            _limpar_ip()
            assert _entrar(portal, token).status_code == 429
            with engine.begin() as conn:
                linha = conn.execute(text(
                    "SELECT lockout_level, round(extract(epoch FROM locked_until - now()) / 60) "
                    "FROM patient_result_accesses WHERE report_document_id=:d"), {"d": doc}).one()
                assert linha[0] == nivel
                assert linha[1] == {1: 15, 2: 60, 3: 240, 4: None}[nivel]
                conn.execute(text("UPDATE patient_result_accesses SET locked_until = now() - interval '1 second' "
                                  "WHERE report_document_id=:d"), {"d": doc})
        _limpar_ip()
        assert _entrar(portal, token).status_code == 429  # travado até nova emissão
        assert _entrar(portal, outro, nascimento="1965-11-23").status_code == 200  # outro paciente intacto
