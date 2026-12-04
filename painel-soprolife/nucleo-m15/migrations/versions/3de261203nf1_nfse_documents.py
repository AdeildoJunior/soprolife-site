"""Private gzip storage for the original authorized NFS-e XML."""

import sqlalchemy as sa
from alembic import op

revision = "3de261203nf1"
down_revision = "e231126msol"
branch_labels = None
depends_on = None
REQUEST_TABLE = "fiscal_issuance_requests"
AMOUNT_CHECK = "fiscal_issuance_request_amount"


def upgrade():
    op.add_column("fiscal_artifacts", sa.Column("xml_gzip", sa.LargeBinary()))
    condition = sa.text("xml_gzip IS NOT NULL")
    op.create_index("uq_fiscal_artifacts_archived_xml", "fiscal_artifacts",
                    ["document_id"], unique=True, postgresql_where=condition,
                    sqlite_where=condition)
    with op.batch_alter_table(REQUEST_TABLE) as batch:
        batch.drop_constraint(AMOUNT_CHECK, type_="check")
        batch.alter_column("amount_confirmed", existing_type=sa.Numeric(12, 2), nullable=True)
        batch.create_check_constraint(
            AMOUNT_CHECK, "(kind = 'reconcile' AND amount_confirmed IS NULL) "
            "OR (amount_confirmed IS NOT NULL AND amount_confirmed > 0)")


def downgrade():
    archived = op.get_bind().execute(sa.text(
        "SELECT 1 FROM fiscal_artifacts WHERE xml_gzip IS NOT NULL LIMIT 1"
    )).scalar()
    if archived:
        raise RuntimeError("Downgrade recusado: há XML autorizado em guarda fiscal.")
    null_amount = op.get_bind().execute(sa.text(
        "SELECT 1 FROM fiscal_issuance_requests WHERE amount_confirmed IS NULL LIMIT 1"
    )).scalar()
    if null_amount:
        raise RuntimeError("Downgrade recusado: há pedidos de consulta sem valor fiscal declarado.")
    with op.batch_alter_table(REQUEST_TABLE) as batch:
        batch.drop_constraint(AMOUNT_CHECK, type_="check")
        batch.alter_column("amount_confirmed", existing_type=sa.Numeric(12, 2), nullable=False)
        batch.create_check_constraint(AMOUNT_CHECK, "amount_confirmed > 0")
    op.drop_index("uq_fiscal_artifacts_archived_xml", table_name="fiscal_artifacts")
    op.drop_column("fiscal_artifacts", "xml_gzip")
