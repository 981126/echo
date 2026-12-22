"""R-288 持久操作回执。请求重发复用结果，明确的新意图仍由原业务规则决定。"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal, engine, write_session
from ..models.operation import OperationReceipt
from ..models.chat import ChatConversation, ChatMessage
from ..models.platform import Creator
from ..models.draft import Draft
from ..models.draft_version import DraftVersion
from .creator_service import current_creator_id

_T = TypeVar("_T")
# 未配置访问令牌和凭据密钥时，也不保存可离线枚举的敏感输入摘要。
_LOCAL_KEY = secrets.token_bytes(32)
_current: ContextVar[str | None] = ContextVar("operation_id", default=None)
revision: ContextVar[str | None] = ContextVar("draft_revision", default=None)


def current_operation() -> str | None:
    return _current.get()


@contextmanager
def operation_context(operation_id: str | None) -> Iterator[None]:
    from .platform.details import detail_scope

    token = _current.set(operation_id)
    try:
        with detail_scope():
            yield
    finally:
        _current.reset(token)


class OperationPending(RuntimeError):
    """对方可能已受理，不允许无条件重发。"""


class DefinitelyFailed(RuntimeError):
    """已知未执行。"""


class WriteSession(Session):
    """兼容原服务的分步 commit，短事务统一在响应确认后提交。"""

    def __init__(self) -> None:
        super().__init__(bind=engine, autoflush=False, expire_on_commit=False)
        self.after_commit: list[Callable[[], None]] = []

    def commit(self) -> None:
        self.flush()

    def rollback(self) -> None:
        self.after_commit.clear()
        super().rollback()

    def finish(self) -> None:
        super().commit()
        for dispatch in self.after_commit:
            dispatch()


def _claim(op: str, item: str, scope: str, action: str, digest: str,
           expected: str | None = None) -> OperationReceipt | None:
    with SessionLocal(expire_on_commit=False) as db:
        if not scope:
            scope = _owner_scope(db, expected)
        new = db.scalar(insert(OperationReceipt).values(
            operation_id=op, item_key=item, scope=scope, action=action, request_digest=digest,
        ).on_conflict_do_nothing().returning(OperationReceipt.operation_id))
        db.commit()
        if new:
            return None
        row = db.get_one(OperationReceipt, (op, item))
        if row.scope != scope or row.action != action or row.request_digest != digest:
            raise HTTPException(409, "操作编号已关联其他身份或参数，请核对原操作")
        return row


def _set(db: Session, op: str, item: str, state: str, code: int | None, ref: dict) -> None:
    stmt = update(OperationReceipt).filter_by(operation_id=op, item_key=item).values(
        state=state, status_code=code, result_ref=ref,
    ).returning(OperationReceipt.operation_id)
    db.execute(stmt).scalar_one()


def complete_stream(db: Session, op: str, conversation_id: int | None, message_id: int) -> None:
    _set(db, op, "", "completed", 200, {"message_id": message_id, "conversation_id": conversation_id})


def _save(op: str, item: str, state: str, code: int | None, ref: dict) -> None:
    with SessionLocal.begin() as db:
        _set(db, op, item, state, code, ref)


def run_step(key: str, fn: Callable[[], _T]) -> _T:
    op = current_operation()
    if not op:
        return fn()
    digest = hashlib.sha256(key.encode()).hexdigest()
    item = "step:" + digest
    if _claim(op, item, "internal", "step", digest):
        raise OperationPending("该步骤已提交，请核对原任务")
    try:
        result = fn()
    except Exception as exc:
        _save(op, item, "failed" if isinstance(exc, DefinitelyFailed) else "unknown", None, {})
        raise
    ref: dict[str, Any] = {}
    if isinstance(result, dict):
        ref = {k: v for k, v in result.items() if k in ("item_index", "task_id", "ok") and isinstance(v, int)}
        if isinstance(result.get("media"), dict) and result["media"].get("task_id"):
            ref["task_id"] = result["media"]["task_id"]
    _save(op, item, "failed" if ref.get("ok") is False else "completed", None, ref)
    return result


def check_revision(draft: Draft, *, required: bool = True) -> None:
    expected = revision.get()
    if expected is None and (not required or not current_operation()):
        return
    if expected != draft.edit_revision:
        raise HTTPException(409, detail={
            "code": "draft_revision_conflict" if expected else "draft_revision_required",
            "message": "稿件已更新，请保留修改并核对最新稿" if expected else "请先核对稿件版本",
        })


def check_owner(expected: str) -> None:
    with SessionLocal() as db:
        _owner_scope(db, expected)


def _owner_scope(db: Session, expected: str | None) -> str:
    owner = current_creator_id(db)
    if expected is not None and expected != str(owner):
        raise HTTPException(409, "当前主博主已切换，请核对原操作")
    return f"owner:{owner or 0}"


def lock_owner(db: Session, op: str) -> None:
    # 短事务内锁定原身份。切换主博主的更新要等这次写入结束。
    row = db.get_one(OperationReceipt, (op, ""))
    owner = db.query(Creator.id).filter(
        Creator.kind == "owner", Creator.is_current.is_(True), Creator.deleted_at.is_(None),
    ).with_for_update(read=True).scalar()
    if row.scope != f"owner:{owner or 0}":
        raise HTTPException(409, "当前主博主已切换，请核对原操作")


def claim(op: str, action: str, digest: str, expected: str | None) -> OperationReceipt | None:
    # 激活本身会改变当前身份。旧请求重放不应再次切换。
    switching = action.startswith("POST /api/creators/") and action.endswith("/activate")
    global_action = switching or action == "POST /api/creators" or action.split(" ", 1)[1].startswith(
        ("/api/settings/", "/api/notifications/", "/api/prompts/")
    )
    return _claim(op, "", "global" if global_action else "", action, digest, expected)


# 仅保留可安全重放的编号及有限的结果标志，正文按原对象权限重新读取。
_RESULT_KEYS = frozenset((
    "id", "draft_id", "task_id", "run_id", "post_id", "video_id", "work_id", "version_id",
    "account_id", "creator_id", "conversation_id", "message_id", "review_id", "job_id", "rolled_back_to",
    "ok", "hidden", "changed", "removed", "reused", "restored", "force", "pending", "unbound",
    "sync_task_id", "scope", "skipped", "creator_count", "merged", "updated", "liked", "rating", "hook_score",
    "pace_score", "ending_score", "style_score", "edit_revision", "quality_passed", "hash",
))


def finish(op: str, action: str, code: int, body: dict[str, Any], *, failed: bool = False) -> None:
    ref: dict[str, Any] = {k: v for k, v in body.items() if k in _RESULT_KEYS and isinstance(v, (int, bool, str, type(None)))}
    if action.startswith("POST /api/platform/") and isinstance(body.get("media"), dict):
        media = body["media"]
        ref["media"] = {k: media[k] for k in ("status", "task_id", "part", "reason_code") if k in media}
        if media.get("task_id"):
            ref["task_id"] = media["task_id"]
    if action == "POST /api/platform/media/retry":
        ref.update({k: body[k] for k in ("status", "part", "reason_code", "reason") if k in body})
    if action.startswith("POST /api/creators") and body.get("sync_warning"):
        ref["sync_warning"] = True
    if action == "POST /api/uploads/image" and body.get("url"):
        ref["url"] = body["url"]
    if isinstance(body.get("version"), dict) and body["version"].get("id"):
        ref["version_id"] = body["version"]["id"]
    if isinstance(body.get("items"), list):
        ref["items"] = [
            {"key": item.get("key"), "ok": item.get("ok"), "media": {
                k: v for k, v in (item.get("media") or {}).items() if k in ("task_id", "status")
            }} for item in body["items"] if isinstance(item, dict) and "key" in item
        ]
    if action.startswith("PATCH /api/drafts/") and body.get("status") == "deleted":
        ref["deleted"] = True
    if failed:
        with SessionLocal() as db:
            uncertain = db.query(OperationReceipt.item_key).filter_by(operation_id=op, state="unknown").first()
        state = "unknown" if code >= 500 or uncertain else "failed"
    else:
        state = "accepted" if ref.get("task_id") or ref.get("sync_task_id") else "completed"
    unit = write_session.get()
    if isinstance(unit, WriteSession) and not failed:
        _set(unit, op, "", state, code, ref)
        unit.finish()
    else:
        _save(op, "", state, code, ref)


def _visible(db: Session, row: OperationReceipt) -> Draft | None:
    owner = current_creator_id(db)
    if row.scope not in ("global", f"owner:{owner or 0}"):
        raise HTTPException(404, "操作不可见")
    ref = row.result_ref
    if row.action == "POST /api/library/restore" and ref.get("ok"):
        from .library_service import check_restore_receipt

        check_restore_receipt(db, ref)
    if row.action.startswith("POST /api/platform/"):
        from ..models.task import BackgroundTask
        from .sync_results import visible_tasks

        ids = {item["media"]["task_id"] for item in ref.get("items", []) if (item.get("media") or {}).get("task_id")}
        if ref.get("task_id"):
            ids.add(ref["task_id"])
        tasks = db.query(BackgroundTask).filter(BackgroundTask.id.in_(ids)).all() if ids else []
        if len(visible_tasks(db, tasks)) != len(tasks):
            raise HTTPException(404, "素材任务不可见")
    if ref.get("deleted"):
        return None
    did = ref.get("draft_id")
    if row.action == "POST /api/drafts":
        did = ref.get("id")
    elif "/api/drafts/" in row.action:
        value = row.action.split("/api/drafts/")[1].split("/")[0]
        if value.isdigit():
            did = int(value)
    if not did:
        return None
    if type(did) is not int or not 0 < did <= 2**63 - 1:
        raise HTTPException(404, "目标稿件不可见")
    draft = db.get(Draft, did)
    if not draft or draft.status == "deleted" or draft.creator_id != owner:
        raise HTTPException(404, "目标稿件不可见")
    return draft


def lookup(db: Session, op: str) -> dict:
    row = db.get(OperationReceipt, (op, ""))
    if not row:
        raise HTTPException(404, "未找到操作")
    _visible(db, row)
    items = db.query(OperationReceipt).filter(
        OperationReceipt.operation_id == op, OperationReceipt.item_key != ""
    ).order_by(OperationReceipt.created_at).all()
    from ..models.task import BackgroundTask

    task_id = row.result_ref.get("task_id") or row.result_ref.get("sync_task_id")
    task = db.get(BackgroundTask, task_id) if isinstance(task_id, int) else None
    return {
        "task_status": task.status if task else None,
        "has_unknown_steps": any(item.state == "unknown" for item in items),
        "operation_id": op, "state": row.state, "status_code": row.status_code,
        "result_ref": row.result_ref, "updated_at": row.updated_at,
        "items": [dict(item.result_ref, state=item.state, item_key=item.item_key) for item in items],
    }


def replay(row: OperationReceipt) -> tuple[int, dict]:
    from ..schemas.draft import DraftOut
    from .draft_versions import version_payload

    ref = dict(row.result_ref)
    with SessionLocal() as db:
        draft = _visible(db, row)
        if row.state in ("unknown", "pending"):
            return 202, {"operation_id": row.operation_id, "state": row.state}
        if row.state == "failed":
            return row.status_code or 409, {"detail": "原操作未成功，请检查后再发起"}
        if row.action == "POST /api/inspiration":
            from ..models.inspiration import InspirationNote
            from .inspiration import note_payload

            note = db.get(InspirationNote, ref["id"])
            if not note or not note.creator_id or note.creator_id != current_creator_id(db):
                raise HTTPException(404, "随手记不存在")
            return 200, note_payload(note)
        if draft and row.action.endswith("/develop"):
            from ..models.author_generation import GenerationRun

            run = db.get(GenerationRun, ref["run_id"])
            if not run or run.draft_id != draft.id or run.creator_id != draft.creator_id:
                raise HTTPException(404, "生成记录不可见")
            ref["topic"] = run.topic
        if row.action == "POST /api/creators" or row.action.endswith(("/accounts", "/activate")):
            from ..schemas.platform import AccountOut, CreatorOut
            from .creator_service import get_visible_account, get_visible_creator

            if row.action.endswith("/accounts"):
                account = get_visible_account(db, ref["id"])
                if not account or account.creator_id != ref.get("creator_id"):
                    raise HTTPException(404, "账号不可见")
                ref.update(AccountOut.model_validate(account).model_dump(mode="json"))
            else:
                creator = get_visible_creator(db, ref["id"])
                if not creator:
                    raise HTTPException(404, "博主不可见")
                ref.update(CreatorOut.model_validate(creator).model_dump(mode="json"))
            if ref.get("sync_warning"):
                ref["sync_warning"] = "账号已保存，请核对同步结果"
        if row.action == "POST /api/videos/upload" or (
            "/api/videos/" in row.action and row.action.endswith(("/video", "/cover", "/confirm-tags"))
        ) or row.action.startswith("PATCH /api/videos/"):
            from ..schemas.video import VideoOut
            from .video_query import get_visible_video
            video = get_visible_video(db, ref["id"])
            if not video or video.creator_id != ref.get("creator_id"):
                raise HTTPException(404, "素材不可见")
            return 200, VideoOut.model_validate(video).model_dump(mode="json")
        if row.action.startswith("POST /api/chat/actions/"):
            from ..models.agent_action import AgentAction
            from .agent_actions import to_dict

            decision = db.get(AgentAction, ref["id"])
            if not decision:
                raise HTTPException(404, "提案不存在")
            return 200, to_dict(decision)
        if row.action in ("POST /api/chat", "POST /api/chat/stream"):
            msg = db.get(ChatMessage, ref.get("message_id"))
            if not msg or msg.role != "assistant":
                raise HTTPException(404, "消息不可见")
            if row.action.endswith("/stream"):
                return 202, {"operation_id": row.operation_id, "state": "completed", "message_id": msg.id}
            return 200, {"message_id": msg.id, "reply": msg.content}
        if row.action == "POST /api/chat/conversations" or row.action.startswith("PATCH /api/chat/conversations/"):
            from ..schemas.chat import ConversationOut
            conv = db.get(ChatConversation, ref.get("id"))
            if not conv:
                raise HTTPException(404, "会话不存在")
            return 200, ConversationOut.model_validate(conv).model_dump(mode="json")
        if draft and (row.action == "POST /api/drafts" or row.action.startswith("PATCH /api/drafts/")):
            if draft.edit_revision != ref.get("edit_revision"):
                raise HTTPException(409, detail={"code": "draft_revision_conflict", "message": "原操作已成功，稿件又有更新"})
            item = DraftOut.model_validate(draft)
            from .draft_history import public_quality
            item.quality = public_quality(item.quality)
            return 200, item.model_dump(mode="json")
        if draft and row.action.endswith("/review-edit"):
            if draft.edit_revision != ref.get("edit_revision"):
                raise HTTPException(409, "审稿修订已保存，稿件又有更新")
            ref.update(script=draft.script, version=draft.version)
        if draft and ref.get("version_id") and row.action.endswith(("/finalize", "/rollback")):
            version = db.get(DraftVersion, ref.pop("version_id"))
            if not version or version.draft_id != draft.id:
                raise HTTPException(404, "版本不可见")
            ref["version"] = version_payload(version)
        if ref.get("deleted"):
            return 200, {"id": ref["id"], "status": "deleted"}
        if not ref or row.action in ("POST /api/creators/parse-link", "POST /api/settings/models/test"):
            return 202, {"operation_id": row.operation_id, "state": "completed"}
        return row.status_code or 200, ref


def digest_input(value: Any, *, sensitive: bool = False) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if sensitive:
        settings = get_settings()
        secret = settings.access_token or settings.douyin_cookie_key
        return hmac.new(secret.encode() if secret else _LOCAL_KEY, raw, "sha256").hexdigest()
    return hashlib.sha256(raw).hexdigest()
