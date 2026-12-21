"""洗稿与历史原文讨论的共享留痕（R-263）。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from ..models.discussion import DraftDiscussion
from ..models.draft import Draft
from ..models.task import BackgroundTask
from .creator_service import get_visible_creator
from .generation_validators import draft_hash, json_dict
from .search_record import search_record


def model_label(vendor: str, model_id: str) -> str:
    from .model_settings import VENDORS

    label = (VENDORS.get(vendor or "") or {}).get("label") or ""
    if label and model_id:
        return f"{label} · {model_id}"
    return label or model_id or ""


def llm_model_fields(llm: Any) -> dict[str, str]:
    if llm is None:
        return {"used_slot": "", "vendor": "", "model_id": ""}
    return {
        "used_slot": str(getattr(llm, "used_slot", "") or ""),
        "vendor": str(getattr(llm, "used_vendor", "") or ""),
        "model_id": str(getattr(llm, "used_model", "") or ""),
    }


def slot_meta(slot: dict) -> dict:
    vendor = str(slot.get("vendor") or "")
    model_id = str(slot.get("model") or "")
    return {
        "slot": str(slot.get("slot") or ""),
        "vendor": vendor,
        "model": model_id,
        "label": model_label(vendor, model_id),
    }


def matches_discussion_task(data: dict, task: BackgroundTask, draft_id: int | None) -> bool:
    """只校验运行头与真实任务的关联。洗稿入队时尚未创建目标草稿。"""
    creator_id = data.get("creator_id")
    if type(creator_id) is not int or type(data.get("task_id")) is not int or data.get("task_id") != task.id:
        return False
    payload = json_dict(task.payload)
    if data.get("entry") == "discuss":
        return (task.kind == "draft_discuss" and payload.get("creator_id") == creator_id
                and draft_id is not None and payload.get("draft_id") == draft_id)
    result = json_dict(task.result)
    return (data.get("entry") == "rewrite" and task.kind == "benchmark_rewrite"
            and payload.get("owner_id") == creator_id and result.get("draft_id", draft_id) == draft_id)


@dataclass
class DiscussionRun:
    """按本次任务及运行头标识写回。仅在更新记录的短事务内持有行锁。"""

    db: Session
    entry: str
    creator_id: int | None
    task_id: int | None
    draft_id: int | None = None
    header_id: int | None = None
    expected_revision: str | None = None

    def lock_for_edit(self, draft: Draft, candidate: str = "") -> None:
        """外呼返回后，在同一行锁内确认作者没有改稿；迟到的候选仅保留在讨论中。"""
        self.check(lock=True)
        self.db.refresh(draft)
        if self.expected_revision is not None and draft.edit_revision != self.expected_revision:
            if candidate:
                self.note(0, "稿件已更新，以下候选未覆盖作者修改：\n" + candidate)
            raise ValueError("稿件已更新，请核对本轮讨论")


    def check(self, *, lock: bool = False) -> None:
        if self.creator_id is not None:
            creator = get_visible_creator(self.db, self.creator_id)
            if not creator or creator.kind != "owner":
                raise ValueError("原主博主不可用")
        if self.draft_id is not None:
            query = self.db.query(Draft.id).filter(
                Draft.id == self.draft_id, Draft.creator_id == self.creator_id, Draft.status != "deleted")
            if not (query.with_for_update() if lock else query).first():
                raise ValueError("原草稿不可用")
        if self.task_id is not None:
            task = self.db.get(BackgroundTask, self.task_id, populate_existing=True)
            info = {"creator_id": self.creator_id, "entry": self.entry, "task_id": self.task_id}
            if task is None or task.status != "running" or not matches_discussion_task(info, task, self.draft_id):
                raise ValueError("讨论任务归属不匹配")

    def start(self, draft_id: int, gen: dict, critic: dict, rounds: int) -> None:
        self.draft_id = draft_id
        self.check(lock=True)
        draft = self.db.get_one(Draft, draft_id, populate_existing=True)
        self.expected_revision = draft.edit_revision
        if self.task_id and self.entry == "discuss":
            task = self.db.get_one(BackgroundTask, self.task_id)
            if task.payload_dict().get("base_edit_revision", self.expected_revision) != self.expected_revision:
                raise ValueError("稿件已更新，请核对原稿")
        payload = {
            "gen": slot_meta(gen), "critic": slot_meta(critic), "rounds": rounds, "rounds_done": 0,
            "degraded": None, "entry": self.entry, "creator_id": self.creator_id, "task_id": self.task_id,
            "message_ids": [], "status": "running", "phase": "evidence", "search": search_record("unknown"),
        }
        row = DraftDiscussion(draft_id=draft_id, round=0, actor="system", kind="run",
                              content=json.dumps(payload, ensure_ascii=False))
        self.db.add(row)
        self.db.flush()
        self.header_id = row.id
        self.db.commit()

    def _locked(self) -> tuple[DraftDiscussion, dict]:
        self.check(lock=True)
        row = self.db.query(DraftDiscussion).filter(
            DraftDiscussion.id == self.header_id, DraftDiscussion.draft_id == self.draft_id,
            DraftDiscussion.kind == "run",
        ).populate_existing().with_for_update().one()
        data = json_dict(row.content)
        if (data.get("creator_id") != self.creator_id or data.get("task_id") != self.task_id
                or data.get("entry") != self.entry or data.get("status") != "running"):
            raise ValueError("讨论记录与当前任务不匹配")
        return row, data

    def update(self, **patch: Any) -> None:
        row, data = self._locked()
        row.content = json.dumps({**data, **patch}, ensure_ascii=False)
        self.db.commit()

    def save_search(self, search: dict) -> None:
        self.update(search=search)

    def message(self, round_no: int, actor: str, kind: str, content: str, *, llm: Any = None,
                cited: list[dict] | None = None) -> None:
        row, data = self._locked()
        message = DraftDiscussion(draft_id=self.draft_id, round=round_no, actor=actor, kind=kind,
                                  content=content, **llm_model_fields(llm))
        self.db.add(message)
        self.db.flush()
        data["message_ids"].append(message.id)
        if kind in ("draft", "revise"):
            draft = self.db.get_one(Draft, self.draft_id)
            data["content_hash"] = draft_hash(draft)
            self.expected_revision = draft.edit_revision
        if kind == "revise" and 1 <= round_no <= data["rounds"]:
            data["rounds_done"] = round_no
        if cited is not None:
            data["search"]["initial_cited_ids"] = [r["_candidate_id"] for r in cited if "_candidate_id" in r]
        row.content = json.dumps(data, ensure_ascii=False)
        self.db.commit()

    def note(self, round_no: int, text: str) -> None:
        self.message(round_no, "system", "note", text)


@contextmanager
def recording(db: Session, entry: str, creator_id: int | None, task_id: int | None,
              draft_id: int | None = None) -> Iterator[DiscussionRun]:
    record = DiscussionRun(db, entry, creator_id, task_id, draft_id)
    record.check()
    previous = db.info.get("discussion_creator_id")
    db.info["discussion_creator_id"] = creator_id
    try:
        yield record
    except Exception:
        db.rollback()
        if record.header_id:
            try:
                record.update(status="failed")
            except Exception:
                db.rollback()
        raise
    finally:
        db.info["discussion_creator_id"] = previous


def interrupt_discussions(db: Session, tasks: list[BackgroundTask]) -> None:
    ids = {task.id: task for task in tasks if task.kind in ("draft_discuss", "benchmark_rewrite")}
    if not ids:
        return
    headers = db.query(DraftDiscussion).filter(
        DraftDiscussion.kind == "run", DraftDiscussion.content.contains('"status": "running"')
    ).with_for_update()
    for row in headers:
        data = json_dict(row.content)
        task = ids.get(data["task_id"]) if type(data.get("task_id")) is int else None
        if task is None or data.get("status") != "running":
            continue
        valid = matches_discussion_task(data, task, row.draft_id)
        if valid and db.query(Draft.id).filter(Draft.id == row.draft_id, Draft.creator_id == data.get("creator_id")).first():
            row.content = json.dumps({**data, "status": "interrupted"}, ensure_ascii=False)


def mark_latest_run_reverted(db: Session, draft_id: int) -> bool:
    draft = db.get(Draft, draft_id)
    header_id = json_dict(draft.quality).get("discussion_header_id") if draft else None
    query = db.query(DraftDiscussion).filter_by(draft_id=draft_id, kind="run")
    if type(header_id) is int:
        query = query.filter_by(id=header_id)
    row = query.order_by(DraftDiscussion.id.desc()).populate_existing().with_for_update().first()
    if row is None:
        return False
    payload = json_dict(row.content)
    if "message_ids" in payload and (header_id != row.id or not draft or payload.get("creator_id") != draft.creator_id):
        return False
    if payload.get("reverted"):
        return False
    payload["reverted"] = True
    row.content = json.dumps(payload, ensure_ascii=False)
    db.commit()
    return True
