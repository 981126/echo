"""平台数据同步编排（M13，R-027/R-029）与选题池评论采集（R-028）。

- 预算护栏：每日请求预算（默认 2000，Kv 可覆盖），超限抛 BudgetExceeded，由任务层停止并通知。
- 封面同步到本地，普通同步通过逐素材队列补齐视频与转写。
"""

from __future__ import annotations

from contextvars import copy_context

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from typing import Any
from ..core.timeutil import now as _app_now

from sqlalchemy import func, text
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from ..config import get_settings
from ..core.log import get_logger
from ..core.pipeline import today_key
from ..core.platform_links import parse_raw
from ..models.hot_topic import TopicIdea
from ..models.task import BackgroundTask
from ..models.video_review import DouyinPostMetric
from ..models.platform import (
    Creator,
    CreatorAccount,
    CreatorAccountSnapshot,
    PlatformPost,
    PlatformPostComment,
    PlatformPostStat,
    SyncJob,
)
from .platform_assets import _ensure_account_avatar, ensure_post_cover
from .local_covers import cover_key, has_post_cover
from .platform.details import detail_scope
from .platform.tikhub import IncompletePosts
from .outbound import operation_stage
from .public_post import bound_platform_posts as _bound_platform_posts, check_author, foreign_conflicts
from .text_tags import strip_hashtags
from .sync_results import card_item, job_items, summarize, summary_message
from .media_progress import stage
from .platform.budget import BudgetExceeded, _charge, charge_legacy, ensure_budget, get_budget, set_budget  # noqa: F401
from .post_meta import parse_duration_seconds
from .events import publish
from .creator_service import get_current_creator, get_visible_account, get_visible_creator, visible_accounts
from .video_query import library_posts
from .douyin_account_policy import resolve_data_policy
from .douyin_creator_sync import CredentialError
from .platform.base import CommentData, DataSource, PostData, ProfileData, make_source
from .platform.readings import PROFILE_FIELDS, count_value

_PLATFORM_LABEL = {"douyin": "抖音", "xiaohongshu": "小红书", "bilibili": "B站"}

log = get_logger("platform_sync")

# R-222：同步进度更新防抖——跨账号/线程共享同一 job_id 时减少数据库写压力
_JOB_PROGRESS_LOCK = threading.Lock()

# R-240 复核修复：灵感池「评论→选题」是「先 COUNT 配额再 INSERT」的读改写。
# R-240 提高了同博主内的并发度（同作品多平台并行、进程级媒体池 6），并发调用会：
#   ① 各自读到同一剩余配额 → 单博主当天进池总量突破 ECHO_POOL_IDEAS_PER_DAY；
#   ② 同一评论文本在各自事务里都查不到对方未提交的行 → 重复插入（topic_ideas 无唯一约束）。
# 进程内单 uvicorn（现状部署）用模块级可重入锁把「读配额 + 去重 + 写入 + commit」串行化；
# commit=False 的批量模式只在单线程/单博主的批量写库循环里调用，不依赖此锁跨线程生效。
_POOL_IDEAS_LOCK = threading.RLock()
_job_progress_pending: dict[int, dict] = {}
# R-241：移除「补全」——B 站补全循环每条都命中它会导致 150 次强制 flush；改由调用方
# 每 10 条/阶段末显式 force=True。保留其余「阶段完成/失败/开始」类关键词。
_JOB_PROGRESS_FORCE_KEYWORDS = ("完成", "失败", "拉取到", "排队中", "同步中")


def _job_progress(
    db: Session,
    job_id: int | None,
    *,
    done: int = 0,
    total: int = 0,
    note: str | None = None,
    force: bool | None = None,
) -> None:
    """R-070/R-222：累加写同步任务进度（done/total 原子累加），进度更新失败不影响同步主体。

    新增防抖：同 job_id 的多次小进度会先累计，每 2s（可配）或遇到阶段关键词/完成时统一 flush，
    显著降低数据库写竞争。R-241：`force` 可显式指定是否立即刷新（None=按关键词自动判断）；
    高频循环（如 B 站补全）每 10 条/阶段末才传 force=True，最终由收尾 flush 保证 100%。
    """
    if not job_id:
        return
    settings = get_settings()
    debounce = float(getattr(settings, "sync_progress_debounce_seconds", 2.0) or 2.0)
    now = time.monotonic()
    auto_force = bool(note and any(k in note for k in _JOB_PROGRESS_FORCE_KEYWORDS))
    should_flush = auto_force if force is None else bool(force)

    with _JOB_PROGRESS_LOCK:
        pending = _job_progress_pending.setdefault(
            job_id, {"done": 0, "total": 0, "last_note": "", "last_at": 0}
        )
        pending["done"] += max(0, int(done))
        pending["total"] += max(0, int(total))
        if note:
            pending["last_note"] = note
        last_at = pending["last_at"]
        if not should_flush and last_at and now - last_at < debounce:
            return
        flush_done = pending["done"]
        flush_total = pending["total"]
        flush_note = note or pending["last_note"]
        pending["done"] = 0
        pending["total"] = 0
        pending["last_note"] = ""
        pending["last_at"] = now

    try:
        if flush_note:
            db.execute(
                text("UPDATE sync_jobs SET progress_done = progress_done + :d, progress_total = progress_total + :t, progress_note = :n WHERE id = :id"),
                {"d": flush_done, "t": flush_total, "n": flush_note[:200], "id": job_id},
            )
        else:
            db.execute(
                text("UPDATE sync_jobs SET progress_done = progress_done + :d, progress_total = progress_total + :t WHERE id = :id"),
                {"d": flush_done, "t": flush_total, "id": job_id},
            )
        db.commit()
        row = db.query(SyncJob).filter(SyncJob.id == job_id).first()
        if row is not None:
            _publish_job(db, row)
    except Exception:  # noqa: BLE001
        db.rollback()


def _merge_values(
    fields: tuple[str, ...], incoming: dict, history: list, platform: str
) -> tuple[dict, dict]:
    """逐字段取最新可信值，旧快照只读。旧数据无法证明公开播放量 0 是真实值。"""
    values = {k: v for k in fields if (v := count_value(incoming.get(k))) is not None}
    retained = []
    for row in history:
        if len(values) == len(fields):
            break
        if isinstance(row, PlatformPostStat):
            marks = parse_raw(row.extra)
        else:
            marks = parse_raw(row.raw).get("_echo", {})
        if not isinstance(marks, dict):
            marks = {}
        for key in fields:
            if key in values or key in (marks.get("unknown_fields") or []):
                continue
            old = count_value(getattr(row, key))
            if old is None:
                continue
            if old == 0 and "unknown_fields" not in marks and (
                (key == "plays" and platform != "bilibili" and row.source == "tikhub")
                or (key == "shares" and platform == "bilibili")
                or (key == "following" and platform == "xiaohongshu")
            ):
                continue
            values[key] = old
            retained.append(key)
    return values, {"unknown_fields": [k for k in fields if k not in values], "retained_fields": retained}


def _save_profile(db: Session, account: CreatorAccount, profile: ProfileData) -> list[str]:
    missing = getattr(profile, "unknown_fields", ())
    incoming = {k: getattr(profile, k) for k in PROFILE_FIELDS if k not in missing}
    query = (db.query(CreatorAccountSnapshot).filter_by(account_id=account.id)
             .order_by(CreatorAccountSnapshot.snapshot_date.desc()))
    history = (query if missing else query.limit(1)).all()
    values, marks = _merge_values(PROFILE_FIELDS, incoming, history, account.platform)
    if incoming or profile.nickname:
        if history and history[0].snapshot_date == today_key():
            row = history[0]
        else:
            row = CreatorAccountSnapshot(account_id=account.id, snapshot_date=today_key())
            db.add(row)
        row.nickname = profile.nickname or (history[0].nickname if history else "") or account.nickname
        row.raw = json.dumps({**profile.raw, "_echo": marks}, ensure_ascii=False)
        for key, value in values.items():
            setattr(row, key, value)
        if profile.nickname:
            account.nickname = profile.nickname
    return [k for k in missing if not (k == "following" and account.platform == "xiaohongshu")]


def _upsert_profile_snapshot(db: Session, account: CreatorAccount, client: DataSource) -> None:
    if not account.platform_user_id:
        return
    profile = client.fetch_profile(account.platform, account.platform_user_id, account)
    charge_legacy(db, client)
    if get_visible_account(db, account.id) is None:
        return
    _save_profile(db, account, profile)
    db.commit()  # 先提交快照/昵称，释放写锁
    avatar_path = _ensure_account_avatar(account, profile)  # 事务外下载头像
    if avatar_path:
        account.avatar_path = avatar_path
        db.commit()  # 短事务更新头像路径


def _ensure_post(
    db: Session,
    account: CreatorAccount,
    post,
    client: DataSource,
    *,
    commit: bool = True,
    existing: dict[tuple[str, str], PlatformPost] | None = None,
    today_stat: PlatformPostStat | None = None,
    metadata_only: bool = False,
    public_list: bool = False,
) -> PlatformPost:
    """确保单条 PlatformPost 存在并写入当天统计。

    R-222：新增 `commit=False` 批量模式与 `existing` 预加载字典，用于消除 N+1 与逐行 commit。
    批量模式下调用方负责在合适的时机统一 commit；封面下载仍由调用方在事务外处理。
    R-269：`today_stat` 非空时表示当天统计已在库里——复用，不再请求单帖指标，也不重复写库。
    """
    key = (account.platform, post.platform_post_id)
    check_author(account, post.raw)
    if existing is None and foreign_conflicts(db, account, [post.platform_post_id]):
        raise ValueError("作品归属冲突")
    raw = dict(post.raw)
    raw.pop("r291_public_uid", None)
    if public_list and account.platform_user_id:
        raw["r291_public_uid"] = account.platform_user_id
    elif metadata_only or (post.stats or {}).get("source") == "tikhub_creator":
        raw["r291_private"] = True
    # R-242：先在**不写库**的情况下拿单条统计；详情接口偶发失败只丢当天统计，绝不再 rollback
    # （旧实现失败时 db.rollback() 会连同批量模式下同批未提交的其它作品一起回滚）。
    stats = None if metadata_only else (post.stats or None)
    if not metadata_only and stats is None and today_stat is None:
        try:
            stats = client.fetch_post_stats(account.platform, post.platform_post_id, account)
            charge_legacy(db, client)
        except BudgetExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 单条失败不中断，作品仍入库
            log.warning(
                "单条统计获取失败（不影响作品入库，留待下次同步补）：%s/%s %s",
                account.platform,
                post.platform_post_id,
                type(exc).__name__,
            )
            stats = None
    row = existing.get(key) if existing is not None else None
    if existing is None:
        row = (
            db.query(PlatformPost)
            .filter(
                PlatformPost.platform == account.platform,
                PlatformPost.platform_post_id == post.platform_post_id,
                PlatformPost.account_id == account.id,
            )
            .first()
        )
    if row is not None and row.account_id != account.id:
        raise ValueError("作品归属冲突")
    if row is None:
        row = PlatformPost(
            account_id=account.id,
            platform=account.platform,
            platform_post_id=post.platform_post_id,
            title=strip_hashtags(post.title),
            desc=post.desc,
            cover_url=post.cover_url,
            video_url=post.video_url,
            publish_time=post.publish_time,
            duration_seconds=parse_duration_seconds(post.raw),
            raw=json.dumps(raw, ensure_ascii=False),
        )
        db.add(row)
        db.flush()
        if existing is not None:
            existing[key] = row
    else:
        row.title = strip_hashtags(post.title) or row.title
        row.desc = post.desc or row.desc
        if post.cover_url and row.cover_path and row.cover_source_key is None:
            row.cover_source_key = cover_key(row.cover_url)
        row.cover_url = post.cover_url or row.cover_url
        row.video_url = post.video_url or row.video_url
        row.publish_time = post.publish_time or row.publish_time
        if raw:
            row.raw = json.dumps(raw, ensure_ascii=False)
        if row.duration_seconds is None:
            row.duration_seconds = parse_duration_seconds(post.raw)
        if existing is not None:
            existing[key] = row
    if post.tags:
        row.tags = json.dumps(list(dict.fromkeys(post.tags))[:20], ensure_ascii=False)
    if stats:
        _write_stat(db, row, stats, commit=False, source=str(stats.get("source") or "tikhub"))
    if commit:
        db.commit()  # 提交作品与统计，释放写锁
    return row


def _backfill_account_covers(
    db: Session, account: CreatorAccount, *, limit: int = 200, exclude: set[int] | None = None,
) -> int:
    """历史补图只访问已知 CDN 地址，本轮尝试过的作品不再处理。"""
    query = (library_posts(db, account.creator_id).filter(PlatformPost.account_id == account.id,
             PlatformPost.cover_url != "", PlatformPost.id.notin_(exclude or set()))
             .order_by(PlatformPost.publish_time.desc().nullslast(), PlatformPost.id.desc()))
    from sqlalchemy.orm import load_only

    # 先只读图片版本所需的小字段，不读取所有历史作品的原始响应。
    ids = []
    for post in query.options(load_only(PlatformPost.cover_path, PlatformPost.cover_source_key,
                                        PlatformPost.cover_url)).all():
        if not has_post_cover(post):
            ids.append(post.id)
            if len(ids) >= limit:
                break
    fixed = 0
    for post_id in ids:
        target = query.filter(PlatformPost.id == post_id).first()
        if target and ensure_post_cover(db, target, historical=True)["state"] == "downloaded":
            fixed += 1
    return fixed


_STAT_SOURCE_PRIORITY = {"tikhub": 1, "tikhub_statistics": 2, "tikhub_creator": 3}


def _write_stat(db: Session, post: PlatformPost, stats: dict, *, commit: bool = True, source: str = "") -> None:
    """写当天平台统计（R-222 commit=False 批量模式；R-239 来源优先级合并）。

    合并规则（防止公开接口的 0 覆盖创作者真实播放）：
    - 新来源优先级 > 行内来源：覆盖全部字段（含真实 0）；
    - 新来源优先级 <= 行内来源：只覆盖 >0 的字段，0 不覆盖已有真实值；
    - stats 里缺失的字段不写（如 fetch_video_statistics 没有收藏）。
    """
    extra = stats.get("extra") or {}
    incoming_source = source or str(stats.get("source") or "tikhub")
    row = (
        db.query(PlatformPostStat)
        .filter(PlatformPostStat.post_id == post.id, PlatformPostStat.stat_date == today_key())
        .first()
    )
    fields = ("plays", "likes", "favorites", "shares", "comments")
    values = {key: int(stats[key]) for key in fields if stats.get(key) is not None}
    extra_json = json.dumps(extra if isinstance(extra, dict) else {}, ensure_ascii=False)
    if row is None:
        db.add(
            PlatformPostStat(
                post_id=post.id,
                stat_date=today_key(),
                source=incoming_source,
                plays=values.get("plays", 0),
                likes=values.get("likes", 0),
                favorites=values.get("favorites", 0),
                shares=values.get("shares", 0),
                comments=values.get("comments", 0),
                extra=extra_json,
            )
        )
    else:
        current_source = row.source or "tikhub"
        incoming_priority = _STAT_SOURCE_PRIORITY.get(incoming_source, 1)
        current_priority = _STAT_SOURCE_PRIORITY.get(current_source, 1)
        kept_existing = False
        for key, value in values.items():
            existing = int(getattr(row, key) or 0)
            if incoming_priority >= current_priority or ("unknown_fields" in extra and key != "plays"):
                setattr(row, key, value)
            elif value > 0 or existing <= 0:
                setattr(row, key, value)
            else:
                kept_existing = True
        if not kept_existing:
            row.source = incoming_source
        if extra or "unknown_fields" in (row.extra or ""):
            merged = parse_raw(row.extra)
            for key in ("unknown_fields", "retained_fields"):
                if key in merged and key not in extra:
                    merged[key] = [k for k in merged[key] if k not in values]
            if isinstance(extra, dict):
                merged.update(extra)
            row.extra = json.dumps(merged, ensure_ascii=False)
    if commit:
        db.commit()


def _raw_of(post) -> dict:
    """平台帖 raw JSON 安全解析。"""
    try:
        return json.loads(post.raw or "{}") if isinstance(post.raw, str) else (post.raw or {})
    except json.JSONDecodeError:
        return {}


def _norm_comment_items(items) -> list[CommentData]:
    """把数据源返回的评论归一化为 CommentData（兼容 str / dict / CommentData）。"""
    out: list[CommentData] = []
    for it in items or []:
        if isinstance(it, CommentData):
            if (it.text or "").strip():
                out.append(it)
        elif isinstance(it, str):
            t = it.strip()
            if t:
                out.append(CommentData(text=t))
        elif isinstance(it, dict):
            t = str(it.get("text") or it.get("content") or "").strip()
            if t:
                out.append(
                    CommentData(
                        text=t,
                        likes=int(it.get("likes") or it.get("like_count") or it.get("digg_count") or 0),
                        user_nick=str(it.get("user_nick") or it.get("nickname") or it.get("user") or "")[:100],
                    )
                )
    return out


def _upsert_comments(
    db: Session,
    post: PlatformPost,
    comments: list[CommentData],
    limit: int = 50,
    *,
    commit: bool = True,
    existing: dict[str, PlatformPostComment] | None = None,
) -> dict:
    """按点赞降序保留 Top limit 条入库；同文本去重（点赞取更高值）。返回 {added, updated}。

    R-222：支持 `existing` 预加载字典（key=text）与 `commit=False` 批量模式。
    """
    items = sorted(
        (c for c in _norm_comment_items(comments)),
        key=lambda c: (c.likes, c.text),
        reverse=True,
    )[: int(limit or 50)]
    if existing is None:
        existing = {
            row.text: row
            for row in db.query(PlatformPostComment)
            .filter(PlatformPostComment.post_id == post.id)
            .all()
        }
    added = 0
    updated = 0
    for c in items:
        text = c.text.strip()
        row = existing.get(text)
        likes = int(c.likes or 0)
        nick = (c.user_nick or "")[:100]
        if row is None:
            row = PlatformPostComment(
                post_id=post.id,
                platform=post.platform,
                text=text,
                likes=likes,
                user_nick=nick,
            )
            db.add(row)
            existing[text] = row
            added += 1
        else:
            if likes > int(row.likes or 0):
                row.likes = likes
                updated += 1
            if nick and nick != (row.user_nick or ""):
                row.user_nick = nick
                updated += 1
    if commit:
        db.commit()
    return {"added": added, "updated": updated}


def _pool_quota(db: Session, creator_id: int | None, date_key: str) -> int:
    """该博主今天还能进池几条（R-140 限量；0/负数表示不限量）。"""
    per_day = int(getattr(get_settings(), "pool_ideas_per_day", 0) or 0)
    if per_day <= 0:
        return 10**9
    used = (
        db.query(TopicIdea)
        .filter(
            TopicIdea.source == "comment",
            TopicIdea.snapshot_date == date_key,
            TopicIdea.creator_id == creator_id,
        )
        .count()
    )
    return max(0, per_day - used)


def pool_ideas_from_comments(
    db: Session,
    post: PlatformPost,
    comments: list,
    *,
    account: CreatorAccount | None = None,
    per_post: int | None = None,
    commit: bool = True,
    existing_ideas: dict[str, TopicIdea] | None = None,
) -> int:
    """把**已入库**的评论按限量写进灵感池（R-140）。

    这是「评论 → 选题池」的唯一实现：全量/每周同步（`_collect_comments`）与
    逐素材队列/单帖同步（`sync_post_comments`）都走这里，避免再出现
    「R-093 队列模式只入库不进池」这种一边有一边没有的回归。

    限量：单帖最多 `ECHO_POOL_IDEAS_PER_POST` 条（按点赞降序）、
    单博主每天最多 `ECHO_POOL_IDEAS_PER_DAY` 条；仍保留「标题 ≥4 字」与按天去重。
    返回本次新增条数。

    R-222：支持 `existing_ideas` 预加载字典（key=title）与 `commit=False` 批量模式。
    """
    # R-240 复核修复：配额检查→去重→插入→commit 必须在同一把进程内锁里完成，
    # 否则并发消费者会各自读到相同剩余配额（超发）或查不到对方未提交行（重复进池）。
    with _POOL_IDEAS_LOCK:
        if account is None and post.account_id:
            account = get_visible_account(db, post.account_id)
        creator_id = account.creator_id if account is not None else None
        platform = (account.platform if account is not None else post.platform) or ""
        nickname = (account.nickname if account is not None else "") or platform
        limit_post = int(
            per_post if per_post is not None else getattr(get_settings(), "pool_ideas_per_post", 0) or 0
        )
        date_key = today_key()
        quota = _pool_quota(db, creator_id, date_key)
        if quota <= 0:
            return 0

        usable = [c for c in comments if len((c.text or "").strip()) >= 4]
        usable.sort(key=lambda c: int(c.likes or 0), reverse=True)
        if limit_post > 0:
            usable = usable[:limit_post]

        if existing_ideas is None:
            existing_ideas = {
                row.title: row
                for row in db.query(TopicIdea)
                .filter(
                    TopicIdea.source == "comment",
                    TopicIdea.snapshot_date == date_key,
                    TopicIdea.creator_id == creator_id,
                )
                .all()
            }

        added = 0
        for c in usable:
            if added >= quota:
                break
            text = (c.text or "").strip()
            likes = int(c.likes or 0)
            exists = existing_ideas.get(text)
            if exists is None:
                idea = TopicIdea(
                    source="comment",
                    platform=platform,
                    title=text,
                    detail=f"来自{nickname}作品《{(post.title or '')[:40]}》的评论",
                    post_id=post.id,
                    post_title=post.title,
                    creator_id=creator_id,
                    snapshot_date=date_key,
                    likes=likes,
                )
                db.add(idea)
                existing_ideas[text] = idea
                added += 1
            else:
                if likes > int(exists.likes or 0):
                    exists.likes = likes
                existing_ideas[text] = exists
        if commit:
            db.commit()
        return added


def sync_post_comments(
    db: Session,
    post: PlatformPost,
    *,
    limit: int = 50,
    client: DataSource | None = None,
    account=None,
    charge: bool = True,
    pool: bool = True,
) -> dict:
    """拉取单帖评论并入库（点赞 Top limit；R-067）。charge=True 时计一次预算。

    R-140：入库后同时按限量写灵感池（`pool=False` 可关闭），这样 daily 走
    「逐素材队列」时灵感池也会被持续填充。
    """
    if get_visible_account(db, post.account_id) is None:
        raise ValueError("平台账号不存在")
    client = client or make_source(post.platform)
    comments = _norm_comment_items(
        client.fetch_comments(
            post.platform, post.platform_post_id, max(1, int(limit)), account, raw=_raw_of(post)
        )
    )
    if charge:
        charge_legacy(db, client)
    if get_visible_account(db, post.account_id) is None:
        raise ValueError("平台账号不存在")
    result = _upsert_comments(db, post, comments, limit=limit)
    if pool:
        result["pool_added"] = pool_ideas_from_comments(db, post, comments, account=account)
    return result


def _post_concurrency() -> int:
    """R-222：单账号内作品/评论/B站补全并发数。"""
    settings = get_settings()
    return max(1, int(getattr(settings, "sync_post_concurrency", 5) or 5))


def _fetch_comments_parallel(
    account: CreatorAccount,
    client: DataSource,
    posts: list[PlatformPost],
    per_post: int,
) -> list[tuple[PlatformPost, list[CommentData], Exception | None]]:
    """R-222：并发抓取多条作品的评论；返回 [(post, comments, error)]。

    预算在请求成功后由独立 Session 逐条扣除（与现有行为一致），失败/异常不扣费。
    注意：ORM 对象（post/account）不跨线程传递， inner thread 只读 platform/post_id/raw。
    """
    if not posts:
        return []
    workers = max(1, min(_post_concurrency(), len(posts)))
    platform = account.platform

    # 在主线程把 ORM 属性抽成 primitive，避免 inner thread 访问主 Session 的 ORM 对象
    post_keys: list[tuple[PlatformPost, str, dict]] = [
        (post, post.platform_post_id, _raw_of(post)) for post in posts
    ]

    def _fetch_one(platform_post_id: str, raw: dict) -> tuple[str, list[CommentData], Exception | None]:
        # 每条请求独立 Session 扣预算，避免共享 Session 跨线程不安全
        from ..db import SessionLocal

        s = SessionLocal()
        try:
            comments = _norm_comment_items(
                client.fetch_comments(platform, platform_post_id, per_post, account=None, raw=raw)
            )
            charge_legacy(s, client)
            s.close()
            return platform_post_id, comments, None
        except BudgetExceeded:
            s.rollback()
            s.close()
            raise
        except Exception as exc:  # noqa: BLE001
            s.rollback()
            s.close()
            return platform_post_id, [], exc

    results: list[tuple[PlatformPost, list[CommentData], Exception | None]] = []
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="echo-comments") as ex:
        futures = {ex.submit(copy_context().run, _fetch_one, platform_post_id, raw): (post, platform_post_id) for post, platform_post_id, raw in post_keys}
        for fut in as_completed(futures):
            post, _ = futures[fut]
            try:
                _, comments, error = fut.result()
                results.append((post, comments, error))
            except BudgetExceeded:
                # 预算耗尽：取消剩余并向上抛，由外层停止本轮
                for f in futures:
                    f.cancel()
                raise
    return results


def _fetch_post_stats_parallel(
    account: CreatorAccount | None,
    client: DataSource,
    posts: list,
    *,
    platform: str | None = None,
) -> list[tuple]:
    """R-222：并发抓取多条作品的统计；返回 [(post, stats, error)]。

    接受 PlatformPost 或 PostData（只要有 platform/platform_post_id 属性即可）。
    预算在请求成功后由独立 Session 逐条扣除。
    注意：ORM 对象不跨线程传递，inner thread 只读 platform/post_id；fetch_post_stats 不依赖 account。
    """
    if not posts:
        return []
    workers = max(1, min(_post_concurrency(), len(posts)))
    default_platform = platform or (account.platform if account else getattr(posts[0], "platform", ""))

    # 主线程抽出 primitive key，避免 inner thread 访问主 Session 的 ORM 对象
    def _plat_of(post) -> str:
        return str(getattr(post, "platform", default_platform) or default_platform)

    def _post_id_of(post) -> str:
        return str(post.platform_post_id)

    post_keys: list[tuple[Any, str, str]] = [
        (post, _plat_of(post), _post_id_of(post))
        for post in posts
    ]

    def _fetch_one(plat: str, platform_post_id: str) -> tuple[str, Any, Exception | None]:
        from ..db import SessionLocal

        s = SessionLocal()
        try:
            stats = client.fetch_post_stats(plat, platform_post_id, account=None)
            charge_legacy(s, client)
            s.close()
            return platform_post_id, stats, None
        except BudgetExceeded:
            s.rollback()
            s.close()
            raise
        except Exception as exc:  # noqa: BLE001
            s.rollback()
            s.close()
            return platform_post_id, None, exc

    results: list[tuple] = []
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="echo-stats") as ex:
        futures = {ex.submit(copy_context().run, _fetch_one, plat, platform_post_id): (post, platform_post_id) for post, plat, platform_post_id in post_keys}
        for fut in as_completed(futures):
            post, _ = futures[fut]
            try:
                _, stats, error = fut.result()
                results.append((post, stats, error))
            except BudgetExceeded:
                for f in futures:
                    f.cancel()
                raise
    return results


def _collect_comments(db: Session, account: CreatorAccount, client: DataSource, posts: list[PlatformPost], per_post: int = 20) -> int:
    """抓取评论区进选题池（R-028）：评论入库（含点赞）+ 选题池去重新增。

    R-140：进池逻辑统一走 `pool_ideas_from_comments`（限量），本函数只负责抓取与入库。
    R-222：对最近 10 条作品的评论抓取改为并发，写入仍由主 Session 批量完成。
    """
    # v33：同一帖评论 6 小时内已同步 → 复用，不再打评论接口（博主管理 daily 限量请求）
    # R-269：按作品年龄分档（≤24h 6h、≤7 天 24h、>7 天不主动拉；从没拉过的仍补一次）
    posts = [
        post
        for post in posts
        if not _comments_synced_recently(db, post.id, hours=_comment_ttl_hours(post.publish_time))
    ]
    if not posts:
        return 0
    # 预加载当天已有灵感池，避免循环内 N+1
    date_key = today_key()
    existing_ideas = {
        row.title: row
        for row in db.query(TopicIdea)
        .filter(
            TopicIdea.source == "comment",
            TopicIdea.snapshot_date == date_key,
            TopicIdea.creator_id == account.creator_id,
        )
        .all()
    }

    fetched = _fetch_comments_parallel(account, client, posts[:], per_post)
    if get_visible_account(db, account.id) is None:
        return 0
    added = 0
    for post, comments, error in fetched:
        if error is not None:
            continue
        try:
            _upsert_comments(db, post, comments, limit=per_post, commit=False)
            added += pool_ideas_from_comments(
                db, post, comments, account=account, per_post=per_post, commit=False, existing_ideas=existing_ideas
            )
        except Exception:  # noqa: BLE001 入库失败不中断
            db.rollback()
    db.commit()
    return added


def _publish_job(db: Session, job: SyncJob) -> None:
    """R-091：同步任务进度/状态广播 sync.job（素材库据此让对应卡片进入同步动画）。"""
    try:
        publish(
            "sync.job",
            {
                "id": job.id,
                "job_type": job.job_type,
                "scope": job.scope,
                "creator_id": job.creator_id,
                "account_id": job.account_id,
                "post_id": job.post_id,
                "status": job.status,
                "progress_done": int(job.progress_done or 0),
                "progress_total": int(job.progress_total or 0),
                "progress_note": job.progress_note or "",
                "message": job.message or "",
            },
        )
    except Exception:  # noqa: BLE001 广播失败不影响同步
        pass


def _log_job(db: Session, job_type: str, scope: str, *, creator_id=None, account_id=None, post_id=None) -> SyncJob:
    job = SyncJob(job_type=job_type, scope=scope, creator_id=creator_id, account_id=account_id, post_id=post_id)
    db.add(job)
    db.commit()
    db.refresh(job)
    _publish_job(db, job)
    return job


def _flush_job_progress(db: Session, job_id: int) -> None:
    """R-222：任务结束前把挂起的进度强制刷到库，避免最后一段进度丢失。"""
    if not job_id:
        return
    with _JOB_PROGRESS_LOCK:
        pending = _job_progress_pending.pop(job_id, None)
        if not pending:
            return
        flush_done = pending["done"]
        flush_total = pending["total"]
        flush_note = pending["last_note"]
    if not flush_done and not flush_total and not flush_note:
        return
    try:
        if flush_note:
            db.execute(
                text("UPDATE sync_jobs SET progress_done = progress_done + :d, progress_total = progress_total + :t, progress_note = :n WHERE id = :id"),
                {"d": flush_done, "t": flush_total, "n": flush_note[:200], "id": job_id},
            )
        else:
            db.execute(
                text("UPDATE sync_jobs SET progress_done = progress_done + :d, progress_total = progress_total + :t WHERE id = :id"),
                {"d": flush_done, "t": flush_total, "id": job_id},
            )
        db.commit()
        row = db.query(SyncJob).filter(SyncJob.id == job_id).first()
        if row is not None:
            _publish_job(db, row)
    except Exception:  # noqa: BLE001
        db.rollback()


def _finish_job(db: Session, job: SyncJob, message: str = "", stats: dict | None = None, failed: bool = False) -> None:
    if failed or (stats or {}).get("failed"):
        from .media_ensure import _fail_remaining

        pending = db.query(BackgroundTask).filter(BackgroundTask.kind == "card_sync",
                                                  BackgroundTask.status.in_(("pending", "running")))
        outstanding = [(p["post_id"], task.id) for task in pending
                       if (p := task.payload_dict()).get("job_id") == job.id and p.get("post_id")]
        if outstanding:
            _fail_remaining(db, outstanding, "账号同步中断，请检查本轮进度")
    _flush_job_progress(db, job.id)
    job.status = "failed" if failed else "done"
    job.message = (message or "")[:2000]
    job.stats = json.dumps(stats or {}, ensure_ascii=False)
    job.finished_at = _app_now()
    if job.account_id:
        acc = get_visible_account(db, job.account_id)
        if acc:
            acc.sync_status = "failed" if failed else "done"
            acc.sync_message = (message or "")[:500]
            if not failed:
                acc.last_sync_at = _app_now()
    db.commit()
    _publish_job(db, job)


def sync_account(
    db: Session,
    account: CreatorAccount,
    *,
    scope: str = "daily",
    top_n: int = 20,
    with_comments: bool = False,
    job_id: int | None = None,
    queue_rows: bool = False,
) -> dict:
    """同步单个账号：主页快照 + 作品列表 + 指标；scope=initial 拉更多作品。

    job_id（R-070）：传入 run_sync 的 SyncJob id 时，实时累加进度（作品数 + 阶段说明）。
    queue_rows（R-093）：分页发现已存在的作品时，立即注册 card_sync 队列任务（素材库卡片排队/动画）。

    R-222 优化：
    - 预加载该账号已有 PlatformPost 消除 N+1；
    - 作品/统计批量写入，按 `sync_commit_batch_size` 分批 commit；
    - 封面下载从事务中拆出，批量在事务外处理；
    - card_sync 队列行批量插入，减少逐条 commit。
    """
    aid, cid, uid = account.id, account.creator_id, account.platform_user_id

    def active() -> bool:
        return visible_accounts(db).filter_by(id=aid, creator_id=cid, enabled=True,
                                              platform_user_id=uid).populate_existing().first() is not None

    if not active():
        return {"account_id": aid, "skipped": "disabled"}
    policy = resolve_data_policy(db, account)
    if policy.is_blocked:
        account.sync_status = "failed"
        account.sync_message = policy.reason
        db.commit()
        return {"account_id": account.id, "platform": account.platform, "skipped": "cookie_invalid", "reason": policy.reason, "posts": 0, "comments": 0}
    if not account.platform_user_id:
        raise ValueError(f"账号 {account.nickname or account.id} 未配置平台用户 ID（先解析主页链接）")
    ensure_budget(db)  # R-135：预算预检，避免"先发请求、后计费"
    label = _PLATFORM_LABEL.get(account.platform, account.platform)
    client = make_source(account.platform)
    creator_client = None
    creator_mode = False
    if policy.is_creator and account.platform == "douyin":
        from .platform.tikhub import make_client

        creator_client = make_client()
        creator_mode = creator_client.mode == "real"
    account.sync_status = "running"
    db.commit()
    stats: dict = {"posts": 0, "comments": 0, "media_items": []}
    queued: list[tuple[int, int]] = []  # (post_id, task_id)
    settings = get_settings()
    batch_size = max(1, int(getattr(settings, "sync_commit_batch_size", 20) or 20))

    _job_progress(db, job_id, note=f"{label}：拉取主页与作品列表…")
    _upsert_profile_snapshot(db, account, client)
    if not active():
        return {"account_id": account.id, "skipped": "deleted"}
    if creator_mode:
        # R-239：启用创作者中心的抖音账号——作品列表/指标走创作者接口；评论/媒体仍用公开接口
        from .platform.base import PostData as _PostData

        from .douyin_creator_sync import fetch_creator_post_data

        try:
            creator_rows = fetch_creator_post_data(
                db,
                account,
                limit=None if scope == "initial" else max(1, int(top_n)),
                full=scope == "initial",
                recent_days=120,
                max_requests=60 if scope == "initial" else 2,
                client=creator_client,
            )
        except Exception as exc:
            from .douyin_creator_sync import _credential_message, is_auth_failure
            from .douyin_account_policy import mark_invalid

            if is_auth_failure(exc):
                mark_invalid(db, account, _credential_message(exc), notify=True)
            raise
        posts_data = [_PostData(**row) for row in creator_rows]
        _job_progress(db, job_id, note=f"{label}：创作者中心返回 {len(posts_data)} 条作品")
    else:
        posts_data = client.fetch_user_posts(account.platform, account.platform_user_id, top_n, account=account)
        charge_legacy(db, client)
        if isinstance(posts_data, IncompletePosts):
            stats["incomplete"] = True
    if not active():
        return {"account_id": account.id, "skipped": "deleted"}
    # R-272：列表接口可能无视 count 返回更多（如抖音），手动 7 条口径在这里严格截断；
    # top_n<=0 表示全量（scope=initial），不截断。
    if top_n and len(posts_data) > top_n:
        posts_data = posts_data[: int(top_n)]
    if posts_data:
        _job_progress(db, job_id, total=len(posts_data), note=f"{label}：拉取到 {len(posts_data)} 条作品")

    # R-222：预加载该账号已有作品，消除循环内 N+1
    post_ids_in_data = [pd.platform_post_id for pd in posts_data if pd.platform_post_id]
    existing_posts: dict[tuple[str, str], PlatformPost] = {}
    if post_ids_in_data:
        existing_posts = {
            (p.platform, p.platform_post_id): p
            for p in db.query(PlatformPost)
            .filter(
                PlatformPost.platform == account.platform,
                PlatformPost.platform_post_id.in_(post_ids_in_data),
                PlatformPost.account_id == account.id,
            )
            .all()
        }

    conflicts = foreign_conflicts(db, account, post_ids_in_data)
    seen: set[str] = set()
    accepted: list[PostData] = []
    for pd in posts_data:
        pid = pd.platform_post_id.strip()
        pd.platform_post_id = pid
        why = ""
        if not pid or pid == "aid:" or len(pid) > 200:
            why = "作品编号无效"
        elif pid in seen:
            why = "列表重复"
        elif pid in conflicts:
            why = "作品归属待核对"
        else:
            try:
                check_author(account, pd.raw)
            except ValueError:
                why = "作品归属待核对"
        seen.add(pid)
        if why:
            stats["media_items"].append({"title": pd.title, "account_id": account.id, "platform": account.platform,
                                         "data": {"state": "skipped", "reason": why, "retryable": False,
                                                  "reason_code": "ownership_conflict" if "归属" in why else "invalid"}})
            _job_progress(db, job_id, done=1)
            continue
        accepted.append(pd)
    posts_data = accepted

    # R-269：预加载当天统计行——列表没带指标且当天已拉过的老帖直接复用，不再请求。
    today_stats: dict[int, PlatformPostStat] = {}
    existing_ids = [p.id for p in existing_posts.values() if p.id]
    if existing_ids:
        today_stats = {
            row.post_id: row
            for row in db.query(PlatformPostStat)
            .filter(PlatformPostStat.post_id.in_(existing_ids), PlatformPostStat.stat_date == today_key())
            .all()
        }

    # R-222/R-269：只对「列表没带指标 + 新帖或发布 ≤48h + 当天还没有统计」的作品补单帖详情
    posts_need_stats: list[PostData] = []
    for pd in posts_data:
        if not pd.platform_post_id or pd.stats:
            continue
        existed = existing_posts.get((account.platform, pd.platform_post_id))
        if existed is not None:
            if existed.id in today_stats:
                continue
            if not _in_incremental_window(existed.publish_time):
                continue
        posts_need_stats.append(pd)
    if posts_need_stats:
        _job_progress(db, job_id, note=f"{label}：并发补全 {len(posts_need_stats)} 条作品指标…", force=True)
        stats_results = _fetch_post_stats_parallel(account, client, posts_need_stats, platform=account.platform)
        for pd, fetched_stats, error in stats_results:
            if fetched_stats and error is None:
                pd.stats = fetched_stats

    synced: list[PlatformPost] = []
    total = len(posts_data)
    queue_tasks: list[BackgroundTask] = []

    for i, pd in enumerate(posts_data, start=1):
        if (i - 1) % batch_size == 0 and not active():
            return {"account_id": account.id, "skipped": "deleted"}
        if not pd.platform_post_id:
            continue
        existed = existing_posts.get((account.platform, pd.platform_post_id))
        try:
            for attempt in range(2):
                try:
                    with db.begin_nested():
                        post = _ensure_post(
                            db, account, pd, client, commit=False, existing=existing_posts if not attempt else None,
                            today_stat=today_stats.get(existed.id) if existed is not None else None,
                            public_list=not creator_mode,
                        )
                    break
                except IntegrityError:
                    if attempt:
                        raise
            stats["posts"] += 1
            if not post.library_hidden_at:
                synced.append(post)
                if queue_rows:
                    qrow = BackgroundTask(kind="card_sync", payload=json.dumps({
                        "post_id": post.id, "job_id": job_id, "account_id": account.id, "creator_id": account.creator_id,
                    }))
                    db.add(qrow)
                    queue_tasks.append(qrow)
            else:
                stats["hidden"] = stats.get("hidden", 0) + 1
        except BudgetExceeded:
            raise
        except Exception:
            log.exception("本轮作品写入失败 account_id=%s", account.id)
            stats["media_items"].append({"title": pd.title, "account_id": account.id, "platform": account.platform,
                                         "data": {"state": "failed", "reason": "作品写入失败", "retryable": False}})
        if i % batch_size == 0:
            db.commit()
        _job_progress(db, job_id, done=1, note=f"{label}：已同步 {i}/{total} 条")

    # 最终批量提交作品/统计/队列行
    db.commit()

    # 带视频的队列逐帖检查封面，其他入口也要独立下载封面。
    synced_ids = {p.id for p in synced}
    if not queue_rows:
        for post in synced:
            stats["media_items"].append({"post_id": post.id, "account_id": account.id, "platform": post.platform,
                                         "data": {"state": "updated"}, "cover": ensure_post_cover(db, post)})
    try:
        stats["cover_backfilled"] = _backfill_account_covers(db, account, exclude=synced_ids)
    except Exception:
        db.rollback()
        stats["cover_backfill_error"] = "历史封面补齐失败"

    # R-222：批量刷新并广播 card_sync 队列行
    if queue_rows and queue_tasks:
        for qrow in queue_tasks:
            db.refresh(qrow)
            qrow.status = "running"
            qrow.progress = 4
            qrow.note = "排队中…"
            db.commit()
            payload_for_event = json.loads(qrow.payload or "{}") or {}
            publish(
                "task.update",
                {"id": qrow.id, "status": "running", "progress": 4, "note": "排队中…", "payload": {"post_id": payload_for_event.get("post_id")}},
            )
            try:
                payload = json.loads(qrow.payload or "{}")
                queued.append((int(payload.get("post_id") or 0), qrow.id))
            except (TypeError, ValueError):
                pass

    if not active():
        return {"account_id": aid, "skipped": "deleted", "queue": queued}
    if with_comments:
        # R-072：每次同步对最近 10 条作品的评论 Top50 都尝试进池（按天去重）；完整评论照常入库
        targets = synced[:10]
        if targets:
            _job_progress(db, job_id, note=f"{label}：拉取评论…")
            # 非队列路径下 _collect_comments 返回的就是「进池条数」（R-140 起走统一限量实现）
            stats["comments"] = _collect_comments(db, account, client, targets, per_post=50)
            stats["pool"] = stats["comments"]
    if account.platform == "bilibili" and active():
        # B站列表不含赞/藏/评，全量时逐条详情太重；这里每轮补全最多 BACKFILL 条
        stats["backfilled"] = _backfill_bili_stats(db, account, client, job_id=job_id)
    if queue_rows:
        stats["queue"] = queued
        _job_progress(db, job_id, note=f"{label}：完成，{len(queued)} 条进入素材队列")
    else:
        _job_progress(db, job_id, note=f"{label}：完成")
    return stats


def _backfill_bili_stats(db: Session, account: CreatorAccount, client: DataSource, limit: int = 150, job_id: int | None = None) -> int:
    """B站：给"最新指标里 likes=0"的作品拉单条详情补全赞/藏/评（每轮限量，重复同步会补完）。

    job_id（R-070）：补全过程逐条累加进度。
    R-222：预加载最新指标消除 N+1；150 条详情请求并发执行，写入由主 Session 批量完成。
    """
    from ..models.platform import PlatformPostStat

    posts = (
        db.query(PlatformPost)
        .filter(PlatformPost.account_id == account.id, PlatformPost.platform == "bilibili")
        .order_by(PlatformPost.id.desc())
        .all()
    )
    # 预加载这些作品的最新指标（一次查询），避免循环内 N+1
    post_ids = [p.id for p in posts]
    latest_stats: dict[int, PlatformPostStat] = {}
    if post_ids:
        # 子查询：每个 post_id 取最新一天
        from sqlalchemy import func

        sub = (
            db.query(
                PlatformPostStat.post_id,
                func.max(PlatformPostStat.stat_date).label("max_date"),
            )
            .filter(PlatformPostStat.post_id.in_(post_ids))
            .group_by(PlatformPostStat.post_id)
            .subquery()
        )
        latest_stats = {
            st.post_id: st
            for st in db.query(PlatformPostStat)
            .join(
                sub,
                (PlatformPostStat.post_id == sub.c.post_id)
                & (PlatformPostStat.stat_date == sub.c.max_date),
            )
            .all()
        }

    missing = []
    for post in posts:
        st = latest_stats.get(post.id)
        if st is not None and _bili_miss_in_cooldown(st.extra):
            continue  # R-269：7 天内补过仍是 0，本轮不再重复请求
        if st is None or st.likes == 0:
            missing.append(post)
        if len(missing) >= limit:
            break

    done = 0
    total = len(missing)
    _job_progress(db, job_id, total=total, note=f"B站：补全 {len(missing)} 条缺失指标…", force=True)
    if not missing:
        return 0

    fetched = _fetch_post_stats_parallel(account, client, missing, platform="bilibili")
    if get_visible_account(db, account.id) is None:
        return 0
    for i, (post, stats, error) in enumerate(fetched, start=1):
        if error is not None or stats is None:
            continue
        try:
            if not int(stats.get("likes") or 0):
                # R-269：补完仍为 0 → 打冷却标记，7 天内不再重复补
                extra = dict(stats.get("extra") or {})
                extra["backfill_miss_at"] = today_key()
                stats["extra"] = extra
            _write_stat(db, post, stats, commit=False, source=str(stats.get("source") or "tikhub"))
            done += 1
            # R-241：每 10 条或阶段末才强制 flush，避免每条补全一次 commit+publish（~150 次/轮）
            _job_progress(
                db,
                job_id,
                done=1,
                note=f"B站：补全中 {i}/{total}",
                force=(i % 10 == 0 or i >= total),
            )
        except Exception:  # noqa: BLE001
            db.rollback()
    # R-241：阶段末兜底 flush（最后一条可能因错误 continue 未命中 force）
    _job_progress(db, job_id, force=True)
    db.commit()
    return done



@detail_scope()
def run_sync(
    db: Session,
    *,
    scope: str = "daily",
    account_id: int | None = None,
    creator_id: int | None = None,
    top_n: int | None = None,
    with_media: bool = False,
    job: SyncJob | None = None,
) -> dict:
    """手动/定时同步入口：
    - scope=daily：默认最新 7 条（R-272 手动入口、R-273 定时同步统一；R-085/R-086 原 10/15 已收敛）；
      调用方可传 top_n 覆盖 + 评论选题采集；
      with_media=True 时同步后对前 N 条做视频下载+自动转写（R-085）
    - scope=initial：指定主博主（或当前）全部账号首次全量
    - scope=weekly：对标账号周同步

    job（R-162）：队列编排时传入预置的 SyncJob 复用（前端在排队阶段就能看到该博主动画）；
    缺省时行为不变（内部 `_log_job` 新建）。
    """
    owner = None
    if account_id:
        acc = get_visible_account(db, account_id)
        if acc is None or not acc.enabled or (creator_id and acc.creator_id != creator_id):
            raise ValueError("账号不存在")
        owner = get_visible_creator(db, acc.creator_id)
        accounts = [acc]
        if job is None:
            job = _log_job(db, "manual" if scope != "weekly" else "weekly", scope, creator_id=owner.id if owner else None, account_id=acc.id)
    else:
        if creator_id:
            owner = get_visible_creator(db, creator_id)
        else:
            owner = get_current_creator(db)
        if owner is None:
            raise ValueError("请先创建并切换到一个主博主")
        accounts = list(
            visible_accounts(db)
            .filter(CreatorAccount.creator_id == owner.id, CreatorAccount.enabled.is_(True))
            .all()
        )
        # 小红书优先（快），再抖音，最后 B站（量大/易受限）
        _order = {"xiaohongshu": 0, "douyin": 1, "bilibili": 2}
        accounts.sort(key=lambda a: _order.get(a.platform, 9))
        if job is None:
            job = _log_job(db, "initial" if scope == "initial" else "daily", scope, creator_id=owner.id)

    try:
        per_owner = int(
            top_n if top_n is not None else (0 if scope == "initial" else (3 if scope == "weekly" else SYNC_TOP_N))
        )
        assert owner is not None
        # R-093：daily 带媒体时改“逐素材队列”（发现即入队+素材库动画），评论也由队列逐条采集
        queue_mode = bool(with_media and scope == "daily")
        with_comments = not queue_mode

        def _limit_for(acc) -> int:
            if scope == "weekly":
                return 3
            return per_owner

        owner_id = owner.id

        def _sync_one_acc(acc_id: int) -> dict:
            from sqlalchemy.orm import sessionmaker

            s = sessionmaker(bind=db.get_bind(), autoflush=False)()
            try:
                acc = get_visible_account(s, acc_id)
                if acc is None or acc.creator_id != owner_id:
                    return {"account_id": acc_id, "error": "账号不存在"}
                plat = acc.platform
                acc.sync_status = "running"
                s.commit()
                with operation_stage("account", acc_id):
                    st = sync_account(s, acc, scope=scope, top_n=_limit_for(acc), with_comments=with_comments,
                                      job_id=job.id, queue_rows=queue_mode)
                acc = get_visible_account(s, acc_id)
                if acc is not None and not st.get("skipped"):
                    acc.sync_status = "done"
                    acc.last_sync_at = _app_now()
                    s.commit()
                return {"account_id": acc_id, "platform": plat, **st}
            except BudgetExceeded:
                # R-135：预算耗尽必须向上抛，否则被当作「单平台失败」吞掉 → 任务仍报「同步完成」
                s.rollback()
                acc = get_visible_account(s, acc_id)
                if acc is not None:
                    acc.sync_status = "failed"
                    acc.sync_message = "今日 TikHub 请求预算已用完"
                    s.commit()
                raise
            except Exception as exc:  # noqa: BLE001 单平台失败不影响其它平台
                s.rollback()
                acc = get_visible_account(s, acc_id)
                if acc is not None:
                    acc.sync_status = "failed"
                    acc.sync_message = "平台账号同步失败，请核对授权或稍后重试"
                    s.commit()
                log.warning("同步账号失败 account_id=%s error=%s", acc_id, type(exc).__name__)
                return {"account_id": acc_id, "platform": acc.platform if acc else "", "error": "平台账号同步失败"}
            finally:
                s.close()

        # 多线程并发：账号同时同步（每个用独立会话），并发数可配（R-222）
        account_workers = max(1, min(int(get_settings().sync_account_concurrency or 3), len(accounts)))
        results = []
        with ThreadPoolExecutor(max_workers=account_workers, thread_name_prefix="echo-account") as ex:
            futures = {ex.submit(copy_context().run, _sync_one_acc, acc.id): acc for acc in accounts}
            for fut in as_completed(futures):
                results.append(fut.result())
        total_posts = sum(int(r.get("posts") or 0) for r in results)
        total_comments = sum(int(r.get("comments") or 0) for r in results)
        total_pool = sum(int(r.get("pool") or 0) for r in results)  # R-140：进灵感池条数
        # R-093：账号分页阶段注册的逐素材队列（post_id, task_id）
        queue_items: list[tuple[int, int]] = []
        if queue_mode:
            for r in results:
                for item in r.get("queue") or []:
                    if len(item) >= 2:
                        queue_items.append((int(item[0]), int(item[1])))
        # 跨平台同作品自动合并（同创作者 + 规范化标题相同）
        from .works_service import auto_merge_creator

        try:
            auto_merge_creator(db, owner.id)
        except Exception:  # noqa: BLE001 合并失败不影响同步主体
            db.rollback()
        # R-092：数据同步收尾给整体说明，避免显示“xx平台：完成”却被当作整体 99%
        try:
            _job_progress(db, job.id, note="数据同步完成，正在下载/转写视频…" if (with_media and scope == "daily") else "同步完成，正在汇总…")
        except Exception:  # noqa: BLE001
            db.rollback()
        # R-093：逐素材队列依次处理（每条：评论采集 → 缺视频下载/转写），素材库卡片全程显示状态
        media = {"downloaded": 0, "transcribed": 0, "skipped": 0, "errors": 0, "comments": 0, "pool": 0}
        if queue_mode:
            job.stats = json.dumps({"accounts": results, "outcome": "running"}, ensure_ascii=False)
            db.commit()
            from .media_ensure import run_card_sync_queue  # 延迟导入避免循环

            media = run_card_sync_queue(db, queue_items, with_media=True)
            total_comments += int(media.get("comments") or 0)
            total_pool += int(media.get("pool") or 0)
        msg = f"同步 {len(results)} 个账号，更新作品 {total_posts}，采集评论 {total_comments}"
        if total_pool:
            msg += f"，灵感池新增 {total_pool}"
        if scope == "initial":
            msg += "，全量同步只更新数据和封面，不下载视频"
        fails = [f"{r.get('platform')}({str(r.get('error'))[:60]})" for r in results if r.get("error")]
        if fails:
            msg += "；失败账号：" + "、".join(fails) + "（可单独重试该账号）"
        payload = {
            "accounts": results,
            "posts": total_posts,
            "comments": total_comments,
            "pool_ideas": total_pool,
            "failed": len(fails),
        }
        if with_media and scope == "daily":
            payload["media"] = {k: v for k, v in media.items() if k != "items"}
        report = summarize(job_items(db, owner_id, payload))
        if fails and report["outcome"] not in ("running", "pending_check"):
            report["outcome"] = "failed" if len(fails) == len(results) else "partial"
        if any(a.get("incomplete") or a.get("cover_backfill_error") for a in results):
            msg += "，部分分页或历史补图未完成"
            if report["outcome"] in ("complete", "empty"):
                report["outcome"] = "partial"
        detail = summary_message(report["summary"])
        if detail:
            msg += "，" + detail
        payload.update(report)
        _finish_job(db, job, msg, payload, failed=report["outcome"] == "failed")
        return {
            **report, "job_id": job.id,
            "message": msg,
            "accounts": results,
            "posts": total_posts,
            "comments": total_comments,
            "pool_ideas": total_pool,
        }
    except BudgetExceeded as exc:
        _finish_job(db, job, str(exc), failed=True)
        raise
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        _finish_job(db, job, str(exc), failed=True)
        raise


def _fetch_post_stats_isolated(s: Session, primitive: dict) -> dict:
    """R-240 M3：独立会话内抓取单帖指标并写当天统计（失败抛错，由主线程决定语义）。"""
    post = s.get(PlatformPost, int(primitive["post_id"]))
    if post is None:
        raise ValueError("云端作品不存在")
    account = get_visible_account(s, int(primitive["account_id"])) if primitive.get("account_id") else None
    if account is None or account.id != post.account_id:
        raise ValueError("平台账号不存在")
    client = make_source(str(primitive["platform"]))
    if primitive.get("use_creator") and account is not None:
        from .douyin_creator_sync import creator_stats_for_post
        from .platform.tikhub import make_client

        creator_client = make_client()
        if creator_client.mode == "real":
            return creator_stats_for_post(s, account, post, client=creator_client)
    stats = client.fetch_post_stats(
        str(primitive["platform"]), str(primitive["platform_post_id"]), account
    )
    charge_legacy(s, client)
    if get_visible_account(s, account.id) is None:
        raise ValueError("平台账号不存在")
    _write_stat(s, post, stats, source=str(stats.get("source") or "tikhub"))
    return stats


def _fetch_post_comments_isolated(s: Session, primitive: dict) -> dict:
    """R-240 M3：独立会话内抓取单帖评论 Top50（失败由调用方按现语义忽略）。"""
    post = s.get(PlatformPost, int(primitive["post_id"]))
    if post is None:
        raise ValueError("云端作品不存在")
    account = get_visible_account(s, int(primitive["account_id"])) if primitive.get("account_id") else None
    return sync_post_comments(
        s,
        post,
        limit=50,
        client=make_source(str(primitive["platform"])),
        account=account,
        charge=True,
    )


POST_SYNC_COMMENT_TTL_HOURS = 6
POST_SYNC_METRIC_TTL_HOURS = 6
# R-269：增量口径——新帖/48h 内才主动补指标；评论按作品年龄分档；B站「补不到」冷却 7 天。
INCREMENTAL_METRIC_WINDOW_HOURS = 48
COMMENT_TTL_RECENT_HOURS = 6.0
COMMENT_TTL_WEEK_HOURS = 24.0
BILI_BACKFILL_RETRY_DAYS = 7


def _comment_ttl_hours(publish_time: datetime | None) -> float:
    """R-269：评论区按作品年龄分档（≤24h 每 6h、≤7 天每 24h、更久不主动拉）。"""
    if publish_time is None:
        return COMMENT_TTL_WEEK_HOURS
    age_hours = (_app_now() - publish_time).total_seconds() / 3600
    if age_hours <= 24:
        return COMMENT_TTL_RECENT_HOURS
    if age_hours <= 24 * 7:
        return COMMENT_TTL_WEEK_HOURS
    return float("inf")


def _in_incremental_window(publish_time: datetime | None) -> bool:
    """R-269：新作品 / 发布 ≤48h 的作品需要主动补指标，其余老帖当天已有时直接跳过。"""
    if publish_time is None:
        return True
    return (_app_now() - publish_time).total_seconds() <= INCREMENTAL_METRIC_WINDOW_HOURS * 3600


def _bili_miss_in_cooldown(extra_json: str | None, *, today: str | None = None) -> bool:
    """R-269：B站「补完仍为 0」的标记 7 天内生效，避免每轮重复补同一批。"""
    if not extra_json:
        return False
    try:
        data = json.loads(extra_json)
    except (TypeError, ValueError):
        return False
    at = str(data.get("backfill_miss_at") or "")
    if len(at) != 10:
        return False
    try:
        missed = date.fromisoformat(at)
        current = date.fromisoformat(today or today_key())
    except ValueError:
        return False
    return (current - missed).days < BILI_BACKFILL_RETRY_DAYS


def _metric_updated_recently(db: Session, post_id: int, hours: float = POST_SYNC_METRIC_TTL_HOURS) -> bool:
    """该帖指标是否在 N 小时内更新过（用于 force=False 时跳过重复请求）。"""
    from datetime import timedelta

    from ..core.timeutil import now as _now

    latest = db.query(func.max(DouyinPostMetric.captured_at)).filter(DouyinPostMetric.post_id == post_id).scalar()
    if latest is None:
        latest = db.query(func.max(PlatformPostStat.updated_at)).filter(PlatformPostStat.post_id == post_id).scalar()
    if latest is None:
        return False
    return (_now() - latest) < timedelta(hours=hours)


def _comments_synced_recently(db: Session, post_id: int, hours: float = POST_SYNC_COMMENT_TTL_HOURS) -> bool:
    """该帖评论最近已同步过（默认 6 小时内）→ 复用之，不再打第三方接口。

    R-269：支持 `hours=inf`（超过 7 天的老帖不主动拉），用秒比较避免 timedelta 溢出。
    """
    from ..core.timeutil import now as _now

    latest = db.query(func.max(PlatformPostComment.created_at)).filter(PlatformPostComment.post_id == post_id).scalar()
    if latest is None:
        return False
    return (_now() - latest).total_seconds() < hours * 3600


def _sync_one_post(db: Session, post: PlatformPost, *, reuse_fresh_comments: bool = False) -> dict:
    """同步单条平台帖：最新指标 + 评论（点赞 Top50）入库。失败抛错。

    R-240 M3：指标与评论是两个**互不依赖**的请求 → 各自独立 Session 并发执行；
    指标失败向上抛（现语义）；评论失败不影响主同步（现语义）。
    """
    account = get_visible_account(db, post.account_id)
    if account is None:
        raise ValueError("平台账号不存在")
    policy = resolve_data_policy(db, account)
    if policy.is_blocked:
        raise ValueError(policy.reason)
    # 主线程把 ORM 属性抽成 primitive，避免跨线程访问主 Session 的 ORM 对象
    primitive = {
        "post_id": int(post.id),
        "account_id": int(post.account_id) if post.account_id else 0,
        "platform": str(post.platform),
        "platform_post_id": str(post.platform_post_id),
        "use_creator": bool(policy.is_creator and post.platform == "douyin"),
    }
    from .sync_pool import gather, session_factory

    new_session = session_factory(db)

    def _run(item: tuple[int, str]) -> tuple[int, dict]:
        key, kind = item
        s = new_session()
        try:
            if kind == "stats":
                return key, _fetch_post_stats_isolated(s, primitive)
            return key, _fetch_post_comments_isolated(s, primitive)
        finally:
            s.close()

    stats: dict = {}
    comments: dict = {"added": 0, "updated": 0, "pool_added": 0}
    if reuse_fresh_comments and _comments_synced_recently(db, post.id):
        # 评论已新鲜：只更新指标，不再请求评论接口
        results = list(gather(_run, [(0, "stats")], workers=1))
        comments_skipped = True
    else:
        results = list(gather(_run, [(0, "stats"), (1, "comments")], workers=2))
        comments_skipped = False
    stats_error: Exception | None = None
    comments_error = False
    # 复用 sync_pool.gather（并发+异常收集；每个任务自建 Session）
    # gather 返回 [((key, kind), result)]，_run 的 result 自身是 (key, payload) 元组，需先拆 item 再拆 result。
    for item, res in results:
        key = int(item[0])
        if isinstance(res, Exception):
            if key == 0:  # 指标失败向上抛（与串行版一致）；评论失败不影响主同步
                stats_error = res
            else:
                comments_error = True
            continue
        if not (isinstance(res, tuple) and len(res) == 2):
            if key == 0:
                stats_error = ValueError(f"指标同步返回异常：{res!r}")
            continue
        _key, payload = res
        if int(_key) == 0:
            stats = payload
        else:
            comments = payload
    if stats_error is not None:
        raise stats_error
    return {
        "platform": post.platform,
        "post_id": post.id,
        "stats": stats,
        "comments_added": int(comments.get("added") or 0),
        "comments_updated": int(comments.get("updated") or 0),
        "pool_added": int(comments.get("pool_added") or 0),  # R-140：本次进灵感池条数
        "comments_skipped": comments_skipped,
        "comments_phase": (stage("failed", "comments_failed", "评论同步失败") if comments_error
                           else stage("reused" if comments_skipped else "updated")),
    }


def sync_post_data(
    db: Session,
    post_id: int,
    *,
    force: bool = True,
    reuse_fresh_comments: bool = False,
    with_media: bool = False,
) -> dict:
    """统一的作品数据更新入口：素材库同步 / 博主管理单帖同步 / 数据看板作品更新都走这里。

    - 指标：创作者账号 → `creator_stats_for_post`（1 次 overview）；否则公开接口
    - 评论 Top50：同一帖 6 小时内已同步过则复用（省 1 次请求）
    - force=False 且指标 6 小时内更新过 → 返回 skipped，不再请求
    - with_media=True：额外提交缺视频/缺转写的媒体补齐任务（素材库按钮原逻辑）

    v33：统一后不再各写一套「更新作品数据」逻辑；接口层的同步/异步只是包装方式不同。
    """
    post = db.get(PlatformPost, post_id)
    if post is None:
        raise ValueError("云端作品不存在")
    account = get_visible_account(db, post.account_id)
    if account is None:
        raise ValueError("平台账号不存在")
    policy = resolve_data_policy(db, account)
    if policy.is_blocked:
        raise CredentialError(policy.reason)
    if not force and _metric_updated_recently(db, post.id):
        return {
            "ok": True,
            "skipped": True,
            "reason": f"数据已是最新（{POST_SYNC_METRIC_TTL_HOURS} 小时内）",
            "post_id": post.id,
            "message": "数据已是最新",
        }
    result = _sync_one_post(db, post, reuse_fresh_comments=reuse_fresh_comments or not force)
    payload: dict = {
        "ok": True,
        "skipped": False,
        "post_id": post.id,
        "message": "单条同步完成（评论 6 小时内已同步，已复用）" if result["comments_skipped"] else "单条同步完成",
        "platforms": [post.platform],
        "stats": result["stats"],
        "comments_added": int(result["comments_added"]),
        "comments_updated": int(result["comments_updated"]),
        "comments_skipped": bool(result["comments_skipped"]),
        "media_items": [card_item(post, comments=result.get("comments_phase"))],
    }
    if with_media:
        from .media_ensure import submit_media_task

        # 有本地素材 → 用 video_id 提交（素材库本地卡可认领动画）；否则用 post_id（云端卡认领）
        if post.local_video_id:
            payload["media"] = submit_media_task(db, video_id=post.local_video_id)
        else:
            payload["media"] = submit_media_task(db, post_id=post.id)
    return payload


def sync_items_batch(db: Session, items: list[dict]) -> dict:
    """素材库「批量数据同步」：一次请求同步多张卡片（R-244 v33）。

    items: [{key, kind: 'local'|'cloud', type?: 'work'|'post', id}]
    - 指标：同账号的抖音创作者作品合并成一次 `fetch_item_overview_data`（ids 批量，最多 20 条/次）；
      非创作者/其它平台逐帖走公开接口（与原来一致）
    - 评论：同帖 6 小时内已同步 → 复用，不再请求
    - 媒体：每张卡片仍按原逻辑提交缺视频/缺转写的补齐任务
    """
    from ..models.work import Work
    from .media_ensure import has_real_file, submit_media_task
    from .video_query import get_visible_video

    from .operations import OperationPending, run_step
    from .outbound import step_key

    results: list[dict] = [{} for _ in items]
    media_by_posts: dict[tuple[int, ...], dict] = {}
    resolved: list[dict] = []
    for position, item in enumerate(items):
        key = str(item.get("key") or "")
        kind = str(item.get("kind") or "")
        try:
            ident = int(item.get("id") or 0)
            target: dict[str, Any]
            posts: list[PlatformPost] = []
            if kind == "local":
                video = get_visible_video(db, ident)
                if video is None:
                    raise ValueError("素材不存在")
                posts = _bound_platform_posts(db, video)
                if not posts and not has_real_file(video):
                    raise ValueError("缺少本地视频和可同步的关联作品")
                target = {"video_id": video.id}
            elif kind == "cloud" and str(item.get("type") or "") == "work":
                work = db.get(Work, ident)
                if work is None:
                    raise ValueError("云端作品不存在")
                posts = library_posts(db, work.creator_id).filter(PlatformPost.work_id == work.id).all()
                if not posts:
                    raise ValueError("没有可同步的关联作品")
                target = {"work_id": work.id}
            else:
                post = library_posts(db).filter(PlatformPost.id == ident).first()
                if post is None:
                    raise ValueError("云端作品不存在")
                posts = [post]
                target = {"post_id": post.id}
            post_ids = tuple(sorted({int(p.id) for p in posts})) or (-ident,)
            if post_ids not in media_by_posts:
                media_by_posts[post_ids] = run_step(
                    step_key("batch_media", post_ids), lambda: submit_media_task(db, **target),
                )
        except OperationPending:
            raise
        except Exception as exc:  # noqa: BLE001 单卡片失败不中断
            results[position] = {"key": key, "ok": False, "message": str(exc)[:200], "media": None}
            continue
        resolved.append({"position": position, "posts": posts, "media": media_by_posts[post_ids]})

    # ---------- 指标：同账号抖音创作者作品合并批量取 ----------
    posts_by_account: dict[int, list[PlatformPost]] = {}
    for entry in resolved:
        for post in entry["posts"]:
            posts_by_account.setdefault(int(post.account_id or 0), []).append(post)
    metrics_done: set[int] = set()
    from .douyin_creator_sync import _apply_item_metrics, _creator_item_id
    from .platform.tikhub import make_client

    for account_id, posts in posts_by_account.items():
        account = get_visible_account(db, account_id) if account_id else None
        if account is None:
            continue
        policy = resolve_data_policy(db, account)
        if policy.is_blocked:
            continue
        unique = {int(post.id): post for post in posts}
        chunk: list[PlatformPost] = list(unique.values())
        if policy.is_creator and account.platform == "douyin":
            client = make_client()
            if client.mode == "real":
                from .douyin_creator_sync import _charge_requests, _cookie

                before = client.requests_used
                try:
                    cookie = _cookie(db, account.id, client)
                    for start in range(0, len(chunk), 20):
                        part = chunk[start:start + 20]
                        ids = ",".join(str(post.platform_post_id) for post in part)
                        overview = client.fetch_douyin_creator_overview(cookie=cookie, item_id=ids)
                        raw_data = overview.get("data") if isinstance(overview, dict) else None
                        raw_items = raw_data.get("items") if isinstance(raw_data, dict) else None
                        index = {
                            _creator_item_id(item): item
                            for item in (raw_items if isinstance(raw_items, list) else [])
                            if isinstance(item, dict) and _creator_item_id(item)
                        }
                        for post in part:
                            found_item = index.get(str(post.platform_post_id))
                            if found_item is None:
                                continue
                            try:
                                _apply_item_metrics(db, post, found_item)
                                metrics_done.add(int(post.id))
                            except Exception:  # noqa: BLE001
                                continue
                        db.commit()
                finally:
                    _charge_requests(db, client, before)
        # 兜底：批量没覆盖到的（mock / 非创作者 / 接口缺失）逐帖更新
        for post in chunk:
            if int(post.id) in metrics_done:
                continue
            try:
                _fetch_post_stats_isolated(db, {
                    "post_id": int(post.id),
                    "account_id": int(post.account_id or 0),
                    "platform": str(post.platform),
                    "platform_post_id": str(post.platform_post_id),
                    "use_creator": bool(policy.is_creator and account.platform == "douyin"),
                })
                metrics_done.add(int(post.id))
            except Exception:  # noqa: BLE001
                continue

    # ---------- 评论（6h 内复用）----------
    comment_states: dict[int, dict] = {}
    for post in {int(p.id): p for entry in resolved for p in entry["posts"]}.values():
        if int(post.id) not in metrics_done:
            continue
        if _comments_synced_recently(db, post.id):
            comment_states[post.id] = stage("reused")
            continue
        try:
            account = get_visible_account(db, post.account_id) if post.account_id else None
            with operation_stage("account", post.account_id):
                sync_post_comments(db, post, limit=50, client=make_source(post.platform), account=account, charge=True)
            comment_states[post.id] = stage("updated")
        except Exception:
            db.rollback()
            comment_states[post.id] = stage("failed", "comments_failed", "评论同步失败")

    for entry in resolved:
        ok = all(int(post.id) in metrics_done for post in entry["posts"])
        position = entry["position"]
        results[position] = {
            "key": str(items[position].get("key") or ""),
            "ok": ok,
            "message": ("已跳过未绑定的平台数据" if not entry["posts"] else
                        "同步完成" if ok else "部分作品指标同步失败"),
            "media": entry["media"],
            "posts": [int(post.id) for post in entry["posts"]],
            "media_items": [card_item(p, ok=p.id in metrics_done, comments=comment_states.get(p.id))
                            for p in entry["posts"]],
        }
    for position, result in enumerate(results):
        run_step(f"batch_result:{position}", lambda: {"item_index": position, **result})
    return {"items": results}


def sync_single_post(db: Session, post_id: int) -> dict:
    """单条作品即时同步（云端作品"同步数据"按钮，R-067：指标 + 评论点赞 Top50）。"""
    post = db.get(PlatformPost, post_id)
    if post is None:
        raise ValueError("云端作品不存在")
    account = get_visible_account(db, post.account_id)
    if account is None:
        raise ValueError("平台账号不存在")
    job = _log_job(db, "single", "post", creator_id=account.creator_id, account_id=post.account_id, post_id=post.id)
    try:
        result = sync_post_data(db, post_id)
        stats = result["stats"]
        added = int(result["comments_added"])
        _finish_job(
            db, job,
            f"单条同步完成（评论新增 {added} 条）",
            {"post_id": post.id, "stats": stats, "comments_added": added, "comments_updated": result["comments_updated"]},
        )
        return {**result, "job_id": job.id, "message": result["message"]}
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        _finish_job(db, job, str(exc), failed=True)
        raise


def sync_work_posts(db: Session, work_id: int) -> dict:
    """云端合并作品卡「同步数据」（R-067）：work 下全部平台帖同步指标+评论。

    修复：之前卡片只同步 cloudPosts[0]（第一个平台）；现合并作品全部平台帖逐个同步，
    单平台失败不中断其它平台。
    R-240 M3：多平台帖改为并发（每任务独立 Session），结果按原顺序回填 → 响应/汇总不变。
    """
    from ..models.work import Work
    from .sync_pool import gather, session_factory

    work = db.get(Work, work_id)
    if work is None:
        raise ValueError("云端合并作品不存在")
    posts = library_posts(db, work.creator_id).filter(PlatformPost.work_id == work_id).all()
    if not posts:
        raise ValueError("该合并作品下没有平台帖子")
    job = _log_job(db, "single", "work", creator_id=work.creator_id)
    post_items = [(index, int(post.id), str(post.platform)) for index, post in enumerate(posts)]
    new_session = session_factory(db)

    def _sync_isolated(item: tuple[int, int, str]) -> tuple[int, dict]:
        index, post_id, _platform = item
        s = new_session()
        try:
            post = s.get(PlatformPost, post_id)
            if post is None:
                raise ValueError("云端作品不存在")
            return index, _sync_one_post(s, post)
        finally:
            s.close()

    fetched = gather(_sync_isolated, post_items, workers=min(3, len(post_items)))
    results_by_index: dict[int, dict] = {}
    for item, res in fetched:
        index, post_id, platform = item
        if isinstance(res, Exception):
            # 单平台失败不影响其它平台（现语义）
            results_by_index[int(index)] = {
                "platform": platform,
                "post_id": post_id,
                "error": "平台数据同步失败",
            }
        else:
            results_by_index[int(index)] = res[1]
    results = [results_by_index[index] for index, _pid, _pl in post_items if index in results_by_index]
    totals = {"plays": 0, "likes": 0, "favorites": 0, "comments": 0, "shares": 0}
    for r in results:
        st = r.get("stats") or {}
        for field in totals:
            totals[field] += int(st.get(field) or 0)
    synced = [r["platform"] for r in results if r.get("platform") and "error" not in r]
    added = sum(int(r.get("comments_added") or 0) for r in results)
    updated = sum(int(r.get("comments_updated") or 0) for r in results)
    fails = [f"{r.get('platform')}({str(r.get('error'))[:80]})" for r in results if r.get("error")]
    msg = f"同步完成（{len(synced)} 个平台，评论新增 {added} 条）"
    if fails:
        msg += "；失败：" + "、".join(fails)
    stats_payload = {
        "platforms": synced,
        "posts": results,
        "stats": totals,
        "comments_added": added,
        "comments_updated": updated,
    }
    if not synced:
        msg = "平台指标未更新，继续检查本地媒体"
    _finish_job(db, job, msg, stats_payload, failed=not synced)
    return {
        "ok": not fails,
        "job_id": job.id,
        "message": msg,
        "media_items": [card_item(p, ok="error" not in r, comments=r.get("comments_phase"))
                        for p, r in zip(posts, results)],
        "platforms": synced,
        "stats": totals,
        "comments_added": added,
        "comments_updated": updated,
    }



def _latest_stats_map(db: Session, post_ids: list[int]) -> dict[int, PlatformPostStat]:
    """每个作品取最新一天的统计行（避免逐条 N+1）。"""
    if not post_ids:
        return {}
    from sqlalchemy import func

    sub = (
        db.query(PlatformPostStat.post_id, func.max(PlatformPostStat.stat_date).label("max_date"))
        .filter(PlatformPostStat.post_id.in_(post_ids))
        .group_by(PlatformPostStat.post_id)
        .subquery()
    )
    return {
        row.post_id: row
        for row in db.query(PlatformPostStat)
        .join(sub, (PlatformPostStat.post_id == sub.c.post_id) & (PlatformPostStat.stat_date == sub.c.max_date))
        .all()
    }


def _sync_local_post_isolated(s: Session, job: dict) -> dict:
    """R-240 M3：本地素材某平台绑定帖的独立会话同步（指标 + 评论）。

    返回 {"ok", "used_source", "blocked", "nickname", "error", "added", "updated"}；
    预算异常向上抛（由主线程统一处理），其它异常写入 error 字段、不中断其它平台。
    """
    post = s.get(PlatformPost, int(job["post_id"]))
    if post is None:
        return {
            "ok": False,
            "used_source": "public",
            "blocked": False,
            "nickname": "",
            "error": "平台作品不存在",
            "added": 0,
            "updated": 0,
        }
    account = get_visible_account(s, int(job["account_id"])) if job.get("account_id") else None
    if account is None or account.id != post.account_id:
        raise ValueError("平台账号不存在")
    used_source = "public"
    try:
        if job.get("use_creator") and account is not None:
            from .douyin_creator_sync import creator_stats_for_post
            from .platform.tikhub import make_client

            creator_client = make_client()
            if creator_client.mode == "real":
                creator_stats_for_post(s, account, post, client=creator_client)
                used_source = "creator"
        if used_source == "public":
            client = make_source(post.platform)
            stats = client.fetch_post_stats(post.platform, post.platform_post_id, account)
            charge_legacy(s, client)
            if get_visible_account(s, account.id) is None:
                raise ValueError("平台账号不存在")
            _write_stat(s, post, stats, source=str(stats.get("source") or "tikhub"))
    except BudgetExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 单帖失败不中断，但不回退公开
        return {
            "ok": False,
            "used_source": used_source,
            "blocked": False,
            "nickname": account.nickname if account is not None else "",
            "error": str(exc)[:160],
            "added": 0,
            "updated": 0,
        }
    blocked = False
    if account is not None:
        try:
            blocked = resolve_data_policy(s, account).is_blocked
        except Exception:  # noqa: BLE001
            blocked = False
    added = 0
    updated = 0
    comments_phase = stage("not_requested")
    if not blocked:
        try:
            client = make_source(post.platform)
            cres = sync_post_comments(s, post, limit=50, client=client, account=account, charge=True)
            added = int(cres["added"])
            updated = int(cres["updated"])
            comments_phase = stage("updated")
        except BudgetExceeded:
            raise
        except Exception:  # noqa: BLE001 评论失败不影响该平台指标
            s.rollback()
            comments_phase = stage("failed", "comments_failed", "评论同步失败")
    return {
        "ok": True,
        "comments_phase": comments_phase,
        "used_source": used_source,
        "blocked": blocked,
        "nickname": account.nickname if account is not None else str(post.platform),
        "added": added,
        "updated": updated,
    }


def sync_local_video_metrics(db: Session, video) -> dict:
    """本地素材的"同步数据"（R-067 + R-239）：按账号策略取数 + 评论 Top50 + 当天指标快照聚合。

    - 抖音账号启用创作者数据：指标走创作者中心（1 次 overview），评论/媒体仍公开；
    - 无 Cookie/开关关闭：公开接口（现状不变）；
    - 账号 Cookie 失效：不发起任何请求、不回退公开，提示去博主管理更新。
    - R-240 M3：各平台绑定帖并发（每任务独立 Session、只做网络+写库），Cookie 策略预判
      与结果汇总仍在主线程；响应结构 / message 语义不变。
    """
    from .sync_pool import gather, session_factory

    posts = _bound_platform_posts(db, video)
    if not posts:
        raise ValueError("该素材未绑定平台作品（请先在编辑页填写平台链接并保存）")
    errors: list[str] = []
    warnings: list[str] = []
    synced: list[str] = []
    sources: set[str] = set()
    blocked_accounts: list[str] = []
    added = 0
    updated = 0
    # 主线程做只读策略预判（Cookie 失效账号不发起任何请求）；并发任务只做网络 + 写库
    jobs: list[dict] = []
    for post in posts:
        account = get_visible_account(db, post.account_id)
        if account is None:
            continue
        policy = resolve_data_policy(db, account)
        if policy.is_blocked:
            nickname = account.nickname if account is not None else post.platform
            blocked_accounts.append(nickname)
            warnings.append(f"{post.platform}: 账号「{nickname}」创作者 Cookie 已失效，已停止数据收集")
            continue
        jobs.append(
            {
                "post_id": int(post.id),
                "account_id": int(post.account_id) if post.account_id else 0,
                "platform": str(post.platform),
                "use_creator": bool(
                    policy is not None
                    and policy.is_creator
                    and account is not None
                    and post.platform == "douyin"
                ),
            }
        )
    new_session = session_factory(db)

    def _run(job: dict) -> dict:
        s = new_session()
        try:
            return _sync_local_post_isolated(s, job)
        finally:
            s.close()

    fetched = gather(_run, jobs, workers=min(3, len(jobs))) if jobs else []
    results_by_post: dict[int, dict | Exception] = {}
    for job, res in fetched:
        results_by_post[int(job["post_id"])] = res
    media_items: list[dict] = []
    for post in posts:
        result = results_by_post.get(post.id)
        phase = result if isinstance(result, dict) else {}
        media_items.append(card_item(post, ok=bool(phase.get("ok")), comments=phase.get("comments_phase")))
    # 主线程按原 posts 顺序聚合（platforms/errors/warnings 顺序与串行版一致）
    for job in jobs:
        platform = str(job["platform"])
        res = results_by_post.get(int(job["post_id"]))
        if res is None:
            continue
        if isinstance(res, BudgetExceeded):
            raise res
        if isinstance(res, Exception):
            message = str(res)[:160]
            errors.append(f"{platform}: {message}")
            if "Cookie" in message or "创作者" in message or "失效" in message:
                warnings.append(f"{platform}: {message}")
            continue
        if not res.get("ok"):
            message = str(res.get("error") or "")[:160]
            errors.append(f"{platform}: {message}")
            if "Cookie" in message or "创作者" in message or "失效" in message:
                warnings.append(f"{platform}: {message}")
            continue
        used_source = str(res.get("used_source") or "public")
        sources.add(used_source)
        synced.append(platform)
        if res.get("blocked"):
            nickname = str(res.get("nickname") or platform)
            blocked_accounts.append(nickname)
            warnings.append(f"{platform}: 账号「{nickname}」创作者 Cookie 已失效，已停止数据收集")
            continue
        added += int(res.get("added") or 0)
        updated += int(res.get("updated") or 0)
    if not synced:
        reason = "；".join(dict.fromkeys(warnings + errors)) or "没有可同步的平台数据"
        if blocked_accounts:
            raise CredentialError(reason)
        return {"ok": False, "message": "作品数据未更新，继续检查本地媒体",
                "platforms": [], "media_items": media_items}
    # 从 DB 最新统计聚合（含本次未同步平台的旧值），避免内存 totals 漏算
    latest = _latest_stats_map(db, [post.id for post in posts])
    totals = {"plays": 0, "likes": 0, "favorites": 0, "comments": 0, "shares": 0}
    for stat in latest.values():
        for field in totals:
            totals[field] += int(getattr(stat, field) or 0)
    from ..models.metrics import MetricsSnapshot

    row = (
        db.query(MetricsSnapshot)
        .filter(MetricsSnapshot.video_id == video.id, MetricsSnapshot.snapshot_date == today_key())
        .first()
    )
    if row is None:
        db.add(
            MetricsSnapshot(
                video_id=video.id,
                snapshot_date=today_key(),
                plays=totals["plays"],
                likes=totals["likes"],
                favorites=totals["favorites"],
                comments=totals["comments"],
                source="tikhub",
            )
        )
    else:
        row.plays = totals["plays"]
        row.likes = totals["likes"]
        row.favorites = totals["favorites"]
        row.comments = totals["comments"]
        row.source = "tikhub"
    db.commit()
    data_source = next(iter(sources)) if len(sources) == 1 else "mixed"
    msg = f"同步完成（{len(synced)} 个平台，评论新增 {added} 条）"
    if data_source == "creator":
        msg += "，指标来自抖音创作者中心"
    elif data_source == "mixed":
        msg += "，部分指标来自抖音创作者中心"
    if warnings:
        msg += "；" + "；".join(dict.fromkeys(warnings))[:300]
    if errors:
        msg += "；部分失败：" + "；".join(errors)[:300]
    return {
        "message": msg,
        "platforms": synced,
        "stats": totals,
        "errors": errors,
        "warnings": list(dict.fromkeys(warnings)),
        "data_source": data_source,
        "blocked_accounts": list(dict.fromkeys(blocked_accounts)),
        "media_items": media_items,
        "comments_added": added,
        "comments_updated": updated,
    }


def _running_sync_creator_ids(db: Session) -> set[int]:
    """R-160：正在排队/执行的 platform_sync 任务涉及的 creator_id 集合（用于跳过硬在跑的对标）。"""
    out: set[int] = set()
    for row in (
        db.query(BackgroundTask)
        .filter(BackgroundTask.kind == "platform_sync", BackgroundTask.status.in_(["pending", "running"]))
        .all()
    ):
        try:
            pl = json.loads(row.payload or "{}")
        except (TypeError, ValueError):
            continue
        cid = pl.get("creator_id")
        if cid is not None:
            try:
                out.add(int(cid))
            except (TypeError, ValueError):
                continue
    return out


def _enabled_account_count(db: Session, creator_id: int) -> int:
    from sqlalchemy import func

    return int(
        visible_accounts(db).with_entities(func.count(CreatorAccount.id))
        .filter(CreatorAccount.creator_id == creator_id, CreatorAccount.enabled.is_(True))
        .scalar()
        or 0
    )


SYNC_TOP_N = 7  # R-272/R-273：手动与定时 daily 同步统一只取最新 7 条（weekly 仍 3、initial 仍全量）


def start_restore_sync(
    db: Session, *, creator_id: int, account_id: int | None = None, retry_task_id: int | None = None
) -> int | None:
    """只记录本次恢复的账号主键，任务执行时不再依赖当前主博主。"""
    from ..tasks import start_task
    from .restore_sync import restore_worker

    creator = get_visible_creator(db, creator_id)
    if creator is None:
        raise ValueError("博主不存在")
    accounts = visible_accounts(db).filter(CreatorAccount.creator_id == creator_id)
    if account_id is not None:
        accounts = accounts.filter(CreatorAccount.id == account_id)
        if not accounts.first():
            raise ValueError("账号不存在")
    if retry_task_id is not None:
        task = db.get(BackgroundTask, retry_task_id)
        if task is None or task.kind != "platform_sync":
            raise ValueError("原恢复任务不存在")
        original = parse_raw(task.payload)
        previous = original.get("account_ids")
        if (original.get("reason") != "restore" or original.get("creator_id") != creator_id
                or original.get("owner_id") != (creator.parent_id or creator.id)
                or original.get("account_id") != account_id or not isinstance(previous, list)
                or not previous or any(type(i) is not int or i <= 0 for i in previous)
                or (account_id is not None and previous != [account_id])):
            raise ValueError("原恢复任务与当前目标不符")
        original_count = db.query(CreatorAccount.id).filter(
            CreatorAccount.creator_id == creator_id, CreatorAccount.id.in_(previous)
        ).count()
        if original_count != len(previous):
            raise ValueError("原恢复任务的账号归属不符")
        if task.status == "done":
            outcomes = parse_raw(task.result).get("accounts")
            if not isinstance(outcomes, list):
                raise ValueError("无法核实原恢复任务的失败范围")
            previous = [
                row["account_id"] for row in outcomes if isinstance(row, dict)
                and row.get("account_id") in previous and (row.get("failed") is True or row.get("partial") is True)
            ]
        elif task.status != "failed":
            raise ValueError("原恢复任务尚未结束")
        accounts = accounts.filter(CreatorAccount.id.in_(previous))
    ids = [a.id for a in accounts.filter(CreatorAccount.enabled.is_(True)).order_by(CreatorAccount.id)]
    if not ids:
        return None
    payload = {
        "reason": "restore", "scope": "daily", "top_n": SYNC_TOP_N,
        "owner_id": creator.parent_id or creator.id, "creator_id": creator_id,
        "account_id": account_id, "account_ids": ids,
    }
    if retry_task_id is not None:
        payload["retry_task_id"] = retry_task_id
    return start_task("platform_sync", payload, restore_worker)


def enqueue_all_top15_sync(db: Session, owner: Creator, *, top_n: int = SYNC_TOP_N) -> dict:
    """R-162/R-272：把「当前主博主 + 其全部对标博主」的同步任务写入队列（每个博主一条）。

    R-272：手动入口只取最新 `top_n`（默认 7）条；定时同步不经过这里，仍按 15。

    - 已有 platform_sync pending/running 的博主（含无启用账号者）跳过，汇总在 skipped；
    - 为每个入队博主**预置一条 running 的 SyncJob**（阶段「排队中…」），
      这样前端轮询 `/api/platform/jobs?status=running` 时所有博主卡片立即出现动画；
    - 返回 `{entries, skipped, total}`；entries 元素为 `{task_id, creator_id, job_id, name}`；
      R-219：skipped 改结构化 `[{creator_id, name, reason}]`（前端按博主展示跳过提示条）。
    """
    from .benchmark import benchmarks_of_owner

    from .operations import run_step

    def enqueue(creator_id: int, name: str, position: int) -> dict:
        job = SyncJob(job_type="daily", scope="daily", creator_id=creator_id, status="running", progress_note="排队中…")
        row = BackgroundTask(
            kind="platform_sync", status="pending",
            payload=json.dumps(
                {"scope": "daily", "creator_id": creator_id, "queued": True, "top_n": top_n}, ensure_ascii=False
            ),
        )
        db.add_all([job, row])
        db.commit()
        _publish_job(db, job)
        return {"task_id": row.id, "creator_id": creator_id, "job_id": job.id, "name": name,
                "top_n": top_n, "item_index": position}

    creators = [owner] + benchmarks_of_owner(db, owner)
    running = _running_sync_creator_ids(db)
    skipped: list[dict] = []
    entries: list[dict] = []
    for position, c in enumerate(creators):
        name = c.name or f"博主#{c.id}"
        if c.id in running:
            skipped.append({"creator_id": c.id, "name": name, "reason": "已在运行"})
            continue
        if _enabled_account_count(db, c.id) == 0:
            skipped.append({"creator_id": c.id, "name": name, "reason": "无启用账号"})
            continue
        entry = run_step(f"sync_creator:{c.id}", lambda: enqueue(c.id, name, position))
        entry.pop("item_index")
        entries.append(entry)
    return {"entries": entries, "skipped": skipped, "total": len(creators)}


def _fail_creator_task(db: Session, task_id: int, error: str) -> None:
    """把某个博主队列任务置 failed 并广播（R-163）。"""
    try:
        row = db.get(BackgroundTask, task_id)
        if row is not None and row.status in ("pending", "running"):
            row.status = "failed"
            row.progress = row.progress or 0
            row.error = error[:500]
            row.note = error[:255]
            db.commit()
            publish(
                "task.update",
                {"id": task_id, "status": "failed", "progress": row.progress, "note": row.note, "error": row.error[:500]},
            )
    except Exception:  # noqa: BLE001 失败标记不影响其它博主
        db.rollback()


def _maybe_start_peer_plays_backfill(db: Session, owner: Creator) -> None:
    """R-270：手动「同步所有博主」完成后补一次对标播放量（已有运行中任务则复用）。

    mock 模式没有真实可补数据，不投递无意义任务（与日更链路口径一致）。
    """
    from ..tasks import find_running_task, start_task

    from .douyin_creator_sync import peer_plays_worker

    settings = get_settings()
    if str(getattr(settings, "tikhub_mode", "") or "").strip().lower() != "real":
        return
    try:
        if find_running_task("peer_plays_backfill"):
            return
        start_task(
            "peer_plays_backfill",
            {
                "owner_id": owner.id,
                "days": settings.metric_backfill_days,
                "max_requests": settings.metric_backfill_max_requests,
                "per_account_limit": settings.metric_backfill_per_account,
                "concurrency": 3,
            },
            peer_plays_worker,
        )
    except Exception as exc:  # noqa: BLE001 补播放量失败不影响同步结果
        log.warning("手动同步后补采播放量入队失败：%s", exc)


def run_all_top15_sync(db: Session, owner: Creator, entries: list[dict], update=None) -> dict:
    """R-163：并发消费者——线程池并行同步 entries 里的博主（daily 同口径：评论+缺视频下载+缺转写）。

    - 每个博主一个消费者（独立 Session），`claim_task` 原子认领其 pending 队列任务；
    - 每个博主复用 `enqueue_all_top15_sync` 预置的 SyncJob（前端动画连续）；
    - 单个博主失败不阻断其余；任一博主 `BudgetExceeded` 触发取消标记，未开始的博主标记失败；
    - 完成后只要有博主实际同步成功，自动触发一次「重新对标」（refetch=False，不重捞）。
    """
    from .benchmark import maybe_start_benchmark_rerun
    from .sync_pool import claim_task, gather, new_cancel, pool_size, session_factory

    total = max(1, len(entries))
    workers = pool_size("creator")
    cancel = new_cancel()
    counter = {"done": 0}
    lock = threading.Lock()
    new_session = session_factory(db)

    def _one(entry: dict) -> dict:
        try:
            task_id = int(entry.get("task_id") or 0)
            creator_id = int(entry.get("creator_id") or 0)
            job_id = int(entry.get("job_id") or 0)
        except (TypeError, ValueError):
            return {"status": "skip", "name": entry.get("name") or "", "creator_id": 0}
        name = entry.get("name") or f"博主#{creator_id}"
        s = new_session()
        try:
            if cancel.is_set():  # 预算已耗尽：不再开始新的博主
                _fail_creator_task(s, task_id, "已取消：同步预算不足")
                return {"status": "cancelled", "name": name, "creator_id": creator_id}
            task_row = s.get(BackgroundTask, task_id)
            job = s.get(SyncJob, job_id)
            if task_row is not None and task_row.status == "failed":  # 重启等导致的中断
                if job is not None and job.status == "running":
                    _finish_job(s, job, "任务中断", failed=True)
                return {"status": "failed", "name": name, "creator_id": creator_id, "reason": "任务中断"}
            if task_row is None or not claim_task(s, task_id):
                return {"status": "skip", "name": name, "creator_id": creator_id}
            if task_row is not None:
                task_row = s.get(BackgroundTask, task_id)
                if task_row is not None:
                    task_row.status = "running"
                    task_row.note = "同步中…"
                    s.commit()
                    publish("task.update", {"id": task_id, "status": "running", "progress": task_row.progress or 5, "note": "同步中…", "payload": {"creator_id": creator_id}})
            try:
                entry_top_n = int(entry.get("top_n") or SYNC_TOP_N)
                sync_res = run_sync(
                    s, scope="daily", creator_id=creator_id, with_media=True, job=job, top_n=entry_top_n
                )
            except BudgetExceeded as exc:  # 预算耗尽：取消后续
                s.rollback()
                _fail_creator_task(s, task_id, str(exc))
                cancel.set()
                return {"status": "budget", "name": name, "creator_id": creator_id, "reason": str(exc)[:80]}
            except Exception as exc:  # noqa: BLE001 单个博主失败不阻断其余
                s.rollback()
                if job is not None and job.status == "running":
                    _finish_job(s, job, str(exc), failed=True)
                _fail_creator_task(s, task_id, str(exc))
                return {"status": "failed", "name": name, "creator_id": creator_id, "reason": str(exc)[:80]}
            # R-262：run_sync 内部「单账号失败」不抛异常，只会写进 accounts[].error；
            # 原先这里一律算 done → TikHub 402 全失败也报「已同步」。这里按账号结果判定。
            accounts = sync_res.get("accounts") if isinstance(sync_res, dict) else None
            acc_rows = [a for a in (accounts or []) if isinstance(a, dict)]
            acc_errors = [a for a in acc_rows if a.get("error")]
            acc_reason = "；".join(
                f"{a.get('platform') or '账号'}：{str(a.get('error'))[:60]}" for a in acc_errors
            )[:300]
            if acc_rows and len(acc_errors) == len(acc_rows):
                _fail_creator_task(s, task_id, f"同步失败：{acc_reason or '全部账号同步失败'}")
                return {
                    "status": "failed",
                    "name": name,
                    "creator_id": creator_id,
                    "reason": acc_reason or "全部账号同步失败",
                }
            if task_row is not None:
                task_row = s.get(BackgroundTask, task_id)
                if task_row is not None:
                    task_row.status = "done"
                    task_row.progress = 100
                    task_row.note = str(sync_res.get("message") or "完成")[:255]
                    task_row.result = json.dumps({k: sync_res[k] for k in ("job_id", "message", "outcome", "summary")
                                                  if k in sync_res}, ensure_ascii=False)
                    s.commit()
                    publish("task.update", {"id": task_id, "status": "done", "progress": 100, "note": task_row.note, "payload": {"creator_id": creator_id}})
            if acc_errors or sync_res.get("outcome") in ("partial", "pending_check", "failed"):
                return {
                    "status": "partial",
                    "name": name,
                    "creator_id": creator_id,
                    "reason": acc_reason or sync_res.get("message") or "部分账号同步失败",
                }
            return {"status": "done", "name": name, "creator_id": creator_id}
        finally:
            s.close()

    def _on_result(_entry: object, res: object) -> None:
        with lock:
            counter["done"] += 1
            n = counter["done"]
        if update:
            name = res.get("name") if isinstance(res, dict) else ""
            update(max(5, min(95, int(n / total * 100))), f"[{n}/{total}] {name}：同步完成")

    results = gather(_one, entries, workers=workers, on_result=_on_result)
    # R-262：按真实结果统计——done=全部账号成功、partial=部分账号失败、failed/budget/cancelled=失败；
    # synced 只代表「至少有数据同步成功的博主」，不再把全失败算成已同步。
    done_rows = [r for _, r in results if isinstance(r, dict) and r.get("status") == "done"]
    partial_rows = [r for _, r in results if isinstance(r, dict) and r.get("status") == "partial"]
    failed_rows = [
        r
        for _, r in results
        if isinstance(r, dict) and r.get("status") in ("failed", "budget", "cancelled")
    ]
    synced = len(done_rows) + len(partial_rows)
    failed: list[str] = []
    for r in failed_rows:
        reason = r.get("reason") or ("已取消：预算不足" if r.get("status") == "cancelled" else "失败")
        failed.append(f"{r.get('name')}({reason})")
    partial: list[str] = [
        f"{r.get('name')}({r.get('reason') or '部分账号失败'})" for r in partial_rows
    ]
    rerun = "no_sync"
    if synced:
        rerun = maybe_start_benchmark_rerun(db, refetch=False)  # 同步完自动重新对标（不重捞）
        _maybe_start_peer_plays_backfill(db, owner)  # R-270：补对标播放量（不阻塞同步结果）
    if not failed and not partial:
        parts = [f"全量同步：共 {len(entries)} 个博主，全部同步成功（并发 {workers}）"]
    else:
        parts = [
            f"全量同步：共 {len(entries)} 个博主，成功 {len(done_rows)}、部分失败 {len(partial_rows)}、"
            f"失败 {len(failed_rows)}（并发 {workers}）"
        ]
    if failed:
        parts.append("失败：" + "、".join(failed[:5]) + (f" 等 {len(failed)} 个" if len(failed) > 5 else ""))
    if partial:
        parts.append("部分失败：" + "、".join(partial[:5]) + (f" 等 {len(partial)} 个" if len(partial) > 5 else ""))
    if synced:
        if isinstance(rerun, str) and rerun.startswith("started:"):
            parts.append("已自动触发「重新对标」")
        elif rerun == "already_running":
            parts.append("已有「重新对标」在跑，跳过自动触发")
    if update:
        update(100, "完成")
    return {
        "message": "；".join(parts),
        "creators": len(entries),
        "synced": synced,
        "done": len(done_rows),
        "partial": len(partial_rows),
        "outcome": ("partial" if synced else "failed") if failed or partial else "complete",
        "failed": failed,
        "rerun": rerun,
    }


def all_top15_worker(db: Session, payload: dict, update=None) -> dict:
    """R-162 后台任务体：消费 `enqueue_all_top15_sync` 写入的博主同步队列。"""
    payload = payload or {}
    entries = payload.get("entries") or []
    owner = None
    oid = payload.get("owner_id")
    if oid:
        try:
            owner = get_visible_creator(db, int(oid))
        except (TypeError, ValueError):
            owner = None
    else:
        owner = get_current_creator(db)
    if owner is None:
        raise ValueError("请先创建并切换到主博主")
    result = run_all_top15_sync(db, owner, entries, update=update)
    # R-262：无一博主同步成功（如 TikHub 402 全失败）→ 抛错让后台任务/通知按失败呈现，
    # 不再出现「平台数据同步完成：已同步 12 个」而实际全部失败。
    if int(result.get("synced") or 0) == 0 and result.get("failed"):
        raise RuntimeError(str(result.get("message") or "全部博主同步失败"))
    return result



def claim_daily_sync_slot(db: Session, slot: str) -> bool:
    """R-268：跨进程抢占「某天某时段」的定时同步执行权。

    多个后端实例各自跑 APScheduler，`start_task` 的进程内锁挡不住跨进程重复触发。
    这里用 `app_kv` 唯一主键 + `ON CONFLICT DO NOTHING` 做原子占位：只有一方能插入成功，
    另一方返回 False 直接跳过，保证同一时段全局只跑一次。

    返回 True＝本次抢到；False＝已有实例跑过。
    """
    key = f"platform_sync_fired:{today_key()}:{slot}"
    row = db.execute(
        text("INSERT INTO app_kv (key, value) VALUES (:k, '1') ON CONFLICT (key) DO NOTHING RETURNING key"),
        {"k": key},
    ).first()
    db.commit()
    return row is not None


def release_daily_sync_slot(db: Session, slot: str) -> None:
    """R-268：释放占位（仅用于「抢到占位但任务入队失败」，让本时段可重试）。"""
    key = f"platform_sync_fired:{today_key()}:{slot}"
    db.execute(text("DELETE FROM app_kv WHERE key = :k"), {"k": key})
    db.commit()


def run_daily_sync_all(db: Session) -> dict:
    """R-109：每日定时两轮（06:00/17:00）统一同步——主博主 + 全部对标博主。

    主博主与对标博主同规格：每账号最新 7 条（R-273）+ 下载视频 + 自动转写
    （已下载/已转写自动跳过，不重复花 ASR 钱）；同步完成后自动触发一次
    「重新对标」（refetch=False：不重复拉取 TikHub，只基于刚同步的数据重算
    前3+最新/补齐极个别缺转写）。R-240 M9：同行播放量补采不再阻塞本任务，
    改为独立后台任务（低并发 3 + 全局令牌桶，失败不影响日更结论）。
    """
    from .benchmark import benchmarks_of_owner, maybe_start_benchmark_rerun
    from .sync_pool import gather, pool_size, session_factory

    owner = get_current_creator(db)
    if owner is None:
        raise ValueError("请先创建并切换到主博主")
    benchmarks = benchmarks_of_owner(db, owner)
    # 主博主保持 creator_id=None（走「当前主博主」语义，与既有行为一致），对标显式指定
    creator_ids: list[int | None] = [None, *(bm.id for bm in benchmarks)]
    new_session = session_factory(db)

    def _sync_one(creator_id: int | None) -> dict:
        s = new_session()
        try:
            # 主博主与对标同规格（daily：7 条 + 评论 + 缺视频下载/转写，已下载/已转写跳过）
            return run_sync(
                s,
                scope="daily",
                creator_id=(None if creator_id is None else int(creator_id)),
                with_media=True,
                top_n=SYNC_TOP_N,
            )
        finally:
            s.close()

    # R-163：主博主 + 全部对标博主并发同步（每个博主独立 Session），全局 TikHub 令牌桶控速
    results = [r for _, r in gather(_sync_one, creator_ids, workers=pool_size("creator")) if isinstance(r, dict)]
    creator_sync: dict = {"synced": 0, "errors": [], "skipped": 0, "backfill_started": 0}
    peer_plays: dict = {"queued": False, "dedup": False}
    try:
        from .douyin_account_policy import resolve_data_policy
        from .douyin_creator_sync import (
            backfill_creator_worker,
            backfill_done,
            peer_plays_worker,
            sync_account_creator_data,
        )
        from ..tasks import find_running_task, start_task

        own_douyin = visible_accounts(db).filter_by(creator_id=owner.id, platform="douyin", enabled=True).all()
        for account in own_douyin:
            policy = resolve_data_policy(db, account)
            if policy.is_blocked:
                creator_sync["errors"].append(f"{account.nickname}: {policy.reason}")
                continue
            if not policy.is_creator:
                creator_sync["skipped"] += 1
                continue
            result = sync_account_creator_data(db, account, limit=30)
            creator_sync["synced"] += int(result["synced"])
            creator_sync["errors"].extend(result["errors"])
            # R-239/R-238：首次自动回填历史作品当天统计（幂等，后台任务，6 小时内不重复）
            if not backfill_done(db, account.id):
                running = find_running_task("douyin_creator_backfill", {"account_id": account.id})
                if not running:
                    start_task(
                        "douyin_creator_backfill",
                        {"account_id": account.id, "owner_id": owner.id, "max_requests": 60},
                        backfill_creator_worker,
                    )
                    creator_sync["backfill_started"] += 1
        # R-237/R-240 M9：列表接口不返回其他账号播放量，同行播放量补采改独立后台任务
        # （低并发 3 + 全局令牌桶，保留 0.25s 降速保护）；失败不影响日更结论。
        # mock 模式无真实可补采数据（TikHub 客户端直接返回空），不投递无意义任务。
        if str(getattr(get_settings(), "tikhub_mode", "") or "").strip().lower() != "real":
            peer_plays = {"queued": False, "dedup": False, "skipped": "mock"}
        else:
            try:
                running_peer = find_running_task("peer_plays_backfill")
                if running_peer:
                    peer_plays = {"queued": False, "dedup": True, "task_id": running_peer}
                else:
                    peer_task_id = start_task(
                        "peer_plays_backfill",
                        {
                            "owner_id": owner.id,
                            "days": get_settings().metric_backfill_days,
                            "max_requests": get_settings().metric_backfill_max_requests,
                            "per_account_limit": get_settings().metric_backfill_per_account,
                            "concurrency": 3,
                        },
                        peer_plays_worker,
                    )
                    peer_plays = {"queued": True, "dedup": False, "task_id": peer_task_id}
            except Exception as exc:  # noqa: BLE001 补采入队失败不影响日更结论
                peer_plays = {"queued": False, "dedup": False, "error": str(exc)[:200]}
                log.warning("同行播放量补采入队失败：%s", exc)
    except Exception as exc:
        creator_sync["errors"].append(str(exc)[:300])
        db.rollback()
    accounts = [a for res in results for a in (res.get("accounts") or [])]
    # R-262：run_sync 单账号失败会写进 accounts[].error（不抛异常）；先按真实结果区分成功/失败，
    # 全部账号失败时不再报「每日同步完成：共同步 N 个账号」，任务按失败上报。
    ok_accounts = [a for a in accounts if not (isinstance(a, dict) and a.get("error"))]
    err_accounts = [a for a in accounts if isinstance(a, dict) and a.get("error")]
    posts = sum(int(r.get("posts") or 0) for r in results)
    comments = sum(int(r.get("comments") or 0) for r in results)
    pool_ideas = sum(int(r.get("pool_ideas") or 0) for r in results)  # R-140：进灵感池条数
    nothing_synced = bool(accounts) and not ok_accounts and not creator_sync["synced"]
    rerun = "no_sync" if nothing_synced else maybe_start_benchmark_rerun(db, refetch=False)
    if err_accounts:
        account_part = f"成功 {len(ok_accounts)}、失败 {len(err_accounts)} 个账号"
    else:
        account_part = f"共同步 {len(ok_accounts)} 个账号"
    if nothing_synced:
        msg = (
            f"每日同步失败：主博主 + {len(benchmarks)} 个对标，"
            f"{len(err_accounts)} 个账号全部同步失败"
        )
    else:
        msg = (
            f"每日同步完成：主博主 + {len(benchmarks)} 个对标，{account_part}，"
            f"更新作品 {posts}，采集评论 {comments}"
        )
    if pool_ideas:
        msg += f"，灵感池新增 {pool_ideas}"
    if creator_sync["synced"]:
        msg += f"，抖音创作者指标更新 {creator_sync['synced']} 条"
    if creator_sync["errors"]:
        msg += f"，创作者指标 {len(creator_sync['errors'])} 条未完成"
    if err_accounts:
        msg += "；失败账号：" + "、".join(
            f"{a.get('platform') or '账号'}({str(a.get('error'))[:60]})" for a in err_accounts[:3]
        ) + (f" 等 {len(err_accounts)} 个" if len(err_accounts) > 3 else "")
    # R-240 M9：同行播放量补采已移出主链路（独立后台任务），日更 message 不再拼接其结果
    if isinstance(rerun, str) and rerun.startswith("started:"):
        msg += "；已自动触发「重新对标」"
    elif rerun == "already_running":
        msg += "；已有「重新对标」在跑，本轮跳过自动触发"
    result = {
        "job_id": results[-1].get("job_id") if results else None,
        "message": msg,
        "accounts": accounts,
        "ok_accounts": len(ok_accounts),
        "failed_accounts": len(err_accounts),
        "posts": posts,
        "comments": comments,
        "pool_ideas": pool_ideas,
        "rerun": rerun,
        "creator_sync": creator_sync,
        "peer_plays": peer_plays,
    }
    if nothing_synced:
        raise RuntimeError(msg)
    return result
