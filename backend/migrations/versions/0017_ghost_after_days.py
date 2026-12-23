"""Mark applications with no reply as ghosted after N days (30 by default, 0 = never), per user

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_settings", sa.Column("ghost_after_days", sa.Integer, nullable=False, server_default="30"))


def downgrade() -> None:
    op.drop_column("user_settings", "ghost_after_days")
