"""Serverless-ready evidence storage + DB-backed audit anchors (idempotent)."""
from alembic import op
import sqlalchemy as sa

revision = "0010_serverless_storage"
down_revision = "0009_memo_counterparty"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("import_batches")}
    if "original_bytes" not in cols:
        op.add_column("import_batches", sa.Column("original_bytes", sa.LargeBinary(), nullable=True))
    if "audit_anchors" not in insp.get_table_names():
        op.create_table(
            "audit_anchors",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("org_id", sa.String(36), sa.ForeignKey("organizations.id"), nullable=False),
            sa.Column("seq", sa.Integer(), nullable=False),
            sa.Column("head_hash", sa.String(64), nullable=False),
            sa.Column("prev_anchor_hash", sa.String(64), nullable=False),
            sa.Column("anchor_hash", sa.String(64), nullable=False),
            sa.Column("anchored_at", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_audit_anchors_org_id", "audit_anchors", ["org_id"])


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "audit_anchors" in insp.get_table_names():
        op.drop_table("audit_anchors")
    cols = {c["name"] for c in insp.get_columns("import_batches")}
    if "original_bytes" in cols:
        op.drop_column("import_batches", "original_bytes")
