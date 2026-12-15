"""ai keys per workspace

Revision ID: 0007
Revises: 0006
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Test results must never leak between workspaces, so the health table becomes per workspace.
    # It only holds connection-test results, so it is recreated.
    op.drop_table("ai_provider_health")
    op.create_table("ai_provider_health",
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("last_test_at", sa.DateTime(), nullable=True),
        sa.Column("last_ok_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("models", sa.JSON(), nullable=True),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("workspace_id", "provider"))
    op.create_table("ai_provider_keys",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("last4", sa.String(length=4), nullable=False),
        sa.Column("updated_by", sa.String(length=36), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"]),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "provider"))
    op.create_index(op.f("ix_ai_provider_keys_updated_by"), "ai_provider_keys", ["updated_by"], unique=False)
    op.create_index(op.f("ix_ai_provider_keys_workspace_id"), "ai_provider_keys", ["workspace_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_ai_provider_keys_workspace_id"), table_name="ai_provider_keys")
    op.drop_index(op.f("ix_ai_provider_keys_updated_by"), table_name="ai_provider_keys")
    op.drop_table("ai_provider_keys")
    op.drop_table("ai_provider_health")
    op.create_table("ai_provider_health",
        sa.Column("provider", sa.String(length=20), nullable=False),
        sa.Column("last_test_at", sa.DateTime(), nullable=True),
        sa.Column("last_ok_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("models", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("provider"))
