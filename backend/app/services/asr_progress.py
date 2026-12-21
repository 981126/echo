"""同一版音频的服务端任务号与已成功片段。整份转写入库后删除临时进度。"""
from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from sqlalchemy.dialects.postgresql import insert

from ..db import SessionLocal
from ..models.kv import Kv
from .outbound import paid_call, step_key
from .transcription import TranscriptionError

_current: ContextVar[str] = ContextVar("asr_checkpoint", default="")


class SubmissionRejected(TranscriptionError):
    """已知未发出或服务明确拒绝，允许后续重新提交。"""


def input_version(path: Path) -> str:
    try:
        stat = path.stat()
    except OSError:
        return step_key("missing", str(path))
    return step_key("media", str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


@contextmanager
def checkpoint(version: str) -> Iterator[None]:
    token = _current.set(step_key("asr", version))
    try:
        yield
    finally:
        _current.reset(token)


def clear_progress() -> None:
    if key := _current.get():
        with SessionLocal.begin() as db:
            db.query(Kv).filter_by(key=key).delete()


def _store(key: str, data: dict) -> None:
    with SessionLocal.begin() as db:
        db.query(Kv).filter_by(key=key).update({"value": json.dumps(data, ensure_ascii=False)})


def _resume(label: str, send: Callable[[], str], *, submission: bool) -> str:
    key = _current.get()
    if not key:
        return send()
    # 在发出前持久化“结果未知”。没有在途标识或已有产物，才允许继续。
    with SessionLocal.begin() as db:
        db.execute(insert(Kv).values(key=key, value="{}").on_conflict_do_nothing())
        row = db.query(Kv).filter_by(key=key).with_for_update().one()
        data = json.loads(row.value)
        if label in data:
            if data[label] is None:
                raise TranscriptionError("转写提交结果待核对，请勿重复提交")
            return str(data[label])
        data[label] = None
        row.value = json.dumps(data, ensure_ascii=False)

    def submit() -> str:
        try:
            return send()
        except TranscriptionError as exc:
            if not submission and "待核对" not in str(exc):
                raise SubmissionRejected(str(exc)) from exc
            raise

    try:
        result = paid_call("asr_submit" if submission else "asr_part", (key, label), submit,
                           rejected=(SubmissionRejected,))
    except SubmissionRejected:
        del data[label]
        _store(key, data)
        raise
    except TranscriptionError as exc:
        raise TranscriptionError("转写提交结果待核对，请勿重复提交") from exc
    data[label] = result
    _store(key, data)
    return result


def accepted_task(send: Callable[[], str]) -> str:
    return _resume("task_id", send, submission=True)


def completed_part(label: str, send: Callable[[], str]) -> str:
    return _resume(label, send, submission=False)
