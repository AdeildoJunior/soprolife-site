"""SOPRANA-OPERATIONAL-01 — Central de Privacidade: solicitações do titular e versões da política.

Aditiva: duas tabelas novas; nada existente muda. Sem texto livre (só códigos e planos estruturados).
"""
from alembic import op
import sqlalchemy as sa

revision = "s261206prvg"
down_revision = "m261205prvx"
branch_labels = None
depends_on = None

TENANTS = "tenant IN ('soprolife','eeglife')"


def upgrade():
    op.create_table(
        "privacy_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("person_id", sa.String(36), sa.ForeignKey("people.id")),
        sa.Column("subject_ref", sa.String(128)),
        sa.Column("origin", sa.String(30), nullable=False),
        sa.Column("requester", sa.String(20), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("due_at", sa.DateTime(timezone=True)),
        sa.Column("plan", sa.JSON()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decided_by", sa.String(36)),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.CheckConstraint(TENANTS, name="tenant"),
        sa.CheckConstraint("kind IN ('acesso', 'eliminacao', 'revogacao', 'correcao')", name="kind"),
        sa.CheckConstraint("status IN ('recebida', 'em_analise', 'atendida', 'atendida_parcial', "
                           "'negada_motivada', 'pendente_decisao_juridica')", name="status"),
        sa.CheckConstraint("person_id IS NOT NULL OR subject_ref IS NOT NULL", name="subject"),
    )
    op.create_index("ix_privacy_requests_tenant_status", "privacy_requests", ["tenant", "status"])
    op.create_table(
        "privacy_policy_versions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant", sa.String(20), nullable=False),
        sa.Column("version", sa.String(40), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by_name", sa.String(120)),
        sa.Column("approval_reference", sa.String(200)),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("approved_by_user", sa.String(36)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(TENANTS, name="tenant"),
        sa.CheckConstraint("status IN ('rascunho','em_revisao','aprovada','publicada','arquivada')", name="status"),
        sa.UniqueConstraint("tenant", "version", name="uq_privacy_policy_version"),
    )


def downgrade():
    op.drop_table("privacy_policy_versions")
    op.drop_index("ix_privacy_requests_tenant_status", table_name="privacy_requests")
    op.drop_table("privacy_requests")
