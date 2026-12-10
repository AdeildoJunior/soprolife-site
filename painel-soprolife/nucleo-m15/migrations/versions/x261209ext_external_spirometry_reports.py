"""Evidence and delivery of independently authored spirometry reports."""

from alembic import op
import sqlalchemy as sa

revision = "x261209ext"
down_revision = "m261207fin"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "external_spirometry_reports",
        sa.Column("exam_id", sa.String(36), sa.ForeignKey("spirometry_exams.id"), primary_key=True),
        sa.Column("provider", sa.String(120), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("recorded_by", sa.String(36), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("physician", sa.String(120)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("pdf", sa.LargeBinary()),
        sa.Column("pdf_sha256", sa.String(64)),
        sa.Column("attached_at", sa.DateTime(timezone=True)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
    )


def downgrade():
    if op.get_bind().scalar(sa.text("SELECT 1 FROM external_spirometry_reports LIMIT 1")):
        raise RuntimeError("Preserve external report evidence and roll back only the application.")
    op.drop_table("external_spirometry_reports")
