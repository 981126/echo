"""将同一次同步的逐帖任务与数据结果按平台作品对齐。"""
from __future__ import annotations

import json
from collections import Counter

from sqlalchemy.orm import Session

from ..models.platform import Creator, CreatorAccount, PlatformPost
from ..models.task import BackgroundTask
from .creator_service import visible_accounts
from .media_progress import stage
from .media_reuse import json_object
from .video_query import library_posts


def card_item(post: PlatformPost, *, ok: bool = True, comments: dict | None = None) -> dict:
    return {
        "post_id": post.id, "account_id": post.account_id, "platform": post.platform, "title": post.title,
        "data": stage("updated") if ok else stage("failed", "data_failed", "作品数据未更新"),
        "comments": comments or stage("not_requested"),
    }


def remember_stages(db: Session, response: dict) -> dict:
    """批量时媒体可能先完成，单独保存本轮指标和评论，避免覆盖工作线程正在更新的 result。"""
    stages = {}
    for item in response.get("items", [response]):
        media = item.get("media") or {}
        if media.get("status") == "started" and media.get("task_id") and item.get("media_items"):
            stages[media["task_id"]] = [
                {key: p[key] for key in ("post_id", "data", "comments")} for p in item["media_items"]
            ]
    if stages:
        for task in db.query(BackgroundTask).filter(BackgroundTask.id.in_(stages), BackgroundTask.kind == "platform_media"):
            task.payload = json.dumps({**task.payload_dict(), "sync_stages": stages[task.id]}, ensure_ascii=False)
        db.commit()
    return response


def job_items(db: Session, creator_id: int | None, stats: dict) -> list[dict]:
    """只补查当前可见作品。运行中读任务最新进度，结束后保留原任务阶段结果。"""
    accounts = sorted(stats.get("accounts") or [], key=lambda a: a.get("account_id") or 0)
    if not accounts:
        return []
    allowed = visible_accounts(db).filter(CreatorAccount.enabled.is_(True))
    if creator_id:
        allowed = allowed.filter(CreatorAccount.creator_id == creator_id)
    ids = {row.id for row in allowed.with_entities(CreatorAccount.id)}
    rows: list[dict] = []
    for acc in accounts:
        aid = acc.get("account_id")
        if aid not in ids:
            continue
        rows.extend(acc.get("media_items") or [])
        for pid, tid in acc.get("queue") or []:
            rows.append({"account_id": aid, "post_id": pid, "task_id": tid})
        if acc.get("hidden"):
            rows.append({"account_id": aid, "platform": acc.get("platform"),
                         "data": stage("skipped", "hidden", f"已隐藏 {acc['hidden']} 条")})
        if acc.get("error") or acc.get("skipped"):
            rows.append({"account_id": aid, "platform": acc.get("platform"),
                         "data": stage("failed", "account_failed", acc.get("reason") or "账号同步失败")})
    post_ids = {row["post_id"] for row in rows if row.get("post_id")}
    posts = {p.id: p for p in library_posts(db, creator_id).filter(PlatformPost.id.in_(post_ids))
             .with_entities(PlatformPost.id, PlatformPost.title, PlatformPost.platform, PlatformPost.account_id)}
    task_ids = {row["task_id"] for row in rows if row.get("task_id")}
    tasks = {t.id: t for t in db.query(BackgroundTask).filter(BackgroundTask.id.in_(task_ids))} if task_ids else {}
    items: list[dict] = []
    for row in rows:
        if not row.get("post_id"):
            items.append(row)
            continue
        post = posts.get(row["post_id"])
        if not post or row["account_id"] != post.account_id:
            continue
        item = {**row, "title": post.title, "platform": post.platform}
        task = tasks.get(row.get("task_id") or 0)
        if task:
            result = json_object(task.result)
            detail: dict = next((p for p in result.get("posts", []) if p.get("post_id") == post.id), {})
            fallback = stage(task.status) if task.status in ("pending", "running") else stage(
                "failed", "interrupted", "任务未完成") if task.status == "failed" else stage("not_requested")
            item["data"] = detail.get("data") or stage("updated")
            for name in ("comments", "cover"):
                item[name] = detail.get(name) or fallback
            for name in ("download", "transcript"):
                item[name] = result.get(name) or fallback
            item["media_task_id"] = result.get("media_task_id") or task.id
        items.append(item)
    return items


def summarize(items: list[dict]) -> dict:
    summary: dict[str, dict] = {}
    all_states: set[str] = set()
    conflict = any((r.get("data") or {}).get("reason_code") == "ownership_conflict" for r in items)
    for field, key in (("data", "posts"), ("download", "video"), ("transcript", "transcript"), ("cover", "cover"),
                       ("comments", "comments")):
        counts: Counter[str] = Counter()
        for item in items:
            phase = item.get(field) or {}
            if not phase or phase.get("state") == "not_requested" or phase.get("reason_code") == "merged":
                continue
            if field in ("download", "transcript") and item.get("media_task_id") != item.get("task_id"):
                continue
            counts[phase["state"]] += 1
        summary[key] = {"total": sum(counts.values()), **counts}
        all_states.update(counts)
    if all_states & {"pending", "running"}:
        outcome = "running"
    elif "pending_check" in all_states:
        outcome = "pending_check"
    elif conflict or all_states & {"failed", "deferred"}:
        outcome = "partial" if all_states & {"updated", "downloaded", "done", "existing", "reused"} else "failed"
    else:
        outcome = "complete" if items else "empty"
    return {"summary": summary, "outcome": outcome}


def summary_message(summary: dict) -> str:
    video, cover = summary["video"], summary["cover"]
    parts = []
    if video["total"] and video.get("failed") == video["total"] and summary["posts"].get("updated"):
        parts.append("数据已更新，视频下载全部失败")
    if video["total"]:
        parts.append(f"视频新下载 {video.get('downloaded', 0)}、复用 {video.get('reused', 0)}、"
                     f"已有 {video.get('existing', 0)}、失败 {video.get('failed', 0)}")
    if cover["total"]:
        saved = cover.get("downloaded", 0) + cover.get("existing", 0)
        parts.append(f"平台封面 {saved}/{cover['total']}")
    return "，".join(parts)


def visible_tasks(db: Session, tasks: list[BackgroundTask]) -> list[BackgroundTask]:
    """按批核实任务目标。独立素材看视频，平台任务要求原成员仍属同一可见范围。"""
    from ..models.video import Video
    from .creator_service import visible_creators
    from .video_query import visible_videos_query

    targets = {t.id: t.payload_dict() for t in tasks if t.kind in ("platform_sync", "platform_media", "card_sync")}
    if not targets:
        return tasks
    owners = {r.id for r in visible_creators(db).with_entities(Creator.id)}
    accounts = {r.id for r in visible_accounts(db).filter_by(enabled=True).with_entities(CreatorAccount.id)}
    ids = {pid for p in targets.values() for pid in [p.get("post_id"), *(p.get("source_ids") or [])] if pid}
    visible = (library_posts(db).join(CreatorAccount, PlatformPost.account_id == CreatorAccount.id)
               .filter(PlatformPost.id.in_(ids)).with_entities(PlatformPost.id, CreatorAccount.creator_id))
    post_owners = {pid: owner for pid, owner in visible} if ids else {}
    vids = {p["video_id"] for p in targets.values() if p.get("video_id") and not p.get("source_ids")}
    visible_video_ids = {r.id for r in visible_videos_query(db, resolve_current=False).filter(Video.id.in_(vids))
                         .with_entities(Video.id)} if vids else set()

    def allowed(p: dict) -> bool:
        owner = p.get("creator_id") or p.get("owner_id")
        if owner and owner not in owners:
            return False
        if p.get("account_id") and p["account_id"] not in accounts:
            return False
        if p.get("video_id") and not p.get("source_ids") and p["video_id"] not in visible_video_ids:
            return False
        return all(pid in post_owners and (not owner or post_owners[pid] == owner)
                   for pid in [p.get("post_id"), *(p.get("source_ids") or [])] if pid)

    return [t for t in tasks if t.id not in targets or allowed(targets[t.id])]
