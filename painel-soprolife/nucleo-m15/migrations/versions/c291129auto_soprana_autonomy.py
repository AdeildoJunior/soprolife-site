"""CONNECT-SOPRANA-AUTONOMY — configuração e autorização simulada do outbox."""

from alembic import op
import sqlalchemy as sa

revision = "c291129auto"
down_revision = "c281128rcsec"
branch_labels = None
depends_on = None


def _outbox_guard(autonomy):
    extra = "OR NEW.autonomy::jsonb IS DISTINCT FROM OLD.autonomy::jsonb" if autonomy else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION connect_outbox_guard() RETURNS trigger AS $$
        BEGIN
            IF NEW.tenant <> OLD.tenant OR NEW.conversation_id <> OLD.conversation_id
               OR NEW.message_id <> OLD.message_id OR NEW.author_id IS DISTINCT FROM OLD.author_id
               {extra} THEN
                RAISE EXCEPTION 'connect: escopo da entrega é imutável';
            END IF;
            IF OLD.state IN ('sent','cancelled') AND NEW.state <> OLD.state THEN
                RAISE EXCEPTION 'connect: entrega terminal não muda de estado';
            END IF;
            RETURN NEW;
        END $$ LANGUAGE plpgsql
    """)


def upgrade():
    op.create_table(
        "connect_autonomy_policy",
        sa.Column("tenant", sa.String(20), primary_key=True),
        sa.Column("channel", sa.String(12), primary_key=True),
        sa.Column("revision", sa.String(32), nullable=False),
        sa.Column("policy", sa.JSON(), nullable=False),
        sa.CheckConstraint("tenant IN ('soprolife','eeglife')", name="tenant"),
        sa.CheckConstraint("channel IN ('whatsapp','instagram','webchat')", name="channel"),
    )
    with op.batch_alter_table("connect_outbox") as batch:
        batch.add_column(sa.Column("autonomy", sa.JSON(none_as_null=True)))
        batch.alter_column("author_id", existing_type=sa.String(36), nullable=True)
        batch.create_check_constraint("authorization", "(author_id IS NULL) = (autonomy IS NOT NULL) "
                                      "AND (autonomy IS NULL OR template_ref IS NULL)")
    if op.get_bind().dialect.name == "postgresql":
        _outbox_guard(True)


def downgrade():
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT 1 FROM connect_autonomy_policy LIMIT 1")) or bind.scalar(
            sa.text("SELECT 1 FROM connect_outbox WHERE autonomy IS NOT NULL LIMIT 1")):
        raise RuntimeError("CONNECT: preserve autonomy policies and delivery evidence")
    if bind.dialect.name == "postgresql":
        _outbox_guard(False)
    with op.batch_alter_table("connect_outbox") as batch:
        batch.drop_constraint("authorization", type_="check")
        batch.alter_column("author_id", existing_type=sa.String(36), nullable=False)
        batch.drop_column("autonomy")
    op.drop_table("connect_autonomy_policy")
