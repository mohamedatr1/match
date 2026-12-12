"""Hardening: users.token_version (session revocation) + UNIQUE audit seq.
Idempotent: the 0001 baseline is generated from current model metadata, so on
fresh databases these already exist and are skipped via inspector checks."""
from alembic import op
import sqlalchemy as sa

revision = "0002_hardening"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = [c["name"] for c in insp.get_columns("users")]
    if "token_version" not in cols:
        op.add_column("users", sa.Column("token_version", sa.Integer(), nullable=False, server_default="1"))
    uniques = {u["name"] for u in insp.get_unique_constraints("audit_events")}
    if "uq_audit_org_seq" not in uniques:
        # batch mode: required on SQLite (copy-and-move), harmless on PostgreSQL
        with op.batch_alter_table("audit_events") as batch_op:
            batch_op.create_unique_constraint("uq_audit_org_seq", ["org_id", "seq"])


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    uniques = {u["name"] for u in insp.get_unique_constraints("audit_events")}
    if "uq_audit_org_seq" in uniques:
        with op.batch_alter_table("audit_events") as batch_op:
            batch_op.drop_constraint("uq_audit_org_seq", type_="unique")
    cols = [c["name"] for c in insp.get_columns("users")]
    if "token_version" in cols:
        op.drop_column("users", "token_version")
