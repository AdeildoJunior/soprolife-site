"""Join the NFS-e/Connect merge (m261204cnxf) and Connect privacy (c041204prv).

c041204prv was already applied in local demo/homologation databases on top of
c291129auto, so its parent is kept and this empty revision unites both lines.
No schema change."""

revision = "m261205prvx"
down_revision = ("m261204cnxf", "c041204prv")
branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
