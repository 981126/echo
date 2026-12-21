"""R-288 新操作回执，无历史回填。"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "r288operations"
down_revision = "r285softdelete"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operation_receipts",
        sa.Column("operation_id", sa.Uuid(as_uuid=False), primary_key=True),
        sa.Column("item_key", sa.String(160), primary_key=True),
        sa.Column("scope", sa.String(160), nullable=False),
        sa.Column("action", sa.String(160), nullable=False),
        sa.Column("request_digest", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("status_code", sa.SmallInteger()),
        sa.Column("result_ref", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("operation_receipts")
