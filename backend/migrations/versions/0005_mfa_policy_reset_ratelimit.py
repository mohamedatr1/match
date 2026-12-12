"""require_mfa policy, DB-backed rate limiting, password reset tokens (idempotent)."""
import os, sys
from alembic import op
import sqlalchemy as sa

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app.database import Base  # noqa: E402
from app.models import PasswordResetToken, RateLimitEvent  # noqa: E402,F401

revision = "0005_mfa_policy_reset_ratelimit"
down_revision = "0004_sso_mfa"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("organizations")}
    if "require_mfa" not in cols:
        op.add_column("organizations", sa.Column("require_mfa", sa.Boolean(), nullable=False, server_default="0"))
    existing = set(insp.get_table_names())
    if "rate_limit_events" not in existing:
        RateLimitEvent.__table__.create(bind=bind, checkfirst=True)
    if "password_reset_tokens" not in existing:
        PasswordResetToken.__table__.create(bind=bind, checkfirst=True)


def downgrade():
    bind = op.get_bind()
    existing = set(sa.inspect(bind).get_table_names())
    if "password_reset_tokens" in existing:
        PasswordResetToken.__table__.drop(bind=bind, checkfirst=True)
    if "rate_limit_events" in existing:
        RateLimitEvent.__table__.drop(bind=bind, checkfirst=True)
    cols = {c["name"] for c in sa.inspect(bind).get_columns("organizations")}
    if "require_mfa" in cols:
        op.drop_column("organizations", "require_mfa")
