"""素材库统一卡片列表（R-179）。

素材库一个页面 = 本地素材（videos）+ 云端作品（works）**合并去重**后按日期倒序展示。
R-179 把这段口径从 `frontend_v2/src/pages/videos/types.ts` 的 `buildCards/applyFiltersTo`
整体搬到服务端：分页（每批 20、游标稳定）、筛选/搜索/计数一起下推，前端只发参数。

口径（与搬移前的 `buildCards` 完全一致）：
- 本地素材：按可见性口径取（`video_query.visible_videos_query`，含 R-107 禁用账号排除），
  再剔除**被云端作品绑定**的那些（`posts[].local_video_id`）；
- 云端作品：与 `/api/works` 同一分组（work_id 合并 + 未合并单条，成员按平台名排序），
  卡片保留 `cloudPosts`（供同步/评论/广告合并用）；
- 排序：日期倒序（同日按 kind/id 兜底，保证游标稳定可复现）。
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import and_, case, cast, func, or_, tuple_
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, aliased, load_only

from ..config import get_settings
from ..models.platform import Creator, CreatorAccount, PlatformPost
from ..models.video import Video
from ..models.work import Work
from .creator_service import current_creator_id, visible_creators
from .local_covers import can_retry_video, cover_fields, has_video_file
from .operations import digest_input
from .text_tags import extract_hashtags, strip_hashtags
from .video_query import Deletion, display_posts, library_posts, post_bindings_match_creator, visible_videos_query
from .works_service import _LIST_WORK_FIELDS, cached_cards, cards_version, latest_stats_map, stat_field_states

# R-226：卡片标签与标题的固定顺序（抖音→小红书→B站，其余排最后）
_PLATFORM_ORDER = {"douyin": 0, "xiaohongshu": 1, "bilibili": 2}

# S5（R-240）：卡片快照缓存（数据版本键 + 20s TTL，版本键/锁/单飞见 works_service）
_Snapshot = tuple[list[dict], list[str]]
_CARD_CACHE: dict[tuple, tuple[float, _Snapshot]] = {}

# R-241 S5：素材库卡片不输出 page_url，云端帖查询可排除 raw（约 19KB/行）等大字段
_CLOUD_POST_FIELDS = load_only(
    PlatformPost.id,
    PlatformPost.account_id,
    PlatformPost.platform,
    PlatformPost.platform_post_id,
    PlatformPost.library_hidden_at,
    PlatformPost.title,
    PlatformPost.desc,
    PlatformPost.tags,
    PlatformPost.is_ad,
    PlatformPost.ad_price,
    PlatformPost.cover_url,
    PlatformPost.cover_path,
    PlatformPost.cover_source_key,
    PlatformPost.video_url,
    PlatformPost.publish_time,
    PlatformPost.local_video_id,
    PlatformPost.work_id,
)
_BOUND_VIDEO_FIELDS = load_only(
    Video.id,
    Video.filename,
    Video.creator_id,
    Video.cover_path,
    Video.work_id,
    Video.platform_post_id,
    Video.main_topics,
    Video.tags,
    Video.is_ad,
    Video.ad_price,
)


def _platform_rank(platform: str) -> int:
    return _PLATFORM_ORDER.get(platform, 9)


def _merge_tags(tags: list[str], seen: set[str], items) -> None:
    """把 items 里的标签并入 tags：忽略大小写去重、保留首次出现的写法。"""
    for raw in items:
        t = str(raw).strip()
        key = t.lower()
        if t and key not in seen:
            seen.add(key)
            tags.append(t)


@dataclass
class CardFilters:
    """素材库筛选（与前端筛选控件一一对应）。"""

    platforms: list[str] = field(default_factory=list)
    status: str = ""
    video: str = ""  # yes | no | ""
    ad: str = ""  # ad | no | ""
    kw: str = ""
    tags: list[str] = field(default_factory=list)
    likes_min: int | None = None
    likes_max: int | None = None


def _restore_version(creator_id: int | None, key: str, rows: list[Video] | list[PlatformPost]) -> str:
    """分开记录绑定和隐藏时间。原卡已恢复时仍须核对成员，避免把停用或改绑误报为成功。"""
    bindings = [
        (r.id, r.work_id, r.platform_post_id, r.account_id, r.platform, r.local_video_id)
        if isinstance(r, PlatformPost) else (r.id, r.work_id, r.platform_post_id)
        for r in rows
    ]
    hidden = [(r.id, r.library_hidden_at.isoformat() if r.library_hidden_at else None) for r in rows]
    return digest_input([creator_id, key, sorted(bindings)])[:32] + digest_input(sorted(hidden))[:32]


def _covers(video: Video | None, posts: list[PlatformPost], mirrors: set[str]) -> dict:
    fields = cover_fields(video, posts, mirrored=bool(video and video.cover_path in mirrors))
    fields["cover_url"] = fields["cover_url"] or ""
    return fields


def _mirrors(db: Session, videos: list[Video]) -> set[str]:
    names = {v.cover_path for v in videos if v.cover_path}
    if not names:
        return set()
    return {name for name, in db.query(PlatformPost.cover_path).filter(PlatformPost.cover_path.in_(names))}


def _date_of(value) -> str:
    return str(value or "")[:10]


def _json_list(value) -> list[str]:
    """Video 的 platforms/main_topics/tags 都是 JSON 数组字符串（TEXT 列）。"""
    import json

    if isinstance(value, list):
        return [str(x) for x in value if x]
    try:
        data = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return [str(x) for x in data if x] if isinstance(data, list) else []


def _local_cards(videos: list[Video], linked: set[int], mirrors: set[str]) -> list[dict]:
    out: list[dict] = []
    for v in videos:
        if v.id in linked:
            continue
        tags: list[str] = []
        _merge_tags(tags, set(), _json_list(v.main_topics) + _json_list(v.tags))
        key = f"v{v.id}"
        deleted = v.library_hidden_at is not None
        out.append(
            {
                "key": key,
                "deletion_state": "deleted" if deleted else "normal",
                "deleted_platforms": [],
                "restore_version": _restore_version(v.creator_id, key, [v]) if deleted else None,
                "kind": "local",
                "id": v.id,
                "type": None,
                "creator_id": v.creator_id,
                "title": strip_hashtags(v.title or "") or v.filename or "",
                **_covers(v, [], mirrors),
                "platforms": sorted(set(_json_list(v.platforms))),
                "tags": tags,
                "status": v.status or "",
                "is_ad": bool(v.is_ad),
                "ad_price": int(v.ad_price) if v.ad_price is not None else None,
                "merged": 0,
                "cloudPosts": [],
                "local_video_id": None,
                "hasVideo": has_video_file(v.filename),
                "can_retry_video": False,
                "filename": v.filename,
                "tags_confirmed": bool(v.tags_confirmed),
                "date": _date_of(v.published_at or v.planned_publish_at or v.created_at),
            }
        )
    return out


def _post_tags(p: PlatformPost) -> list[str]:
    """PlatformPost.tags 是 JSON 数组字符串（与 works_service 同解析口径）。"""
    import json

    try:
        raw = json.loads(p.tags or "[]") if isinstance(p.tags, str) else (p.tags or [])
    except json.JSONDecodeError:
        raw = []
    return [str(t) for t in raw if t]


def _plays_known(platform: str, source: str) -> bool:
    """播放量是否可信：B 站公开可拿；抖音只有创作者中心/作品统计接口可信，普通公开接口恒 0 视为未知。"""
    if platform == "bilibili":
        return True
    return (source or "tikhub") in ("tikhub_creator", "tikhub_statistics")


def _slim_post(p: PlatformPost, stat) -> dict:
    """卡片只需要这些（完整字段由 `/api/works` 详情接口提供）。"""
    source = (stat.source or "tikhub") if stat is not None else ""
    return {
        "id": p.id,
        "platform": p.platform,
        "is_ad": bool(p.is_ad),
        "ad_price": int(p.ad_price) if p.ad_price is not None else None,
        "local_video_id": p.local_video_id,
        "publish_time": p.publish_time.isoformat() if p.publish_time else None,
        "latest_stat": (
            {
                "likes": stat.likes,
                "comments": stat.comments,
                "favorites": stat.favorites,
                "shares": stat.shares,
                "plays": stat.plays,
                "plays_known": _plays_known(p.platform, source),
                "plays_source": source,
                **stat_field_states(stat),
            }
            if stat
            else None
        ),
    }


def _bound_videos(
    db: Session, posts: list[PlatformPost], owners: dict[int, int],
) -> tuple[dict[int, list[Video]], dict[int, list[PlatformPost]], set[str]]:
    """批量处理双向及历史单向绑定。外部编号可能在不同博主下重复，不能仅凭编号串用本地稿。"""
    direct: dict[int, list[PlatformPost]] = defaultdict(list)
    works: dict[int, list[PlatformPost]] = defaultdict(list)
    external: dict[tuple[int, str], list[PlatformPost]] = defaultdict(list)
    for post in posts:
        if post.local_video_id:
            direct[post.local_video_id].append(post)
        if post.work_id:
            works[post.work_id].append(post)
        if post.platform_post_id and post.account_id in owners:
            external[owners[post.account_id], f"{post.platform}:{post.platform_post_id}"].append(post)
    videos = db.query(Video).options(_BOUND_VIDEO_FIELDS).filter(
        Video.library_hidden_at.is_(None),
        or_(Video.id.in_(direct.keys()), Video.work_id.in_(works.keys()),
            tuple_(Video.creator_id, Video.platform_post_id).in_(external.keys())),
    ).all() if posts else []
    by_post: dict[int, list[Video]] = defaultdict(list)
    by_video: dict[int, list[PlatformPost]] = defaultdict(list)
    for video in videos:
        linked = direct.get(video.id, []) + works.get(video.work_id or 0, [])
        # 与 bound_platform_posts 一致。外部编号仅补全唯一未绑定、同平台又没有直接关联的旧帖。
        fallback = external.get((video.creator_id or 0, video.platform_post_id), [])
        if (len(fallback) == 1 and not fallback[0].local_video_id
                and not any(p.platform == fallback[0].platform for p in linked)):
            linked.append(fallback[0])
        for post in set(linked):
            if video.creator_id is None or owners.get(post.account_id) == video.creator_id:
                by_post[post.id].append(video)
                by_video[video.id].append(post)
    return by_post, by_video, _mirrors(db, videos)


def _image_only_ids(db: Session, ids: list[int]) -> set[int]:
    """只回传明确图文的编号。旧 PG 无安全 JSON 校验时保留任务侧判断。"""
    if not ids or (db.get_bind().dialect.server_version_info or ()) < (16,):
        return set()
    source = aliased(PlatformPost)
    data = case((func.pg_input_is_valid(source.raw, "jsonb"), cast(source.raw, JSONB)))
    # 与 media_ensure._image_only 一致，不能按缺播放地址猜测图文。
    empty = ("", "[]", "{}", "false", "0")
    images = func.coalesce(data["images"].astext, "")
    video = func.coalesce(data["video"].astext, "")
    video_info = func.coalesce(data["video_info_v2"].astext, "")
    return {pid for pid, in db.query(source.id).filter(source.id.in_(ids), or_(
        and_(source.platform == "douyin", source.raw.contains('"images"'), images.notin_(empty), video.in_(empty)),
        and_(source.platform == "xiaohongshu", data["type"].astext.in_(("normal", "image")), video_info.in_(empty)),
    ))}


def _cloud_cards(db: Session, creator_id: int, deletion: Deletion = "normal") -> tuple[list[dict], set[int]]:
    """云端作品 → 卡片；同时返回被绑定的本地素材 id（本地卡片要剔除它们）。"""
    q = library_posts(db, creator_id, for_display=True, include_hidden=deletion != "normal").options(_CLOUD_POST_FIELDS)
    masked: set[int] = set()
    visible = display_posts(q.order_by(PlatformPost.publish_time.desc().nullslast(), PlatformPost.id.desc()), masked=masked)
    posts = [p for p in visible if p.library_hidden_at] if deletion == "deleted" else visible

    complete: dict[int, list[PlatformPost]] = defaultdict(list)
    for p in visible:
        if p.work_id:
            complete[p.work_id].append(p)
    work_map: dict[int, list[PlatformPost]] = {}
    singles: list[PlatformPost] = []
    for p in posts:
        if p.work_id:
            work_map.setdefault(p.work_id, []).append(p)
        else:
            singles.append(p)

    work_rows = (
        {w.id: w for w in db.query(Work).options(_LIST_WORK_FIELDS).filter(Work.id.in_(work_map.keys())).all()}
        if work_map
        else {}
    )
    owners = {
        aid: cid for aid, cid in db.query(CreatorAccount.id, CreatorAccount.creator_id)
        .filter(CreatorAccount.id.in_({p.account_id for p in visible}))
    } if visible else {}
    stat_map = latest_stats_map(db, [p.id for p in posts])
    linked = {p.local_video_id for p in posts if p.local_video_id}
    by_post, by_video, mirrors = _bound_videos(db, posts, owners)
    videos = {v for values in by_post.values() for v in values}
    available = {v.id for v in videos if has_video_file(v.filename)}
    images = _image_only_ids(db, [
        p.id for p in posts if not p.library_hidden_at and not any(v.id in available for v in by_post.get(p.id, []))
    ])

    groups: list[tuple[str, int, list[PlatformPost], int | None, str]] = []
    for wid, members in work_map.items():
        work = work_rows.get(wid)
        if work is None:
            continue
        members.sort(key=lambda m: m.platform)
        owner = work.creator_id or owners.get(members[0].account_id)
        groups.append(("work", wid, members, owner, work.title or members[0].title))
    for p in singles:
        groups.append(("post", p.id, [p], owners.get(p.account_id), p.title))

    out: list[dict] = []
    for kind, gid, members, owner_id, title in groups:
        key = ("w" if kind == "work" else "p") + str(gid)
        deleted = [m for m in members if m.library_hidden_at]
        state = "normal" if not deleted else "deleted" if len(deleted) == len(members) else "partial"
        group = complete[gid] if kind == "work" else members
        valid = owner_id and all(m.id not in masked and owners.get(m.account_id) == owner_id for m in group)
        version = _restore_version(owner_id, key, group) if deleted and valid else None
        direct = {m.local_video_id for m in members}
        candidates = {v for m in members for v in by_post.get(m.id, [])}
        bound = min(candidates, key=lambda v: (v.id not in available, v.id not in direct, v.id), default=None)
        has_video = bool(bound and bound.id in available)
        covers = list(set(members + [p for p in by_video[bound.id] if not p.library_hidden_at])) if bound else members
        # R-226：标签=三平台已存 tags + 标题/简介补提 #话题（覆盖抖音 top15 帖 tags 为空），
        # 再并入绑定本地素材标签；忽略大小写去重，按平台顺序（成员已排序）。
        tags: list[str] = []
        seen_tags: set[str] = set()
        for m in sorted(members, key=lambda x: (_platform_rank(x.platform), x.platform)):
            _merge_tags(tags, seen_tags, _post_tags(m))
            _merge_tags(tags, seen_tags, extract_hashtags(m.title or "", m.desc or ""))
        if bound is not None:
            _merge_tags(tags, seen_tags, _json_list(bound.main_topics) + _json_list(bound.tags))
        prices = [int(m.ad_price) for m in members if m.ad_price is not None]
        if bound is not None and bound.ad_price is not None:
            prices.append(int(bound.ad_price))
        out.append(
            {
                "key": key,
                "deletion_state": state,
                "deleted_platforms": sorted({m.platform for m in deleted}),
                "restore_version": version,
                "kind": "cloud",
                "id": gid,
                "type": kind,
                "creator_id": owner_id,
                "title": strip_hashtags(title or "")
                or strip_hashtags((members[0].desc or "") if members else "")
                or "（无标题）",
                **_covers(bound, covers, mirrors),
                "platforms": sorted({m.platform for m in members if m.platform}),
                "tags": tags,
                "status": "published",
                "is_ad": any(bool(m.is_ad) for m in members) or bool(bound is not None and bound.is_ad),
                "ad_price": max(prices) if prices else None,
                "merged": len(members) if kind == "work" else 0,
                "cloudPosts": [_slim_post(m, stat_map.get(m.id)) for m in members],
                "local_video_id": bound.id if bound else None,
                "hasVideo": has_video,
                "can_retry_video": bool(valid and not deleted and not has_video
                                        and can_retry_video([m for m in members if m.id not in images])),
                "filename": bound.filename if bound is not None else None,
                "tags_confirmed": None,
                "date": _date_of(members[0].publish_time) if members else "",
            }
        )
    return out, linked


def _snapshot(db: Session, creator_id: int, deletion: Deletion = "normal") -> _Snapshot:
    # 当前博主可能在另一个窗口切换。只在入口解析一次，未选中时也要沿用该范围。
    cid = creator_id or current_creator_id(db) or 0

    # cards_version 只追踪正常素材。其余范围须读取实时状态及恢复版本。
    if deletion != "normal":
        cards = _build_cards(db, cid, deletion)
        return cards, facets(cards)["tags"]

    def build() -> _Snapshot:
        cards = _build_cards(db, cid)
        return cards, facets(cards)["tags"]

    try:
        # 文件增删也可能发生在数据库以外。无需每次翻页扫描所有文件。
        settings = get_settings()
        key = cards_version(db, cid) + tuple(
            path.stat().st_mtime_ns if path.is_dir() else None
            for path in (settings.videos_dir, settings.covers_dir)
        )
    except Exception as exc:  # noqa: BLE001 版本失败时回到同范围的无缓存查询
        if isinstance(exc, DBAPIError):
            db.rollback()
        return build()
    return cached_cards(_CARD_CACHE, key, build)


def build_cards(db: Session, creator_id: int = 0) -> list[dict]:
    """需要完整卡片时返回独立副本，分页请求直接读取内部快照。"""
    return deepcopy(_snapshot(db, creator_id)[0])


def _build_cards(db: Session, creator_id: int = 0, deletion: Deletion = "normal") -> list[dict]:
    """全量构建卡片（缓存未命中时执行）。"""
    cloud, linked = _cloud_cards(db, creator_id, deletion)
    videos = (
        visible_videos_query(db, creator_id, standalone=True, resolve_current=False, deletion=deletion)
        .order_by(Video.created_at.desc())
        .all()
    )
    cards = _local_cards(videos, linked, _mirrors(db, videos)) + cloud
    return sorted(cards, key=_sort_key, reverse=True)


def _likes_of(card: dict) -> list[int]:
    out: list[int] = []
    for p in card.get("cloudPosts") or []:
        stat = p.get("latest_stat") or {}
        if stat.get("likes") is not None and "likes" not in (stat.get("unknown_fields") or []):
            out.append(int(stat["likes"]))
    return out


def apply_filters(cards: list[dict], f: CardFilters) -> list[dict]:
    """与搬移前 `applyFiltersTo` 完全同语义。"""
    kw = (f.kw or "").strip().lower()
    out: list[dict] = []
    for c in cards:
        if kw and kw not in str(c.get("title") or "").lower():
            continue
        if f.status and c.get("status") != f.status:
            continue
        if f.ad == "ad" and not c.get("is_ad"):
            continue
        if f.ad == "no" and c.get("is_ad"):
            continue
        if f.video == "yes" and not c.get("hasVideo"):
            continue
        if f.video == "no" and c.get("hasVideo"):
            continue
        if f.platforms and not any(p in (c.get("platforms") or []) for p in f.platforms):
            continue
        if f.tags and not all(t in (c.get("tags") or []) for t in f.tags):
            continue
        if f.likes_min is not None or f.likes_max is not None:
            likes = _likes_of(c)
            ok = any(
                (f.likes_min is None or v >= f.likes_min) and (f.likes_max is None or v <= f.likes_max)
                for v in likes
            )
            if not ok:
                continue
        out.append(c)
    return out


def facets(cards: list[dict]) -> dict:
    """筛选项候选（标签来自**全部**卡片，不受当前筛选影响）。"""
    return {"tags": sorted({t for c in cards for t in (c.get("tags") or []) if t})}


_Cursor = tuple[str, str, int] | tuple[str, str, int, str]


def _sort_key(card: dict) -> tuple[str, str, int, str]:
    return (str(card["date"]), str(card["kind"]), int(card["id"]), card.get("key", ""))


def page(
    db: Session,
    *,
    creator_id: int = 0,
    deletion: Deletion = "normal",
    filters: CardFilters | None = None,
    cursor: _Cursor | None = None,
    limit: int = 20,
) -> dict:
    """一页卡片：`{total, filtered_total, facets, items, next_cursor}`。

    同日同号的单帖与合并作品按 key 区分，旧三段游标继续按原规则跳过同号条目。
    """
    cards, tags = _snapshot(db, creator_id, deletion)
    filtered = apply_filters(cards, filters) if filters and filters != CardFilters() else cards
    start, end = 0, len(filtered)
    if cursor is not None:
        # 降序有序数组中第一个组合键严格小于游标的位置。游标对应卡已被删除也适用。
        while start < end:
            mid = (start + end) // 2
            if _sort_key(filtered[mid]) >= cursor:
                start = mid + 1
            else:
                end = mid
    limit = max(1, min(int(limit or 20), 100))
    items = deepcopy(filtered[start:start + limit])
    has_more = start + limit < len(filtered)
    return {
        "total": len(cards),
        "filtered_total": len(filtered),
        "facets": {"tags": tags.copy()},
        "items": items,
        "next_cursor": _encode_cursor(items[-1]) if has_more and items else None,
        "has_more": has_more,
    }


def _encode_cursor(card: dict) -> str:
    import base64
    import json

    date, kind, cid, key = _sort_key(card)
    raw = json.dumps({"d": date, "k": kind, "i": cid, "key": key}, ensure_ascii=False).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(token: str) -> _Cursor | None:
    """坏游标不致命：解不出来就当作从头开始。"""
    import base64
    import json

    if not token:
        return None
    try:
        pad = "=" * (-len(token) % 4)
        data = json.loads(base64.urlsafe_b64decode(token + pad).decode())
        base = (str(data["d"]), str(data["k"]), int(data["i"]))
        return (*base, str(data["key"])) if data.get("key") else base
    except Exception:  # noqa: BLE001
        return None


def _restore_rows(
    db: Session, creator_id: int | None, target: dict[str, int], *, lock: bool,
) -> tuple[str, list[Video] | list[PlatformPost]]:
    """与列表使用相同的可见成员集合。回执只核对身份和关联，不再修改隐藏状态。"""
    if creator_id is not None:
        owner = visible_creators(db).filter(Creator.id == creator_id)
        if lock:
            owner = owner.with_for_update(read=True)
        if owner.first() is None:
            raise HTTPException(404, "博主不可见")
    if vid := target.get("video_id"):
        video = db.get(Video, vid, populate_existing=True, with_for_update=lock)
        if video is None:
            raise HTTPException(404, "素材不存在")
        standalone = visible_videos_query(db, creator_id or 0, standalone=True, resolve_current=False, deletion="all")
        if video.creator_id != creator_id or not standalone.filter(Video.id == vid).first():
            raise HTTPException(409, "素材绑定或归属已变化，请刷新后重试")
        return f"v{vid}", [video]

    query = library_posts(db, for_display=True, include_hidden=True).join(CreatorAccount).filter(
        CreatorAccount.enabled.is_(True), CreatorAccount.deleted_at.is_(None),
    )
    wid = target.get("work_id")
    if wid:
        work = db.get(Work, wid, populate_existing=True, with_for_update=lock)
        if work is None:
            raise HTTPException(404, "合并作品不存在")
        if work.creator_id is not None and work.creator_id != creator_id:
            raise HTTPException(409, "作品归属已变化，请刷新后重试")
        key = f"w{wid}"
        query = query.filter(PlatformPost.work_id == wid)
    else:
        pid = target["post_id"]
        key = f"p{pid}"
        query = query.filter(PlatformPost.id == pid)
    if lock:
        query = query.with_for_update()
    rows = query.populate_existing().order_by(PlatformPost.id).add_columns(
        CreatorAccount.creator_id, post_bindings_match_creator(),
    ).all()
    if not rows:
        raise HTTPException(404, "云端素材不可见")
    if any(cid != creator_id or post.work_id != wid or not valid for post, cid, valid in rows):
        raise HTTPException(409, "作品归属或绑定已变化，请刷新后重试")
    return key, [post for post, _, _ in rows]


def check_restore_receipt(db: Session, ref: dict) -> None:
    target = {name: ref[name] for name in ("video_id", "post_id", "work_id") if ref.get(name)}
    try:
        _restore_rows(db, ref["creator_id"], target, lock=False)
    except HTTPException as exc:
        raise HTTPException(404, "素材不可见") from exc


def restore_item(db: Session, creator_id: int | None, target: dict[str, int], version: str) -> dict:
    """一张卡同一事务，只有列表所确认的删除才能撤销。"""
    key, rows = _restore_rows(db, creator_id, target, lock=True)
    current = _restore_version(creator_id, key, rows)
    pending = [r for r in rows if r.library_hidden_at is not None]
    if current[:32] != version[:32] or (pending and current != version):
        raise HTTPException(409, "素材成员、绑定或删除状态已变化，请刷新后重试")
    for row in pending:
        row.library_hidden_at = None
    db.commit()
    return {"ok": True, "creator_id": creator_id, **target, "changed": bool(pending)}
