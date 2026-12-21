"""跨平台同作品合并服务（M13+）。

规则：同一创作者（主博主或某个对标各自独立）下的云端作品，
规范化标题相同 → 自动归为同一作品（work）；标题不同但内容同源 → 作者手动合并。
"""

from __future__ import annotations

import json
import re
import threading
import time
from functools import lru_cache
from typing import Any, Callable, TypeVar

from fastapi import HTTPException
from pydantic import TypeAdapter
from sqlalchemy import ColumnElement, Integer, Select, Text, bindparam, func, or_, select, true
from sqlalchemy.exc import DBAPIError
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.orm import Session, load_only

from ..core.timeutil import now
from ..core.platform_links import build_platform_page_url_from_data, parse_raw
from ..models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostStat
from ..models.video import Video
from ..models.work import Work
from .creator_service import visible_creator_condition
from .text_tags import strip_hashtags
from .video_query import display_posts, library_posts

_SPACE_RE = re.compile(r"\\s+")
_TAG_RE = re.compile(r"[#＃][^\\s#＃，,。！？!?]*")
_PUNCT_RE = re.compile(r"[，。！？!?,.;:：、|\\[\\]()（）《》\"'“”…\\-—\\s]+")

# R-241 S5：列表/卡片查询只加载实际使用的列（逐项核对 post_item/_work_member_item/
# _slim_post 的字段）。`platform_posts.raw` 约 19KB/行：作品列表的 `post_item.page_url`
# 需要 raw 里的 bvid/share_url，必须保留；素材库卡片不输出 page_url，其查询在 library 里排除。
_LIST_POST_FIELDS = load_only(
    PlatformPost.id,
    PlatformPost.account_id,
    PlatformPost.platform,
    PlatformPost.platform_post_id,
    PlatformPost.title,
    PlatformPost.desc,
    PlatformPost.tags,
    PlatformPost.is_ad,
    PlatformPost.ad_price,
    PlatformPost.cover_url,
    PlatformPost.cover_path,
    PlatformPost.video_url,
    PlatformPost.publish_time,
    PlatformPost.raw,
    PlatformPost.local_video_id,
    PlatformPost.work_id,
    PlatformPost.created_at,
)
_SLIM_POST_FIELDS = load_only(
    PlatformPost.id,
    PlatformPost.account_id,
    PlatformPost.platform,
    PlatformPost.title,
    PlatformPost.cover_url,
    PlatformPost.cover_path,
    PlatformPost.work_id,
)
_LIST_ACCOUNT_FIELDS = load_only(
    CreatorAccount.id,
    CreatorAccount.creator_id,
    CreatorAccount.platform,
    CreatorAccount.nickname,
    CreatorAccount.enabled,
)
_LIST_CREATOR_FIELDS = load_only(Creator.id, Creator.name, Creator.kind)
_LIST_WORK_FIELDS = load_only(Work.id, Work.creator_id, Work.title)


def normalize_work_title(title: str) -> str:
    """规范化标题用于跨平台匹配：去话题/标点/空白、小写。"""
    t = _TAG_RE.sub(" ", title or "")
    t = _PUNCT_RE.sub("", t)
    t = _SPACE_RE.sub("", t)
    return t.strip().lower()


def recompute_video_platforms(db: Session, video: Video) -> None:
    """R-225：按素材绑定的平台帖（local_video_id 或 work 聚合）刷新 video.platforms。"""
    posts: list[PlatformPost] = []
    seen_ids: set[int] = set()
    for p in db.query(PlatformPost).filter(PlatformPost.local_video_id == video.id).all():
        if p.id not in seen_ids:
            posts.append(p)
            seen_ids.add(p.id)
    if video.work_id:
        for p in db.query(PlatformPost).filter(PlatformPost.work_id == video.work_id).all():
            if p.id not in seen_ids:
                posts.append(p)
                seen_ids.add(p.id)
    plats = sorted({p.platform for p in posts if p.platform})
    if plats:
        video.platforms = json.dumps(plats, ensure_ascii=False)


def latest_stats_map(db: Session, post_ids: list[int]) -> dict[int, PlatformPostStat]:
    """每个作品只从数据库带回最新一天的统计，(post_id, stat_date) 唯一。"""
    if not post_ids:
        return {}
    return {
        row.post_id: row for row in db.query(PlatformPostStat)
        .filter(PlatformPostStat.post_id.in_(post_ids))
        .distinct(PlatformPostStat.post_id)
        .order_by(PlatformPostStat.post_id, PlatformPostStat.stat_date.desc())
    }


def _latest_stat(db: Session, post_id: int):
    return (
        db.query(PlatformPostStat)
        .filter(PlatformPostStat.post_id == post_id)
        .order_by(PlatformPostStat.stat_date.desc())
        .first()
    )


# ---------------------------------------------------------------------------
# S5（R-240）：卡片快照进程内缓存
#
# 素材库（library_service.build_cards）与博主管理页（works_service.list_works）每次
# 翻页/筛选都会全量重建 600~1900 行 → 这次加「数据版本键 + 20s TTL」双保险快照缓存。
# R-241：版本键补 videos.updated_at / platform_post_stats.updated_at（视频原地编辑、
# 同日统计原地更新也能精确失效），stats 组按 creator 作品集合作用域（不再全表 count
# 导致跨 creator 抖动）；TTL 保留 20s 作为 fail-safe；并发过期由单飞只重建一次。
# ---------------------------------------------------------------------------

_Snapshot = TypeVar("_Snapshot")
_WORKS_ADAPTER = TypeAdapter(dict)
_CARD_CACHE_TTL = 20.0
_CARD_CACHE_MAX = 20
_CARD_CACHE_LOCK = threading.Lock()
_CARD_CACHE: dict[tuple, tuple[float, list[dict]]] = {}
_WORKS_CACHE: dict[tuple, tuple[float, bytes]] = {}

# R-241 单飞：per-key Event；构建在锁外，等待者上限 2s 后降级自行构建（fail-open）
_INFLIGHT_WAIT = 2.0
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[tuple[int, tuple], threading.Event] = {}


@lru_cache(maxsize=2)
def _version_statement(scoped: bool) -> Select:
    """只复用 SQL 结构。每次用当次身份读库，不缓存会话、身份值或查询结果。"""
    cid = bindparam("scope_id", type_=Integer)
    creators = select(Creator.id, Creator.kind, Creator.name).where(visible_creator_condition())
    if scoped:
        creators = creators.where(Creator.id == cid)
    owners = creators.cte()
    identity = func.json_build_array(
        CreatorAccount.id, CreatorAccount.nickname, owners.c.id, owners.c.kind, owners.c.name,
    )
    accounts = (
        select(CreatorAccount.id, identity.label("identity"))
        .join(owners, owners.c.id == CreatorAccount.creator_id)
        .where(CreatorAccount.enabled.is_(True), CreatorAccount.deleted_at.is_(None))
        .cte()
    )
    posts = (
        select(PlatformPost.id, PlatformPost.updated_at, PlatformPost.local_video_id, PlatformPost.work_id)
        .where(PlatformPost.library_hidden_at.is_(None), PlatformPost.account_id.in_(select(accounts.c.id)))
        .cte()
    )
    # 接口复用旧数据时，条数和时间可能都没变。必须保留可见账号、改名和归属。
    scope = select(func.json_agg(aggregate_order_by(accounts.c.identity, accounts.c.id)).cast(Text)).scalar_subquery()
    post_counts = select(
        func.count(posts.c.id), func.coalesce(func.max(posts.c.id), 0), func.max(posts.c.updated_at)
    ).subquery()
    visible_video: ColumnElement[bool] = Video.creator_id.in_(select(owners.c.id))
    # 无归属的旧记录可展示。补填其他博主后要立即失效，不能等 TTL 才屏蔽。
    legacy_video: ColumnElement[bool] = Video.creator_id.is_(None)
    if scoped:
        legacy_video = legacy_video & Video.id.in_(select(posts.c.local_video_id))
    visible_video = or_(visible_video, legacy_video)
    video_counts = select(
        func.count(Video.id), func.coalesce(func.max(Video.id), 0), func.max(Video.created_at), func.max(Video.updated_at)
    ).where(Video.library_hidden_at.is_(None), visible_video).subquery()
    works = select(func.count(Work.id), func.max(Work.updated_at))
    if scoped:
        works = works.where(or_(
            Work.creator_id == cid, Work.creator_id.is_(None) & Work.id.in_(select(posts.c.work_id)),
        ))
    work_counts = works.subquery()
    stat_counts = (
        select(func.count(PlatformPostStat.id), func.max(PlatformPostStat.updated_at))
        .where(PlatformPostStat.post_id.in_(select(posts.c.id)))
        .subquery()
    )
    # 四组各为一行，保持原顺序和空值，一条 SQL 确保读取同一数据库快照。
    return (
        select(post_counts, video_counts, work_counts, stat_counts, scope)
        .select_from(post_counts)
        .join(video_counts, true())
        .join(work_counts, true())
        .join(stat_counts, true())
    )


def cards_version(db: Session, creator_id: int | None) -> tuple:
    """数据版本包括视频编辑、作品绑定和同日统计更新。未选主博主时沿用全量可见口径。"""
    version = db.execute(_version_statement(bool(creator_id)), {"scope_id": creator_id}).one()
    return (creator_id or 0, *version)


def _cache_get(cache: dict[tuple, tuple[float, _Snapshot]], key: tuple) -> _Snapshot | None:
    """进程内快照只读，出口按实际返回范围复制。"""
    now = time.monotonic()
    with _CARD_CACHE_LOCK:
        hit = cache.get(key)
        if hit is None or hit[0] <= now:
            return None
        return hit[1]


def _cache_put(cache: dict[tuple, tuple[float, _Snapshot]], key: tuple, items: _Snapshot) -> None:
    """写入快照；条目上限 20，超限整体清空（与设计一致，单用户缓存不会持续增长）。"""
    with _CARD_CACHE_LOCK:
        if len(cache) >= _CARD_CACHE_MAX:
            cache.clear()
        cache[key] = (time.monotonic() + _CARD_CACHE_TTL, items)


def cached_cards(
    cache: dict[tuple, tuple[float, _Snapshot]],
    key: tuple,
    build: Callable[[], _Snapshot],
) -> _Snapshot:
    """R-241 S5：卡片缓存读取 + 单飞（缓存过期瞬间并发只重建一次）。

    - 命中：返回只读快照，分页后再复制；
    - 未命中：首个线程在锁外构建；其余线程最多等 `_INFLIGHT_WAIT` 后读缓存，
      等待超时则降级自行构建（fail-open，不阻塞请求）；
    - 构建异常：清除 inflight 并向上抛（等待者醒来后缓存仍 miss，再自行构建/失败），不产生死锁。
    """
    cached = _cache_get(cache, key)
    if cached is not None:
        return cached
    inflight_key = (id(cache), key)
    event: threading.Event | None
    with _INFLIGHT_LOCK:
        event = _INFLIGHT.get(inflight_key)
        owner = event is None
        if event is None:
            event = threading.Event()
            _INFLIGHT[inflight_key] = event
    assert event is not None
    if not owner:
        event.wait(_INFLIGHT_WAIT)
        cached = _cache_get(cache, key)
        if cached is not None:
            return cached
    try:
        items = build()
        _cache_put(cache, key, items)
        return items
    finally:
        if owner:
            with _INFLIGHT_LOCK:
                _INFLIGHT.pop(inflight_key, None)
            event.set()


def stat_field_states(stat: PlatformPostStat) -> dict[str, list[str]]:
    """旧快照没有逐字段状态，保留原有的平台来源判断。"""
    extra = parse_raw(getattr(stat, "extra", None) or "")
    return {key: extra[key] for key in ("unknown_fields", "retained_fields") if isinstance(extra.get(key), list)}


_STAT_NOT_FETCHED = object()


def post_item(
    db: Session, p: PlatformPost, account: CreatorAccount | None = None,
    stat: Any = _STAT_NOT_FETCHED, creator: Creator | None = None,
) -> dict:
    """平台作品统一序列化（works/platform 共用，R-061 收敛）。

    返回字段为两类消费方字段的并集；多返回的字段不影响既有前端。
    R-179：可传入已预取的 `account` / `creator`（列表页批量序列化时避免 N+1 的 `db.get(Creator)`）；
    `raw` 只解析一次（原来每条作品要 json.loads 两次）。
    """
    if account is None:
        account = db.get(CreatorAccount, p.account_id)
    if stat is _STAT_NOT_FETCHED:  # 已预取但无统计时，None 是最终结果
        stat = _latest_stat(db, p.id)
    acc = account
    if creator is None and acc is not None:
        creator = db.get(Creator, acc.creator_id)
    tags = []
    try:
        tags = json.loads(p.tags or "[]") if isinstance(p.tags, str) else (p.tags or [])
    except json.JSONDecodeError:
        tags = []
    return {
        "id": p.id,
        "account_id": p.account_id,
        "creator_id": acc.creator_id if acc else None,
        "creator_name": (creator.name if creator else (acc.nickname if acc else "")),
        "creator_kind": creator.kind if creator else "owner",
        "platform": p.platform,
        "tags": tags,
        "is_ad": p.is_ad,
        "ad_price": p.ad_price,
        "platform_post_id": p.platform_post_id,
        "page_url": build_platform_page_url_from_data(p.platform, p.platform_post_id, parse_raw(p.raw or "")),
        "title": p.title,
        "desc": p.desc,
        "cover": p.cover_url_local,
        "video_url": p.video_url,
        "publish_time": p.publish_time.isoformat() if p.publish_time else None,
        "local_video_id": p.local_video_id,
        "account_nickname": acc.nickname if acc else "",
        "latest_stat": {
            "date": stat.stat_date,
            "plays": stat.plays,
            "likes": stat.likes,
            "favorites": stat.favorites,
            "shares": stat.shares,
            "comments": stat.comments,
            "extra": getattr(stat, "extra", None),
            **stat_field_states(stat),
        }
        if stat
        else None,
        "created_at": p.created_at.isoformat() if p.created_at else None,
    }


def posts_creator_id(db: Session, posts: list[PlatformPost]) -> int:
    """从作品的原账号确定归属，避免浏览对标素材时误用当前主博主。"""
    accounts = {p.account_id for p in posts}
    creators = {cid for (cid,) in db.query(CreatorAccount.creator_id).filter(CreatorAccount.id.in_(accounts))}
    if len(creators) != 1:
        raise HTTPException(status_code=409, detail="合并成员归属不一致，请刷新后重试")
    return creators.pop()


def hide_cloud_item(db: Session, item_id: int, kind: str) -> int:
    """对同一次删除的整组成员只写隐藏时间，避免破坏依赖作品的历史数据。"""
    query = db.query(PlatformPost)
    if kind == "work":
        work = db.get(Work, item_id, with_for_update=True)
        if work is None:
            raise HTTPException(status_code=404, detail="作品不存在")
        query = query.filter(PlatformPost.work_id == item_id)
    else:
        work = None
        query = query.filter(PlatformPost.id == item_id)
    posts = query.order_by(PlatformPost.id).with_for_update().all()
    if not posts:
        raise HTTPException(status_code=404, detail="云端素材不存在")
    pending = [post for post in posts if post.library_hidden_at is None]
    if not pending:
        return 0
    if not work and posts[0].work_id is not None:
        raise HTTPException(status_code=409, detail="作品已合并，请刷新后重试")
    creator_id = posts_creator_id(db, posts)
    if work and work.creator_id and work.creator_id != creator_id:
        raise HTTPException(status_code=409, detail="合并成员归属不一致，请刷新后重试")
    if not library_posts(db).filter(PlatformPost.id.in_([p.id for p in pending])).first():
        raise HTTPException(status_code=404, detail="云端素材已不可见")
    hidden_at = now()
    for post in pending:
        post.library_hidden_at = hidden_at
    db.commit()
    return len(pending)


def auto_merge_creator(db: Session, creator_id: int) -> int:
    """自动合并：同创作者 + 规范化标题相同 → 同一 work。返回新建 work 数。"""
    posts = (
        library_posts(db, creator_id)
        .filter(PlatformPost.title != "")
        .order_by(PlatformPost.id)
        .all()
    )
    groups: dict[str, list[PlatformPost]] = {}
    for p in posts:
        key = normalize_work_title(p.title)
        if not key:
            continue
        groups.setdefault(key, []).append(p)

    created = 0
    touched_videos: set[int] = set()
    for key, members in groups.items():
        if len(members) < 2:
            continue
        # 已有 work：取任一成员的 work；否则新建
        existing = next((m.work_id for m in members if m.work_id), None)
        work = db.get(Work, existing) if existing else None
        if work is None:
            longest = max(members, key=lambda m: len(m.title)).title or members[0].title
            work = Work(creator_id=creator_id, title=strip_hashtags(longest))
            db.add(work)
            db.flush()
            created += 1
        assert work is not None  # 上面已查询到或新建
        for m in members:
            if m.work_id != work.id:
                m.work_id = work.id
            if m.local_video_id:
                touched_videos.add(m.local_video_id)
                v = db.get(Video, m.local_video_id)
                if v is not None and v.work_id != work.id:
                    v.work_id = work.id
    if touched_videos:
        db.flush()
    for vid in touched_videos:
        v = db.get(Video, vid)
        if v is not None:
            recompute_video_platforms(db, v)
    db.commit()
    return created


def merge_manual(db: Session, platform_post_ids: list[int], creator_id: int | None = None) -> dict:
    """手动把多条素材标识为同一作品（可跨不同标题）。"""
    ids = [int(x) for x in (platform_post_ids or []) if x]
    if len(ids) < 2:
        raise HTTPException(status_code=400, detail="至少选择 2 条才能合并为同一作品")
    posts = library_posts(db).filter(PlatformPost.id.in_(ids)).order_by(PlatformPost.id).with_for_update().all()
    if len(posts) != len(ids):
        raise HTTPException(status_code=409, detail="部分素材已不可见，请刷新后重试")
    cids = set()
    for p in posts:
        acc = db.get(CreatorAccount, p.account_id)
        if acc:
            cids.add(acc.creator_id)
    if len(cids) > 1 or (creator_id and creator_id not in cids):
        raise HTTPException(status_code=400, detail="只能合并同一博主下的素材")
    creator_id = creator_id or next(iter(cids), None)
    existing = next((p.work_id for p in posts if p.work_id), None)
    work = db.get(Work, existing) if existing else None
    if work is None:
        first = posts[0]
        work = Work(
            creator_id=creator_id,
            title=strip_hashtags(first.title or ""),
            cover_path=first.cover_path,
        )
        db.add(work)
        db.flush()
    assert work is not None  # 上面已查询到或新建
    touched_videos: set[int] = set()
    for p in posts:
        p.work_id = work.id
        if p.local_video_id:
            touched_videos.add(p.local_video_id)
            v = db.get(Video, p.local_video_id)
            if v is not None and v.work_id != work.id:
                v.work_id = work.id
    if touched_videos:
        db.flush()
    for vid in touched_videos:
        v = db.get(Video, vid)
        if v is not None:
            recompute_video_platforms(db, v)
    if not work.title and posts:
        work.title = strip_hashtags(posts[0].title or "")
    db.commit()
    return {"ok": True, "work_id": work.id, "members": len(posts)}


def split_work(db: Session, work_id: int, keep_ids: list[int] | None = None) -> dict:
    """拆分作品：未指定的成员移出该 work；全部移出后删除空 work。"""
    work = db.get(Work, work_id, with_for_update=True)
    if work is None:
        raise HTTPException(status_code=404, detail="作品不存在")
    keep = set(int(x) for x in (keep_ids or []))
    members = db.query(PlatformPost).filter(PlatformPost.work_id == work_id).order_by(PlatformPost.id).with_for_update().all()
    if len(members) != library_posts(db).filter(PlatformPost.work_id == work_id).count():
        raise HTTPException(status_code=409, detail="合并作品包含已隐藏成员，请刷新后重试")
    touched_videos: set[int] = {p.local_video_id for p in members if p.local_video_id}
    for p in members:
        if p.id not in keep:
            p.work_id = None
    if not keep:
        db.delete(work)
    db.commit()
    for vid in touched_videos:
        v = db.get(Video, vid)
        if v is not None:
            recompute_video_platforms(db, v)
    if touched_videos:
        db.commit()
    return {"ok": True}


def _work_member_item(db: Session, m: PlatformPost, account_map: dict, stat_map: dict, creator_map: dict) -> dict:
    """列表内单条作品的序列化：账号/创作者都用预取好的 map（R-179 去掉 N+1）。"""
    acc = account_map.get(m.account_id)
    creator = creator_map.get(acc.creator_id) if acc is not None else None
    return post_item(db, m, acc, stat_map.get(m.id), creator)


def list_works(db: Session, creator_id: int | None = None, *, slim: bool = False) -> list[dict]:
    """Python 调用方拿到独立副本，修改成员不会污染缓存。"""
    return json.loads(works_json(db, creator_id, slim=slim))["items"]


def works_json(db: Session, creator_id: int | None, *, slim: bool) -> bytes:
    """时间线和完整作品分开缓存。HTTP 直接复用按原响应模型序列化的不可变字节。"""
    def build() -> bytes:
        items = _list_works(db, creator_id, slim=slim)
        return _WORKS_ADAPTER.dump_json({"total": len(items), "items": items})

    try:
        key = (slim, *cards_version(db, creator_id))
    except Exception as exc:  # noqa: BLE001 版本失败时回到同范围的无缓存查询
        if isinstance(exc, DBAPIError):
            db.rollback()
        return build()
    return cached_cards(_WORKS_CACHE, key, build)


def _list_works(db: Session, creator_id: int | None = None, *, slim: bool = False) -> list[dict]:
    """全量构建作品列表（缓存未命中时执行）。"""
    q = library_posts(db, creator_id, for_display=True).options(_SLIM_POST_FIELDS if slim else _LIST_POST_FIELDS)
    posts = display_posts(q.order_by(PlatformPost.publish_time.desc().nullslast(), PlatformPost.id.desc()))

    work_map: dict[int, list[PlatformPost]] = {}
    singles: list[PlatformPost] = []
    for p in posts:
        if p.work_id:
            work_map.setdefault(p.work_id, []).append(p)
        else:
            singles.append(p)

    # 批量预取：账号、作品、每条最新统计、创作者（避免 N+1 逐条查询）
    account_ids = {p.account_id for p in (singles if slim else posts)}
    account_map = {
        a.id: a for a in db.query(CreatorAccount).options(_LIST_ACCOUNT_FIELDS)
        .filter(CreatorAccount.id.in_(account_ids))
    } if account_ids else {}
    creator_map = {
        c.id: c for c in db.query(Creator).options(_LIST_CREATOR_FIELDS)
        .filter(Creator.id.in_({a.creator_id for a in account_map.values()}))
    } if not slim and account_map else {}
    work_map_cache = (
        {w.id: w for w in db.query(Work).options(_LIST_WORK_FIELDS).filter(Work.id.in_(work_map.keys())).all()}
        if work_map
        else {}
    )
    stat_map = {} if slim else latest_stats_map(db, [p.id for p in posts])

    out: list[dict] = []
    for wid, members in work_map.items():
        work = work_map_cache.get(wid)
        if work is None:
            continue
        members.sort(key=lambda m: m.platform)
        out.append(
            {
                "type": "work",
                "id": wid,
                "title": work.title or members[0].title,
                "creator_id": work.creator_id,
                "cover": next((m.cover_url_local for m in members if m.cover_url_local), None),
                "platforms": [m.platform for m in members],
                "posts": [] if slim else [_work_member_item(db, m, account_map, stat_map, creator_map) for m in members],
            }
        )
    for p in singles:
        acc = account_map.get(p.account_id)
        out.append(
            {
                "type": "post",
                "id": p.id,
                "title": p.title,
                "creator_id": acc.creator_id if acc else None,
                "cover": p.cover_url_local,
                "platforms": [p.platform],
                "posts": [] if slim else [_work_member_item(db, p, account_map, stat_map, creator_map)],
            }
        )
    return out


def work_item_for_post(db: Session, post_id: int) -> dict | None:
    """R-241：按单帖直接取所属云端条目（`/api/works/by-post/{id}` 深链）。

    旧实现会先 `list_works()` 全量重建（缓存未命中时 200ms+）再线性扫描；这里只查该
    work 的成员（或单帖）并复用账号/创作者/最新统计批量 map。成员过滤口径与
    `_list_works` 完全一致（同 creator + enabled 账号），work 行缺失/禁用账号 → None。
    """
    rows = display_posts(library_posts(db, for_display=True).filter(PlatformPost.id == post_id))
    if not rows:
        return None
    post = rows[0]
    acc = db.get(CreatorAccount, post.account_id)
    if acc is None or not acc.enabled:
        return None
    if post.work_id:
        work = db.get(Work, post.work_id)
        if work is None:
            return None
        candidates = display_posts(
            library_posts(db, acc.creator_id, for_display=True)
            .options(_LIST_POST_FIELDS)
            .filter(PlatformPost.work_id == post.work_id)
            .order_by(PlatformPost.publish_time.desc().nullslast(), PlatformPost.id.desc())
        )
        account_map = {
            a.id: a
            for a in db.query(CreatorAccount)
            .options(_LIST_ACCOUNT_FIELDS)
            .filter(CreatorAccount.id.in_({m.account_id for m in candidates}))
            .all()
        }
        members = [
            m
            for m in candidates
            if (member_acc := account_map.get(m.account_id)) is not None
            and member_acc.enabled
            and member_acc.creator_id == acc.creator_id
        ]
        if not members:
            return None
        members.sort(key=lambda m: m.platform)
        creator_map = {
            c.id: c
            for c in db.query(Creator)
            .options(_LIST_CREATOR_FIELDS)
            .filter(Creator.id.in_({a.creator_id for a in account_map.values()}))
            .all()
        }
        stat_map = latest_stats_map(db, [m.id for m in members])
        return {
            "type": "work",
            "id": work.id,
            "title": work.title or members[0].title,
            "creator_id": work.creator_id,
            "cover": next((m.cover_url_local for m in members if m.cover_url_local), None),
            "platforms": [m.platform for m in members],
            "posts": [_work_member_item(db, m, account_map, stat_map, creator_map) for m in members],
        }
    creator_map = {
        c.id: c
        for c in db.query(Creator).options(_LIST_CREATOR_FIELDS).filter(Creator.id == acc.creator_id).all()
    }
    stat_map = latest_stats_map(db, [post.id])
    return {
        "type": "post",
        "id": post.id,
        "title": post.title,
        "creator_id": acc.creator_id,
        "cover": post.cover_url_local,
        "platforms": [post.platform],
        "posts": [post_item(db, post, acc, stat_map.get(post.id), creator_map.get(acc.creator_id))],
    }
