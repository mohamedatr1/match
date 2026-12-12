"""Match allocations (explicit confirmed allocations), worker fencing
generation, run engine version + input snapshot. Idempotent."""
import os, sys
from alembic import op
import sqlalchemy as sa

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app.database import Base  # noqa: E402
from app.models import MatchAllocation  # noqa: E402,F401

revision = "0006_allocations_fencing"
down_revision = "0005_mfa_policy_reset_ratelimit"
branch_labels = None
depends_on = None


def _add_col(table, name, type_, **kw):
    insp = sa.inspect(op.get_bind())
    cols = {c["name"] for c in insp.get_columns(table)}
    if name not in cols:
        op.add_column(table, sa.Column(name, type_, **kw))


def upgrade():
    bind = op.get_bind()
    if "match_allocations" not in sa.inspect(bind).get_table_names():
        MatchAllocation.__table__.create(bind=bind, checkfirst=True)
    _add_col("jobs", "fencing_generation", sa.Integer(), nullable=False, server_default="0")
    _add_col("jobs", "last_heartbeat_at", sa.DateTime(timezone=True))
    _add_col("reconciliation_runs", "engine_version", sa.String(32), nullable=False, server_default="1")
    _add_col("reconciliation_runs", "snapshot", sa.JSON(), nullable=False, server_default="{}")


def downgrade():
    bind = op.get_bind()
    if "match_allocations" in sa.inspect(bind).get_table_names():
        MatchAllocation.__table__.drop(bind=bind, checkfirst=True)
    for table, col in (("reconciliation_runs", "snapshot"), ("reconciliation_runs", "engine_version"),
                       ("jobs", "last_heartbeat_at"), ("jobs", "fencing_generation")):
        cols = {c["name"] for c in sa.inspect(bind).get_columns(table)}
        if col in cols:
            op.drop_column(table, col)
