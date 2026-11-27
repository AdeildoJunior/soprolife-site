"""CONNECT-03-B — status do provedor que chegaram antes da entrega correspondente (aditiva).

`connect_pending_statuses` guarda, sem conteúdo e sem telefone, um webhook de
status que ainda não casa com nenhuma entrega (ex.: chegou antes de o WAMID
ser gravado e sem `biz_opaque_callback_data`). Quando a entrega recebe o
WAMID, os status guardados são aplicados; o que não casar expira.

Também alarga `provider_ref` (WAMID) de `connect_messages` e `connect_outbox`
de 80 para 255: a Meta não fixa o tamanho do WAMID, e um valor maior que a
coluna quebraria a gravação e faria o webhook ser reentregue em laço.

Downgrade recusa apagar evidência.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271127pst'
down_revision = 'c271127cld'
branch_labels = None
depends_on = None


def upgrade():
    for table in ('connect_messages', 'connect_outbox'):
        with op.batch_alter_table(table) as batch:
            batch.alter_column('provider_ref', type_=sa.String(255), existing_type=sa.String(80),
                               existing_nullable=True)
    op.create_table(
        'connect_pending_statuses',
        sa.Column('tenant', sa.String(20), primary_key=True),
        sa.Column('account_id', sa.String(64), primary_key=True),
        sa.Column('provider_ref', sa.String(255), primary_key=True),
        sa.Column('status', sa.String(10), primary_key=True),
        sa.Column('status_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('correlation', sa.String(36)),
        sa.Column('error_code', sa.String(12)),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("tenant IN ('soprolife','eeglife')", name='tenant'),
        sa.CheckConstraint("status IN ('sent','delivered','read','failed')", name='status'),
    )
    op.create_index('ix_connect_pending_statuses_expires_at', 'connect_pending_statuses', ['expires_at'])
    op.create_index('ix_connect_pending_statuses_correlation', 'connect_pending_statuses', ['correlation'])


def downgrade():
    bind = op.get_bind()
    if bind.scalar(sa.text('SELECT count(*) FROM connect_pending_statuses')):
        raise RuntimeError('Connect contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    op.drop_index('ix_connect_pending_statuses_correlation', table_name='connect_pending_statuses')
    op.drop_index('ix_connect_pending_statuses_expires_at', table_name='connect_pending_statuses')
    op.drop_table('connect_pending_statuses')
    for table in ('connect_outbox', 'connect_messages'):
        with op.batch_alter_table(table) as batch:
            batch.alter_column('provider_ref', type_=sa.String(80), existing_type=sa.String(255),
                               existing_nullable=True)
