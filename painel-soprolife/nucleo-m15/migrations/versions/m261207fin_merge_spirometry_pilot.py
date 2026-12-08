"""Join LIFE-SPIROMETRY-MULTI-EXAM-01 (t261207spx) and PILOT-FINAL-01 (p261206plt).

Both revisions sit on s261206prvg and may already be applied: t261207spx in
production (1abb658), p261206plt in demo/homologation databases. Their IDs
and parents are kept; this empty revision unites both lines
(LIFE-FINAL-CONSOLIDATION-01). No schema change."""

revision = "m261207fin"
down_revision = ("t261207spx", "p261206plt")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
