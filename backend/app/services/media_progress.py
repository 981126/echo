"""同步的阶段回执和本次正在执行的媒体认领。"""
from __future__ import annotations

import errno
import json
import time

from sqlalchemy import text
from sqlalchemy.orm import Session

from ..models.task import BackgroundTask
from .media_downloader import ExpiredVideoURL
from .media_reuse import json_object
from .operations import OperationPending
from .platform.budget import BudgetExceeded
from .platform.tikhub import TikHubUnknownResult
from .transcription import TranscriptionError


class TargetChanged(ValueError):
    pass


class InvalidCredential(ValueError):
    pass


class NoVideo(ValueError):
    pass


def stage(state: str, code: str = "", reason: str = "", retryable: bool = False) -> dict:
    return {"state": state, "reason_code": code, "reason": reason, "retryable": retryable}


def failure(exc: Exception, part: str) -> dict:
    if isinstance(exc, (OperationPending, TikHubUnknownResult)) or (
        isinstance(exc, TranscriptionError) and "待核对" in str(exc)
    ):
        return stage("pending_check", "request_unknown", "请求结果待核对，请勿重复提交")
    if isinstance(exc, BudgetExceeded):
        return stage("failed", "budget_exhausted", "同步预算不足")
    if isinstance(exc, InvalidCredential):
        return stage("failed", "credential_invalid", "账号凭据失效，请先更新授权")
    if isinstance(exc, TargetChanged):
        return stage("failed", "ownership_conflict", "素材已隐藏、停用或归属发生变化")
    if isinstance(exc, NoVideo):
        return stage("skipped", "no_video", "纯图文作品，无视频")
    if isinstance(exc, ExpiredVideoURL):
        return stage("failed", "video_expired", "平台视频地址失效", True)
    if isinstance(exc, OSError):
        if exc.errno == errno.ENOSPC:
            return stage("failed", "disk_full", "磁盘空间不足", True)
        if exc.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            return stage("failed", "video_dir_denied", "视频目录读写权限不足", True)
        return stage("failed", "video_io_error", "视频文件读写失败", True)
    code, note = {
        "comments": ("comments_failed", "评论同步失败"),
        "cover": ("cover_missing", "封面保存失败"),
        "transcript": ("asr_failed", "自动转写失败，可在素材编辑页手动重试"),
    }.get(part, ("source_unavailable", "暂时无法下载视频"))
    return stage("failed", code, note, part in ("cover", "download"))


def outcome(result: dict) -> str:
    phases = [result[k] for k in ("download", "transcript") if k in result]
    phases += [p[k] for p in result.get("posts", []) for k in ("data", "comments", "cover")]
    states = {p["state"] for p in phases}
    if states.intersection({"pending", "running"}):
        return "running"
    if "pending_check" in states:
        return "pending_check"
    if states.intersection({"failed", "deferred"}):
        return "partial" if states.intersection({"updated", "downloaded", "existing", "reused", "done"}) else "failed"
    return "complete"


def save(db: Session, result: dict) -> None:
    if task_id := result.get("task_id"):
        row = db.get(BackgroundTask, task_id)
        if row is not None:
            row.result = json.dumps(result, ensure_ascii=False)
    db.commit()


def lock_media(db: Session, key: str) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": "media:" + key})


def claim(db: Session, result: dict, keys: list[str]) -> dict | None:
    """只等待已认领的运行中步骤。等待不占用事务，结束后由调用方重读自己的目标。"""
    if not result.get("task_id"):
        return None
    for key in sorted(set(keys)):
        lock_media(db, key)
    tasks = db.query(BackgroundTask).filter(
        BackgroundTask.kind.in_(("platform_media", "card_sync")),
        BackgroundTask.status == "running", BackgroundTask.id != result["task_id"],
    ).populate_existing()
    leader = next((task.id for task in tasks if set(json_object(task.result).get("_media_keys", ())).intersection(keys)), None)
    if not leader:
        result["_media_keys"] = keys
        save(db, result)
        return None
    result["_waiting"] = True
    save(db, result)
    deadline = time.monotonic() + 3600
    while time.monotonic() < deadline:
        row = db.get(BackgroundTask, leader, populate_existing=True)
        previous = json_object(row.result) if row else {}
        active = row and row.status == "running" and set(previous.get("_media_keys", ())).intersection(keys)
        db.commit()
        if not active:
            result.pop("_waiting", None)
            if not previous or set(previous.get("_media_keys", ())).intersection(keys):
                raise OperationPending("原任务中断，结果待核对")
            return previous
        time.sleep(0.25)
    raise OperationPending("原任务未返回，结果待核对")
