"""CONNECT-05-D — Soprana LLM (aditiva).

- `soprana_llm_usage`: consumo por marca, dia e provedor (requisições, tokens de
  entrada/saída, quedas para o modo local, respostas recusadas pela checagem de
  fundamentação). Sem conteúdo: só contagens. Base do limite diário de tokens.
- `soprana_proposals`: SINAL do atendimento (`draft_correction`) nasce SEM texto
  — o CHECK passa a exigir isso; propostas editoriais seguem com texto só
  enquanto pendentes.

Downgrade recusa apagar evidência.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271127llm'
down_revision = 'c271127sec'
branch_labels = None
depends_on = None

TENANT = "tenant IN ('soprolife','eeglife')"
CONTENT_05C = ("(status = 'pending' AND title IS NOT NULL AND body IS NOT NULL AND redacted_at IS NULL) OR "
               "(status <> 'pending' AND title IS NULL AND body IS NULL AND note IS NULL AND redacted_at IS NOT NULL)")
CONTENT_05D = ("(status = 'pending' AND origin = 'draft_correction' AND title IS NULL AND body IS NULL "
               "AND redacted_at IS NULL) OR "
               "(status = 'pending' AND origin <> 'draft_correction' AND title IS NOT NULL AND body IS NOT NULL "
               "AND redacted_at IS NULL) OR "
               "(status <> 'pending' AND title IS NULL AND body IS NULL AND note IS NULL AND redacted_at IS NOT NULL)")


def upgrade():
    op.create_table(
        'soprana_llm_usage',
        sa.Column('tenant', sa.String(20), primary_key=True),
        sa.Column('day', sa.Date(), primary_key=True),
        sa.Column('provider', sa.String(20), primary_key=True),
        sa.Column('requests', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('input_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('output_tokens', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('fallbacks', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('rejected', sa.Integer(), nullable=False, server_default='0'),
        sa.CheckConstraint(TENANT, name='tenant'),
        sa.CheckConstraint("requests >= 0 AND input_tokens >= 0 AND output_tokens >= 0 AND fallbacks >= 0 "
                           "AND rejected >= 0", name='non_negative'),
    )
    bind = op.get_bind()
    if bind.scalar(sa.text("SELECT count(*) FROM soprana_proposals WHERE status = 'pending' "
                           "AND origin = 'draft_correction'")):
        # Propostas de correção pendentes COM texto (formato 05-C): o texto sai antes
        # do novo CHECK — expiram, como qualquer conteúdo vindo do atendimento.
        bind.execute(sa.text("UPDATE soprana_proposals SET status = 'expired', title = NULL, body = NULL, "
                             "note = NULL, redacted_at = CURRENT_TIMESTAMP WHERE status = 'pending' "
                             "AND origin = 'draft_correction'"))
    with op.batch_alter_table('soprana_proposals', recreate='always') as batch:
        batch.drop_constraint('content_only_while_pending', type_='check')
        batch.create_check_constraint('content_only_while_pending', CONTENT_05D)


def downgrade():
    bind = op.get_bind()
    if (bind.scalar(sa.text('SELECT count(*) FROM soprana_llm_usage'))
            or bind.scalar(sa.text("SELECT count(*) FROM soprana_proposals WHERE status = 'pending' "
                                   "AND origin = 'draft_correction'"))):
        raise RuntimeError('Soprana contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    with op.batch_alter_table('soprana_proposals', recreate='always') as batch:
        batch.drop_constraint('content_only_while_pending', type_='check')
        batch.create_check_constraint('content_only_while_pending', CONTENT_05C)
    op.drop_table('soprana_llm_usage')
