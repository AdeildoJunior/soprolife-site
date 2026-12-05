"""CONNECT-02-C — outbox transacional e marcas de leitura do Connect (aditiva).

Cria `connect_outbox` (entrega de resposta aprovada por humano, sem texto) e
`connect_read_marks` (não lidas por atendente). Nenhuma tabela existente é
alterada. FKs compostas (id, tenant) com a conversa.

No PostgreSQL, um trigger impede que uma entrega terminal (`sent`,
`cancelled`) mude de estado e que marca/conversa/mensagem de uma entrega
mudem — reenvio de algo já entregue é impossível pelo banco também.

Downgrade recusa apagar evidência.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271127obx'
down_revision = 'c271126cnx'
branch_labels = None
depends_on = None

STATES = "('queued','sending','retry_wait','sent','failed','uncertain','cancelled')"
TABLES = ('connect_read_marks', 'connect_outbox')


def upgrade():
    op.create_table(
        'connect_outbox',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('conversation_id', sa.String(36), nullable=False),
        sa.Column('message_id', sa.String(36), nullable=False),
        sa.Column('author_id', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('state', sa.String(12), nullable=False),
        sa.Column('attempts', sa.Integer(), nullable=False),
        sa.Column('reconcile_attempts', sa.Integer(), nullable=False),
        sa.Column('next_attempt_at', sa.DateTime(timezone=True)),
        sa.Column('lease_until', sa.DateTime(timezone=True)),
        sa.Column('last_error', sa.String(40)),
        sa.Column('provider_ref', sa.String(80)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('sent_at', sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(['conversation_id', 'tenant'],
                                ['connect_conversations.id', 'connect_conversations.tenant'],
                                name='fk_connect_outbox_conversation_tenant', ondelete='CASCADE'),
        sa.UniqueConstraint('message_id', name='uq_connect_outbox_message'),
        sa.CheckConstraint("tenant IN ('soprolife','eeglife')", name='tenant'),
        sa.CheckConstraint(f"state IN {STATES}", name='state'),
        sa.CheckConstraint("attempts >= 0 AND reconcile_attempts >= 0", name='attempts'),
        sa.CheckConstraint("state <> 'sending' OR lease_until IS NOT NULL", name='sending_has_lease'),
        sa.CheckConstraint("state <> 'sent' OR provider_ref IS NOT NULL", name='sent_has_ref'),
    )
    op.create_index('ix_connect_outbox_due', 'connect_outbox', ['state', 'next_attempt_at'])
    op.create_index('ix_connect_outbox_conversation', 'connect_outbox', ['conversation_id'])

    op.create_table(
        'connect_read_marks',
        sa.Column('conversation_id', sa.String(36), primary_key=True),
        sa.Column('user_id', sa.String(36), sa.ForeignKey('users.id', ondelete='CASCADE'), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('read_at', sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(['conversation_id', 'tenant'],
                                ['connect_conversations.id', 'connect_conversations.tenant'],
                                name='fk_connect_read_marks_conversation_tenant', ondelete='CASCADE'),
        sa.CheckConstraint("tenant IN ('soprolife','eeglife')", name='tenant'),
    )

    if op.get_bind().dialect.name == 'postgresql':
        op.execute("""
            CREATE FUNCTION connect_outbox_guard() RETURNS trigger AS $$
            BEGIN
                IF NEW.tenant <> OLD.tenant OR NEW.conversation_id <> OLD.conversation_id
                   OR NEW.message_id <> OLD.message_id OR NEW.author_id <> OLD.author_id THEN
                    RAISE EXCEPTION 'connect: escopo da entrega é imutável';
                END IF;
                IF OLD.state IN ('sent','cancelled') AND NEW.state <> OLD.state THEN
                    RAISE EXCEPTION 'connect: entrega terminal não muda de estado';
                END IF;
                RETURN NEW;
            END $$ LANGUAGE plpgsql""")
        op.execute("CREATE TRIGGER trg_connect_outbox_guard BEFORE UPDATE ON connect_outbox "
                   "FOR EACH ROW EXECUTE FUNCTION connect_outbox_guard()")


def downgrade():
    bind = op.get_bind()
    if any(bind.scalar(sa.text(f'SELECT count(*) FROM {t}')) for t in TABLES):
        raise RuntimeError('Connect contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    if bind.dialect.name == 'postgresql':
        op.execute("DROP TRIGGER IF EXISTS trg_connect_outbox_guard ON connect_outbox")
        op.execute("DROP FUNCTION IF EXISTS connect_outbox_guard()")
    for table in TABLES:
        op.drop_table(table)
