"""素材库的卡片可见性。隐藏卡片不影响原作品、文件和历史引用。"""

from __future__ import annotations

from typing import Literal

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, func, or_, select, tuple_
from sqlalchemy.orm import Query, Session

from ..core.timeutil import now
from ..models.platform import Creator, CreatorAccount, PlatformPost
from ..models.video import Video
from ..models.work import Work
from .creator_service import current_creator_id, visible_accounts, visible_creators

Deletion = Literal["normal", "all", "deleted"]


def visible_platform_posts(db: Session) -> Query[PlatformPost]:
    """平台历史记录只受账号及博主可见性约束，单独删除素材不影响历史统计。"""
    return db.query(PlatformPost).filter(
        PlatformPost.account_id.in_(visible_accounts(db).with_entities(CreatorAccount.id))
    )


def post_binding_checks() -> tuple[ColumnElement[bool], ColumnElement[bool]]:
    """只认原帖账号归属。旧作品或视频未填归属时继续兼容。"""
    owner = (
        select(CreatorAccount.creator_id).where(CreatorAccount.id == PlatformPost.account_id)
        .correlate(PlatformPost).scalar_subquery()
    )
    foreign_work = select(Work.id).where(
        Work.id == PlatformPost.work_id, Work.creator_id != owner,
    ).correlate(PlatformPost).exists()
    foreign_video = select(Video.id).where(
        Video.id == PlatformPost.local_video_id, Video.creator_id != owner,
    ).correlate(PlatformPost).exists()
    return (
        or_(PlatformPost.work_id.is_(None), ~foreign_work),
        or_(PlatformPost.local_video_id.is_(None), ~foreign_video),
    )


def post_bindings_match_creator() -> ColumnElement[bool]:
    """写入和后台执行只接受归属一致的关联。"""
    return and_(*post_binding_checks())


def display_post(post: PlatformPost, work_ok: bool, video_ok: bool) -> PlatformPost:
    """历史错绑只遮掉错误的关联，原帖仍可见，不能修改会话里的 ORM 实体。"""
    if work_ok and video_ok:
        return post
    loaded = vars(post)
    view = PlatformPost(**{c.name: loaded[c.name] for c in PlatformPost.__table__.columns if c.name in loaded})
    if not work_ok:
        view.work_id = None
    if not video_ok:
        view.local_video_id = None
    return view


def display_posts(query: Query[PlatformPost], *, masked: set[int] | None = None) -> list[PlatformPost]:
    posts = []
    for p, work_ok, video_ok in query.add_columns(*post_binding_checks()):
        if masked is not None and not (work_ok and video_ok):
            masked.add(p.id)
        posts.append(display_post(p, work_ok, video_ok))
    return posts


def library_posts(
    db: Session, creator_id: int | None = None, *, for_display: bool = False, include_hidden: bool = False,
) -> Query[PlatformPost]:
    accounts = visible_accounts(db).filter(CreatorAccount.enabled.is_(True))
    if creator_id:
        accounts = accounts.filter(CreatorAccount.creator_id == creator_id)
    query = db.query(PlatformPost).filter(PlatformPost.account_id.in_(accounts.with_entities(CreatorAccount.id)))
    if not include_hidden:
        query = query.filter(PlatformPost.library_hidden_at.is_(None))
    # 只读列表由 display_posts 单独核验每种关联。其余入口不允许利用错绑继续写入。
    return query if for_display else query.filter(post_bindings_match_creator())


def visible_videos_query(
    db: Session, creator_id: int = 0, *, standalone: bool = False, resolve_current: bool = True,
    deletion: Deletion = "normal",
) -> Query[Video]:
    """视频列表保留可用的绑定视频。素材墙把绑定素材统一交给云端组卡，隐藏时不退回本地卡。"""
    cid = creator_id or (current_creator_id(db) if resolve_current else None)
    owners = visible_creators(db).with_entities(Creator.id)
    q = db.query(Video)
    if not standalone or deletion == "normal":
        q = q.filter(Video.library_hidden_at.is_(None))
    elif deletion == "deleted":
        q = q.filter(Video.library_hidden_at.isnot(None))
    if cid:
        q = q.filter(Video.creator_id == cid, Video.creator_id.in_(owners))
    else:
        q = q.filter(or_(Video.creator_id.is_(None), Video.creator_id.in_(owners)))

    # 旧数据可能只有一侧绑定，合并作品可能仅在 videos.work_id 中留有本地关联。
    def bound(posts: Query[PlatformPost], *, visible: bool = False) -> ColumnElement[bool]:
        bound_ids = posts.filter(PlatformPost.local_video_id.isnot(None)).with_entities(PlatformPost.local_video_id)
        work_posts = posts.filter(PlatformPost.work_id.isnot(None))
        external = PlatformPost.platform + ":" + PlatformPost.platform_post_id
        # 排除独立卡时仍看全部绑定。判断可见性时，同一外部作品不能替其他博主解开隐藏。
        if visible:
            if not cid:
                work_posts = work_posts.join(CreatorAccount).filter(
                    or_(Video.creator_id.is_(None), Video.creator_id == CreatorAccount.creator_id),
                ).correlate(Video)
            keys = (posts.join(CreatorAccount).with_entities(CreatorAccount.creator_id, external)
                    .group_by(CreatorAccount.creator_id, external)
                    .having(func.count(PlatformPost.id) == 1, func.count(PlatformPost.local_video_id) == 0))
            by_key = tuple_(Video.creator_id, Video.platform_post_id).in_(keys)
        else:
            by_key = Video.platform_post_id.in_(posts.with_entities(external))
        return or_(
            Video.id.in_(bound_ids),
            Video.work_id.isnot(None) & Video.work_id.in_(work_posts.with_entities(PlatformPost.work_id)),
            by_key,
        )

    local = ~bound(db.query(PlatformPost))
    return q.filter(local if standalone else or_(local, bound(library_posts(db, cid), visible=True)))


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
