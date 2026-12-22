"""R-285 找回账号后的定向刷新。任务只更新原账号的主页和最近作品，不触发媒体流水线。"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..core.timeutil import now
from ..models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostStat, SyncJob
from . import douyin_creator_sync as douyin
from . import platform_sync as sync
from .creator_service import get_visible_account, visible_accounts
from .douyin_account_policy import mark_invalid, resolve_data_policy
from .platform.base import DataSource, PostData
from .platform.budget import BudgetExceeded, charge_legacy, ensure_budget
from .platform.readings import POST_FIELDS, PROFILE_FIELDS, count_value, public_stats
from .platform.tikhub import TikHubClient
from .platform_assets import _ensure_account_avatar, ensure_post_cover
from .public_post import foreign_conflicts
from .outbound import operation_stage


class RestoreError(ValueError):
    """可以直接展示给作者的恢复失败原因。"""


def _save_post(db: Session, account: CreatorAccount, item: PostData, client: DataSource,
               *, public_list: bool) -> tuple[PlatformPost, bool]:
    post = sync._ensure_post(db, account, item, client, commit=False, metadata_only=True, public_list=public_list)
    incoming = {k: v for k in POST_FIELDS if (v := count_value(item.stats.get(k))) is not None}
    if not incoming:
        return post, False
    history = []
    if len(incoming) < len(POST_FIELDS):
        history = (db.query(PlatformPostStat).filter_by(post_id=post.id)
                   .order_by(PlatformPostStat.stat_date.desc()).all())
    values, marks = sync._merge_values(POST_FIELDS, incoming, history, account.platform)
    values["extra"] = {**item.stats.get("extra", {}), **marks}
    source = item.stats.get("source", "tikhub")
    if "plays" not in incoming and history and "plays" in values:
        source = history[0].source
    sync._write_stat(db, post, values, commit=False, source=source)
    return post, True


def _target(db: Session, payload: dict, account_id: int) -> CreatorAccount:
    owner_id = payload["owner_id"]
    account = (visible_accounts(db).join(Creator, CreatorAccount.creator_id == Creator.id)
               .filter(CreatorAccount.id == account_id, CreatorAccount.enabled.is_(True),
                       Creator.id == payload["creator_id"],
                       (Creator.kind == "owner") if payload["creator_id"] == owner_id
                       else (Creator.parent_id == owner_id) & (Creator.kind == "benchmark"))
               .populate_existing().first())
    if account is None:
        raise RestoreError("账号已隐藏、停用或归属变化，已停止同步")
    return account


def _latest(
    db: Session, account: CreatorAccount, client: DataSource, creator_mode: bool,
    before_request: Callable[[], None], warnings: list[str],
) -> list[PostData]:
    platform, uid = account.platform, account.platform_user_id
    seen: dict[str, PostData] = {}
    cursor = ""
    for _ in range(2):
        before_request()
        if isinstance(client, TikHubClient) and client.mode == "real":
            try:
                if creator_mode:
                    page, next_cursor = douyin.restore_creator_page(db, account, client, cursor)
                else:
                    page, next_cursor = client.fetch_post_page(platform, uid, sync.SYNC_TOP_N, cursor)
            except Exception as exc:
                if not seen or (creator_mode and douyin.is_auth_failure(exc)):
                    raise
                warnings.append("作品第二页获取失败，仅更新已取得的作品")
                break
        else:
            page = client.fetch_user_posts(platform, uid, sync.SYNC_TOP_N, account=account)
            next_cursor = ""
        charge_legacy(db, client)
        previous_count = len(seen)
        for item in page:
            pid = item.platform_post_id.strip()
            if pid and pid != "aid:" and len(pid) <= 200:
                item.platform_post_id = pid
                seen.setdefault(pid, item)
        if len(seen) >= sync.SYNC_TOP_N or len(seen) == previous_count or not next_cursor or next_cursor == cursor:
            break
        cursor = next_cursor
    return sorted(seen.values(), key=lambda p: p.publish_time or datetime.min, reverse=True)[:sync.SYNC_TOP_N]


def _fill_stats(
    db: Session, client: DataSource, account: CreatorAccount, posts: list[PostData],
    creator_mode: bool, before_request: Callable[[], None],
) -> None:
    platform = account.platform
    if isinstance(client, TikHubClient) and client.mode == "real" and platform == "douyin" and not creator_mode:
        for i in range(0, len(posts), 2):
            batch = posts[i:i + 2]
            before_request()
            try:
                raw = client.fetch_douyin_video_statistics([p.platform_post_id for p in batch])
                charge_legacy(db, client)
                index = douyin._stats_by_aweme(raw)
            except BudgetExceeded:
                raise
            except Exception:
                continue
            for post in batch:
                stats = public_stats(platform, index.get(post.platform_post_id, {}), statistics=True)
                if "plays" in stats:
                    post.stats["plays"] = stats["plays"]
                    post.stats["source"] = "tikhub_statistics"
                for key, value in stats.items():
                    post.stats.setdefault(key, value)
    for post in posts:
        needed = set(POST_FIELDS).difference(post.stats)
        if platform == "douyin" and not creator_mode:
            needed.discard("plays")  # 普通单帖详情拿不到播放量。
        if not needed:
            continue
        before_request()
        try:
            if isinstance(client, TikHubClient) and client.mode == "real":
                if creator_mode:
                    raw = client.fetch_douyin_creator_overview(
                        cookie=douyin._cookie(db, account.id, client), item_id=post.platform_post_id
                    )
                    detail = douyin.creator_readings(douyin._item(raw, post.platform_post_id))
                else:
                    detail = client._real_post_stats(platform, post.platform_post_id, restore=True)
            else:
                detail = client.fetch_post_stats(platform, post.platform_post_id, account)
            charge_legacy(db, client)
            for key in needed.intersection(detail):
                post.stats[key] = detail[key]
            if detail.get("extra"):
                post.stats.setdefault("extra", {}).update(detail["extra"])
        except BudgetExceeded:
            raise
        except Exception as exc:
            if creator_mode and douyin.is_auth_failure(exc):
                raise


def _refresh_account(db: Session, payload: dict, account_id: int, job: SyncJob) -> dict:
    account = _target(db, payload, account_id)
    policy = resolve_data_policy(db, account)
    if policy.is_blocked:
        raise RestoreError(policy.reason)
    if not account.platform_user_id:
        raise RestoreError("账号缺少平台用户 ID")
    platform = account.platform
    label = sync._PLATFORM_LABEL.get(platform, platform)
    client = sync.make_source(platform)
    account.sync_status = "running"
    db.commit()

    def before_request() -> None:
        _target(db, payload, account_id)
        ensure_budget(db)

    warnings: list[str] = []
    sync._job_progress(db, job.id, note=f"{label}：正在更新主页和最新作品", force=True)
    before_request()
    try:
        profile = client.fetch_profile(platform, account.platform_user_id, account)
        charge_legacy(db, client)
    except BudgetExceeded:
        raise
    except Exception:
        warnings.append("主页同步失败")
    else:
        _target(db, payload, account_id)
        avatar = _ensure_account_avatar(account, profile)
        if avatar:
            _target(db, payload, account_id)
        missing_home = sync._save_profile(db, account, profile)
        if missing_home:
            profile_names = dict(zip(PROFILE_FIELDS, ("粉丝", "累计获赞", "作品数", "关注数")))
            warnings.append("主页未取得" + "、".join(profile_names[k] for k in missing_home))
        if avatar:
            account.avatar_path = avatar
        db.commit()

    candidates = _latest(db, account, client, policy.is_creator, before_request, warnings)
    ids = [p.platform_post_id for p in candidates]
    others = foreign_conflicts(db, account, ids)
    if others:
        warnings.append(f"{len(others)} 条作品归属冲突")
    posts = [p for p in candidates if p.platform_post_id not in others]
    sync._job_progress(db, job.id, total=len(candidates), done=len(others), note=f"{label}：刷新 {len(posts)} 条作品", force=True)
    try:
        _fill_stats(db, client, account, posts, policy.is_creator, before_request)
    except BudgetExceeded:
        # 列表已取回的有效指标仍可更新，停止继续付费补查。
        warnings.append("预算不足，部分指标未补齐")
    updated = 0
    media_items: list[dict] = []
    missing: set[str] = set()
    for index, item in enumerate(posts, start=1):
        _target(db, payload, account_id)
        for attempt in range(2):
            try:
                with db.begin_nested():
                    post, saved = _save_post(db, account, item, client, public_list=not policy.is_creator)
                db.commit()
                if not post.library_hidden_at:
                    cover = ensure_post_cover(db, post)
                    media_items.append({"post_id": post.id, "account_id": account.id, "platform": platform,
                                        "data": {"state": "updated"}, "cover": cover})
                updated += int(saved)
                missing.update(set(POST_FIELDS).difference(item.stats))
                break
            except IntegrityError:
                if attempt:
                    warnings.append("作品写入冲突")
            except ValueError as exc:
                warnings.append("作品归属冲突" if str(exc) == "作品归属冲突" else "作品数据格式错误")
                break
        sync._job_progress(db, job.id, done=1, note=f"{label}：已处理 {index}/{len(posts)} 条")
    if any(item["cover"]["state"] in ("failed", "pending_check") for item in media_items):
        warnings.append("部分平台封面未保存")
    if missing:
        names = dict(zip(POST_FIELDS, ("播放", "点赞", "收藏", "分享", "评论")))
        warnings.append("部分作品未取得" + "、".join(names[k] for k in POST_FIELDS if k in missing))
    message = f"{label}：更新 {updated} 条作品" if candidates else f"{label}：暂无作品"
    if warnings:
        message += "，" + "，".join(warnings)
    failed = not updated and bool(candidates or "主页同步失败" in warnings)
    return {"account_id": account_id, "posts": updated, "failed": failed, "media_items": media_items,
            "partial": bool(warnings) and not failed, "message": message}


def restore_worker(db: Session, payload: dict, update: Callable[[int, str], None]) -> dict:
    job = sync._log_job(db, "restore", "daily", creator_id=payload["creator_id"], account_id=payload.get("account_id"))
    ids = payload["account_ids"]
    target = {"reason": "restore", "task_id": payload.get("task_id"), "account_ids": ids}
    job.stats = json.dumps(target)
    db.commit()
    accounts: list[dict[str, Any]] = []
    for index, aid in enumerate(ids):
        update(max(5, index * 100 // len(ids)), f"正在刷新第 {index + 1}/{len(ids)} 个账号")
        try:
            with operation_stage("account", aid):
                result = _refresh_account(db, payload, aid, job)
        except Exception as exc:
            db.rollback()
            account = get_visible_account(db, aid)
            if account and resolve_data_policy(db, account).is_creator and douyin.is_auth_failure(exc):
                message = "抖音创作者凭据失效，请更新后重试"
                mark_invalid(db, account, message, notify=True)
            elif isinstance(exc, BudgetExceeded) or isinstance(exc, RestoreError):
                message = str(exc)[:160]
            else:
                message = "平台同步失败，请稍后重试"
                sync.log.warning("恢复账号 %s 同步失败：%s", aid, type(exc).__name__)
            if account:
                message = f"{sync._PLATFORM_LABEL.get(account.platform, account.platform)}：{message}"
            result = {"account_id": aid, "posts": 0, "failed": True, "partial": False, "message": message}
        accounts.append(result)
        account = get_visible_account(db, aid)
        if account and account.creator_id == payload["creator_id"]:
            account.sync_status = "failed" if result["failed"] else "done"
            account.sync_message = result["message"]
            if not result["failed"]:
                account.last_sync_at = now()
        db.commit()
    stats = {
        **target, "accounts": accounts,
        "posts": sum(a["posts"] for a in accounts), "failed": sum(a["failed"] for a in accounts),
        "partial": sum(a["partial"] for a in accounts),
    }
    stats.update(sync.summarize(sync.job_items(db, payload["creator_id"], stats)))
    failed = stats["failed"] == len(ids)
    if (failed or stats["partial"] or stats["failed"]) and stats["outcome"] not in ("pending_check", "running"):
        stats["outcome"] = "failed" if failed else "partial"
    message = "；".join(a["message"] for a in accounts)
    sync._finish_job(db, job, message, stats, failed=failed)
    if failed:
        raise RuntimeError(message)
    return {**stats, "job_id": job.id, "message": message}
