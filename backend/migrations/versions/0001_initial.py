"""Initial schema (baseline generated from app.models metadata; verified by
`alembic upgrade head` from an empty database — see OPERATIONS.md)."""
import os, sys
from alembic import op

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
from app.database import Base  # noqa: E402
import app.models  # noqa: E402,F401

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    Base.metadata.create_all(bind=op.get_bind())


def downgrade():
    Base.metadata.drop_all(bind=op.get_bind())
