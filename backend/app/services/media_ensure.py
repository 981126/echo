"""博主与素材卡同步共用的视频、转写和封面补齐。"""
from __future__ import annotations

import json
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models.platform import CreatorAccount, PlatformPost
from ..models.video import Transcript, Video
from .creator_service import get_visible_account
from .video_query import get_visible_video, library_posts
from .local_covers import has_post_cover, has_video_file
from .media_progress import (
    InvalidCredential, NoVideo, TargetChanged, claim, failure, lock_media, outcome, save, stage,
)
from .media_reuse import file_digest, find_copy, json_object, public_key
from .operations import OperationPending
from .outbound import operation_stage
from .platform.details import detail_scope, refresh_details
from .platform.tikhub import TikHubError, TikHubUnknownResult
from .media_downloader import (
    ExpiredVideoURL, MediaDownloadError,
    download_bilibili_via_ytdlp,
    download_platform_video,
)
from .media_naming import media_stem, publish_file
from .platform.budget import BudgetExceeded, charge_legacy, ensure_budget
from .public_post import bound_platform_posts
from .text_tags import extract_hashtags, strip_hashtags
from ..tasks import push_notification, start_task
from ..models.task import BackgroundTask
from .events import publish
from ..core.log import get_logger

log = get_logger("media_ensure")

# 下载源平台优先级：抖音单文件最简单，其次小红书，B站最重（需合并）放最后
_PLATFORM_PRIORITY = ["douyin", "xiaohongshu", "bilibili"]

# 对标分析直接调用时无任务号，保留进程内互斥。同步任务使用数据库认领。
_active_work_media: set[int] = set()
_active_work_media_lock = threading.Lock()


def _videos_dir() -> Path:
    return get_settings().videos_dir


def has_real_file(video: Video | None) -> bool:
    """是否有真实落盘的视频文件（占位 __cloud__* 不算）。"""
    return bool(video and has_video_file(video.filename, _videos_dir()))


def has_transcript(video: Video | None) -> bool:
    if video is None or video.transcript is None:
        return False
    tr = video.transcript
    return bool((tr.transcript_text or "").strip() and tr.asr_status == "done")


def _posts_of(
    db: Session,
    *,
    video_id: int | None = None,
    work_id: int | None = None,
    post_id: int | None = None,
) -> list[PlatformPost]:
    query = library_posts(db)
    if work_id is not None:
        return query.filter(PlatformPost.work_id == work_id).all()
    if post_id is not None:
        post = query.filter(PlatformPost.id == post_id).first()
        if post is None:
            return []
        if post.work_id:
            return query.filter(PlatformPost.work_id == post.work_id).all()
        return [post]
    if video_id is not None:
        video = get_visible_video(db, video_id)
        return bound_platform_posts(db, video) if video else []
    return []


def _find_video(
    db: Session, posts: list[PlatformPost], *, video_id: int | None = None
) -> Video | None:
    """云端卡：返回已绑定/已存在的本地视频；本地卡直接返回自身。"""
    from ..models.work import Work
    from .works_service import posts_creator_id

    owner = posts_creator_id(db, posts) if posts else None

    def matching(video: Video | None) -> bool:
        if video is None or video.library_hidden_at or (owner is not None and video.creator_id not in (None, owner)):
            return False
        if video.work_id:
            work = db.get(Work, video.work_id)
            if work and work.creator_id and (owner or video.creator_id) not in (None, work.creator_id):
                return False
        return True

    if video_id is not None:
        video = get_visible_video(db, video_id)
        return video if matching(video) else None
    if not posts:
        return None
    direct = {p.local_video_id for p in posts if p.local_video_id}
    work_ids = {p.work_id for p in posts if p.work_id}
    legacy = {f"{p.platform}:{p.platform_post_id}": p for p in posts
              if not p.local_video_id and p.platform_post_id not in ("", "aid:")}
    candidates = db.query(Video).filter(
        Video.library_hidden_at.is_(None),
        or_(Video.id.in_(direct), Video.work_id.in_(work_ids),
            (Video.creator_id == owner) & Video.platform_post_id.in_(legacy.keys())),
    )
    rows = [v for v in candidates if matching(v)]
    bound = [v for v in rows if v.id in direct or v.work_id in work_ids]
    # 旧版只写了视频一侧的关联。必须双向都唯一，且当前博主能看到这条作品。
    for key, post in legacy.items():
        choices = [v for v in rows if v.creator_id == owner and v.platform_post_id == key]
        if len(choices) == 1 and choices[0] not in bound and post in bound_platform_posts(db, choices[0]):
            bound.append(choices[0])
    return min(bound, key=lambda v: (not has_real_file(v), v.id not in direct, v.id), default=None)


def _video_owner_id(db: Session, posts: list[PlatformPost]) -> int | None:
    """自动下载的本地素材应归属「素材所属博主」，而不是全局当前主博主（R-082 修复跨博主错挂）。

    优先级：合并作品 work.creator_id → 平台帖账号的 creator_id。无归属不写入。
    """
    if not posts:
        return None
    work_id = posts[0].work_id
    if work_id:
        from ..models.work import Work  # 延迟导入避免循环

        work = db.get(Work, work_id)
        if work is not None and work.creator_id:
            return work.creator_id
    account = db.get(CreatorAccount, posts[0].account_id) if posts[0].account_id else None
    if account is not None and account.creator_id:
        return account.creator_id
    return None


def _work_id_of(posts: list[PlatformPost]) -> int | None:
    """从 posts 中取出所属 work_id（用于 work 级媒体互斥）。"""
    for p in posts:
        if p.work_id:
            return p.work_id
    return None


def _create_video(db: Session, posts: list[PlatformPost], *, filename: str) -> Video | None:
    """下载成功后为云端卡建本地素材行；找不到归属博主则不建（调用方清理文件）。"""
    cid = _video_owner_id(db, posts)
    if cid is None or not posts:
        return None
    first = posts[0]
    platforms: list[str] = []
    known5 = ["求职", "面试", "赚钱", "知识", "其他"]
    main_topics: list[str] = []
    tags: list[str] = []
    for p in posts:
        if p.platform not in platforms:
            platforms.append(p.platform)
        try:
            arr = json.loads(p.tags or "[]")
        except json.JSONDecodeError:
            arr = []
        # R-226：帖子无话题标签时，从标题/简介补提 #话题
        candidates = list(arr or []) + extract_hashtags(p.title or "", p.desc or "")
        for t in candidates:
            if t in known5:
                if t not in main_topics:
                    main_topics.append(t)
            elif t not in tags:
                tags.append(t)
    video = Video(
        filename=filename,
        title=strip_hashtags(first.title or ""),
        creator_id=cid,
        platform_post_id=f"{first.platform}:{first.platform_post_id}",
        platforms=json.dumps(platforms, ensure_ascii=False),
        main_topics=json.dumps(main_topics, ensure_ascii=False),
        tags=json.dumps(tags, ensure_ascii=False),
        work_id=first.work_id,
        status="published",  # 平台已发布 => 本地素材视为已发布
        published_at=first.publish_time,
    )
    db.add(video)
    db.flush()
    for p in posts:
        p.local_video_id = video.id
    return video


def _scope(db: Session, payload: dict) -> tuple[list[PlatformPost], Video | None, str]:
    vid, pid, wid = (payload.get(k) for k in ("video_id", "post_id", "work_id"))
    posts = _pick_source_posts(_posts_of(db, video_id=vid, work_id=wid, post_id=pid))
    if "source_ids" in payload:
        posts = [p for p in posts if p.id in payload["source_ids"]]
    video = _find_video(db, posts, video_id=vid)
    owner = _video_owner_id(db, posts) if posts else (video.creator_id if video else None)
    work = _work_id_of(posts) or wid
    key = f"work:{work}" if work else (f"video:{video.id}" if video else f"post:{pid}")
    return posts, video, f"{owner}:{key}"


def _target(db: Session, payload: dict) -> tuple[list[PlatformPost], Video | None, str]:
    posts, video, key = _scope(db, payload)
    if (payload.get("video_id") and not video) or (not posts and not video):
        raise TargetChanged()
    if "creator_id" in payload and payload["creator_id"] != (
        _video_owner_id(db, posts) if posts else video.creator_id if video else None
    ):
        raise TargetChanged()
    if payload.get("account_id") and not any(
        p.account_id == payload["account_id"] and p.id == payload.get("post_id") for p in posts
    ):
        raise TargetChanged()
    if payload.get("source_ids") and not posts:
        raise TargetChanged()
    return posts, video, key


def _cover_targets(posts: list[PlatformPost], payload: dict) -> list[PlatformPost]:
    if payload.get("part") == "video":
        return []
    if payload.get("post_id") and (payload.get("part") == "cover" or payload.get("queue")):
        return [p for p in posts if p.id == payload["post_id"]]
    return posts


def retry_pending(db: Session, posts: list[PlatformPost], part: str) -> bool:
    """只检查目标缺项。评论或转写待核对不妨碍已知失败的视频或封面。"""
    ids = {p.id for p in posts if part == "video" or not has_post_cover(p)}
    if not ids or (part == "video" and has_real_file(_find_video(db, posts))):
        return False
    works = {p.work_id for p in posts if p.work_id}
    videos = {p.local_video_id for p in posts if p.local_video_id}
    tasks = db.query(BackgroundTask).filter(
        BackgroundTask.kind.in_(("card_sync", "platform_media")),
        BackgroundTask.result.contains('"pending_check"'),
    )
    for row in tasks:
        payload, result = row.payload_dict(), json_object(row.result)
        if part == "cover":
            if any(p.get("post_id") in ids and (p.get("cover") or {}).get("state") == "pending_check"
                   for p in result.get("posts", [])):
                return True
        elif (result.get("download") or {}).get("state") == "pending_check" and (
            payload.get("post_id") in ids or payload.get("work_id") in works or payload.get("video_id") in videos
            or ids.intersection(payload.get("source_ids", []))
        ):
            return True
    return False


def inspect_media(
    db: Session, *, video_id: int | None = None, work_id: int | None = None, post_id: int | None = None,
    part: str = "all",
) -> dict:
    """只查本地。视频、原文和各平台封面独立判断。"""
    payload = dict(video_id=video_id, work_id=work_id, post_id=post_id, part=part)
    posts, video, _ = _scope(db, payload)
    file_ok, tr_ok = has_real_file(video), has_transcript(video)
    covers = [p.id for p in _cover_targets(posts, payload) if not has_post_cover(p)]
    if part != "cover" and not file_ok:
        action = "download_transcribe"
    elif part == "all" and not tr_ok:
        action = "transcribe"
    elif covers and (part == "cover" or any(p.raw or p.cover_path or p.cover_url for p in posts)):
        action = "cover"
    else:
        action = "skip"
    return {
        "action": action, "video_id": video.id if video else None,
        "has_file": file_ok, "has_transcript": tr_ok, "missing_covers": covers,
        "source_posts": len(posts), "source_platforms": sorted({p.platform for p in posts}),
    }


def submit_media_task(
    db: Session, *, video_id: int | None = None, work_id: int | None = None, post_id: int | None = None,
    part: str = "all",
) -> dict:
    """同一目标的两个入口短事务去重。仅补图不能吞掉补视频请求，反之亦然。"""
    ids = {k: v for k, v in dict(video_id=video_id, post_id=post_id, work_id=work_id).items() if v is not None}
    payload: dict = {**ids, "part": part}
    posts, video, key = _scope(db, payload)
    lock_media(db, key)
    info = inspect_media(db, **ids, part=part)
    action = info["action"]
    if action == "skip" and info.get("missing_covers"):
        action = "cover"
    receipt = {"action": action, "part": part, "task_id": None, "reason": "", "reason_code": ""}
    if action == "skip":
        return {**receipt, "status": "skip", "reason_code": "existing", "reason": "所需内容已齐全"}
    if action == "transcribe" and video:
        from .ingest import import_plan
        payload["asr_plan"] = import_plan(db, video)
    if posts:
        payload["creator_id"] = _video_owner_id(db, posts)
        payload["source_ids"] = [p.id for p in posts]
        if post_id:
            payload["account_id"] = next(p.account_id for p in posts if p.id == post_id)
    elif video:
        payload["creator_id"] = video.creator_id
    pending = db.query(BackgroundTask).filter(
        BackgroundTask.kind.in_(("platform_media", "card_sync")),
        BackgroundTask.status.in_(("pending", "running")),
    ).order_by(BackgroundTask.id)
    for row in pending:
        pl = row.payload_dict()
        same = (any(pl.get(k) == v for k, v in ids.items())
                or pl.get("post_id") in payload.get("source_ids", [])
                or (video and pl.get("video_id") == video.id)
                or (pl.get("work_id") and pl["work_id"] == _work_id_of(posts)))
        if not same or (part != "cover" and pl.get("part") == "cover"):
            continue
        if pl.get("creator_id") and pl["creator_id"] != payload.get("creator_id"):
            continue
        if info["action"] == "transcribe" and pl.get("part") == "video":
            continue
        if info.get("missing_covers"):
            if pl.get("part") == "video":
                continue
            if pl.get("post_id") and (pl.get("part") == "cover" or row.kind == "card_sync"):
                if info["missing_covers"] != [pl["post_id"]]:
                    continue
        previous = json_object(row.result)
        if part != "cover" and previous.get("media_task_id", row.id) != row.id:
            continue
        return {**receipt, "status": "duplicate", "task_id": row.id,
                "reason_code": "in_progress", "reason": "该素材已在补齐队列中"}
    tid = start_task("platform_media", payload, platform_media_task, session=db)
    return {**receipt, "status": "started", "task_id": tid, "video_id": info["video_id"]}


def _bvid_of(post: PlatformPost) -> str:
    """从 B站平台帖 raw（列表接口 archives 自带 bvid）取 BV 号；兼容 data 包装。"""
    try:
        raw = json.loads(post.raw or "{}") if isinstance(post.raw, str) else (post.raw or {})
    except json.JSONDecodeError:
        raw = {}
    bvid = raw.get("bvid") or ""
    if not bvid and isinstance(raw.get("data"), dict):
        bvid = (raw.get("data") or {}).get("bvid") or ""
    return str(bvid or "").strip()


def _pick_source_posts(posts: list[PlatformPost]) -> list[PlatformPost]:

    return sorted(
        [p for p in posts if p.platform in _PLATFORM_PRIORITY],
        key=lambda p: (_PLATFORM_PRIORITY.index(p.platform), p.id),
    )


def _image_only(post: PlatformPost) -> bool:
    raw = json_object(post.raw)
    if post.platform == "xiaohongshu":
        return raw.get("type") in ("normal", "image") and not raw.get("video_info_v2")
    return post.platform == "douyin" and bool(raw.get("images")) and not raw.get("video")


def _probe_directory() -> None:
    directory = _videos_dir()
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory) as probe:
        probe.write(b"1")
        probe.flush()


def _download_pick(
    db: Session, posts: list[PlatformPost], on_try: Callable[[str], None] | None = None,
) -> tuple[str, PlatformPost]:
    """先尝试每个平台的备用流；仅明确过期才刷新详情。解析异常不写入进度原文。"""
    from .douyin_account_policy import resolve_data_policy
    from .platform.base import make_source
    from .public_post import check_author

    last: Exception = MediaDownloadError("无可用视频源")
    if posts and all(_image_only(p) for p in posts):
        raise NoVideo()
    ready = False
    for post in _pick_source_posts(posts):
        if _image_only(post) or post.platform_post_id in ("", "aid:"):
            continue
        account = get_visible_account(db, post.account_id)
        if account is None or not account.enabled:
            continue
        if resolve_data_policy(db, account).is_blocked:
            last = InvalidCredential()
            continue
        if not ready:
            _probe_directory()
            ready = True
        platform, pid = post.platform, post.platform_post_id
        try:
            if on_try:
                on_try(platform)
            client = make_source(platform)
            fetch = getattr(client, "fetch_video_source", None)
            if not callable(fetch):
                continue
            stem = media_stem(platform, post.title or pid, "视频")
            with tempfile.TemporaryDirectory(dir=_videos_dir()) as temp:
                dest = Path(temp) / "source.mp4"
                for attempt in range(2):
                    with refresh_details() if attempt else detail_scope():
                        try:
                            source = fetch(platform, pid, account=account, prefer_url="")
                            if getattr(client, "mode", "") == "real":
                                charge_legacy(db, client)
                        except TikHubUnknownResult:
                            raise
                        except TikHubError as exc:
                            if platform != "bilibili" or "HTTP 404" not in str(exc):
                                raise
                            source = None
                        detail = getattr(client, "post_detail", None)
                        if callable(detail) and source:
                            try:
                                check_author(account, detail(platform, pid, cached_only=True))
                            except ValueError as exc:
                                raise TargetChanged() from exc
                    bvid, cookie = _bvid_of(post), account.extra().get("cookie") or ""
                    db.commit()
                    try:
                        if source:
                            download_platform_video(source, platform, dest)
                        elif platform == "bilibili" and bvid:
                            download_bilibili_via_ytdlp(bvid, dest, cookie=cookie)
                        else:
                            break
                    except ExpiredVideoURL:
                        if attempt or not source:
                            raise
                        dest.unlink(missing_ok=True)
                        continue
                    return publish_file(dest, _videos_dir(), stem, ".mp4").name, post
        except (BudgetExceeded, OperationPending, TikHubUnknownResult, OSError):
            raise
        except Exception as exc:
            db.rollback()
            last = exc
    if isinstance(last, (ExpiredVideoURL, InvalidCredential, TargetChanged)):
        raise last
    raise MediaDownloadError("无可用视频源") from last


def _ensure_cover(db: Session, result: dict, entry: dict, post: PlatformPost) -> None:
    from .platform_assets import ensure_post_cover

    entry["cover"] = stage("running")
    try:
        previous = claim(db, result, [f"cover:{post.id}"])
        if previous:
            old = next((p["cover"] for p in previous.get("posts", []) if p["post_id"] == post.id), None)
            if has_post_cover(post):
                entry["cover"] = stage("existing")
            elif old and old["state"] in ("failed", "pending_check", "skipped"):
                entry["cover"] = old
            else:
                entry["cover"] = failure(OperationPending(), "cover")
        else:
            entry["cover"] = ensure_post_cover(db, post)
    except Exception as exc:
        db.rollback()
        entry["cover"] = failure(exc, "cover")
    result.pop("_media_keys", None)
    result.pop("_waiting", None)
    save(db, result)


def _post_result(post: PlatformPost) -> dict:
    return {"post_id": post.id, "platform": post.platform, "data": stage("not_requested"),
            "comments": stage("not_requested"), "cover": stage("not_requested")}


def _binding(posts: list[PlatformPost], video: Video | None) -> tuple:
    return (
        [(p.id, p.account_id, p.platform, p.platform_post_id, p.work_id, p.local_video_id) for p in posts],
        (video.id, video.filename, video.creator_id) if video else None,
    )


def _store_raw(db: Session, video: Video, raw: str, digest: str) -> None:
    if not raw or has_transcript(video):
        return
    db.refresh(video, with_for_update=True)
    if video.library_hidden_at or video.public_file_sha256 != digest:
        raise TargetChanged()
    tr = db.query(Transcript).filter_by(video_id=video.id).with_for_update().one_or_none()
    if tr is None:
        tr = Transcript(video_id=video.id)
        db.add(tr)
    if tr.asr_status != "done" or not (tr.transcript_text or "").strip():
        tr.transcript_text = raw
        tr.asr_status = "done"
        tr.raw_file_sha256 = digest


def _obtain_video(
    db: Session, payload: dict, result: dict, posts: list[PlatformPost], video: Video | None,
    keys: dict[int, str], previous: dict | None, update: Callable[[int, str], None],
) -> Video:
    """文件发布后在一次事务中复核归属、绑定文件并写阶段。回滚时只清理本次新文件。"""
    snapshot = _binding(posts, video)
    directory = _videos_dir()
    if video and video.filename and Path(video.filename).name == video.filename:
        old = directory / video.filename
        try:
            if not old.is_symlink() and old.stat().st_size and old.is_file():
                with old.open("rb") as stream:
                    stream.read(1)
        except FileNotFoundError:
            pass
    copy = None
    for hit in posts:
        if not keys[hit.id]:
            continue
        copy = find_copy(db, directory, hit, keys[hit.id])
        if copy:
            break
    if copy:
        _probe_directory()
        dest = publish_file(copy.path, directory, media_stem(hit.platform, hit.title or hit.platform_post_id, "视频"), ".mp4")
    else:
        if previous and previous.get("download", {}).get("state") not in ("existing", "downloaded", "reused"):
            if previous.get("download", {}).get("state") == "pending_check":
                raise OperationPending()
            raise MediaDownloadError("原任务没有可复用文件")
        if payload.get("budget_exhausted"):
            raise BudgetExceeded()
        name, hit = _download_pick(db, posts, on_try=lambda platform: update(42, "正在下载视频…"))
        dest = directory / name
    try:
        digest = file_digest(dest)
        if copy and digest != copy.digest:
            raise TargetChanged()
        hit_id = hit.id
        db.expire_all()
        db.query(PlatformPost).filter(PlatformPost.id.in_(keys)).order_by(PlatformPost.id).with_for_update().all()
        if video:
            db.refresh(video, with_for_update=True)
        current, target, _ = _target(db, payload)
        if _binding(current, target) != snapshot or public_key(db, hit) != keys[hit_id]:
            raise TargetChanged()
        if target is None:
            target = _create_video(db, current, filename=dest.name)
            if not target:
                raise TargetChanged()
        else:
            target.filename = dest.name
            if not target.platform_post_id:
                target.platform_post_id = f"{hit.platform}:{hit.platform_post_id}"
        target.public_source_key = keys[hit_id]
        target.public_file_sha256 = digest if keys[hit_id] else None
        if copy and copy.text and not has_transcript(target):
            db.flush()
            _store_raw(db, target, copy.text, digest)
            result["transcript"] = stage("reused")
        result.update(video_id=target.id, download=stage("reused" if copy else "downloaded"))
        save(db, result)
        return target
    except Exception:
        db.rollback()
        dest.unlink(missing_ok=True)
        result.update(video_id=None, download=stage("failed"), transcript=stage("pending"))
        raise


def _ensure_transcript(
    db: Session, payload: dict, video: Video, posts: list[PlatformPost], previous: dict | None,
) -> dict:
    from .ingest import asr_backoff_reason, import_plan, import_video_task, notify_asr_give_up_once

    if has_transcript(video):
        return stage("existing")
    if video.public_source_key and video.public_file_sha256:
        for post in posts:
            if public_key(db, post) != video.public_source_key:
                continue
            digest = video.public_file_sha256
            copy = find_copy(db, _videos_dir(), post, video.public_source_key, digest=digest)
            if copy and copy.text and digest == file_digest(_videos_dir() / video.filename):
                _store_raw(db, video, copy.text, digest)
                return stage("reused")
    if previous:
        old = previous.get("transcript") or {}
        if old.get("state") in ("failed", "deferred", "pending_check"):
            return old
        raise OperationPending()
    if reason := asr_backoff_reason(db, video.id):
        notify_asr_give_up_once(db, video)
        return stage("deferred", "asr_backoff", reason)
    plan = payload.get("asr_plan") or import_plan(db, video)
    if plan["video_id"] != video.id:
        raise TargetChanged()
    args = {**plan, "auto": True, "creator_id": video.creator_id}
    if posts:
        p = next((p for p in posts if p.id == payload.get("post_id")), posts[0])
        args.update(source_post_id=p.id, account_id=p.account_id, work_id=p.work_id, binding=p.local_video_id)
    import_video_task(db, args)
    db.refresh(video)
    if not has_transcript(video):
        raise RuntimeError("转写结果未保存")
    return stage("done")


def _media_steps(
    db: Session, payload: dict, result: dict, update: Callable[[int, str], None],
) -> None:
    posts, video, key = _target(db, payload)
    part = payload.get("part", "all")
    if not payload.get("queue"):
        if payload.get("task_id") or part == "cover":
            targets = _cover_targets(posts, payload)
            result["posts"] = [_post_result(p) for p in (targets if part == "cover" else posts)]
            for entry, post in zip(result["posts"], targets):
                if payload.get("budget_exhausted") and not has_post_cover(post):
                    entry["cover"] = failure(BudgetExceeded(), "cover")
                    continue
                update(22, "正在保存平台封面…")
                _ensure_cover(db, result, entry, post)
                if entry["cover"]["reason_code"] == "budget_exhausted":
                    payload = {**payload, "budget_exhausted": True}
        if part == "cover":
            return
    if video and has_real_file(video) and (part == "video" or has_transcript(video)):
        result.update(video_id=video.id, download=stage("existing"),
                      transcript=stage("existing" if part == "all" else "not_requested"))
        return
    if not posts and not has_real_file(video):
        result.update(download=stage("skipped", "no_binding", "没有绑定平台，无法补视频"),
                      transcript=stage("skipped", "missing_video", "无视频，未转写"))
        return
    result["download"] = stage("running")
    keys = {p.id: public_key(db, p) for p in posts}
    scopes = [v for v in keys.values() if v] if not has_real_file(video) else (
        [video.public_source_key] if video and video.public_source_key else []
    )
    # 单帖首次绑定视频后，其本地标识会改变，保留帖号让新入口也能找到在途转写。
    previous = claim(db, result, [key, *(f"post:{p.id}" for p in posts), *scopes])
    posts, video, _ = _target(db, payload)
    if keys != {p.id: public_key(db, p) for p in posts}:
        raise TargetChanged()
    if not has_real_file(video):
        update(35, "正在检查已有视频…")
        video = _obtain_video(db, payload, result, posts, video, keys, previous, update)
        if result["download"]["state"] == "downloaded":
            previous = None
    elif video:
        result.update(video_id=video.id, download=stage("existing"))
        if part == "video":
            result["transcript"] = stage("not_requested")
            return
    if not video or result["transcript"]["state"] == "reused":
        return
    result["transcript"] = stage("running")
    save(db, result)
    update(85, "正在检查和补齐转写…")
    posts, current, _ = _target(db, payload)
    if not current or current.id != video.id or not has_real_file(current):
        raise TargetChanged()
    result["transcript"] = _ensure_transcript(db, payload, current, posts, previous)


def _finish(result: dict) -> None:
    result.pop("_media_keys", None)
    result.pop("_waiting", None)
    result["outcome"] = outcome(result)
    download, transcript = result["download"], result["transcript"]
    result["downloaded"] = download["state"] == "downloaded"
    result["transcribed"] = transcript["state"] == "done"
    status = "done"
    if result["outcome"] == "failed":
        status = "failed"
    elif transcript["state"] == "deferred" and download["state"] == "existing":
        status = "skipped"
    elif (download["state"] in ("existing", "skipped") and transcript["state"] != "done"
          and not any(p["cover"]["state"] == "downloaded" for p in result["posts"])):
        status = "skip"
    notes = []
    if download["state"] == "downloaded":
        notes.append("已下载视频")
    if download["state"] == "reused":
        notes.append("已复用视频")
    if transcript["state"] in ("done", "reused"):
        notes.append("已自动转写" if transcript["state"] == "done" else "已复用原始转写")
    for p in result["posts"]:
        if p["cover"]["state"] == "downloaded":
            notes.append("已保存封面")
        notes.extend(p[k]["reason"] for k in ("comments", "cover") if p[k]["reason"])
    notes.extend(p["reason"] for p in (download, transcript) if p["reason"])
    message = "；".join(dict.fromkeys(notes)) or ("所需内容已齐全" if status == "skip" else "完成")
    result.update(status=status, message=message[:240])


@detail_scope()
def platform_media_task(db: Session, payload: dict, update: Callable[[int, str], None] | None = None) -> dict:
    """平台队列已保存的单帖结果与单卡共用同一套视频和转写流程。"""
    up = update or (lambda pct, note: None)
    result = payload.get("result") or {
        "task_id": payload.get("task_id"), "outcome": "running", "video_id": None,
        "download": stage("not_requested" if payload.get("part") == "cover" else "pending"),
        "transcript": stage("not_requested"), "posts": [],
    }
    guarded = None
    if not payload.get("task_id"):
        posts, _, _ = _scope(db, payload)
        guarded = _work_id_of(posts)
        if guarded:
            with _active_work_media_lock:
                if guarded in _active_work_media:
                    return {"status": "skip", "reason": "同合并作品：其它平台正在处理该视频"}
                _active_work_media.add(guarded)
    try:
        _media_steps(db, payload, result, up)
    except Exception as exc:
        db.rollback()
        if not payload.get("task_id") and isinstance(exc, MediaDownloadError):
            raise
        if result["download"]["state"] in ("downloaded", "existing", "reused"):
            result["transcript"] = failure(exc, "transcript")
        elif payload.get("part") == "cover":
            result["posts"] = [{"post_id": payload.get("post_id"), "platform": "",
                                "data": stage("not_requested"), "comments": stage("not_requested"),
                                "cover": failure(exc, "cover")}]
        else:
            result["download"] = failure(exc, "download")
            result["transcript"] = stage("skipped", "missing_video", "无视频，未转写")
    finally:
        if guarded:
            with _active_work_media_lock:
                _active_work_media.discard(guarded)
    _finish(result)
    save(db, result)
    return result


def _fail_remaining(db, remaining: list[tuple[int, int]], reason: str) -> int:
    """R-134：队列中断（预算耗尽/异常）时把剩余排队行统一置 failed，避免永久「排队中…」。"""
    n = 0
    for _post_id, task_id in remaining:
        row = db.get(BackgroundTask, task_id)
        if row is not None and row.status in ("pending", "running"):
            row.status = "failed"
            row.error = reason[:2000]
            row.note = reason[:255]
            db.commit()
            publish(
                "task.update",
                {"id": task_id, "status": "failed", "progress": row.progress, "note": row.note, "error": row.error[:500]},
            )
            n += 1
    if n:
        log.warning("素材队列中断：%d 条排队任务已标记 failed（%s）", n, reason)
    return n


def _queue_light_card(db: Session, post_id: int) -> bool:
    """R-240 M8：判断该卡是否「轻卡」（无需下载/转写，或转写正处退避期）。

    只用于队列执行顺序（轻卡先完成，先看到卡片收尾），不改变任何处理结果；
    查询失败按重卡处理（保守）。
    """
    try:
        info = inspect_media(db, post_id=post_id)
    except Exception:  # noqa: BLE001
        return False
    if info.get("action") in ("skip", "cover"):
        return True
    if info.get("action") == "transcribe" and info.get("video_id"):
        try:
            from .ingest import asr_backoff_reason

            return bool(asr_backoff_reason(db, int(info["video_id"])))
        except Exception:  # noqa: BLE001
            return False
    return False


def _queue_post(
    db: Session, payload: dict, task: BackgroundTask, result: dict, cancel: threading.Event, with_media: bool,
) -> None:
    from .douyin_account_policy import resolve_data_policy
    from .platform_sync import sync_post_comments

    def update(pct: int, note: str) -> None:
        task.progress, task.note, task.status = pct, note[:255], "running"
        save(db, result)
        publish("task.update", {"id": task.id, "status": "running", "progress": pct, "note": note})

    update(12, "正在同步素材评论…")
    posts, _, _ = _target(db, payload)
    post = next(p for p in posts if p.id == payload["post_id"])
    item = result["posts"][0]
    account = get_visible_account(db, post.account_id)
    try:
        if resolve_data_policy(db, account).is_blocked:
            raise InvalidCredential()
        if cancel.is_set():
            raise BudgetExceeded()
        ensure_budget(db)
        with operation_stage("account", post.account_id):
            comments = sync_post_comments(db, post, limit=50, charge=True, account=account)
        result["comments"] = int(comments.get("added") or 0) + int(comments.get("updated") or 0)
        result["pool"] = int(comments.get("pool_added") or 0)
        item["comments"] = stage("updated")
    except Exception as exc:
        db.rollback()
        if isinstance(exc, BudgetExceeded):
            cancel.set()
        item["comments"] = failure(exc, "comments")
    save(db, result)
    if not with_media:
        return
    if cancel.is_set() and not has_post_cover(post):
        item["cover"] = failure(BudgetExceeded(), "cover")
    else:
        update(22, "正在保存平台封面…")
        _ensure_cover(db, result, item, post)
        if item["cover"]["reason_code"] == "budget_exhausted":
            cancel.set()
    if result["media_task_id"] != task.id:
        result["download"] = result["transcript"] = stage("skipped", "merged", "同合并作品由另一平台处理")
        return
    media = platform_media_task(db, {**payload, "queue": True, "task_id": task.id,
                                    "result": result, "budget_exhausted": cancel.is_set()}, update)
    result.update(media)
    if result["download"]["reason_code"] == "budget_exhausted":
        cancel.set()


@detail_scope()
def run_card_sync_queue(db: Session, items: list[tuple[int, int]], with_media: bool = True) -> dict:
    """按平台优先级选媒体负责人，轻卡先执行。回执按输入顺序逐帖返回。"""
    from .sync_pool import gather_media, new_cancel, session_factory

    order: list[tuple[int, int, int, str]] = []
    for post_id, task_id in items:
        posts, _, key = _scope(db, {"post_id": post_id})
        post = next((p for p in posts if p.id == post_id), None)
        priority = _PLATFORM_PRIORITY.index(post.platform) if post else 9
        order.append((priority, post_id, task_id, key))
    leaders: dict[str, int] = {}
    prepared: list[dict] = []
    for _, post_id, task_id, key in sorted(order):
        leader = leaders.setdefault(key, task_id)
        prepared.append({"post_id": post_id, "task_id": task_id, "media_task_id": leader,
                         "light": _queue_light_card(db, post_id)})
    prepared.sort(key=lambda item: not item["light"])
    cancel = new_cancel()
    new_session = session_factory(db)

    def one(entry: dict) -> dict:
        post_id, task_id = entry["post_id"], entry["task_id"]
        with new_session() as s:
            task = s.get(BackgroundTask, task_id)
            post = s.get(PlatformPost, post_id)
            if not task or not post:
                _fail_remaining(s, [(post_id, task_id)], "素材已不可用")
                return {}
            payload = {**task.payload_dict(), "post_id": post_id}
            item = _post_result(post)
            item.update(data=stage("updated"), comments=stage("pending"),
                        cover=stage("pending" if with_media else "not_requested"))
            result = {
                "post_id": post_id, "task_id": task_id, "media_task_id": entry["media_task_id"],
                "video_id": None, "posts": [item], "outcome": "running",
                "download": stage("pending" if with_media else "not_requested"),
                "transcript": stage("not_requested"),
            }
            try:
                _queue_post(s, payload, task, result, cancel, with_media)
            except Exception as exc:
                s.rollback()
                for field in ("comments", "cover"):
                    if item[field]["state"] in ("pending", "running"):
                        item[field] = failure(exc, field)
                if result["download"]["state"] in ("pending", "running"):
                    result["download"] = failure(exc, "download")
            _finish(result)
            task.status = "failed" if result["outcome"] == "failed" else "done"
            task.progress = 100
            task.note = result["message"]
            task.error = result["message"] if task.status == "failed" else ""
            save(s, result)
            publish("task.update", {"id": task_id, "status": task.status, "progress": 100, "note": task.note})
            if result["outcome"] in ("failed", "partial", "pending_check"):
                try:
                    push_notification(s, kind="card_sync", status="failed", title="素材同步未全部完成",
                                      message=result["message"], target="/videos")
                except Exception:
                    s.rollback()
            return result

    by_task: dict[int, dict] = {}
    for entry, value in gather_media(one, prepared):
        tid = entry["task_id"]
        if isinstance(value, dict) and value:
            by_task[tid] = value
        else:
            _fail_remaining(db, [(entry["post_id"], tid)], "素材任务中断，请核对结果")
    results = [by_task[tid] for _, tid in items if tid in by_task]
    stats: dict = {"items": results, "errors": len(items) - len(results),
                   "downloaded": 0, "reused": 0, "existing": 0, "transcribed": 0,
                   "skipped": 0, "comments": 0, "pool": 0, "cover_saved": 0,
                   "cover_existing": 0, "cover_failed": 0}
    for row in results:
        item = row["posts"][0]
        for name in ("comments", "pool", "transcribed"):
            stats[name] += int(row.get(name) or 0)
        state = row["download"]["state"]
        if state in ("downloaded", "reused", "existing"):
            stats[state] += 1
        if row["status"] in ("skip", "skipped"):
            stats["skipped"] += 1
        if any(p["state"] in ("failed", "pending_check") for p in (row["download"], row["transcript"], item["comments"])):
            stats["errors"] += 1
        cover_key = {"downloaded": "cover_saved", "existing": "cover_existing", "failed": "cover_failed"}
        if counter := cover_key.get(item["cover"]["state"]):
            stats[counter] += 1
    return stats
