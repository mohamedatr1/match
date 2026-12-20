"""Memo/description and counterparty columns on normalized transactions."""
from alembic import op
import sqlalchemy as sa

revision = "0009_memo_counterparty"
down_revision = "0008_soft_delete_flags"
branch_labels = None
depends_on = None


def _add_col(table, name, type_, **kw):
    insp = sa.inspect(op.get_bind())
    if name not in {c["name"] for c in insp.get_columns(table)}:
        op.add_column(table, sa.Column(name, type_, **kw))


def upgrade():
    _add_col("normalized_transactions", "memo", sa.String(1000))
    _add_col("normalized_transactions", "counterparty", sa.String(500))


def downgrade():
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("normalized_transactions")}
    for col in ("memo", "counterparty"):
        if col in cols:
            op.drop_column("normalized_transactions", col)
