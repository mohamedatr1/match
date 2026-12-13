"""Sign-convention evidence columns + legacy migration outcomes (idempotent)."""
import os, sys
from alembic import op
import sqlalchemy as sa

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app.database import Base  # noqa: E402
from app.models import LegacyMigrationOutcome  # noqa: E402,F401

revision = "0007_sign_conventions_legacy"
down_revision = "0006_allocations_fencing"
branch_labels = None
depends_on = None


def _add_col(table, name, type_, **kw):
    insp = sa.inspect(op.get_bind())
    if name not in {c["name"] for c in insp.get_columns(table)}:
        op.add_column(table, sa.Column(name, type_, **kw))


def upgrade():
    _add_col("normalized_transactions", "source_direction_raw", sa.String(64))
    _add_col("normalized_transactions", "sign_convention", sa.String(32))
    _add_col("normalized_transactions", "normalization_evidence", sa.JSON(), nullable=False, server_default="{}")
    bind = op.get_bind()
    if "legacy_migration_outcomes" not in sa.inspect(bind).get_table_names():
        LegacyMigrationOutcome.__table__.create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    if "legacy_migration_outcomes" in sa.inspect(bind).get_table_names():
        LegacyMigrationOutcome.__table__.drop(bind=bind, checkfirst=True)
    for col in ("normalization_evidence", "sign_convention", "source_direction_raw"):
        cols = {c["name"] for c in sa.inspect(bind).get_columns("normalized_transactions")}
        if col in cols:
            op.drop_column("normalized_transactions", col)
