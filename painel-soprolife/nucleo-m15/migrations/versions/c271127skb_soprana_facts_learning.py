"""CONNECT-05-B — fatos verificados e aprendizado da Soprana (aditiva).

- `soprana_facts`: preço, horário, unidade/endereço e pagamento ESTRUTURADOS
  (valor numérico, grade de horário, unidade = FK para `partner_units`
  existente, formas de pagamento do vocabulário do atendimento), com quatro
  olhos, validade e uma versão publicada por fato;
- `soprana_article_versions.fact_slugs`: fatos ligados a um artigo;
- `soprana_proposals`: correção humana → proposta → aprovação → nova versão.

Downgrade recusa apagar evidência.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271127skb'
down_revision = 'c271127spi'
branch_labels = None
depends_on = None

TENANT = "tenant IN ('soprolife','eeglife')"
STATES = "('draft','approved','published','archived')"
FOUR_EYES = "state NOT IN ('approved','published') OR (approved_by IS NOT NULL AND approved_by <> author_id)"


def upgrade():
    op.add_column('soprana_article_versions', sa.Column('fact_slugs', sa.JSON()))
    op.create_table(
        'soprana_facts',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('slug', sa.String(60), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('state', sa.String(10), nullable=False),
        sa.Column('label', sa.String(80), nullable=False),
        sa.Column('service_ref', sa.String(60)),
        sa.Column('amount', sa.Numeric(10, 2)),
        sa.Column('partner_unit_id', sa.String(36), sa.ForeignKey('partner_units.id')),
        sa.Column('schedule', sa.JSON()),
        sa.Column('payment_methods', sa.JSON()),
        sa.Column('note', sa.String(200)),
        sa.Column('source', sa.String(200), nullable=False),
        sa.Column('valid_from', sa.Date()),
        sa.Column('valid_until', sa.Date()),
        sa.Column('change_note', sa.String(200)),
        sa.Column('author_id', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('approved_by', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('approved_at', sa.DateTime(timezone=True)),
        sa.Column('published_by', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('published_at', sa.DateTime(timezone=True)),
        sa.Column('archived_by', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('archived_at', sa.DateTime(timezone=True)),
        sa.UniqueConstraint('tenant', 'slug', 'version', name='uq_soprana_facts_tenant'),
        sa.CheckConstraint(TENANT, name='tenant'),
        sa.CheckConstraint("kind IN ('preco','horario','unidade','pagamento')", name='kind'),
        sa.CheckConstraint(f"state IN {STATES}", name='state'),
        sa.CheckConstraint("version >= 1", name='version'),
        sa.CheckConstraint("valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from", name='validity'),
        sa.CheckConstraint(FOUR_EYES, name='four_eyes'),
        sa.CheckConstraint("kind <> 'preco' OR (amount IS NOT NULL AND amount > 0 AND service_ref IS NOT NULL)",
                           name='price_shape'),
        sa.CheckConstraint("kind <> 'unidade' OR partner_unit_id IS NOT NULL", name='unit_shape'),
        sa.CheckConstraint("kind <> 'horario' OR schedule IS NOT NULL", name='hours_shape'),
        sa.CheckConstraint("kind <> 'pagamento' OR payment_methods IS NOT NULL", name='payment_shape'),
    )
    op.create_index('ix_soprana_facts_one_published', 'soprana_facts', ['tenant', 'slug'], unique=True,
                    postgresql_where=sa.text("state = 'published'"), sqlite_where=sa.text("state = 'published'"))
    op.create_table(
        'soprana_proposals',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('article_id', sa.String(36), sa.ForeignKey('soprana_articles.id', ondelete='SET NULL')),
        sa.Column('base_version', sa.Integer()),
        sa.Column('category', sa.String(20)),
        sa.Column('slug', sa.String(60)),
        sa.Column('origin', sa.String(20), nullable=False),
        sa.Column('origin_ref', sa.String(80)),
        sa.Column('title', sa.String(120), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('note', sa.String(300)),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('created_by', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('reviewed_by', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('reviewed_at', sa.DateTime(timezone=True)),
        sa.Column('resulting_version_id', sa.String(36)),
        sa.CheckConstraint(TENANT, name='tenant'),
        sa.CheckConstraint("origin IN ('draft_correction','knowledge_gap','manual')", name='origin'),
        sa.CheckConstraint("status IN ('pending','approved','rejected')", name='status'),
        sa.CheckConstraint("status = 'pending' OR (reviewed_by IS NOT NULL AND reviewed_by <> created_by)",
                           name='reviewed_by_other'),
        sa.CheckConstraint("article_id IS NOT NULL OR (category IS NOT NULL AND slug IS NOT NULL)", name='target'),
    )
    op.create_index('ix_soprana_proposals_tenant_status', 'soprana_proposals', ['tenant', 'status'])


def downgrade():
    bind = op.get_bind()
    if (bind.scalar(sa.text('SELECT count(*) FROM soprana_facts'))
            or bind.scalar(sa.text('SELECT count(*) FROM soprana_proposals'))
            or bind.scalar(sa.text('SELECT count(*) FROM soprana_article_versions WHERE fact_slugs IS NOT NULL'))):
        raise RuntimeError('Soprana contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    op.drop_index('ix_soprana_proposals_tenant_status', table_name='soprana_proposals')
    op.drop_table('soprana_proposals')
    op.drop_index('ix_soprana_facts_one_published', table_name='soprana_facts')
    op.drop_table('soprana_facts')
    with op.batch_alter_table('soprana_article_versions') as batch:
        batch.drop_column('fact_slugs')
