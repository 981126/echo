"""后台任务运行器：DB 任务表 + 后台线程；任务结束自动写入通知（R-019）。"""

from __future__ import annotations

import inspect
import json
import threading
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from .db import SessionLocal, write_session
from .services.operations import WriteSession, current_operation, operation_context
from .core.log import get_logger
from .core.task_meta import KIND_LABELS, target as task_target
from .models.notification import Notification
from .models.task import BackgroundTask
from .services.events import publish

log = get_logger("tasks")


def _target(kind: str, payload: dict, result) -> str:
    return task_target(kind, payload, result)


def _notify(db, *, kind: str, payload: dict, status: str, result=None, error: str = "") -> None:
    label = KIND_LABELS.get(kind, kind)
    result_status = str(result.get("status") or "") if isinstance(result, dict) else ""
    # R-275：作者改稿学习在没有可学内容（删除/归档未改过的稿、无评价）时返回 skipped，
    # 这类空跑不发「作者改稿学习完成」通知，避免删除草稿后通知台刷无效消息。
    if status == "done" and kind == "daily_pipeline" and result_status == "running":
        return
    if status == "done" and kind == "generation_feedback":
        created = int(result.get("created") or 0) if isinstance(result, dict) else 0
        if not created:
            return
    outcome = result.get("outcome") if isinstance(result, dict) else None
    if kind in ("platform_media", "platform_sync", "platform_sync_all") and outcome in ("partial", "failed", "pending_check"):
        status = "failed"
        title = label + {"failed": "失败", "partial": "部分完成", "pending_check": "待核对"}[outcome]
        message = str(result.get("message") or title)[:240]
    elif status == "done" and result_status in {"needs_input", "needs_review"}:
        title = f"{label}待补充" if result_status == "needs_input" else f"{label}待作者修改"
        message = str(result.get("message") or title)[:240]
    elif status == "done":
        title = f"{label}完成"
        message = title
        if isinstance(result, dict) and result.get("title"):
            message = f"{title}：{result['title']}"
        elif isinstance(result, dict) and result.get("message"):
            message = f"{title}：{result['message']}"
    else:
        title = f"{label}失败"
        message = f"{title}：{(error or '未知错误')[:200]}"
    nt = Notification(
        kind=kind,
        status=status,
        title=title,
        message=message,
        target=_target(kind, payload, result),
    )
    db.add(nt)
    db.commit()
    db.refresh(nt)
    publish("notification.new", {"id": nt.id, "kind": nt.kind, "status": nt.status, "title": nt.title, "message": nt.message, "target": nt.target or ""})


def push_notification(db, *, kind: str, status: str, title: str, message: str, target: str = "") -> None:
    """统一通知写入（R-061 B 二期：避免各处手拼 Notification）；写后广播（R-087）。"""
    nt = Notification(kind=kind, status=status, title=title, message=message, target=target)
    db.add(nt)
    db.commit()
    db.refresh(nt)
    publish("notification.new", {"id": nt.id, "kind": nt.kind, "status": nt.status, "title": nt.title, "message": nt.message, "target": nt.target or ""})


def find_running_task(kind: str, payload_match: dict | None = None) -> int | None:
    """同 kind（可选 payload 字段匹配）的 pending/running 任务 id，用于防重复入队（R-202）。"""
    db = SessionLocal()
    try:
        rows = (
            db.query(BackgroundTask)
            .filter(
                BackgroundTask.kind == kind,
                BackgroundTask.status.in_(["pending", "running"]),
            )
            .order_by(BackgroundTask.id.desc())
            .all()
        )
        for row in rows:
            if not payload_match:
                return row.id
            pd = row.payload_dict()
            if all(str(pd.get(k)) == str(v) for k, v in payload_match.items()):
                return row.id
        return None
    finally:
        db.close()


# R-241：同 kind + payload 完全相同的 pending/running 任务直接复用（防双击/重试重复造任务）。
# 与 `find_running_task`（入口自选 payload 子集匹配）互补；这里用于 start_task 的默认去重。
def find_running_payload(kind: str, payload: dict, *, session: Session | None = None) -> int | None:
    """同 kind 且 payload 完全相等的 pending/running 任务 id（无则 None）。"""
    db = session or SessionLocal()
    try:
        rows = (
            db.query(BackgroundTask)
            .filter(BackgroundTask.kind == kind, BackgroundTask.status.in_(["pending", "running"]))
            .order_by(BackgroundTask.id.desc())
            .all()
        )
        for row in rows:
            if row.payload_dict() == payload:
                return row.id
        return None
    finally:
        if session is None:
            db.close()


# R-241：后台任务全局并发上限（超出任务保持 pending 排队，不丢任务）。
# 用懒初始化：测试可把 `_TASK_SLOTS` 替换成小信号量验证排队行为。
_TASK_SLOTS: threading.BoundedSemaphore | None = None
_TASK_SLOTS_LOCK = threading.Lock()


def _task_slots() -> threading.BoundedSemaphore:
    global _TASK_SLOTS
    if _TASK_SLOTS is None:
        with _TASK_SLOTS_LOCK:
            if _TASK_SLOTS is None:
                from .config import get_settings

                limit = max(1, int(getattr(get_settings(), "max_parallel_tasks", 8) or 8))
                _TASK_SLOTS = threading.BoundedSemaphore(limit)
    return _TASK_SLOTS


def start_task(kind: str, payload: dict, fn, *, dedupe: bool = True, session: Session | None = None) -> int:
    """创建后台任务并启动 daemon 线程；`dedupe=True`（默认）时同 kind+payload 运行中任务直接复用。"""
    from .core.log import get_logger

    log = get_logger("tasks")
    unit = write_session.get()
    if isinstance(unit, WriteSession) and session is None:
        session = unit
    db = session or SessionLocal()
    try:
        if dedupe:
            # 锁与任务行同事务释放；外层推迟提交或另一个进程入队时也不会穿透。
            identity = json.dumps([kind, payload], sort_keys=True, ensure_ascii=False)
            db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"), {"identity": identity})
            existing = find_running_payload(kind, payload, session=db)
            if existing is not None:
                log.info("任务去重：复用运行中的 %s task_id=%s", kind, existing)
                return existing
        task = BackgroundTask(kind=kind, payload=json.dumps(payload, ensure_ascii=False))
        db.add(task)
        db.flush()
        task_id = task.id
        if kind == "douyin_review_analyze" and session is not None:
            from .models.video_review import VideoReview
            db.query(VideoReview).filter_by(id=payload["review_id"]).update({"task_id":task_id})
            if payload.get("media_task_id"):
                task.note = "等待本片转写完成"
        db.commit()
    finally:
        if session is None:
            db.close()
    from .services.platform.details import current_details, detail_scope

    op = current_operation()
    details = current_details.get()

    def worker() -> None:
        with operation_context(op), detail_scope(details):
            _run_worker(task_id, kind, payload, fn)

    thread = threading.Thread(target=worker, daemon=True)
    def dispatch() -> None:
        try:
            thread.start()
        except RuntimeError:
            log.exception("后台任务派发失败 task_id=%s", task_id)
            with SessionLocal.begin() as check:
                check.query(BackgroundTask).filter_by(id=task_id, status="pending").update(
                    {"status": "failed", "error": "后台任务未能启动，请核对后重试"}
                )

    if isinstance(session, WriteSession):
        session.after_commit.append(dispatch)
    else:
        dispatch()
    return task_id


def _run_worker(task_id: int, kind: str, payload: dict, fn: Callable[..., Any]) -> None:
    from .core.log import get_logger

    log = get_logger("tasks")
    # R-282：依赖结束前不占任务执行槽，也不持有数据库连接。
    if kind == "douyin_review_analyze" and payload.get("media_task_id"):
        while True:
            with SessionLocal() as waiting:
                dependency = waiting.get(BackgroundTask, payload["media_task_id"])
                if dependency is None or dependency.status not in ("pending", "running"):
                    break
            time.sleep(1)
    slots = _task_slots()
    wait_started = time.monotonic()
    # 数据库会话创建或关闭失败时也要归还名额，否则并发上限会逐步耗尽。
    with slots:
        waited = time.monotonic() - wait_started
        if waited > 1.0:
            log.info("任务排队 %.1fs 后开始执行（kind=%s task_id=%s）", waited, kind, task_id)
        with SessionLocal() as db:
            _execute_task(db, task_id, kind, payload, fn)


def _execute_task(db: Session, task_id: int, kind: str, payload: dict, fn: Callable[..., Any]) -> None:
    def _emit(status: str, progress: int, note: str, error: str = "") -> None:
        """广播任务状态（R-202：带 kind/label/target，顶栏「进行中」指示器直接消费）。"""
        data = {
            "id": task_id,
            "kind": kind,
            "label": KIND_LABELS.get(kind, kind),
            "target": task_target(kind, payload, None),
            "status": status,
            "progress": progress,
            "note": note or "",
            "payload": ({k: v for k, v in payload.items() if k in ("post_id", "work_id", "video_id", "creator_id", "part")}
                        if kind == "platform_media" else payload),
        }
        if error:
            data["error"] = error
        try:
            publish("task.update", data)
        except Exception:  # noqa: BLE001
            log.exception("进度广播失败 task_id=%s", task_id)

    def _update(pct: int | None = None, note: str = "") -> None:
        """任务函数（三参签名 fn(db,payload,update)）实时回写进度/阶段说明（R-081）。"""
        task = db.get(BackgroundTask, task_id)
        if task is None:
            return
        if pct is not None:
            task.progress = max(0, min(100, int(pct)))
        if note:
            task.note = note[:255]
        db.commit()
        _emit(task.status, task.progress, task.note or "")

    try:
        task = db.get(BackgroundTask, task_id, with_for_update=True)
        if task is None or task.status != "pending":
            return
        task.status = "running"
        task.progress = 5
        db.commit()
        _emit("running", task.progress, task.note or "")
        if kind in ("benchmark_rewrite", "draft_discuss", "platform_media") or (
            kind == "platform_sync" and payload.get("reason") == "restore"
        ):
            payload = {**payload, "task_id": task_id}
        params = inspect.signature(fn).parameters
        if len(params) >= 3:
            result = fn(db, payload, _update)
        else:
            result = fn(db, payload)
        task = db.get(BackgroundTask, task_id)
        if task is not None:
            task.status = "done"
            task.progress = 100
            task.note = "完成"
            if kind in ("platform_media", "platform_sync", "platform_sync_all") and isinstance(result, dict):
                task.note = str(result.get("message") or "完成")[:255]
                if result.get("outcome") == "failed":
                    task.status = "failed"
                    task.error = task.note
            if kind == "generate_draft" and isinstance(result, dict):
                task.note = {"needs_input": "待补充", "needs_review": "待作者修改"}.get(str(result.get("status")), "完成")
            if result is not None:
                try:
                    task.result = json.dumps(result, ensure_ascii=False)
                except (TypeError, ValueError):
                    task.result = str(result)
            db.commit()
            _emit(task.status, 100, task.note, task.error)
        try:
            _notify(db, kind=kind, payload=payload, status="done", result=result)
        except Exception:  # noqa: BLE001
            db.rollback()
            log.exception("任务已完成，通知失败 task_id=%s", task_id)
        if kind == "import_video":
            try:
                _maybe_extract_author_assets(payload)
            except Exception:  # noqa: BLE001
                log.exception("转写已完成，后续整理失败 task_id=%s", task_id)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        log.exception("后台任务失败 kind=%s task_id=%s", kind, task_id)
        task = db.get(BackgroundTask, task_id)
        if task is not None:
            task.status = "failed"
            task.error = str(exc)[:2000]
            db.commit()
            _emit("failed", task.progress, task.note or "", error=task.error[:500])
        try:
            _notify(db, kind=kind, payload=payload, status="failed", error=str(exc))
        except Exception:  # noqa: BLE001 R-133：通知失败不得影响终态（否则会把已成功的任务改判 failed）
            db.rollback()
            log.exception("后台任务失败通知写入失败 task_id=%s", task_id)


def _maybe_extract_author_assets(payload: dict) -> None:
    """ASR 入库后异步整理作者资产；整理失败不影响原始转写。"""
    from .models.video import Video
    from .services.author_assets import author_asset_task

    db = SessionLocal()
    try:
        video = db.get(Video, int(payload.get("video_id") or 0))
        text = video.transcript.corrected_text or video.transcript.transcript_text if video and video.transcript else ""
        if video is None or video.creator_id is None or not text:
            return
        start_task(
            "author_assets",
            {"creator_id": video.creator_id, "video_id": video.id},
            author_asset_task,
        )
    except Exception:  # noqa: BLE001 资产任务入队失败不影响导入主流程
        db.rollback()
    finally:
        db.close()


def mark_interrupted_tasks_on_startup() -> int:
    """服务重启时把遗留 pending/running 任务标记失败（线程已随进程消失）。

    R-134：改为逐条标记并写一条汇总站内通知（原来静默改判，通知中心毫无记录）；
    同时消费 `persona_incremental_pending` 补跑标记（重新入队增量校验）。
    """
    db = SessionLocal()
    try:
        from .models.operation import OperationReceipt

        db.query(OperationReceipt).filter_by(state="pending").update({"state": "unknown"})
        rows = db.query(BackgroundTask).filter(BackgroundTask.status.in_(["pending", "running"])).all()
        kinds: dict[str, int] = {}
        for row in rows:
            row.status = "failed"
            row.error = "服务重启，任务中断"
            row.note = "任务中断"
            kinds[row.kind] = kinds.get(row.kind, 0) + 1
        from .models.video_review import VideoReview

        interrupted = [t.id for t in rows if t.kind == "douyin_review_analyze"]
        if interrupted:
            db.query(VideoReview).filter(VideoReview.task_id.in_(interrupted), VideoReview.status == "running").update(
                {"status":"failed", "error":"服务重启，任务中断"}
            )
        from .services.discussion_service import interrupt_discussions

        interrupt_discussions(db, rows)
        from .models.author_generation import GenerationRun

        interrupted_runs = db.query(GenerationRun).filter(GenerationRun.status.in_(["queued", "running"])).all()
        for run in interrupted_runs:
            run.status = "failed"
            run.quality_passed = False
            run.error = "服务重启，任务中断"
            if run.stage == "expand":
                from .services.generation_validators import json_dict

                data = json_dict(run.draft_json)
                revision = data.get("duration_revision")
                if isinstance(revision, dict) and revision.get("state") == "running":
                    revision["state"] = "interrupted"
                    run.draft_json = json.dumps(data, ensure_ascii=False)
                    run.error = "服务重启，补写中断，初稿已保留"
        db.commit()
        n = len(rows)
        if n:
            log.warning("服务重启：%d 个中断任务已标记 failed（%s）", n, kinds)
            try:
                summary = "、".join(f"{KIND_LABELS.get(k, k)}×{v}" for k, v in kinds.items())
                push_notification(
                    db,
                    kind="task_interrupted",
                    status="failed",
                    title=f"服务重启，{n} 个任务被中断",
                    message=f"这些任务已标记失败，可重新发起：{summary}",
                    target="/videos",
                )
            except Exception:  # noqa: BLE001 通知失败不影响启动
                db.rollback()
                log.exception("重启中断任务通知写入失败")
        _resume_persona_incremental_if_pending(db)
        _cleanup_stale_sync_state(db)
        _cleanup_stale_draft_ai_state(db)
        return n
    finally:
        db.close()


def _cleanup_stale_sync_state(db) -> dict:
    """R-134：清理同步侧残留 running —— `sync_jobs` 与账号 `sync_status`。

    否则同步中途重启后，博主页进度条会永久显示「同步中」（原先要等 60 天清理）。
    """
    from .core.timeutil import now as _now
    from .models.platform import CreatorAccount, SyncJob

    n_job = (
        db.query(SyncJob)
        .filter(SyncJob.status == "running")
        .update({"status": "failed", "message": "服务重启，同步中断", "finished_at": _now()}, synchronize_session=False)
    )
    n_acc = (
        db.query(CreatorAccount)
        .filter(CreatorAccount.sync_status.in_(["running", "pending"]))
        .update({"sync_status": "failed", "sync_message": "服务重启，同步中断"}, synchronize_session=False)
    )
    db.commit()
    if n_job or n_acc:
        log.warning("启动自愈：sync_jobs=%d、账号 sync_status=%d 已复位", n_job or 0, n_acc or 0)
    return {"sync_jobs": int(n_job or 0), "accounts": int(n_acc or 0)}


def _cleanup_stale_draft_ai_state(db) -> int:
    """R-173：清理草稿 AI 长任务残留状态 —— 讨论/洗稿/回炉中途重启后卡片会永久转圈。

    残留 `running` 改判为「服务重启，任务中断」（卡片显示「上次讨论中断」但不转圈），
    同时删掉 R-173 之前的旧键 `debate:{id}`。
    """
    from .services import draft_status

    n = draft_status.reset_stale_on_startup(db)
    if n:
        log.warning("启动自愈：%d 条草稿 AI 状态由 running 改判中断", n)
    return n


def _resume_persona_incremental_if_pending(db) -> bool:
    """R-134：重启后消费 `persona_incremental_pending` 标记，重新入队增量校验（提取结果有缓存，成本可控）。"""
    from .models.kv import Kv

    try:
        row = db.get(Kv, "persona_incremental_pending")
        if row is None or row.value != "1":
            return False
        _set_persona_pending(db, "0")
        from .services.creator_service import current_creator_id
        from .services.ingest import enqueue_persona_incremental

        enqueue_persona_incremental(db, creator_id=current_creator_id(db))
        log.info("重启后已重新入队人设增量校验（存在未消费的 pending 标记）")
        return True
    except Exception:  # noqa: BLE001
        db.rollback()
        log.exception("重启后补跑人设增量校验失败")
        return False


def _set_persona_pending(db, value: str) -> None:
    from .models.kv import Kv

    row = db.get(Kv, "persona_incremental_pending")
    if row is None:
        db.add(Kv(key="persona_incremental_pending", value=value))
    else:
        row.value = value
    db.commit()
