"""PILOT-FINAL-01 — endereços de resposta de Instagram/chat e rascunhos de governança.

Aditiva:
* `connect_channel_addresses.kind` passa a aceitar `igsid` e `session` (além de phone/bsuid);
* tabela `privacy_governance_drafts`: rascunho/aprovação das decisões institucionais. Rascunho
  NUNCA vale como decisão; só a revisão aprovada (nome + referência humanos) é aplicada.
"""
from alembic import op
import sqlalchemy as sa

revision = "p261206plt"
down_revision = "s261206prvg"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("connect_channel_addresses") as b:
        b.drop_constraint(op.f("ck_connect_channel_addresses_kind"), type_="check")
        b.create_check_constraint(op.f("ck_connect_channel_addresses_kind"), "kind IN ('phone','bsuid','igsid','session')")
    op.create_table(
        "privacy_governance_drafts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False, unique=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("saved_by", sa.String(36), nullable=False),
        sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by_name", sa.String(120)),
        sa.Column("approval_reference", sa.String(200)),
        sa.Column("approved_by_user", sa.String(36)),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("status IN ('rascunho','aprovada','substituida')", name=op.f("ck_privacy_governance_drafts_status")),
    )


def downgrade():
    op.drop_table("privacy_governance_drafts")
    op.execute("DELETE FROM connect_channel_addresses WHERE kind IN ('igsid','session')")
    with op.batch_alter_table("connect_channel_addresses") as b:
        b.drop_constraint(op.f("ck_connect_channel_addresses_kind"), type_="check")
        b.create_check_constraint(op.f("ck_connect_channel_addresses_kind"), "kind IN ('phone','bsuid')")
