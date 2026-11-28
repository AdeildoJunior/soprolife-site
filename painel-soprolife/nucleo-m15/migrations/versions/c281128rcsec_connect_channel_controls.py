"""CONNECT-RC-SECURITY — controles e limites operacionais por conta."""

import sqlalchemy as sa
from alembic import op

revision = "c281128rcsec"
down_revision = "c271127llm"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "connect_channel_controls",
        sa.Column("tenant", sa.String(20), primary_key=True),
        sa.Column("channel", sa.String(12), primary_key=True),
        sa.Column("account_id", sa.String(64), primary_key=True),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.CheckConstraint("tenant IN ('soprolife','eeglife')", name="tenant"),
        sa.CheckConstraint("channel IN ('whatsapp','instagram','webchat')", name="channel"),
        sa.CheckConstraint("mode IN ('active','inbound_only','paused')", name="mode"),
    )
    op.create_table(
        "connect_channel_quota",
        sa.Column("bucket", sa.String(64), primary_key=True),
        sa.Column("expires", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Integer(), nullable=False),
        sa.CheckConstraint("used > 0", name="positive"),
    )
    op.create_index("ix_connect_channel_quota_expires", "connect_channel_quota", ["expires"])


def downgrade():
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT 1 FROM connect_channel_controls LIMIT 1")):
        raise RuntimeError("CONNECT: pause and preserve channel controls before downgrading")
    op.drop_table("connect_channel_quota")
    op.drop_table("connect_channel_controls")
