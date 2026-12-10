"""Mail rules (label / read / archive mail from a sender, and read the jobs in job alerts)

Revision ID: 0016
Revises: 0015
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mail_rules",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("user_id", sa.Integer, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("name", sa.String(100), nullable=False, server_default=""),
        sa.Column("from_match", sa.String(320), nullable=False),
        sa.Column("from_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("label", sa.String(200), nullable=False, server_default=""),
        sa.Column("mark_read", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("archive", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("collect_jobs", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("position", sa.Integer, nullable=False, server_default="0"),
        sa.Column("matched_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("jobs_added", sa.Integer, nullable=False, server_default="0"),
        sa.Column("last_matched_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column(
        "gmail_messages",
        sa.Column("rule_id", sa.Integer, sa.ForeignKey("mail_rules.id", ondelete="SET NULL"), nullable=True),
    )
    op.add_column("gmail_messages", sa.Column("jobs_found", sa.Integer, nullable=False, server_default="0"))
    op.add_column("gmail_messages", sa.Column("jobs_added", sa.Integer, nullable=False, server_default="0"))
    op.add_column("gmail_messages", sa.Column("details", sa.JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("gmail_messages", "details")
    op.drop_column("gmail_messages", "jobs_added")
    op.drop_column("gmail_messages", "jobs_found")
    op.drop_column("gmail_messages", "rule_id")
    op.drop_table("mail_rules")
