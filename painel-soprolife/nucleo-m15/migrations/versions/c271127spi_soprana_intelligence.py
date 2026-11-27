"""CONNECT-05-A — Soprana Intelligence (aditiva).

Base de conhecimento versionada por marca (`soprana_articles`,
`soprana_article_versions`), persona por marca (`soprana_personas`) e retornos
humanos para aprendizado futuro (`soprana_feedback`). Conteúdo institucional,
nunca dado de paciente. Regras no banco:

- quatro olhos: aprovada/publicada exige aprovador diferente do autor;
- no máximo UMA versão publicada por artigo (e uma persona publicada por marca);
- validade coerente; publicada sempre com quem publicou;
- retorno revisado por pessoa diferente de quem o criou.

Downgrade recusa apagar evidência.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271127spi'
down_revision = 'c271127pst'
branch_labels = None
depends_on = None

TENANT = "tenant IN ('soprolife','eeglife')"
CATEGORIES = ("('servicos','exames','preparo','unidades','horarios','precos','pagamentos',"
              "'telemedicina','faq')")
STATES = "('draft','approved','published','archived')"
FOUR_EYES = "state NOT IN ('approved','published') OR (approved_by IS NOT NULL AND approved_by <> author_id)"
TABLES = ('soprana_feedback', 'soprana_personas', 'soprana_article_versions', 'soprana_articles')


def _workflow_columns():
    return [sa.Column('author_id', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
            sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
            sa.Column('approved_by', sa.String(36), sa.ForeignKey('users.id')),
            sa.Column('approved_at', sa.DateTime(timezone=True)),
            sa.Column('published_by', sa.String(36), sa.ForeignKey('users.id')),
            sa.Column('published_at', sa.DateTime(timezone=True)),
            sa.Column('archived_by', sa.String(36), sa.ForeignKey('users.id')),
            sa.Column('archived_at', sa.DateTime(timezone=True))]


def upgrade():
    op.create_table(
        'soprana_articles',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('category', sa.String(20), nullable=False),
        sa.Column('slug', sa.String(60), nullable=False),
        sa.Column('created_by', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint('tenant', 'slug', name='uq_soprana_articles_tenant_slug'),
        sa.UniqueConstraint('id', 'tenant', name='uq_soprana_articles_id_tenant'),
        sa.CheckConstraint(TENANT, name='tenant'),
        sa.CheckConstraint(f"category IN {CATEGORIES}", name='category'),
    )
    op.create_table(
        'soprana_article_versions',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('article_id', sa.String(36), nullable=False),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('state', sa.String(10), nullable=False),
        sa.Column('title', sa.String(120), nullable=False),
        sa.Column('body', sa.Text(), nullable=False),
        sa.Column('keywords', sa.JSON()),
        sa.Column('source', sa.String(200), nullable=False),
        sa.Column('canonical_ref', sa.String(40)),
        sa.Column('valid_from', sa.Date()),
        sa.Column('valid_until', sa.Date()),
        sa.Column('change_note', sa.String(200)),
        *_workflow_columns(),
        sa.ForeignKeyConstraint(['article_id', 'tenant'], ['soprana_articles.id', 'soprana_articles.tenant'],
                                name='fk_soprana_versions_article_tenant', ondelete='CASCADE'),
        sa.UniqueConstraint('article_id', 'version', name='uq_soprana_article_versions_article_id'),
        sa.CheckConstraint(TENANT, name='tenant'),
        sa.CheckConstraint(f"state IN {STATES}", name='state'),
        sa.CheckConstraint("version >= 1", name='version'),
        sa.CheckConstraint("valid_until IS NULL OR valid_from IS NULL OR valid_until >= valid_from", name='validity'),
        sa.CheckConstraint(FOUR_EYES, name='four_eyes'),
        sa.CheckConstraint("state <> 'published' OR published_by IS NOT NULL", name='published_has_actor'),
    )
    op.create_index('ix_soprana_versions_one_published', 'soprana_article_versions', ['article_id'], unique=True,
                    postgresql_where=sa.text("state = 'published'"), sqlite_where=sa.text("state = 'published'"))
    op.create_index('ix_soprana_article_versions_tenant_state', 'soprana_article_versions', ['tenant', 'state'])
    op.create_table(
        'soprana_personas',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.Column('state', sa.String(10), nullable=False),
        sa.Column('display_name', sa.String(40), nullable=False),
        sa.Column('tone', sa.String(200), nullable=False),
        sa.Column('greeting', sa.String(300)),
        sa.Column('closing', sa.String(300)),
        sa.Column('extra_limits', sa.JSON()),
        sa.Column('max_answer_chars', sa.Integer(), nullable=False),
        sa.Column('change_note', sa.String(200)),
        *_workflow_columns(),
        sa.UniqueConstraint('tenant', 'version', name='uq_soprana_personas_tenant'),
        sa.CheckConstraint(TENANT, name='tenant'),
        sa.CheckConstraint(f"state IN {STATES}", name='state'),
        sa.CheckConstraint(FOUR_EYES, name='four_eyes'),
    )
    op.create_index('ix_soprana_personas_one_published', 'soprana_personas', ['tenant'], unique=True,
                    postgresql_where=sa.text("state = 'published'"), sqlite_where=sa.text("state = 'published'"))
    op.create_table(
        'soprana_feedback',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('article_id', sa.String(36), sa.ForeignKey('soprana_articles.id', ondelete='SET NULL')),
        sa.Column('article_version', sa.Integer()),
        sa.Column('kind', sa.String(20), nullable=False),
        sa.Column('note', sa.String(600), nullable=False),
        sa.Column('status', sa.String(10), nullable=False),
        sa.Column('created_by', sa.String(36), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('reviewed_by', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('reviewed_at', sa.DateTime(timezone=True)),
        sa.Column('resulting_version_id', sa.String(36)),
        sa.CheckConstraint(TENANT, name='tenant'),
        sa.CheckConstraint("kind IN ('correction','missing_answer','outdated','wrong_category')", name='kind'),
        sa.CheckConstraint("status IN ('new','accepted','rejected')", name='status'),
        sa.CheckConstraint("status = 'new' OR (reviewed_by IS NOT NULL AND reviewed_by <> created_by)",
                           name='reviewed_by_other'),
    )
    op.create_index('ix_soprana_feedback_tenant_status', 'soprana_feedback', ['tenant', 'status'])


def downgrade():
    bind = op.get_bind()
    if any(bind.scalar(sa.text(f'SELECT count(*) FROM {t}')) for t in TABLES):
        raise RuntimeError('Soprana contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    op.drop_index('ix_soprana_feedback_tenant_status', table_name='soprana_feedback')
    op.drop_index('ix_soprana_personas_one_published', table_name='soprana_personas')
    op.drop_index('ix_soprana_article_versions_tenant_state', table_name='soprana_article_versions')
    op.drop_index('ix_soprana_versions_one_published', table_name='soprana_article_versions')
    for t in TABLES:
        op.drop_table(t)
