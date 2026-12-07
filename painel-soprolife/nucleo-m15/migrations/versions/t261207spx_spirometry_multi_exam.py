"""posição de realização e identificador externo original da espirometria

LIFE-SPIROMETRY-MULTI-EXAM-01 — caso de 07/12/2026: uma paciente fez duas
espirometrias sem BD no mesmo dia (sentada e deitada). Ambas são exames
distintos e faturáveis. No app do MIR o operador registrou um com o CPF
verdadeiro e o outro com o mesmo CPF seguido de um traço, para o aparelho não
fundir os dois.

`posicao_realizacao`: NULL = histórico sem evidência (nunca presumido);
'nao_informada' = escolha explícita de não informar.

`identificador_externo_original`: o identificador do paciente exatamente como
o equipamento o recebeu (ex.: CPF + traço). Não é chave cadastral — o CPF
cadastral continua sendo o de `people.cpf`, verdadeiro e validado.

Aditiva, nullable, sem backfill.
"""

from alembic import op
import sqlalchemy as sa

revision = "t261207spx"
down_revision = "s261206prvg"
branch_labels = None
depends_on = None

_CHECK = "spirometry_posicao_realizacao_valida"


def upgrade() -> None:
    with op.batch_alter_table("spirometry_exams", schema=None) as batch_op:
        batch_op.add_column(sa.Column("posicao_realizacao", sa.String(length=20), nullable=True))
        batch_op.add_column(
            sa.Column("identificador_externo_original", sa.String(length=40), nullable=True)
        )
        batch_op.create_check_constraint(
            _CHECK,
            "posicao_realizacao IS NULL OR posicao_realizacao IN "
            "('sentada','decubito_dorsal','em_pe','outra','nao_informada')",
        )


def downgrade() -> None:
    with op.batch_alter_table("spirometry_exams", schema=None) as batch_op:
        batch_op.drop_constraint(_CHECK, type_="check")
        batch_op.drop_column("identificador_externo_original")
        batch_op.drop_column("posicao_realizacao")
