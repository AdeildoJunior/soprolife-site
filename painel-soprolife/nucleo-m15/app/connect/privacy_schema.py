"""Tabela do livro de privacidade (CONNECT-PRIVACY-ONBOARDING). MetaData PRÓPRIO: não entra no
head Alembic enquanto a migração não for aprovada; criada só fora de produção."""
from sqlalchemy import (BigInteger, Boolean, Integer, Column, DateTime, Identity, Index, MetaData, String, Table)

metadata = MetaData()
TABLE = Table(
    "connect_privacy_events", metadata,
    Column("seq", BigInteger().with_variant(Integer, "sqlite"),
           Identity(), primary_key=True),
    Column("id", String(36), nullable=False, unique=True),
    Column("tenant", String(20), nullable=False),
    Column("subject_ref", String(128), nullable=False),
    Column("channel", String(20), nullable=False),
    Column("purpose", String(30), nullable=False),
    Column("decision", String(30), nullable=False),
    Column("actor", String(20), nullable=False),
    Column("policy_version", String(40), nullable=False),
    Column("purpose_version", String(10), nullable=False, default=""),
    Column("minor", Boolean, nullable=False, default=False),
    Column("shared_contact", Boolean, nullable=False, default=False),
    Column("person_id", String(36)),
    Column("staff_user", String(36)),
    Column("reason", String(30)),
    Column("at", DateTime(timezone=True), nullable=False),
    Index("ix_connect_privacy_subject", "tenant", "subject_ref", "seq"),
)

PG_GUARD = """
CREATE OR REPLACE FUNCTION connect_privacy_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'connect_privacy_events_append_only'; END $$;
DROP TRIGGER IF EXISTS connect_privacy_append_only ON connect_privacy_events;
CREATE TRIGGER connect_privacy_append_only BEFORE UPDATE OR DELETE ON connect_privacy_events
FOR EACH ROW EXECUTE FUNCTION connect_privacy_append_only();
"""
