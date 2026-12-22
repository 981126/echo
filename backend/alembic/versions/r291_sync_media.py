"""R-291 本地账号独立作品、平台原图和公开视频版本。"""

import sqlalchemy as sa
from alembic import op

revision = "r291syncmedia"
down_revision = "r288operations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint("uq_account_platform_post", "platform_posts",
                                ["account_id", "platform", "platform_post_id"])
    op.drop_constraint("uq_platform_post", "platform_posts", type_="unique")
    op.add_column("platform_posts", sa.Column("cover_source_key", sa.String(64)))
    op.add_column("videos", sa.Column("public_source_key", sa.String(64)))
    op.add_column("videos", sa.Column("public_file_sha256", sa.String(64)))
    op.create_index("ix_videos_public_source_key", "videos", ["public_source_key"])
    op.add_column("transcripts", sa.Column("raw_file_sha256", sa.String(64)))


def downgrade() -> None:
    conflicts = op.get_bind().scalar(sa.text(
        "SELECT count(*) FROM (SELECT 1 FROM platform_posts "
        "GROUP BY platform, platform_post_id HAVING count(*) > 1) AS conflicts"
    ))
    if conflicts:
        raise RuntimeError(f"有 {conflicts} 组多账号作品，无法恢复原唯一约束")
    op.create_unique_constraint("uq_platform_post", "platform_posts", ["platform", "platform_post_id"])
    op.drop_constraint("uq_account_platform_post", "platform_posts", type_="unique")
    op.drop_column("transcripts", "raw_file_sha256")
    op.drop_index("ix_videos_public_source_key", table_name="videos")
    op.drop_column("videos", "public_file_sha256")
    op.drop_column("videos", "public_source_key")
    op.drop_column("platform_posts", "cover_source_key")
