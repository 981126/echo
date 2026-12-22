"""平台数据接口（M13，R-027/R-028/R-029）：云端作品/指标/同步任务/预算/选题池/转素材。"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

from ..core.timeutil import today
from ..db import get_db
from ..models.hot_topic import TopicIdea
from ..models.platform import (
    Creator,
    CreatorAccount,
    CreatorAccountSnapshot,
    PlatformPost,
    PlatformPostStat,
    SyncJob,
)
from ..models.video import Video
from ..schemas.platform import MediaRetry, SyncRequest
from ..services.platform.details import detail_scope
from ..services.sync_results import card_item, job_items, remember_stages
from ..services.public_post import bound_platform_posts
from ..services.operations import OperationPending
from ..services.platform.budget import BudgetExceeded
from ..services.platform.tikhub import TikHubUnknownResult
from ..services.creator_service import (
    current_creator_id, get_current_creator, get_visible_account, get_visible_creator,
    visible_accounts, visible_creators,
)
from ..services.video_query import get_visible_video, library_posts, visible_platform_posts
from ..services.media_ensure import inspect_media, submit_media_task
from ..services.local_covers import referenced
from ..services.platform.base import make_source
from ..services.platform.budget import get_budget, set_budget
from ..services.platform_sync import (
    all_top15_worker,
    enqueue_all_top15_sync,
    run_sync,
    sync_items_batch,
    sync_local_video_metrics,
    sync_single_post,
    sync_work_posts,
)
from ..services.text_tags import strip_hashtags
from ..tasks import start_task

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


# ---------- 云端作品 ----------
@router.get("/posts")
def list_posts(
    creator_id: int = 0,
    account_id: int = 0,
    platform: str = "",
    kind: str = "",  # owner | benchmark
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(get_db),
):
    q = visible_platform_posts(db).join(CreatorAccount, CreatorAccount.id == PlatformPost.account_id)
    if creator_id:
        q = q.filter(CreatorAccount.creator_id == creator_id)
    elif kind:
        cids = [c.id for c in visible_creators(db).filter(Creator.kind == kind).all()]
        q = q.filter(CreatorAccount.creator_id.in_(cids)) if cids else q.filter(CreatorAccount.creator_id < 0)
    if account_id:
        q = q.filter(PlatformPost.account_id == account_id)
    if platform:
        q = q.filter(PlatformPost.platform == platform)
    from ..services.video_query import display_posts

    total = q.count()
    items = display_posts(
        q.order_by(PlatformPost.publish_time.desc().nullslast(), PlatformPost.id.desc()).offset(offset).limit(limit)
    )
    # 批量预取账号与最新统计，避免 N+1
    ids = [p.id for p in items]
    account_map = {
        a.id: (a, c) for a, c in db.query(CreatorAccount, Creator)
        .join(Creator, Creator.id == CreatorAccount.creator_id)
        .filter(CreatorAccount.id.in_({p.account_id for p in items}))
    }
    from ..services.works_service import latest_stats_map, post_item

    stat_map = latest_stats_map(db, ids)
    return {
        "total": total,
        "items": [
            post_item(db, p, account_map[p.account_id][0], stat_map.get(p.id), account_map[p.account_id][1])
            for p in items
        ],
    }


@router.post("/videos/{video_id}/bind-links", response_model=dict)
def bind_video_links(video_id: int, payload: dict, db: Session = Depends(get_db)):
    """R-036：编辑页按平台填写链接 → 解析并绑定各平台作品（支持三平台）。

    每个非空链接解析后：若平台作品表已有该作品则直接绑定（local_video_id），
    否则在素材原博主的该平台账号下创建占位作品再绑定。
    """
    from ..services.platform.tikhub import parse_post_id

    video = get_visible_video(db, video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    links = (payload or {}).get("links") or {}
    if not isinstance(links, dict):
        raise HTTPException(status_code=400, detail="links 格式错误")
    cid = video.creator_id
    if not cid:
        raise HTTPException(status_code=409, detail="素材缺少归属博主")
    bound: list[dict] = []
    errors: list[str] = []
    for platform in ("douyin", "bilibili", "xiaohongshu"):
        link = str(links.get(platform) or "").strip()
        if not link:
            continue
        parsed_platform, ext = parse_post_id(link)
        if not parsed_platform or not ext:
            errors.append(f"{platform} 链接无法解析")
            continue
        if parsed_platform != platform:
            errors.append(f"该链接是 {parsed_platform}，却填在了 {platform} 栏")
            continue
        matches = library_posts(db, cid).filter_by(platform=platform, platform_post_id=ext).all()
        if len(matches) > 1 or (matches and matches[0].local_video_id not in (None, video.id)):
            errors.append(f"{platform}：存在多个来源或已绑定其他素材")
            continue
        post = matches[0] if matches else None
        if post is None:
            if db.query(PlatformPost.id).filter_by(platform=platform, platform_post_id=ext).first():
                errors.append(f"{platform}：作品不可用或归属不符")
                continue
            accounts = visible_accounts(db).filter_by(creator_id=cid, platform=platform, enabled=True).limit(2).all()
            if len(accounts) != 1:
                errors.append(f"{platform}：请先确认该平台唯一可用账号")
                continue
            account = accounts[0]
            post = PlatformPost(
                account_id=account.id,
                platform=platform,
                platform_post_id=ext,
                title=video.title or "",
                raw="{}",
            )
            db.add(post)
            db.flush()
        post.local_video_id = video.id
        plats = json.loads(video.platforms or "[]") if isinstance(video.platforms, str) else (video.platforms or [])
        if platform not in plats:
            plats.append(platform)
            video.platforms = json.dumps(plats, ensure_ascii=False)
        if not (video.platform_post_id or "").strip():
            video.platform_post_id = f"{platform}:{ext}"
        bound.append({"platform": platform, "platform_post_id": ext})
    # 存在真实平台链接 => 已发布
    if bound:
        video.status = "published"
        from ..core.timeutil import now as _app_now

        if not video.published_at:
            video.published_at = _app_now()
    db.commit()
    if errors and not bound:
        raise HTTPException(status_code=400, detail="；".join(errors))
    _rename_media_after_bind(db, video)
    return {"ok": True, "bound": bound, "errors": errors}


def _read_comments(db: Session, post_id: int, limit: int = 50) -> list[dict]:
    """读本地评论：按点赞降序（同赞按新到旧），文本去重，最多 200 条供分页截断。"""
    from ..models.platform import PlatformPostComment

    rows = (
        db.query(PlatformPostComment)
        .filter(PlatformPostComment.post_id == post_id)
        .order_by(PlatformPostComment.likes.desc(), PlatformPostComment.id.desc())
        .all()
    )
    seen: set[str] = set()
    items: list[dict] = []
    for r in rows:
        if r.text in seen:
            continue
        seen.add(r.text)
        items.append({"text": r.text, "likes": int(r.likes or 0), "user_nick": r.user_nick or ""})
        if len(items) >= max(1, min(int(limit or 50), 200)):
            break
    return items


@router.post("/media/retry", response_model=dict)
def retry_media(payload: MediaRetry, db: Session = Depends(get_db)) -> dict:
    """只补选中的资源，重新核对素材归属与可用性。"""
    from ..services.douyin_account_policy import resolve_data_policy

    if payload.video_id:
        video = get_visible_video(db, payload.video_id)
        if not video:
            raise HTTPException(404, "素材不可见")
        posts = bound_platform_posts(db, video)
    elif payload.post_id:
        posts = library_posts(db).filter_by(id=payload.post_id).all()
    else:
        posts = library_posts(db).filter_by(work_id=payload.work_id).all()
    if not posts:
        raise HTTPException(404, "没有可用的平台来源")
    if payload.part == "video" and payload.post_id and posts[0].work_id:
        posts = library_posts(db).filter_by(work_id=posts[0].work_id).all()
    from ..services.media_ensure import retry_pending

    if retry_pending(db, posts, payload.part):
        raise HTTPException(409, "上次请求结果待核对，请先查看原任务")
    if all(resolve_data_policy(db, get_visible_account(db, p.account_id)).is_blocked for p in posts):
        raise HTTPException(409, "账号凭据失效，请先更新授权")
    return submit_media_task(db, **payload.model_dump(exclude_none=True))


@router.post("/works/{work_id}/sync", response_model=dict)
@detail_scope()
def sync_work(work_id: int, db: Session = Depends(get_db)):
    """云端合并作品卡「同步数据」（R-067/R-077）：同步全部平台帖指标+评论 Top50；缺视频/转写则补齐。"""
    if not library_posts(db).filter(PlatformPost.work_id == work_id).first():
        raise HTTPException(status_code=404, detail="云端作品不可见")
    try:
        res = sync_work_posts(db, work_id)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    res["media"] = submit_media_task(db, work_id=work_id)  # R-077
    return remember_stages(db, res)


@router.post("/posts/{post_id}/sync", response_model=dict)
@detail_scope()
def sync_post(post_id: int, db: Session = Depends(get_db)):
    """云端单条作品卡「同步数据」（R-067/R-077）：指标+评论 Top50；缺视频/转写则补齐。"""
    post = library_posts(db).filter(PlatformPost.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="云端作品不可见")
    try:
        res = sync_single_post(db, post_id)
    except (OperationPending, TikHubUnknownResult, BudgetExceeded) as exc:
        raise HTTPException(status_code=409, detail="平台预算不足" if isinstance(exc, BudgetExceeded) else "平台查询待核对") from exc
    except Exception as exc:
        from ..services.douyin_creator_sync import CredentialError

        if isinstance(exc, CredentialError):
            raise HTTPException(409, "账号凭据失效，请先更新授权") from exc
        db.rollback()
        res = {"ok": False, "message": "作品数据未更新，继续检查本地媒体", "media_items": [card_item(post, ok=False)]}
    res["media"] = submit_media_task(db, post_id=post_id)  # R-077
    return remember_stages(db, res)


@router.post("/posts/sync-batch", response_model=dict)
@detail_scope()
def sync_posts_batch(payload: dict, db: Session = Depends(get_db)):
    """素材库「批量数据同步」（R-244 v33）：多卡片一次请求。

    同账号抖音创作者作品合并成一次 overview（ids 批量 ≤20/次），评论 6 小时内复用；
    每张卡片仍按原逻辑提交媒体补齐任务。items: [{key, kind, type?, id}]
    """
    items = payload.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 20 or not all(isinstance(i, dict) for i in items):
        raise HTTPException(422, "每次请选择 1 至 20 张素材卡")
    try:
        return remember_stages(db, sync_items_batch(db, items))
    except OperationPending:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/posts/{post_id}/to-material", response_model=dict)
def post_to_material(post_id: int, db: Session = Depends(get_db)):
    """把云端作品转为原博主的本地素材（无视频文件时可后补上传）。"""
    post = library_posts(db).filter(PlatformPost.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="云端作品不存在")
    if post.local_video_id:
        return {"ok": True, "video_id": post.local_video_id}
    from ..services.works_service import posts_creator_id

    cid = posts_creator_id(db, [post])
    # R-225：若该帖已属于合并 work，素材的平台应包含全部成员平台
    if post.work_id:
        work_platforms = sorted(
            {p.platform for p in library_posts(db, cid).filter(PlatformPost.work_id == post.work_id).all() if p.platform}
        )
    else:
        work_platforms = [post.platform]
    video = Video(
        filename=f"__cloud__{post.id}",  # 无真实文件：占位名保证唯一（前端据此不显示转写）
        title=strip_hashtags(post.title or ""),
        creator_id=cid,
        platform_post_id=f"{post.platform}:{post.platform_post_id}",
        platforms=json.dumps(work_platforms, ensure_ascii=False),
        status="planned",
        work_id=post.work_id,
    )
    db.add(video)
    db.commit()
    db.refresh(video)
    post.local_video_id = video.id
    if post.work_id and video.work_id is None:
        video.work_id = post.work_id
    db.commit()
    return {"ok": True, "video_id": video.id, "video": {"id": video.id, "title": video.title}}


@router.post("/posts/{post_id}/comments/refresh", response_model=dict)
def refresh_post_comments(post_id: int, limit: int = 50, db: Session = Depends(get_db)):
    """点“加载评论”：实时调第三方拉取（点赞 Top50）→ 去重落库 → 返回（下次直接读本地）。"""
    import json as _json

    from ..services.platform_sync import _upsert_comments

    post = visible_platform_posts(db).filter(PlatformPost.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="云端作品不存在")
    acc = db.get(CreatorAccount, post.account_id)
    if acc is not None:
        from ..services.douyin_account_policy import resolve_data_policy

        policy = resolve_data_policy(db, acc)
        if policy.is_blocked:
            raise HTTPException(status_code=400, detail=policy.reason)
    raw = {}
    try:
        raw = _json.loads(post.raw or "{}") if isinstance(post.raw, str) else (post.raw or {})
    except _json.JSONDecodeError:
        raw = {}
    client = make_source(post.platform)
    want = max(1, min(int(limit or 50), 50))
    try:
        items = client.fetch_comments(post.platform, post.platform_post_id, want, acc, raw=raw)
    except Exception:  # noqa: BLE001
        items = []
    cres = _upsert_comments(db, post, items, limit=want)
    return {
        "post_id": post_id,
        "platform": post.platform,
        "items": _read_comments(db, post_id, 200),
        "added": cres["added"],
        "updated": cres["updated"],
    }


@router.get("/posts/{post_id}/comments", response_model=dict)
def post_comments(post_id: int, limit: int = 50, refresh: int = 0, db: Session = Depends(get_db)):
    """评论：默认读本地库（按点赞降序）；refresh=1 时实时调第三方（点赞 Top50）落库后再返回。"""
    import json as _json

    from ..services.platform_sync import _upsert_comments

    post = visible_platform_posts(db).filter(PlatformPost.id == post_id).first()
    if post is None:
        raise HTTPException(status_code=404, detail="云端作品不存在")
    if int(refresh or 0):
        acc = db.get(CreatorAccount, post.account_id)
        raw = {}
        try:
            raw = _json.loads(post.raw or "{}") if isinstance(post.raw, str) else (post.raw or {})
        except _json.JSONDecodeError:
            raw = {}
        try:
            client = make_source(post.platform)
            items = client.fetch_comments(post.platform, post.platform_post_id, 50, acc, raw=raw)
        except Exception:  # noqa: BLE001 拉取失败不阻断
            items = []
        _upsert_comments(db, post, items, limit=50)
    return {
        "post_id": post_id,
        "platform": post.platform,
        "items": _read_comments(db, post_id, limit),
    }



@router.get("/posts/{post_id}/stats", response_model=dict)
def post_stats_series(post_id: int, db: Session = Depends(get_db)):
    if not visible_platform_posts(db).filter(PlatformPost.id == post_id).first():
        raise HTTPException(status_code=404, detail="云端作品不存在")
    rows = (
        db.query(PlatformPostStat)
        .filter(PlatformPostStat.post_id == post_id)
        .order_by(PlatformPostStat.stat_date)
        .all()
    )
    return {
        "post_id": post_id,
        "series": [
            {
                "date": r.stat_date,
                "plays": r.plays,
                "likes": r.likes,
                "favorites": r.favorites,
                "shares": r.shares,
                "comments": r.comments,
            }
            for r in rows
        ],
    }


# ---------- 主页快照 ----------
@router.get("/accounts/{account_id}/snapshots")
def account_snapshots(account_id: int, db: Session = Depends(get_db)):
    if get_visible_account(db, account_id) is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    rows = (
        db.query(CreatorAccountSnapshot)
        .filter(CreatorAccountSnapshot.account_id == account_id)
        .order_by(CreatorAccountSnapshot.snapshot_date)
        .all()
    )
    return {
        "account_id": account_id,
        "items": [
            {
                "date": r.snapshot_date,
                "nickname": r.nickname,
                "followers": r.followers,
                "likes_total": r.likes_total,
                "posts_total": r.posts_total,
                "following": r.following,
            }
            for r in rows
        ],
    }


# ---------- 同步触发与任务 ----------
def _start_sync(payload: dict, scope: str = "daily"):
    def fn(db: Session, pl: dict):
        result = run_sync(
            db,
            scope=pl.get("scope", scope),
            account_id=pl.get("account_id"),
            creator_id=pl.get("creator_id"),
            top_n=pl.get("top_n"),
            with_media=(pl.get("scope", scope) == "daily"),  # R-085：前10条同步带视频下载+转写
        )
        # R-262：单账号/单博主同步时 run_sync 内部失败不抛异常（写进 accounts[].error）；
        # 全部账号失败（如 TikHub 402）→ 任务按失败上报，通知不再写「平台数据同步完成」。
        accounts = result.get("accounts") if isinstance(result, dict) else None
        errors = [a for a in (accounts or []) if isinstance(a, dict) and a.get("error")]
        if accounts and len(errors) == len(accounts):
            raise RuntimeError(str(result.get("message") or "同步失败"))
        return result

    return start_task("platform_sync", payload, fn)


@router.post("/sync", response_model=dict)
def trigger_sync(payload: SyncRequest, db: Session = Depends(get_db)):
    """手动同步：initial=首次全量；daily=最新 7 条（R-272/R-273）；weekly=对标每周；可限定 account/creator。"""
    creator_id = payload.creator_id
    if payload.reason == "restore" and not creator_id:
        raise HTTPException(status_code=422, detail="恢复同步必须指定原博主")
    if creator_id is not None and get_visible_creator(db, creator_id) is None:
        raise HTTPException(status_code=404, detail="博主不存在")
    if payload.account_id is not None:
        account = get_visible_account(db, payload.account_id)
        if account is None or (creator_id is not None and account.creator_id != creator_id):
            raise HTTPException(status_code=404, detail="账号不存在或归属不符")
        creator_id = account.creator_id
    if creator_id is None:
        owner = get_current_creator(db)
        if owner is None:
            raise HTTPException(status_code=400, detail="请先创建并切换到主博主")
        creator_id = owner.id
    # R-135：相同 scope/账号/博主的同步已在排队或执行中 → 拒绝重复入队（连点会重复拉 TikHub + 重复下载）
    from ..models.task import BackgroundTask

    for row in (
        db.query(BackgroundTask)
        .filter(BackgroundTask.kind == "platform_sync", BackgroundTask.status.in_(["pending", "running"]))
        .all()
    ):
        try:
            pl = json.loads(row.payload or "{}")
        except (TypeError, ValueError):
            continue
        if (
            pl.get("scope") == ("daily" if payload.reason == "restore" else payload.scope)
            and pl.get("account_id") == payload.account_id
            and (pl.get("creator_id") == creator_id or (payload.account_id and not pl.get("creator_id")))
        ):
            raise HTTPException(status_code=409, detail="相同的同步任务正在进行中，请稍候")
    if payload.reason == "restore":
        from ..services.platform_sync import start_restore_sync

        try:
            task_id = start_restore_sync(
                db, creator_id=creator_id, account_id=payload.account_id, retry_task_id=payload.retry_task_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if task_id is None:
            raise HTTPException(status_code=409, detail="没有可同步的启用账号")
        return {"task_id": task_id, "scope": "daily"}
    task_id = _start_sync(
        {
            "scope": payload.scope,
            "account_id": payload.account_id,
            "creator_id": creator_id,
            "top_n": payload.top_n,
        },
        scope=payload.scope,
    )
    return {"task_id": task_id, "scope": payload.scope}


@router.post("/sync-all", response_model=dict)
def trigger_sync_all(db: Session = Depends(get_db)):
    """R-162/R-272：一键同步当前主博主 + 其全部对标博主最新 7 条（手动入口口径）。

    点击后为每个博主入队一条任务并预置同步记录（前端所有卡片立即可见动画），
    由**一个后台消费者按队列顺序逐个消费**；运行中的博主跳过并汇总。完成后自动重新对标。
    """
    from ..models.task import BackgroundTask

    owner = get_current_creator(db)
    if owner is None:
        raise HTTPException(status_code=400, detail="请先创建并切换到主博主")
    for row in (
        db.query(BackgroundTask)
        .filter(BackgroundTask.kind == "platform_sync", BackgroundTask.status.in_(["pending", "running"]))
        .all()
    ):
        try:
            pl = json.loads(row.payload or "{}")
        except (TypeError, ValueError):
            continue
        if pl.get("scope") == "all_top15" and pl.get("owner_id") == owner.id:
            raise HTTPException(status_code=409, detail="全部博主同步任务正在进行中，请稍候")
    enq = enqueue_all_top15_sync(db, owner)
    if not enq["entries"]:
        detail = "没有可同步的博主（可能都在运行中或未配置账号）"
        if enq["skipped"]:
            # R-219：skipped 为结构化 [{creator_id, name, reason}]
            detail += "：" + "、".join(f"{s['name']}({s['reason']})" for s in enq["skipped"])
        raise HTTPException(status_code=400, detail=detail)
    task_id = start_task(
        "platform_sync",
        {"scope": "all_top15", "owner_id": owner.id, "entries": enq["entries"]},
        all_top15_worker,
    )
    return {"task_id": task_id, "creator_count": len(enq["entries"]), "skipped": enq["skipped"]}


@router.post("/backfill-plays", response_model=dict)
def trigger_backfill_plays(payload: dict | None = None, db: Session = Depends(get_db)):
    """R-270：手动触发对标账号播放量回补（批量 statistics；预算/冷却/暂停沿用后台任务）。"""
    from ..config import get_settings
    from ..services.douyin_creator_sync import metric_backfill_paused, peer_plays_worker
    from ..tasks import find_running_task

    owner = get_current_creator(db)
    if owner is None:
        raise HTTPException(status_code=400, detail="请先创建并切换到主博主")
    if metric_backfill_paused(db):
        raise HTTPException(status_code=400, detail="播放量回补已暂停（app_kv metric_backfill_paused=1）")
    body = payload or {}
    settings = get_settings()
    days = int(body.get("days", settings.metric_backfill_days))
    max_requests = int(body.get("max_requests", settings.metric_backfill_max_requests))
    plan = {
        "owner_id": owner.id, "days": days, "max_requests": max_requests,
        "per_account_limit": settings.metric_backfill_per_account, "concurrency": 3,
        "force": bool(body.get("force")),
    }
    running = find_running_task("peer_plays_backfill", plan)
    if running:
        return {"task_id": running, "dedup": True}
    if find_running_task("peer_plays_backfill", {"owner_id": owner.id}):
        raise HTTPException(status_code=409, detail="该博主正在补采另一范围的播放量")
    task_id = start_task("peer_plays_backfill", plan, peer_plays_worker)
    return {"task_id": task_id, "dedup": False, "days": days, "max_requests": max_requests}


@router.post("/videos/{video_id}/sync", response_model=dict)
@detail_scope()
def sync_video_data(video_id: int, db: Session = Depends(get_db)):
    """素材库本地卡"同步数据"（R-067/R-077）：同步绑定平台指标+评论 Top50；缺转写则自动补齐。

    未绑定平台帖时不再硬报错：有本地视频缺转写仍会触发转写（数据同步部分跳过）。
    """
    video = get_visible_video(db, video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    from ..services.douyin_creator_sync import CredentialError

    try:
        res = sync_local_video_metrics(db, video)
    except CredentialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        info = inspect_media(db, video_id=video.id)
        if info["action"] == "skip":  # 已完整则无需处理，维持原提示
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        res = {"message": "该素材未绑定平台作品，已跳过数据同步", "platforms": []}
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    res["media"] = submit_media_task(db, video_id=video.id)  # R-077
    return remember_stages(db, res)


@router.get("/jobs", response_model=dict)
def list_jobs(limit: int = 30, status: str = "", db: Session = Depends(get_db),
              job_id: int | None = None, creator_id: int | None = None) -> dict:
    q = db.query(SyncJob).filter(
        SyncJob.creator_id.is_(None) | SyncJob.creator_id.in_(visible_creators(db).with_entities(Creator.id)),
        SyncJob.account_id.is_(None) | SyncJob.account_id.in_(visible_accounts(db).with_entities(CreatorAccount.id)),
    )
    if job_id is not None:
        q = q.filter(SyncJob.id == job_id)
    if creator_id is not None:
        q = q.filter(SyncJob.creator_id == creator_id)
    if status:
        q = q.filter(SyncJob.status == status)
    rows = q.order_by(SyncJob.id.desc()).limit(max(1, min(limit, 200))).all()
    items = []
    for r in rows:
        stats = json.loads(r.stats or "{}")
        details = job_items(db, r.creator_id, stats) if job_id is not None else None
        for account in stats.get("accounts") or []:
            account.pop("media_items", None)
            account.pop("queue", None)
        items.append({
            "id": r.id, "job_type": r.job_type, "scope": r.scope, "status": r.status, "message": r.message,
            "stats": stats, "creator_id": r.creator_id, "account_id": r.account_id,
            "summary": stats.get("summary"), "outcome": stats.get("outcome"),
            "progress_done": r.progress_done or 0, "progress_total": r.progress_total or 0,
            "progress_note": r.progress_note or "",
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None,
            **({"media_items": details} if job_id is not None else {}),
        })
    return {"items": items}


# ---------- 预算 / 余额 ----------
@router.get("/budget", response_model=dict)
def budget(db: Session = Depends(get_db), refresh_balance: bool = False):
    """预算额度（本地 Kv，毫秒级）；余额查询第三方较慢，默认不阻塞页面，
    需要时显式 ?refresh_balance=true 再拉取。"""
    b = get_budget(db)
    bal = None
    if refresh_balance:
        try:
            bal = make_source().get_balance()
        except Exception:  # noqa: BLE001
            bal = {"mode": "unknown"}
    return {**b, "balance": bal}


@router.put("/budget", response_model=dict)
def update_budget(payload: dict, db: Session = Depends(get_db)):
    try:
        limit = int(payload.get("limit") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="limit 必须为数字") from exc
    return set_budget(db, limit)


# ---------- 选题池（R-028） ----------
@router.get("/topic-pool")
def topic_pool(date: str = "", db: Session = Depends(get_db)):
    from ..services import ideas_service, topic_evidence

    key = date or today().isoformat()
    cid = current_creator_id(db)
    if not cid:
        return {"date": key, "total": 0, "items": []}
    profile = ideas_service.persona_profile(db, cid)
    rows = topic_evidence.comments(db, cid, profile, topic_evidence.counts(), day=key)
    return {"date": key, "total": len(rows), "items": ideas_service.annotate_items(db, rows, profile)}


@router.post("/topic-pool/{idea_id}/generate", response_model=dict)
def generate_from_idea(idea_id: int, db: Session = Depends(get_db)):
    """从选题池灵感进入统一异步普通生成链路。"""
    idea = db.get(TopicIdea, idea_id)
    owner = current_creator_id(db)
    if not owner:
        raise HTTPException(status_code=400, detail="请先选择当前主博主")
    if idea is None or idea.creator_id != owner:
        raise HTTPException(status_code=404, detail="选题灵感不存在")
    if not idea.title.strip():
        raise HTTPException(status_code=400, detail="选题不能为空")
    from ..services import draft_flow, topic_evidence

    topic_evidence.resolve_topic_source(db, owner, f"comment:{idea.id}")
    task_id, draft_id, run_id = draft_flow.start_generation(
        db, idea.title, duration_source=("topic_pool", idea.id), owner_id=owner,
    )
    idea.used = True
    db.commit()
    return {"ok": True, "task_id": task_id, "draft_id": draft_id, "run_id": run_id}


@router.delete("/topic-pool/{idea_id}", response_model=dict)
def dismiss_idea(idea_id: int, db: Session = Depends(get_db)):
    idea = db.get(TopicIdea, idea_id, with_for_update=True, populate_existing=True)
    if idea is None or not idea.creator_id or idea.creator_id != current_creator_id(db):
        raise HTTPException(status_code=404, detail="选题灵感不存在")
    idea.used = True
    db.commit()
    return {"ok": True}


@router.get("/creator-summary")
def creator_summary(db: Session = Depends(get_db)):
    """复盘/博主页"我 vs 对标"汇总（粉丝/作品数/互动中位数/爆款率，基于最新快照与统计）。

    R-241：原实现每 creator/账号/帖子逐条查询（实测 703 条 SQL / 380ms）→ 改为 5 条批量
    SQL（创作者、账号、DISTINCT ON 最新快照、ROW_NUMBER 各账号最近 50 帖、DISTINCT ON
    最新统计），Python 聚合算法与输出结构/排序完全不变。
    """
    creators = visible_creators(db).order_by(Creator.id).all()
    # 与原实现同口径：不显式排序（PG 堆序遍历），按 creator 分组后保持原相对顺序
    accounts = visible_accounts(db).all()
    accounts_by_creator: dict[int, list[CreatorAccount]] = {}
    for account in accounts:
        accounts_by_creator.setdefault(account.creator_id, []).append(account)
    account_ids = [account.id for account in accounts]

    snap_by_account: dict[int, CreatorAccountSnapshot] = {}
    posts_by_account: dict[int, list[int]] = {}
    stat_by_post: dict[int, PlatformPostStat] = {}
    if account_ids:
        for row_snap in (
            db.query(CreatorAccountSnapshot)
            .filter(CreatorAccountSnapshot.account_id.in_(account_ids))
            .distinct(CreatorAccountSnapshot.account_id)
            .order_by(CreatorAccountSnapshot.account_id, CreatorAccountSnapshot.snapshot_date.desc())
            .all()
        ):
            snap_by_account.setdefault(row_snap.account_id, row_snap)  # DESC 序首个即最新
        numbered = (
            db.query(
                PlatformPost.account_id.label("account_id"),
                PlatformPost.id.label("post_id"),
                func.row_number()
                .over(
                    partition_by=PlatformPost.account_id,
                    # R-241 复核：publish_time 相同（含 NULL）时用 id 兜底，保证 rn/前50 确定性
                    order_by=(PlatformPost.publish_time.desc(), PlatformPost.id.desc()),
                )
                .label("rn"),
            )
            .filter(PlatformPost.account_id.in_(account_ids))
            .subquery()
        )
        post_rows = (
            db.query(numbered.c.account_id, numbered.c.post_id)
            .filter(numbered.c.rn <= 50)
            .all()
        )
        post_ids: list[int] = []
        for account_id, post_id in post_rows:
            posts_by_account.setdefault(account_id, []).append(post_id)
            post_ids.append(post_id)
        if post_ids:
            for row_stat in (
                db.query(PlatformPostStat)
                .filter(PlatformPostStat.post_id.in_(post_ids))
                .distinct(PlatformPostStat.post_id)
                .order_by(PlatformPostStat.post_id, PlatformPostStat.stat_date.desc())
                .all()
            ):
                stat_by_post.setdefault(row_stat.post_id, row_stat)  # DESC 序首个即最新

    out = []
    for c in creators:
        totals = {"followers": 0, "posts": 0, "plays": 0, "likes": 0, "favorites": 0, "comments": 0}
        account_info = []
        for a in accounts_by_creator.get(c.id, []):
            snap = snap_by_account.get(a.id)
            post_id_list = posts_by_account.get(a.id, [])
            stats = [stat_by_post[pid] for pid in post_id_list if pid in stat_by_post]
            followers = snap.followers if snap else 0
            plays_list = [s.plays for s in stats]
            med_plays = sorted(plays_list)[len(plays_list) // 2] if plays_list else 0
            hot_count = sum(1 for s in stats if s.plays >= 100000)
            totals["followers"] += followers
            totals["posts"] += len(stats) or len(post_id_list)
            totals["plays"] += sum(plays_list)
            totals["likes"] += sum(s.likes for s in stats)
            totals["favorites"] += sum(s.favorites for s in stats)
            totals["comments"] += sum(s.comments for s in stats)
            account_info.append(
                {
                    "platform": a.platform,
                    "nickname": snap.nickname if snap else a.nickname,
                    "followers": followers,
                    "posts": len(post_id_list),
                    "median_plays": med_plays,
                    "hot_posts": hot_count,
                }
            )
        out.append(
            {
                "creator": {"id": c.id, "kind": c.kind, "parent_id": c.parent_id, "name": c.name, "is_current": c.is_current},
                "totals": totals,
                "accounts": account_info,
            }
        )
    return {"items": out}


def _rename_media_after_bind(db: Session, video: Video) -> None:
    """绑定平台后，把已存在的本地视频/封面补成「平台-主标题-视频/封面」。"""
    try:
        from ..services.media_naming import media_stem, rename_to
        import json as _json

        plats = _json.loads(video.platforms or "[]") if isinstance(video.platforms, str) else (video.platforms or [])
        plat = plats[0] if plats else ""
        if not plat or not video.title:
            return
        from ..config import get_settings as _gs

        settings = _gs()
        if video.filename and not video.filename.startswith("__cloud__"):
            old = settings.videos_dir / video.filename
            if old.exists():
                video.filename = rename_to(old, media_stem(plat, video.title, "视频"))
        if video.cover_path and not video.cover_path.startswith("avatar_") and not referenced(db, video.cover_path, video.id):
            old = settings.covers_dir / video.cover_path
            if old.exists():
                video.cover_path = rename_to(old, media_stem(plat, video.title, "封面"))
        db.commit()
    except Exception:  # noqa: BLE001 改名失败不影响绑定
        db.rollback()
