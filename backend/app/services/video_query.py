"""素材库的卡片可见性。隐藏卡片不影响原作品、文件和历史引用。"""

from __future__ import annotations

from fastapi import HTTPException
from sqlalchemy import ColumnElement, or_
from sqlalchemy.orm import Query, Session

from ..core.timeutil import now
from ..models.platform import Creator, CreatorAccount, PlatformPost
from ..models.video import Video
from .creator_service import current_creator_id, visible_accounts, visible_creators


def visible_platform_posts(db: Session) -> Query[PlatformPost]:
    """平台历史记录只受账号及博主可见性约束，单独删除素材不影响历史统计。"""
    return db.query(PlatformPost).filter(
        PlatformPost.account_id.in_(visible_accounts(db).with_entities(CreatorAccount.id))
    )


def library_posts(db: Session, creator_id: int | None = None) -> Query[PlatformPost]:
    accounts = visible_accounts(db).filter(CreatorAccount.enabled.is_(True))
    if creator_id:
        accounts = accounts.filter(CreatorAccount.creator_id == creator_id)
    return db.query(PlatformPost).filter(
        PlatformPost.library_hidden_at.is_(None),
        PlatformPost.account_id.in_(accounts.with_entities(CreatorAccount.id)),
    )


def visible_videos_query(db: Session, creator_id: int = 0, *, standalone: bool = False) -> Query[Video]:
    """视频列表保留可用的绑定视频。素材墙把绑定素材统一交给云端组卡，隐藏时不退回本地卡。"""
    cid = creator_id or current_creator_id(db)
    owners = visible_creators(db).with_entities(Creator.id)
    q = db.query(Video).filter(Video.library_hidden_at.is_(None))
    if cid:
        q = q.filter(Video.creator_id == cid, Video.creator_id.in_(owners))
    else:
        q = q.filter(or_(Video.creator_id.is_(None), Video.creator_id.in_(owners)))

    # 旧数据可能只有一侧绑定，合并作品可能仅在 videos.work_id 中留有本地关联。
    def bound(posts: Query[PlatformPost]) -> ColumnElement[bool]:
        bound_ids = posts.filter(PlatformPost.local_video_id.isnot(None)).with_entities(PlatformPost.local_video_id)
        work_ids = posts.filter(PlatformPost.work_id.isnot(None)).with_entities(PlatformPost.work_id)
        keys = posts.with_entities(PlatformPost.platform + ":" + PlatformPost.platform_post_id)
        return or_(
            Video.id.in_(bound_ids),
            Video.work_id.isnot(None) & Video.work_id.in_(work_ids),
            Video.platform_post_id.in_(keys),
        )

    local = ~bound(db.query(PlatformPost))
    return q.filter(local if standalone else or_(local, bound(library_posts(db, cid))))


def get_visible_video(db: Session, video_id: int) -> Video | None:
    video = db.get(Video, video_id)
    if video is None:
        return None
    return visible_videos_query(db, video.creator_id or 0).filter(Video.id == video_id).first()


def hide_local_video(db: Session, video_id: int) -> bool:
    video = db.get(Video, video_id, with_for_update=True)
    if video is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    if video.library_hidden_at is not None:
        return False
    if not visible_videos_query(db, video.creator_id or 0, standalone=True).filter(Video.id == video_id).first():
        raise HTTPException(status_code=409, detail="素材绑定或归属已变化，请刷新后重试")
    video.library_hidden_at = now()
    db.commit()
    return True
