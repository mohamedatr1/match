"""SSO + MFA user fields (idempotent for fresh DBs where 0001 baseline from
current metadata may already include them)."""
from alembic import op
import sqlalchemy as sa

revision = "0004_sso_mfa"
down_revision = "0003_jobs_currencies"
branch_labels = None
depends_on = None

COLUMNS = [
    ("auth_provider", sa.String(16), "local"),
    ("sso_subject", sa.String(255), None),
    ("totp_enabled", sa.Boolean(), "0"),
    ("totp_secret_enc", sa.Text(), None),
    ("recovery_code_hashes", sa.JSON(), "[]"),
]


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    cols = {c["name"] for c in insp.get_columns("users")}
    for name, type_, default in COLUMNS:
        if name not in cols:
            kw = {}
            if default is not None:
                kw["server_default"] = default
            op.add_column("users", sa.Column(name, type_, nullable=False if name != "sso_subject" and name != "totp_secret_enc" else True, **kw) if name in ("auth_provider", "totp_enabled", "recovery_code_hashes") else sa.Column(name, type_))
    uniques = {u["name"] for u in insp.get_unique_constraints("users")}
    if "uq_sso_provider_subject" not in uniques:
        with op.batch_alter_table("users") as batch_op:
            batch_op.create_unique_constraint("uq_sso_provider_subject", ["auth_provider", "sso_subject"])


def downgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    uniques = {u["name"] for u in insp.get_unique_constraints("users")}
    if "uq_sso_provider_subject" in uniques:
        with op.batch_alter_table("users") as batch_op:
            batch_op.drop_constraint("uq_sso_provider_subject", type_="unique")
    cols = {c["name"] for c in insp.get_columns("users")}
    for name, _, _ in reversed(COLUMNS):
        if name in cols:
            op.drop_column("users", name)
