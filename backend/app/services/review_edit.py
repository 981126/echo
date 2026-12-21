"""应用与撤销一条已保存的审稿建议。历史运行和已审正文始终只读。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..models.author_generation import GenerationRun
from ..models.draft import Draft
from ..models.draft_version import DraftVersion
from ..models.task import BackgroundTask
from . import draft_status
from .creator_service import current_creator_id
from .generation_validators import draft_hash, extract_numbers, json_dict, json_list, script_hash
from .history_safety import safe_text


def _busy(db: Session, draft_id: int) -> bool:
    if (draft_status.read(db, draft_id) or {}).get("running"):
        return True
    active = db.query(BackgroundTask.payload).filter(
        BackgroundTask.status.in_(("pending", "running")),
        BackgroundTask.kind.in_(("generate_draft", "draft_discuss")),
    )
    return any(json_dict(payload).get("draft_id") == draft_id for (payload,) in active)


def _edits(review: dict[str, Any], script: str, *, for_undo: bool = False) -> dict[int, str]:
    edits = review.get("edits")
    fields = ("quote", "replacement", "reason")
    results = {}
    for index, item in enumerate(edits[:2] if isinstance(edits, list) else []):
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) and item[k].strip() for k in fields):
            continue
        # 屏蔽后的展示内容与原建议不同，不能采用。已产生的旧版本仍可按原规则撤销。
        if not for_undo and any(safe_text(item[k]) != item[k] for k in fields):
            continue
        quote, replacement = item["quote"], item["replacement"]
        if (quote == replacement or quote not in script or script.find(quote) != script.rfind(quote)
                or set(extract_numbers(replacement)) - set(extract_numbers(quote))):
            continue
        results[index] = script.replace(quote, replacement, 1)
    return results


def _resolve(db: Session, run: GenerationRun, draft: Draft) -> tuple[dict[str, Any], dict[int, str], str]:
    quality = json_dict(draft.quality)
    edited = quality.get("run_id") == run.id and quality.get("changed") is True
    state = {"base_hash": draft_hash(draft), "base_version": draft.version, "can_apply_edit": False,
             "undo_version_id": None, "edited": edited}
    disabled: tuple[dict[str, Any], dict[int, str], str] = (state, {}, "")
    if (draft.status in {"deleted", "archived"} or draft.creator_id != run.creator_id or draft.id != run.draft_id
            or run.stage != "done" or run.status not in {"succeeded", "needs_review"}
            or json_dict(run.attempts_json).get("composition_version") != "R-284"
            or quality.get("run_id") != run.id):
        return disabled
    reviews = json_list(run.reviews_json)
    review = reviews[-1] if reviews and isinstance(reviews[-1], dict) else {}
    body = json_dict(run.draft_json).get("script")
    if (not isinstance(body, str) or not body.strip() or review.get("executed") is not True
            or review.get("script_hash") != script_hash(body) or run.final_script_hash != script_hash(body)
            or review.get("content_hash") != quality.get("content_hash") or _busy(db, draft.id)
            or db.query(GenerationRun.id).filter(GenerationRun.draft_id == draft.id, GenerationRun.id > run.id).first()):
        return disabled
    edits = _edits(review, body, for_undo=edited)
    if not edited:
        if (state["base_hash"] != review.get("content_hash") or body != draft.script
                or json_dict(run.input_context).get("base_version") != draft.version):
            return disabled
        state["can_apply_edit"] = bool(edits)
        return state, edits, ""

    versions = db.query(DraftVersion).filter_by(draft_id=draft.id).order_by(DraftVersion.id.desc()).limit(2).all()
    if len(versions) != 2:
        return disabled
    current, prior = versions
    if (current.source == prior.source == "ai_rewrite"
            and current.note == f"采用审稿建议 #{run.id} · v{draft.version}"
            and prior.note == f"采用前留底 #{run.id}" and prior.script == body
            and draft_hash(current) == state["base_hash"] and draft_hash(prior) == review.get("content_hash")
            and current.script in edits.values()):
        state["undo_version_id"] = current.id
        return state, {}, prior.script
    return disabled


def edit_state(db: Session, run: GenerationRun, draft: Draft) -> dict[str, Any]:
    return _resolve(db, run, draft)[0]


def apply_edit(
    db: Session, draft_id: int, *, run_id: int, base_version: int, base_hash: str,
    edit_index: int | None = None, undo_version_id: int | None = None,
) -> dict[str, Any]:
    draft = db.get(Draft, draft_id, populate_existing=True, with_for_update=True)
    if not draft:
        raise HTTPException(404, "草稿不存在")
    if not draft.creator_id or draft.creator_id != current_creator_id(db):
        raise HTTPException(403, "无权访问该草稿")
    from .operations import check_revision
    check_revision(draft, required=False)
    run = db.get(GenerationRun, run_id, populate_existing=True)
    if not run or run.draft_id != draft_id or run.creator_id != draft.creator_id:
        raise HTTPException(404, "未找到本篇审稿")
    if draft.version != base_version or draft_hash(draft) != base_hash:
        raise HTTPException(409, "草稿已有变化，请刷新后重试")
    state, edits, previous = _resolve(db, run, draft)

    def snapshot(note: str) -> DraftVersion:
        row = DraftVersion(draft_id=draft.id, source="ai_rewrite", note=note, title=draft.title,
                           cover_text=draft.cover_text, script=draft.script, tags=draft.tags)
        db.add(row)
        return row

    if edit_index is not None and edit_index in edits:
        snapshot(f"采用前留底 #{run.id}")
        draft.script = edits[edit_index]
        action = "采用"
    elif undo_version_id is not None and undo_version_id == state["undo_version_id"] and previous:
        draft.script = previous
        action = "撤销"
    else:
        raise HTTPException(409, "审稿建议或撤销已失效，请等待当前任务结束或重新复核")
    draft.version += 1
    version = snapshot(f"{action}审稿建议 #{run.id} · v{draft.version}")
    draft.quality = json.dumps({**json_dict(draft.quality), "changed": True, "passed": False,
                                "quality_passed": False, "review_executed": False}, ensure_ascii=False)
    db.flush()
    result = {"script": draft.script, "version": draft.version, "version_id": version.id,
              "hash": draft_hash(draft), "quality_passed": False, "edit_revision": draft.edit_revision}
    db.commit()
    return result
