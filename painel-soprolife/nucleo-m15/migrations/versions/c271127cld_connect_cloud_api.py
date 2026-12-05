"""CONNECT-03-A — adaptador WhatsApp Cloud API (aditiva).

- `connect_outbox`: + `provider_status` (accepted|sent|delivered|read|failed,
  vindo de webhook), `provider_status_at`, `provider_error`, `template_ref`
  e índice por `provider_ref` (WAMID) para casar webhook de status.
- `connect_channel_addresses`: endereço de RESPOSTA do contato (BSUID ou
  telefone), só cifrado (AES-GCM), com expiração.

Nenhuma coluna existente muda; o trigger `connect_outbox_guard` continua
impedindo que entrega terminal mude de estado (status do provedor é coluna
própria). Downgrade recusa apagar evidência.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271127cld'
down_revision = 'c271127obx'
branch_labels = None
depends_on = None

PROVIDER = "('accepted','sent','delivered','read','failed')"


def upgrade():
    op.add_column('connect_outbox', sa.Column('provider_status', sa.String(10)))
    op.add_column('connect_outbox', sa.Column('provider_status_at', sa.DateTime(timezone=True)))
    op.add_column('connect_outbox', sa.Column('provider_error', sa.String(40)))
    op.add_column('connect_outbox', sa.Column('template_ref', sa.String(60)))
    op.create_index('ix_connect_outbox_provider_ref', 'connect_outbox', ['provider_ref'])
    if op.get_bind().dialect.name == 'postgresql':
        op.create_check_constraint(op.f('ck_connect_outbox_provider_status'), 'connect_outbox',
                                   f"provider_status IS NULL OR provider_status IN {PROVIDER}")
    op.create_table(
        'connect_channel_addresses',
        sa.Column('tenant', sa.String(20), primary_key=True),
        sa.Column('channel', sa.String(20), primary_key=True),
        sa.Column('account_id', sa.String(64), primary_key=True),
        sa.Column('sender_ref', sa.String(64), primary_key=True),
        sa.Column('kind', sa.String(8), nullable=False),
        sa.Column('key_version', sa.String(8), nullable=False),
        sa.Column('nonce', sa.LargeBinary(), nullable=False),
        sa.Column('ciphertext', sa.LargeBinary(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("tenant IN ('soprolife','eeglife')", name='tenant'),
        sa.CheckConstraint("channel IN ('whatsapp','instagram','webchat')", name='channel'),
        sa.CheckConstraint("kind IN ('phone','bsuid')", name='kind'),
    )
    op.create_index('ix_connect_channel_addresses_expires_at', 'connect_channel_addresses', ['expires_at'])


def downgrade():
    bind = op.get_bind()
    if (bind.scalar(sa.text('SELECT count(*) FROM connect_channel_addresses'))
            or bind.scalar(sa.text('SELECT count(*) FROM connect_outbox WHERE provider_status IS NOT NULL '
                                   'OR template_ref IS NOT NULL'))):
        raise RuntimeError('Connect contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    op.drop_index('ix_connect_channel_addresses_expires_at', table_name='connect_channel_addresses')
    op.drop_table('connect_channel_addresses')
    op.drop_index('ix_connect_outbox_provider_ref', table_name='connect_outbox')
    if bind.dialect.name == 'postgresql':
        op.drop_constraint(op.f('ck_connect_outbox_provider_status'), 'connect_outbox', type_='check')
    with op.batch_alter_table('connect_outbox') as batch:
        for col in ('template_ref', 'provider_error', 'provider_status_at', 'provider_status'):
            batch.drop_column(col)
