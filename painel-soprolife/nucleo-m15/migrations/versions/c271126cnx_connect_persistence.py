"""CONNECT-02-A — persistência do SoproLife Connect (aditiva, separada de w141126wa).

Cria só tabelas `connect_*`; nenhuma tabela existente é alterada. Conteúdo
existe apenas cifrado (AES-GCM na aplicação). FKs compostas (id, tenant)
impedem pendurar mensagem/rascunho de uma marca em conversa de outra.

No PostgreSQL, triggers acrescentam duas garantias que a aplicação também
mantém: conteúdo eliminado/expirado nunca volta a `present`, e marca,
conversa e direção de uma linha nunca mudam.

Downgrade recusa apagar evidência: com qualquer linha, preserve o schema e
desligue `M15_CONNECT_ENABLED`.
"""
from alembic import op
import sqlalchemy as sa

revision = 'c271126cnx'
down_revision = 'e231126msol'
branch_labels = None
depends_on = None

TENANTS = "tenant IN ('soprolife','eeglife')"
CHANNELS = "channel IN ('whatsapp','instagram','webchat')"
STATES = "('new','triage','awaiting_human','human_active','resolved','blocked')"
IDENTITY = "('unknown','suggested','ambiguous','confirmed')"
REASONS = ("('urgency_signal','clinical_question','opt_out_requested','untrusted_instruction_detected',"
           "'identity_required','human_requested','operator_decision')")
CONTENT_STATES = "content_state IN ('present','absent','expired','erased')"
CONTENT_SHAPE = ("(content_state = 'present' AND content_ct IS NOT NULL AND content_nonce IS NOT NULL "
                 "AND content_key_version IS NOT NULL) OR (content_state <> 'present' AND content_ct IS NULL "
                 "AND content_nonce IS NULL AND content_key_version IS NULL)")
TABLES = ('connect_erasures', 'connect_suppressions', 'connect_preferences', 'connect_drafts',
          'connect_messages', 'connect_event_receipts', 'connect_conversations')


def _content_columns():
    return [sa.Column('content_state', sa.String(10), nullable=False),
            sa.Column('content_key_version', sa.String(8)),
            sa.Column('content_nonce', sa.LargeBinary()),
            sa.Column('content_ct', sa.LargeBinary())]


def upgrade():
    op.create_table(
        'connect_conversations',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('channel', sa.String(20), nullable=False),
        sa.Column('account_id', sa.String(64), nullable=False),
        sa.Column('sender_ref', sa.String(64), nullable=False),
        sa.Column('sender_hint', sa.String(16), nullable=False),
        sa.Column('state', sa.String(20), nullable=False),
        sa.Column('priority', sa.String(10), nullable=False),
        sa.Column('identity_status', sa.String(12), nullable=False),
        sa.Column('identity_person_id', sa.String(36), sa.ForeignKey('people.id')),
        sa.Column('identity_candidates', sa.Integer(), nullable=False),
        sa.Column('observed_status', sa.String(12), nullable=False),
        sa.Column('observed_person_id', sa.String(36), sa.ForeignKey('people.id')),
        sa.Column('observed_candidates', sa.Integer(), nullable=False),
        sa.Column('observed_candidate_ids', sa.JSON()),
        sa.Column('observed_archived', sa.Boolean(), nullable=False),
        sa.Column('assigned_to', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('handoff_reason', sa.String(40)),
        sa.Column('flags', sa.JSON()),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('first_inbound_at', sa.DateTime(timezone=True)),
        sa.Column('last_inbound_at', sa.DateTime(timezone=True)),
        sa.Column('first_human_reply_at', sa.DateTime(timezone=True)),
        sa.Column('erased_at', sa.DateTime(timezone=True)),
        sa.Column('version', sa.Integer(), nullable=False),
        sa.UniqueConstraint('tenant', 'channel', 'account_id', 'sender_ref', name='uq_connect_conversation_sender'),
        sa.UniqueConstraint('id', 'tenant', name='uq_connect_conversation_id_tenant'),
        sa.CheckConstraint(TENANTS, name='tenant'),
        sa.CheckConstraint(CHANNELS, name='channel'),
        sa.CheckConstraint(f"state IN {STATES}", name='state'),
        sa.CheckConstraint("priority IN ('normal','urgent')", name='priority'),
        sa.CheckConstraint(f"identity_status IN {IDENTITY}", name='identity_status'),
        sa.CheckConstraint(f"observed_status IN {IDENTITY}", name='observed_status'),
        sa.CheckConstraint(f"handoff_reason IS NULL OR handoff_reason IN {REASONS}", name='handoff_reason'),
        sa.CheckConstraint("version >= 1", name='version'),
        sa.CheckConstraint("state <> 'human_active' OR assigned_to IS NOT NULL", name='active_has_owner'),
    )
    op.create_index('ix_connect_conversations_tenant_state', 'connect_conversations', ['tenant', 'state'])
    op.create_index('ix_connect_conversations_assigned_to', 'connect_conversations', ['assigned_to'])

    op.create_table(
        'connect_event_receipts',
        sa.Column('tenant', sa.String(20), primary_key=True),
        sa.Column('channel', sa.String(20), primary_key=True),
        sa.Column('account_id', sa.String(64), primary_key=True),
        sa.Column('event_key', sa.String(64), primary_key=True),
        sa.Column('kind', sa.String(10), nullable=False),
        sa.Column('received_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(TENANTS, name='tenant'),
        sa.CheckConstraint(CHANNELS, name='channel'),
        sa.CheckConstraint("kind IN ('message','echo','status','system')", name='kind'),
    )
    op.create_index('ix_connect_event_receipts_expires_at', 'connect_event_receipts', ['expires_at'])

    op.create_table(
        'connect_messages',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('conversation_id', sa.String(36), nullable=False),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('direction', sa.String(3), nullable=False),
        sa.Column('content_type', sa.String(12), nullable=False),
        sa.Column('at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('author_id', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('provider_ref', sa.String(80)),
        sa.Column('reply_key', sa.String(36)),
        sa.Column('reply_draft_id', sa.String(36)),
        *_content_columns(),
        sa.ForeignKeyConstraint(['conversation_id', 'tenant'],
                                ['connect_conversations.id', 'connect_conversations.tenant'],
                                name='fk_connect_messages_conversation_tenant', ondelete='CASCADE'),
        sa.UniqueConstraint('conversation_id', 'author_id', 'reply_key', name='uq_connect_message_reply_key'),
        sa.CheckConstraint(TENANTS, name='tenant'),
        sa.CheckConstraint("direction IN ('in','out')", name='direction'),
        sa.CheckConstraint("content_type IN ('text','image','audio','document','video','sticker','unsupported')",
                           name='content_type'),
        sa.CheckConstraint(CONTENT_STATES, name='content_state'),
        sa.CheckConstraint(CONTENT_SHAPE, name='content_shape'),
        sa.CheckConstraint("direction = 'out' OR (author_id IS NULL AND reply_key IS NULL)",
                           name='inbound_has_no_author'),
    )
    op.create_index('ix_connect_messages_conversation_at', 'connect_messages', ['conversation_id', 'at'])
    op.create_index('ix_connect_messages_expires_present', 'connect_messages', ['expires_at', 'content_state'])

    op.create_table(
        'connect_drafts',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('conversation_id', sa.String(36), nullable=False),
        sa.Column('tenant', sa.String(20), nullable=False),
        sa.Column('kb_ref', sa.String(80), nullable=False),
        sa.Column('status', sa.String(20), nullable=False),
        sa.Column('decided_by', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('decided_at', sa.DateTime(timezone=True)),
        sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        *_content_columns(),
        sa.ForeignKeyConstraint(['conversation_id', 'tenant'],
                                ['connect_conversations.id', 'connect_conversations.tenant'],
                                name='fk_connect_drafts_conversation_tenant', ondelete='CASCADE'),
        sa.CheckConstraint(TENANTS, name='tenant'),
        sa.CheckConstraint("status IN ('pending_approval','approved','discarded')", name='status'),
        sa.CheckConstraint(CONTENT_STATES, name='content_state'),
        sa.CheckConstraint(CONTENT_SHAPE, name='content_shape'),
        sa.CheckConstraint("status <> 'pending_approval' OR content_state = 'present'", name='pending_has_content'),
    )
    op.create_index('ix_connect_drafts_conversation', 'connect_drafts', ['conversation_id'])
    op.create_index('ix_connect_drafts_expires_present', 'connect_drafts', ['expires_at', 'content_state'])

    op.create_table(
        'connect_preferences',
        sa.Column('tenant', sa.String(20), primary_key=True),
        sa.Column('sender_ref', sa.String(64), primary_key=True),
        sa.Column('pref_key', sa.String(40), primary_key=True),
        sa.Column('value_key_version', sa.String(8), nullable=False),
        sa.Column('value_nonce', sa.LargeBinary(), nullable=False),
        sa.Column('value_ct', sa.LargeBinary(), nullable=False),
        sa.Column('updated_by', sa.String(36), sa.ForeignKey('users.id')),
        sa.Column('updated_at', sa.DateTime(timezone=True), nullable=False),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(TENANTS, name='tenant'),
        sa.CheckConstraint("pref_key IN ('canal_preferido','melhor_horario','unidade_preferida','idioma')",
                           name='pref_key'),
    )
    op.create_index('ix_connect_preferences_expires_at', 'connect_preferences', ['expires_at'])

    for table, extra in (('connect_suppressions', [sa.Column('reason', sa.String(40), nullable=False),
                                                   sa.Column('created_at', sa.DateTime(timezone=True), nullable=False),
                                                   sa.CheckConstraint("reason IN ('opt_out_requested')", name='reason')]),
                         ('connect_erasures', [sa.Column('erased_at', sa.DateTime(timezone=True), nullable=False),
                                               sa.Column('erased_by', sa.String(36), sa.ForeignKey('users.id'))])):
        op.create_table(
            table,
            sa.Column('tenant', sa.String(20), primary_key=True),
            sa.Column('channel', sa.String(20), primary_key=True),
            sa.Column('account_id', sa.String(64), primary_key=True),
            sa.Column('sender_ref', sa.String(64), primary_key=True),
            *extra,
            sa.CheckConstraint(TENANTS, name='tenant'),
            sa.CheckConstraint(CHANNELS, name='channel'),
        )

    if op.get_bind().dialect.name == 'postgresql':
        op.execute("""
            CREATE FUNCTION connect_content_guard() RETURNS trigger AS $$
            BEGIN
                IF NEW.tenant <> OLD.tenant OR NEW.conversation_id <> OLD.conversation_id THEN
                    RAISE EXCEPTION 'connect: marca/conversa imutáveis';
                END IF;
                IF OLD.content_state <> 'present' AND NEW.content_state = 'present' THEN
                    RAISE EXCEPTION 'connect: conteúdo removido não pode voltar';
                END IF;
                RETURN NEW;
            END $$ LANGUAGE plpgsql""")
        op.execute("""
            CREATE FUNCTION connect_conversation_guard() RETURNS trigger AS $$
            BEGIN
                IF NEW.tenant <> OLD.tenant OR NEW.channel <> OLD.channel OR NEW.account_id <> OLD.account_id
                   OR NEW.sender_ref <> OLD.sender_ref THEN
                    RAISE EXCEPTION 'connect: escopo da conversa é imutável';
                END IF;
                IF OLD.state = 'blocked' AND NEW.state <> 'blocked' THEN
                    RAISE EXCEPTION 'connect: conversa bloqueada não é desbloqueada pelo Connect';
                END IF;
                RETURN NEW;
            END $$ LANGUAGE plpgsql""")
        op.execute("""
            CREATE FUNCTION connect_suppression_guard() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'connect: supressão (opt-out) é append-only';
            END $$ LANGUAGE plpgsql""")
        for table in ('connect_messages', 'connect_drafts'):
            op.execute(f"CREATE TRIGGER trg_{table}_guard BEFORE UPDATE ON {table} "
                       "FOR EACH ROW EXECUTE FUNCTION connect_content_guard()")
        op.execute("CREATE TRIGGER trg_connect_conversations_guard BEFORE UPDATE ON connect_conversations "
                   "FOR EACH ROW EXECUTE FUNCTION connect_conversation_guard()")
        op.execute("CREATE TRIGGER trg_connect_suppressions_guard BEFORE UPDATE OR DELETE ON connect_suppressions "
                   "FOR EACH ROW EXECUTE FUNCTION connect_suppression_guard()")


def downgrade():
    bind = op.get_bind()
    if any(bind.scalar(sa.text(f'SELECT count(*) FROM {t}')) for t in TABLES):
        raise RuntimeError('Connect contém evidência; preserve o schema e desligue M15_CONNECT_ENABLED.')
    if bind.dialect.name == 'postgresql':
        for table in ('connect_messages', 'connect_drafts', 'connect_conversations', 'connect_suppressions'):
            op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_guard ON {table}")
        for fn in ('connect_content_guard', 'connect_conversation_guard', 'connect_suppression_guard'):
            op.execute(f"DROP FUNCTION IF EXISTS {fn}()")
    for table in TABLES:
        op.drop_table(table)
