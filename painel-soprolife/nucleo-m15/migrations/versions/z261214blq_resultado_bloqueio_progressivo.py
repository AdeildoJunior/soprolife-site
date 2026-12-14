"""Bloqueio progressivo por link no portal de resultados.

Uma coluna nova, `lockout_level`, nas duas tabelas de acesso (espirometria e
EEG). Default 0 no servidor: todo link já emitido continua funcionando
exatamente como antes, sem reemissão e sem backfill.
"""

from alembic import op
import sqlalchemy as sa

revision = "z261214blq"
down_revision = "y261209tec"
branch_labels = None
depends_on = None

TABELAS = ("patient_result_accesses", "eeg_result_accesses")
CHECK = "resultado_nivel_bloqueio"


def upgrade():
    for tabela in TABELAS:
        with op.batch_alter_table(tabela) as batch:
            batch.add_column(sa.Column("lockout_level", sa.Integer(), nullable=False,
                                       server_default="0"))
            batch.create_check_constraint(CHECK, "lockout_level >= 0")


def downgrade():
    # Reverter só remove o degrau: os links continuam válidos e voltam ao
    # resfriamento fixo de 15 minutos da versão anterior.
    for tabela in TABELAS:
        with op.batch_alter_table(tabela) as batch:
            batch.drop_constraint(CHECK, type_="check")
            batch.drop_column("lockout_level")
