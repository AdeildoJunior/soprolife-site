"""Preserve the technical PDF attached during an external referral."""

from alembic import op
import sqlalchemy as sa

revision = "y261209tec"
down_revision = "x261209ext"
branch_labels = None
depends_on = None

EVIDENCE_CHECK = "ck_external_spirometry_reports_technical_pdf_integrity"


def upgrade():
    with op.batch_alter_table("external_spirometry_reports") as batch:
        batch.add_column(sa.Column("technical_pdf", sa.LargeBinary(), nullable=True))
        batch.add_column(sa.Column("technical_pdf_sha256", sa.String(64), nullable=True))
        batch.create_check_constraint(op.f(EVIDENCE_CHECK),
                                      "(technical_pdf IS NULL) = (technical_pdf_sha256 IS NULL)")


def downgrade():
    if op.get_bind().scalar(sa.text(
        "SELECT 1 FROM external_spirometry_reports WHERE technical_pdf IS NOT NULL LIMIT 1"
    )):
        raise RuntimeError("Preserve external technical PDFs and roll back only the application.")
    with op.batch_alter_table("external_spirometry_reports") as batch:
        batch.drop_constraint(op.f(EVIDENCE_CHECK), type_="check")
        batch.drop_column("technical_pdf_sha256")
        batch.drop_column("technical_pdf")
