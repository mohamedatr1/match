"""Durable jobs table + currency metadata backfill (missing ISO currencies)."""
import os, sys
from alembic import op
import sqlalchemy as sa

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app.database import Base  # noqa: E402
from app.financial import SEED_MINOR_UNITS  # noqa: E402
from app.models import Job  # noqa: E402,F401

revision = "0003_jobs_currencies"
down_revision = "0002_hardening"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "jobs" not in insp.get_table_names():
        Job.__table__.create(bind=bind, checkfirst=True)
    # Backfill any missing currency metadata rows (never overwrite existing).
    existing = {r[0] for r in bind.execute(sa.text("SELECT code FROM currencies")).fetchall()}
    for code, minor in SEED_MINOR_UNITS.items():
        if code not in existing:
            bind.execute(sa.text("INSERT INTO currencies (code, minor_units, metadata_version) VALUES (:c, :m, 1)"),
                         {"c": code, "m": minor})


def downgrade():
    bind = op.get_bind()
    if "jobs" in sa.inspect(bind).get_table_names():
        Job.__table__.drop(bind=bind, checkfirst=True)
