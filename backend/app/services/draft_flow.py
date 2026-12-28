"""普通生成入队与洗稿/历史原文讨论入队（R-263）。"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from typing import Any, Callable

from fastapi import HTTPException

from sqlalchemy.orm import Session

from ..models.author_generation import GenerationRun
from ..models.draft import Draft
from ..models.draft_version import DraftVersion
from ..tasks import start_task
from . import draft_status
from .creator_service import current_creator_id
from .discussion_service import DiscussionRun
from .search_record import preserve_unassigned
from .rewrite_debate import run_source_discussion
from .generation_pipeline import (
    GENERATION_PLACEHOLDER,
    _verified_writer,
    create_generation_run,
    generation_target,
    morning_failure,
    run_generation_pipeline,
)
from .generation_validators import json_dict, json_list
from .script_duration import CHARS_PER_SECOND, MIN_CHARS


def _morning_origin(db: Session, run: GenerationRun) -> bool:
    """首版写稿中断的记录可能只有父编号，按同作者同稿向前查找。"""
    while True:
        context = json_dict(run.input_context)
        if context.get("morning") or "morning_review" in json_dict(run.evidence_json):
            return True
        parent_id = context.get("parent_run_id")
        if type(parent_id) is not int or not 0 < parent_id < run.id:
            return False
        parent = db.get(GenerationRun, parent_id)
        if not parent or parent.creator_id != run.creator_id or parent.draft_id != run.draft_id:
            return False
        run = parent


def generation_task(db: Session, payload: dict, update: Callable[[int, str], None] | None = None) -> dict:
    draft_id = int(payload.get("draft_id") or 0)
    run_id = int(payload.get("run_id") or 0)
    draft = db.get(Draft, draft_id)
    run = db.get(GenerationRun, run_id)
    if draft is None or run is None or run.draft_id != draft.id:
        raise ValueError("生成运行或草稿不存在")
    inputs = json_dict(run.input_context)
    morning = _morning_origin(db, run)
    if morning and not inputs.get("morning"):
        run.input_context = json.dumps({**inputs, "morning": True}, ensure_ascii=False)
    if inputs.get("duration_rule"):
        db.refresh(run, with_for_update=True)
        if run.status != "queued":
            db.commit()
            return {"run_id": run.id, "draft_id": draft.id, "status": run.status}
        run.status = "running"
        db.commit()
    try:
        result = run_generation_pipeline(
            db,
            run,
            draft,
            selected_angle_id=str(payload.get("angle_id") or ""), update=update,
        )
    except Exception as exc:
        db.rollback()
        draft = db.get(Draft, draft_id) or draft
        run = db.get(GenerationRun, run_id) or run
        run.status = "failed"
        run.quality_passed = False
        failure = morning_failure(exc) if morning else exc
        run.error = str(failure)[:1000]
        if not generation_target(db, run, draft) or db.query(GenerationRun.id).filter(
            GenerationRun.draft_id == draft_id, GenerationRun.id > run_id
        ).first():
            db.commit()
            if morning:
                raise failure from None
            raise
        if (draft.script or "") == GENERATION_PLACEHOLDER:
            draft.script = ""
        if not draft.script or (morning and inputs.get("review_only")):
            draft.quality = json.dumps(
                {**preserve_unassigned(draft.quality), "run_id": run.id, "passed": False,
                 **({"quality_passed": False} if morning else {}), "review_executed": False, "error": run.error},
                ensure_ascii=False,
            )
        db.commit()
        draft_status.set_failed(db, draft_id, f"生成失败：{run.error[:150]}", kind="generate", phase=run.stage)
        if morning:
            raise failure from None
        raise
    if db.query(GenerationRun.id).filter(GenerationRun.draft_id == draft_id, GenerationRun.id > run_id).first():
        return result
    if result.get("status") == "succeeded":
        draft_status.clear(db, draft_id)
    else:
        label = "待补充" if result.get("status") == "needs_input" else "待作者修改"
        draft_status.set_failed(
            db,
            draft_id,
            f"{label}：{str(result.get('message') or '')[:150]}",
            kind="generate",
            phase=run.stage,
        )
    return result


def create_placeholder_draft(db: Session, topic: str, *, owner_id: int | None = None) -> Draft:
    from .persona_profile import current_persona_version

    creator_id = owner_id or current_creator_id(db)
    if creator_id is None:
        raise ValueError("请先选择当前主博主")
    draft = Draft(
        title=topic.strip(),
        cover_text="",
        script=GENERATION_PLACEHOLDER,
        source="ai",
        creator_id=creator_id,
        persona_version=current_persona_version(db, creator_id),
    )
    db.add(draft)
    db.commit()
    db.refresh(draft)
    return draft


def _origin_evidence(db: Session, creator_id: int, origin: dict[str, Any]) -> dict[str, Any]:
    if origin["kind"] == "topic":
        from . import opportunity
        resolve = getattr(opportunity, "resolve_topic_source", None)
        if resolve is not None:
            return resolve(db, creator_id, origin["source_id"])
    else:
        from . import video_review_service
        review = getattr(video_review_service, "resolve_review_origin", None)
        if review is not None:
            return review(db, creator_id=creator_id, source_id=origin["source_id"], angle=origin["angle"],
                          experiment=origin.get("experiment", ""))
    raise HTTPException(409, "此来源尚未接入，请直接输入选题")


def start_generation(
    db: Session, topic: str, query_source: str = "", *, origin: dict[str, Any] | None = None,
    duration_source: tuple[str, str | int] | None = None, owner_id: int | None = None,
) -> tuple[int, int, int]:
    clean_topic = (topic or "").strip()
    if not clean_topic:
        raise ValueError("选题不能为空")
    creator_id = current_creator_id(db)
    if not creator_id:
        raise ValueError("请先选择当前主博主")
    if owner_id is not None and owner_id != creator_id:
        raise HTTPException(409, "当前主博主已切换，请重新选择")
    context: dict[str, Any] = {"origin": {**origin, "evidence": _origin_evidence(db, creator_id, origin)}} if origin else {}
    if origin and origin["kind"] == "topic":
        duration_source = ("topic", origin["source_id"])
    if duration_source:
        context["duration_rule"] = {"entry": duration_source[0], "source_id": str(duration_source[1]),
                                    "min_chars": MIN_CHARS, "chars_per_second": CHARS_PER_SECOND}
    draft = create_placeholder_draft(db, clean_topic, owner_id=creator_id)
    run = create_generation_run(
        db,
        creator_id=int(draft.creator_id or 0),
        draft_id=draft.id,
        topic=clean_topic,
        query_source=query_source.strip(), context=context,
    )
    draft_status.set_running(db, draft.id, f"正在生成《{clean_topic[:20]}》…", kind="generate", phase="queued")
    task_id = start_task(
        "generate_draft",
        {"draft_id": draft.id, "run_id": run.id},
        generation_task,
    )
    return task_id, draft.id, run.id


def _rework_reference(draft: Draft, latest: GenerationRun | None) -> dict[str, Any]:
    body = draft.script.strip()
    excerpts = [{"kind": "current", "quote": body}]
    if len(body) > 1000:
        excerpts = [{"kind": "opening", "quote": body[:200]}]
        if draft.original_script and draft.original_script.strip() != body:
            # 按句对比，长段无标点时也分块，避免只留下首尾。
            chunks = re.compile(r"[^。！？!?\n]{1,80}[。！？!?\n]*|[。！？!?\n]+")
            current = chunks.findall(body)
            diff = SequenceMatcher(None, chunks.findall(draft.original_script.strip()), current)
            for op, _, _, start, end in diff.get_opcodes():
                if op == "equal" or start == end:
                    continue
                offset = max(0, sum(map(len, current[:start])) - 40)
                excerpts.append({"kind": "edit", "quote": body[offset:offset + 200]})
                if len(excerpts) == 4:
                    break
        if len(excerpts) == 1:
            mid = len(body) // 2
            excerpts.append({"kind": "middle", "quote": body[mid - 300:mid + 300]})
        excerpts.append({"kind": "ending", "quote": body[-200:]})
    reviews = json_list(latest.reviews_json) if latest else []
    review = reviews[-1] if reviews and isinstance(reviews[-1], dict) else {}
    issues: list[dict[str, str]] = []
    for key in ("hard_issues", "issues"):
        for item in review[key] if isinstance(review.get(key), list) else []:
            if not isinstance(item, dict):
                continue
            quote, problem, fix = (str(item.get(k) or "").strip() for k in ("quote", "problem", "fix"))
            if quote and len(quote) <= 200 and problem and body.count(quote) == 1 and len(issues) < 3:
                issues.append({"quote": quote, "problem": problem[:140], "fix": fix[:140]})
    return {"purpose": "仅供修改参考，保留手改意图，不能作为事实或亲历证据。", "excerpts": excerpts, "issues": issues}


def start_rework(db: Session, draft_id: int, angle_id: str = "", *, supplement: str | None = None, retry: bool = False, review_only: bool = False) -> tuple[int, int]:
    draft = db.get(Draft, draft_id, with_for_update=True, populate_existing=True)
    if draft is None or draft.status == "deleted":
        raise ValueError("草稿不存在")
    latest = (
        db.query(GenerationRun)
        .filter(GenerationRun.draft_id == draft.id, GenerationRun.creator_id == draft.creator_id,
                GenerationRun.status != "legacy")
        .order_by(GenerationRun.id.desc())
        .first()
    )
    if latest and latest.status in {"queued", "running"}:
        raise HTTPException(409, "这篇草稿正在生成")
    topic = latest.topic if latest is not None else (draft.title or "").strip()
    if not topic:
        raise ValueError("这篇草稿没有可重跑的选题")
    if angle_id:
        if latest is None:
            raise ValueError("没有可复用的生成角度")
        angles = json.loads(latest.angles_json or "[]")
        angle = next((item for item in angles if item.get("angle_id") == angle_id), None)
        if angle is None or angle.get("reject_reasons") or float(angle.get("total_score") or 0) < 65:
            raise LookupError("角度不属于最近生成的合格备选角度")
    if not draft.creator_id or draft.creator_id != current_creator_id(db):
        raise HTTPException(403, "无权访问该草稿")
    if review_only and not draft.script.strip():
        raise ValueError("请先写好需要复核的正文")
    if review_only and (not latest or not _verified_writer(db, latest)):
        raise HTTPException(409, "缺少可追溯的原稿，请重新生成")
    if supplement is not None and not supplement.strip():
        raise ValueError("补充内容不能为空")
    old = json_dict(latest.input_context) if latest else {}
    if old.get("origin"):
        _origin_evidence(db, draft.creator_id, old["origin"])
    context: dict[str, Any] = {k: old[k] for k in ("origin", "supplement", "duration_rule") if k in old}
    if latest:
        context["parent_run_id"] = latest.id
        if _morning_origin(db, latest):
            context["morning"] = True
    if supplement:
        context["supplement"] = (context.get("supplement", "") + "\n" + supplement).strip()
    if retry:
        if not latest or latest.status != "failed":
            raise HTTPException(409, "当前没有可重试的失败任务")
        context["retry"] = True
        context["review_only"] = bool(old.get("review_only"))
    if review_only:
        context["review_only"] = True
    if context.get("morning") and context.get("review_only"):
        # 与排队记录一起提交。复核进行中或异常退出，都不能再用上一次的合格资格。
        draft.quality = json.dumps({**json_dict(draft.quality), "passed": False, "quality_passed": False},
                                   ensure_ascii=False)
    if retry or review_only:
        angle_id = old.get("angle_id", "")
    if angle_id:
        context["angle_id"] = angle_id
    if not context.get("review_only") and not angle_id and supplement is None:
        if retry and isinstance(old.get("rework"), dict):
            context["rework"] = old["rework"]
        elif not retry and draft.script.strip() not in ("", GENERATION_PLACEHOLDER):
            context["rework"] = _rework_reference(draft, latest)
    if draft.script.strip():
        note = "复核前" if context.get("review_only") else "重新生成前"
        db.add(DraftVersion(draft_id=draft.id, source="manual", note=note, title=draft.title,
                            cover_text=draft.cover_text, script=draft.script, tags=draft.tags))
    run = create_generation_run(
        db,
        creator_id=int(draft.creator_id or current_creator_id(db) or 0),
        draft_id=draft.id,
        topic=topic,
        query_source=str(old.get("query_source") or ""), context=context,
    )
    if angle_id and latest is not None:
        run.angles_json = latest.angles_json
        run.evidence_json = latest.evidence_json
        db.commit()
    draft_status.set_running(db, draft.id, "正在重新生成…", kind="rework", phase="queued")
    task_id = start_task(
        "generate_draft",
        {"draft_id": draft.id, "run_id": run.id, "angle_id": angle_id},
        generation_task,
    )
    return task_id, run.id


def resolve_discussion_source(db: Session, draft: Draft) -> tuple[str, str]:
    source = (draft.original_script or "").strip()
    if source:
        title = (draft.title or "").strip()
        try:
            ref = json.loads(draft.source_ref or "{}")
        except (TypeError, ValueError):
            ref = {}
        if isinstance(ref, dict) and ref.get("source_title"):
            title = str(ref["source_title"]).strip()
        return source, title
    return (draft.script or "").strip(), (draft.title or "").strip()


def discussion_task(db: Session, payload: dict) -> dict:
    from .draft_versions import finalize_version, list_versions

    draft_id = int(payload.get("draft_id") or 0)
    draft = db.get(Draft, draft_id)
    if draft is None:
        raise ValueError("草稿不存在")
    creator_id = payload.get("creator_id", draft.creator_id)
    record = DiscussionRun(db, "discuss", creator_id, payload.get("task_id"), draft_id)
    record.check(lock=True)
    db.refresh(draft)
    if payload.get("base_edit_revision", draft.edit_revision) != draft.edit_revision:
        draft_status.set_failed(db, draft_id, "稿件已更新，请核对原稿", kind="discuss")
        raise ValueError("稿件已更新，请核对原稿")
    if not list_versions(db, draft.id):
        finalize_version(db, draft, source="ai_discuss", note="讨论前")
    source_text = str(payload.get("source_text") or "")
    source_title = str(payload.get("source_title") or "")
    topic = (draft.title or "").strip() or source_title or "重新讨论"
    try:
        result = run_source_discussion(db, draft, topic, source_text=source_text, source_title=source_title,
                                       task_id=payload.get("task_id"))
    except Exception:
        try:
            db.rollback()
            record.check()
            draft_status.set_failed(db, draft_id, "讨论中断，请重试", kind="discuss")
        except Exception:  # noqa: BLE001 标记失败不能掩盖原始错误
            db.rollback()
        raise
    record.check()
    finalize_version(db, draft, source="ai_discuss", note="讨论后")
    return result


def start_discussion(db: Session, draft_id: int) -> int:
    draft = db.get(Draft, draft_id)
    if not draft or draft.status == "deleted" or not draft.creator_id or draft.creator_id != current_creator_id(db):
        raise ValueError("草稿不存在")
    source_text, source_title = resolve_discussion_source(db, draft)
    if not source_text:
        raise ValueError("这篇草稿没有可讨论的原文或正文")
    draft_status.set_running(db, draft.id, "正在准备讨论…", kind="discuss", phase="queued")
    return start_task(
        "draft_discuss",
        {"draft_id": draft.id, "creator_id": draft.creator_id, "base_edit_revision": draft.edit_revision,
         "source_text": source_text, "source_title": source_title},
        discussion_task,
    )


__all__ = [
    "create_placeholder_draft",
    "discussion_task",
    "generation_task",
    "resolve_discussion_source",
    "start_discussion",
    "start_generation",
    "start_rework",
]
