"""Soft-delete markers for financial accounts and import profiles (idempotent).

Accounts/profiles referenced by imported batches are hidden from active
master-data lists instead of being hard-deleted, preserving evidence and the
audit trail. Unused rows are still hard-deleted.
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_soft_delete_flags"
down_revision = "0007_sign_conventions_legacy"
branch_labels = None
depends_on = None


def _add_col(table, name, type_, **kw):
    insp = sa.inspect(op.get_bind())
    if name not in {c["name"] for c in insp.get_columns(table)}:
        op.add_column(table, sa.Column(name, type_, **kw))


def upgrade():
    _add_col("financial_accounts", "deleted_at", sa.DateTime(timezone=True))
    _add_col("import_profiles", "deleted_at", sa.DateTime(timezone=True))


def downgrade():
    bind = op.get_bind()
    for table, col in (("financial_accounts", "deleted_at"), ("import_profiles", "deleted_at")):
        cols = {c["name"] for c in sa.inspect(bind).get_columns(table)}
        if col in cols:
            op.drop_column(table, col)

