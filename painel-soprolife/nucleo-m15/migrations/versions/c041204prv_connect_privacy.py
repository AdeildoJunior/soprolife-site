"""CONNECT-PRIVACY-02 — livro de privacidade por interlocutor e consentimento canônico por finalidade.

Aditiva: duas tabelas novas, nada existente muda. `connect_privacy_events` é append-only (gatilho).
`consent_purposes` é a projeção canônica por pessoa×marca×finalidade escrita pelo livro.
"""
from alembic import op
import sqlalchemy as sa

revision = "c041204prv"
down_revision = "c291129auto"
branch_labels = None
depends_on = None

TENANTS = "tenant IN ('soprolife','eeglife')"


def upgrade():
    op.create_table(
        "connect_privacy_events",
        sa.Column("seq", sa.BigInteger().with_variant(sa.Integer, "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("id", sa.String(36), nullable=False, unique=True),
        sa.Column("tenant", sa.String(20), nullable=False),
        sa.Column("subject_ref", sa.String(128), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("purpose", sa.String(30), nullable=False),
        sa.Column("decision", sa.String(30), nullable=False),
        sa.Column("actor", sa.String(20), nullable=False),
        sa.Column("policy_version", sa.String(40), nullable=False),
        sa.Column("purpose_version", sa.String(10), nullable=False, server_default=""),
        sa.Column("minor", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("shared_contact", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("person_id", sa.String(36), sa.ForeignKey("people.id")),
        sa.Column("staff_user", sa.String(36)),
        sa.Column("reason", sa.String(30)),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(TENANTS, name="tenant"),
        sa.CheckConstraint("channel IN ('whatsapp','instagram','webchat')", name="channel"),
        sa.CheckConstraint("purpose IN ('ciencia_politica','atendimento','vinculo','lembretes','marketing',"
                           "'aprendizado_ia')", name="purpose"),
        sa.CheckConstraint("actor IN ('titular','responsavel','equipe','sistema')", name="actor"),
    )
    op.create_index("ix_connect_privacy_subject", "connect_privacy_events", ["tenant", "subject_ref", "seq"])
    op.create_index("ix_connect_privacy_events_person_id", "connect_privacy_events", ["person_id"])
    op.create_table(
        "consent_purposes",
        sa.Column("person_id", sa.String(36), sa.ForeignKey("people.id"), primary_key=True),
        sa.Column("tenant", sa.String(20), primary_key=True),
        sa.Column("purpose", sa.String(30), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("policy_version", sa.String(40), nullable=False),
        sa.Column("purpose_version", sa.String(10), nullable=False),
        sa.Column("channel", sa.String(20), nullable=False),
        sa.Column("source_event_id", sa.String(36), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(TENANTS, name="tenant"),
        sa.CheckConstraint("purpose IN ('lembretes','marketing','aprendizado_ia')", name="purpose"),
        sa.CheckConstraint("status IN ('concedido','recusado','revogado')", name="status"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""
            CREATE FUNCTION connect_privacy_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'connect_privacy_events_append_only'; END $$;
            CREATE TRIGGER connect_privacy_append_only BEFORE UPDATE OR DELETE ON connect_privacy_events
            FOR EACH ROW EXECUTE FUNCTION connect_privacy_append_only();
        """)


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS connect_privacy_append_only ON connect_privacy_events;"
                   "DROP FUNCTION IF EXISTS connect_privacy_append_only();")
    op.drop_table("consent_purposes")
    op.drop_index("ix_connect_privacy_events_person_id", "connect_privacy_events")
    op.drop_index("ix_connect_privacy_subject", "connect_privacy_events")
    op.drop_table("connect_privacy_events")
