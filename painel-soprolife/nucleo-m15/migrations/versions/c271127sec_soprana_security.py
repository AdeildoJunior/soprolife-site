"""CONNECT-05-C — segurança final da Soprana (aditiva).

- `connect_drafts.knowledge_facts`: versões EXATAS dos fatos usados num rascunho
  da base (`slug@vN`), conferidas antes de enfileirar e antes de cada despacho;
- `soprana_unit_authorizations`: quais unidades do cadastro existente cada marca
  pode listar, ligar e renderizar (autorização explícita, por marca);
- `soprana_article_versions.from_proposal_id`: rastreio do derivado de uma proposta;
- `soprana_proposals`: conteúdo descartável — título/corpo/nota apagados na
  decisão ou na expiração (`redacted_at`), estado `expired`, versão exata de origem.

Downgrade recusa apagar evidência.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271127sec'
down_revision = 'c271127skb'
branch_labels = None
depends_on = None

TENANT = "tenant IN ('soprolife','eeglife')"


def upgrade():
    with op.batch_alter_table('connect_drafts') as batch:
        batch.add_column(sa.Column('knowledge_facts', sa.JSON()))
    with op.batch_alter_table('soprana_article_versions') as batch:
        batch.add_column(sa.Column('from_proposal_id', sa.String(36)))
    op.create_table(
        'soprana_unit_authorizations',
        sa.Column('tenant', sa.String(20), primary_key=True),
        sa.Column('partner_unit_id', sa.String(36), sa.ForeignKey('partner_units.id'), primary_key=True),
        sa.Column('authorized_by', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('authorized_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(TENANT, name='tenant'),
    )
    with op.batch_alter_table('soprana_proposals', recreate='always') as batch:
        batch.alter_column('title', existing_type=sa.String(120), nullable=True)
        batch.alter_column('body', existing_type=sa.Text(), nullable=True)
        batch.add_column(sa.Column('redacted_at', sa.DateTime(timezone=True)))
        batch.drop_constraint('status', type_='check')
        batch.drop_constraint('reviewed_by_other', type_='check')
        batch.create_check_constraint('status', "status IN ('pending','approved','rejected','expired')")
        batch.create_check_constraint(
            'reviewed_by_other',
            "status IN ('pending','expired') OR (reviewed_by IS NOT NULL AND reviewed_by <> created_by)")
        # Conteúdo só existe enquanto a proposta espera decisão humana.
        batch.create_check_constraint(
            'content_only_while_pending',
            "(status = 'pending' AND title IS NOT NULL AND body IS NOT NULL AND redacted_at IS NULL) OR "
            "(status <> 'pending' AND title IS NULL AND body IS NULL AND note IS NULL AND redacted_at IS NOT NULL)")


def downgrade():
    bind = op.get_bind()
    if (bind.scalar(sa.text('SELECT count(*) FROM soprana_unit_authorizations'))
            or bind.scalar(sa.text('SELECT count(*) FROM soprana_proposals'))
            or bind.scalar(sa.text('SELECT count(*) FROM soprana_article_versions WHERE from_proposal_id IS NOT NULL'))
            or bind.scalar(sa.text('SELECT count(*) FROM connect_drafts WHERE knowledge_facts IS NOT NULL'))):
        raise RuntimeError('Soprana contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    with op.batch_alter_table('soprana_proposals', recreate='always') as batch:
        batch.drop_constraint('content_only_while_pending', type_='check')
        batch.drop_constraint('reviewed_by_other', type_='check')
        batch.drop_constraint('status', type_='check')
        batch.create_check_constraint('status', "status IN ('pending','approved','rejected')")
        batch.create_check_constraint('reviewed_by_other',
                                      "status = 'pending' OR (reviewed_by IS NOT NULL AND reviewed_by <> created_by)")
        batch.drop_column('redacted_at')
        batch.alter_column('body', existing_type=sa.Text(), nullable=False)
        batch.alter_column('title', existing_type=sa.String(120), nullable=False)
    op.drop_table('soprana_unit_authorizations')
    with op.batch_alter_table('soprana_article_versions') as batch:
        batch.drop_column('from_proposal_id')
    with op.batch_alter_table('connect_drafts') as batch:
        batch.drop_column('knowledge_facts')
