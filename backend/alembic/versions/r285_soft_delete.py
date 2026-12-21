"""R-285：分开记录博主、账号删除与素材卡片隐藏。"""

import sqlalchemy as sa
from alembic import op

revision = "r285softdelete"
down_revision = "r267draftpost"
branch_labels = None
depends_on = None

_COLUMNS = (
    ("creators", "deleted_at"),
    ("creator_accounts", "deleted_at"),
    ("videos", "library_hidden_at"),
    ("platform_posts", "library_hidden_at"),
)


def upgrade() -> None:
    for table, column in _COLUMNS:
        op.add_column(table, sa.Column(column, sa.DateTime(), nullable=True))


def downgrade() -> None:
    for table, column in reversed(_COLUMNS):
        op.drop_column(table, column)
