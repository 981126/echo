"""脚本历史只读投影。不同存储中的 ID 只在所属草稿和记录类型内生效。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session, load_only

from ..models.author_generation import GenerationRun
from ..models.discussion import DraftDiscussion
from ..models.draft import Draft
from ..models.task import BackgroundTask
from .creator_service import current_creator_id
from .discussion_service import matches_discussion_task, model_label
from .generation_validators import content_hash, draft_hash, json_dict, json_list
from .history_basis import basis_view, legacy_basis
from .history_safety import array, as_dict, number, objects, public_note, safe_text
from .history_sources import source_view
from .review_edit import _edits
from .script_duration import duration

_KEY = re.compile(r"(?:generation|discussion|orphan):[1-9]\d{0,18}|legacy:[1-9]\d{0,18}:(?:[1-9]\d{0,18}|index-\d{1,18}|empty)|snapshot")
_RUNNING = ("running", "queued")
_OLD_SOURCES = ("online_sources", "references", "sources", "search_queries")


def visible_draft(db: Session, draft_id: int, *, lock: bool = False) -> Draft:
    if not 0 < draft_id <= 2**63 - 1:
        raise HTTPException(422, "无效的草稿编号")
    draft = db.get(Draft, draft_id, with_for_update=lock, populate_existing=lock)
    if not draft or draft.status == "deleted":
        raise HTTPException(404, "草稿不存在")
    if not draft.creator_id or draft.creator_id != current_creator_id(db):
        raise HTTPException(403, "无权访问该草稿")
    return draft


def _time(value: Any) -> str | None:
    try:
        return datetime.fromisoformat(value).isoformat() if isinstance(value, str) else None
    except ValueError:
        return None


def _model(info: dict) -> str | None:
    return model_label(safe_text(info.get("vendor")), safe_text(info.get("model") or info.get("model_id"))) or None


def _configured(header: dict) -> dict[str, str | None]:
    result: dict[str, str | None] = {}
    for key in ("gen", "critic"):
        slot = as_dict(header.get(key))
        result[key] = safe_text(slot.get("label")) or _model(slot)
    return result


def _header_text(header: dict) -> str:
    public = {k: header[k] for k in ("rounds", "rounds_done", "degraded", "reverted")
              if k in header and type(header[k]) in (int, bool)}
    for key in ("gen", "critic"):
        slot = as_dict(header.get(key))
        public[key] = {k: safe_text(slot[k]) for k in ("slot", "vendor", "model", "label") if k in slot}
    return json.dumps(public, ensure_ascii=False)


def _message(row: dict) -> dict:
    kind = safe_text(row.get("kind"))
    text = public_note(row.get("content")) if kind == "note" else safe_text(row.get("content"))
    if kind == "run":
        text = _header_text(json_dict(row.get("content")))
    return {
        "id": number(row.get("id")), "round": number(row.get("round")),
        "actor": safe_text(row.get("actor")), "kind": kind, "content": text,
        "used_slot": safe_text(row.get("used_slot")), "vendor": safe_text(row.get("vendor")),
        "model_id": safe_text(row.get("model_id")), "model_label": _model(row) or "",
        "created_at": _time(row.get("created_at")),
    }


def _discussion_rows(db: Session, draft: Draft) -> list[dict]:
    rows = db.query(DraftDiscussion).filter_by(draft_id=draft.id).order_by(DraftDiscussion.id)
    return [{**vars(row), "created_at": row.created_at.isoformat()} for row in rows]


@dataclass
class _Record:
    summary: dict[str, Any]
    run: GenerationRun | None = None
    header: dict = field(default_factory=dict)
    messages: list[dict] = field(default_factory=list)
    old: dict = field(default_factory=dict)
    legacy: dict | None = None


def _summary(key: str, kind: str, created: str | None, status: str = "unknown") -> dict:
    return {
        "record_key": key, "kind": kind, "action": kind, "created_at": created,
        "status": status, "stage": None, "current": None, "reverted": False,
        "has_revision": False, "quality_passed": False, "notice": None,
    }


def _groups(rows: list[dict], owner_id: int | None, legacy: int | None = None) -> list[_Record]:
    """有明确归属的消息按 ID 取。老数据按头切分，缺头的段单列。"""
    result: list[_Record] = []
    explicit: dict[int, _Record | None] = {}
    heads: dict[int, _Record | None] = {}
    for pos, row in enumerate(rows):
        if row.get("kind") != "run":
            continue
        header = json_dict(row.get("content"))
        head_id = number(row.get("id")) or f"index-{pos}"
        key = f"legacy:{legacy}:{head_id}" if legacy else f"discussion:{head_id}"
        kind = "legacy" if legacy else ("rewrite" if header.get("entry") == "rewrite" else "discuss")
        status = safe_text(header.get("status"))
        if status not in (*_RUNNING, "succeeded", "failed", "interrupted"):
            status = "succeeded" if number(header.get("rounds_done")) is not None else "unknown"
        summary = _summary(key, kind, _time(row.get("created_at")), status)
        summary.update(stage=safe_text(header.get("phase")) or None, reverted=header.get("reverted") is True)
        if not header and row.get("content") != "{}":
            summary["notice"] = "部分记录无法读取"
        valid = "creator_id" not in header or number(header["creator_id"]) == owner_id
        record = _Record(summary, header=header) if valid else None
        heads[pos] = record
        for mid in array(header.get("message_ids")):
            if number(mid):
                explicit[mid] = record if mid not in explicit else None

    current: _Record | None = None
    orphan: _Record | None = None
    hidden = False
    for pos, row in enumerate(rows):
        if pos in heads:
            current, orphan = heads[pos], None
            hidden = current is None
            if current:
                result.append(current)
            continue
        row_id = number(row.get("id"))
        if row_id and row_id in explicit:
            target = explicit[row_id]
            if target:
                target.messages.append(row)
        elif hidden:
            continue
        elif current and "message_ids" not in current.header:
            current.messages.append(row)
        else:
            if orphan is None:
                key = f"legacy:{legacy}:{row_id or f'index-{pos}'}" if legacy else f"orphan:{row_id}"
                summary = _summary(key, "legacy" if legacy else "orphan", _time(row.get("created_at")))
                summary["notice"] = "历史记录，轮次不详"
                orphan = _Record(summary)
                result.append(orphan)
            orphan.messages.append(row)
    return result


def public_discussions(db: Session, draft: Draft) -> list[dict]:
    rows = _discussion_rows(db, draft)
    ids: set[int] = set()
    for group in _groups(rows, draft.creator_id):
        ids.update(row["id"] for row in group.messages)
        if group.summary["record_key"].startswith("discussion:"):
            ids.add(int(group.summary["record_key"].split(":")[1]))
    return [_message(row) for row in rows if row["id"] in ids]


def _generation(run: GenerationRun, digest: str) -> _Record:
    inputs, data = json_dict(run.input_context), json_dict(run.draft_json)
    action = "review" if inputs.get("review_only") else "retry" if inputs.get("retry") else (
        "rework" if inputs.get("parent_run_id") or inputs.get("rework") else "generate")
    status = "interrupted" if run.status == "failed" and "中断" in run.error else run.status
    summary = _summary(f"generation:{run.id}", "generation", run.created_at.isoformat(), status)
    if all(isinstance(data.get(k), str) for k in ("title", "cover_text", "script")) and data["script"]:
        summary["current"] = content_hash(data["title"], data["cover_text"], data["script"]) == digest
    writing = as_dict(as_dict(json_dict(run.attempts_json).get("stages")).get("writing"))
    revised = bool(as_dict(data.get("duration_revision"))) and not (inputs.get("review_only") or writing.get("reused_from"))
    summary.update(stage=run.stage, action=action, has_revision=bool(revised),
                   quality_passed=status == "succeeded" and run.quality_passed)
    if status in ("failed", "interrupted"):
        summary["notice"] = "任务中断，已保留完成的步骤" if status == "interrupted" else "本次创作失败，已保留完成的步骤"
    elif not data and run.draft_json not in ("", "{}"):
        summary["notice"] = "部分记录无法读取"
    return _Record(summary, run=run)


def _records(db: Session, draft: Draft, *, discussions_only: bool = False) -> list[_Record]:
    rows = _discussion_rows(db, draft)
    result = _groups(rows, draft.creator_id)
    seen = {(row["id"], row["content"]) for row in rows}
    digest = draft_hash(draft)
    runs = db.query(GenerationRun).filter_by(creator_id=draft.creator_id, draft_id=draft.id).options(
        load_only(GenerationRun.id, GenerationRun.status, GenerationRun.created_at, GenerationRun.stage,
                  GenerationRun.input_context, GenerationRun.draft_json, GenerationRun.error, GenerationRun.attempts_json,
                  GenerationRun.quality_passed)
    ).order_by(GenerationRun.id)
    if discussions_only:
        runs = runs.filter(GenerationRun.status == "legacy")
    for group in result:
        if group.header.get("content_hash"):
            group.summary["current"] = group.header["content_hash"] == digest
    for run in runs:
        if run.status != "legacy":
            result.append(_generation(run, digest))
            continue
        migrated = objects(json_dict(run.attempts_json).get("legacy_discussions"))
        historical = []
        repeated_heads: set[str] = set()
        for row in migrated:
            mid = number(row.get("id"))
            content = row.get("content")
            signature = (mid or 0, content if isinstance(content, str) else "")
            if mid and signature in seen:
                if row.get("kind") != "run":
                    continue
                # 重复的头仍参与分组，避免把他人名下仅在迁移副本中的发言当作无头消息。
                repeated_heads.add(f"legacy:{run.id}:{mid}")
            if mid:
                seen.add(signature)
            historical.append(row)
        if historical and all(number(row.get("id")) for row in historical):
            historical.sort(key=lambda row: row["id"])
        result.extend(group for group in _groups(historical, draft.creator_id, run.id)
                      if group.messages or group.summary["record_key"] not in repeated_heads)
        if not migrated:
            summary = _summary(f"legacy:{run.id}:empty", "legacy", None)
            summary["notice"] = "历史消息未记录或无法读取"
            result.append(_Record(summary))

    quality = json_dict(draft.quality)
    header_id = quality.get("discussion_header_id")
    legacy = legacy_basis(quality)
    if header_id is not None:
        # 明确的归属失效时不能退到未归属资料，也不能套到迁移前同号消息上。
        target = f"discussion:{number(header_id)}"
        for entry in result:
            if entry.summary["record_key"] == target:
                entry.legacy = legacy
                break
        legacy = None
    old = as_dict(quality.get("unassigned_search"))
    if not old and header_id is None:
        old = quality
    if not any(any(public_search_row(row, key == "search_queries").values())
               for key in _OLD_SOURCES for row in objects(old.get(key))):
        old = {}
    if legacy or old:
        summary = _summary("snapshot", "snapshot", None)
        summary["notice"] = "历史资料，未记录所属轮次" if legacy else "历史来源，未记录所属轮次"
        if legacy and old:
            summary["notice"] += "，无法确认创作依据和联网来源是否属于同轮"
        result.append(_Record(summary, old=old, legacy=legacy))

    pending = [row for row in result if row.summary["status"] == "running" and number(row.header.get("task_id"))]
    if pending:
        interrupted = db.query(BackgroundTask).filter(
            BackgroundTask.id.in_([row.header["task_id"] for row in pending]), BackgroundTask.status == "failed")
        tasks = {task.id: task for task in interrupted}
        for entry in pending:
            task = tasks.get(entry.header["task_id"])
            if task and matches_discussion_task(entry.header, task, draft.id):
                entry.summary.update(status="interrupted", notice="任务已中断，保留已完成的步骤")
    result.sort(key=lambda r: (r.summary["created_at"] or "", r.summary["kind"] != "snapshot",
                               r.summary["kind"], tuple(map(int, re.findall(r"\d+", r.summary["record_key"])))), reverse=True)
    return result


def list_history(db: Session, draft: Draft) -> dict:
    items = [r.summary for r in _records(db, draft)]
    active = next((s["record_key"] for s in items if s["status"] in _RUNNING), None)
    return {"draft_id": draft.id, "items": items, "active_key": active}


def _step(kind: str, text: str, *, status: str = "completed", actor: str = "system",
          model: str | None = None, at: str | None = None, round_no: int | None = None,
          reused: str | None = None, review: dict | None = None) -> dict:
    label = {"system": "系统", "writer": "写稿方", "reviewer": "审稿方"}.get(actor, actor)
    return {"kind": kind, "text": text, "actor": label, "status": status, "model_label": model,
            "created_at": at, "round": round_no, "reused_from": reused, "review": review}


def _review(data: dict) -> dict:
    out = {k: data[k] for k in ("executed", "logic_passed") if type(data.get(k)) is bool}
    for key in ("author_score", "attraction_score"):
        score = data.get(key)
        if isinstance(score, (int, float)) and not isinstance(score, bool) and 1 <= score <= 5:
            out[key] = score
    for key in ("issues", "hard_issues", "edits"):
        fields = ("quote", "replacement", "reason") if key == "edits" else ("dimension", "quote", "problem", "fix")
        out[key] = [{k: safe_text(row[k]) for k in fields if k in row} for row in objects(data.get(key))]
    out["watch"] = {}
    for criterion in ("first5", "hold", "follow", "response"):
        info = as_dict(as_dict(data.get("watch")).get(criterion))
        score = info.get("score")
        if isinstance(score, (int, float)) and not isinstance(score, bool) and 1 <= score <= 5:
            out["watch"][criterion] = {"score": score, "quote": safe_text(info.get("quote")),
                                       "reason": safe_text(info.get("reason"))}
    for key in ("promise_quote", "payoff_quote", "angle_quote", "experiment_quote", "answer_quote"):
        if key in data:
            out[key] = safe_text(data[key])
    return out


def _has_review_data(report: dict) -> bool:
    """明确的未执行或未通过也是记录。只有空字段或损坏明细不能视作末审。"""
    for value in report.values():
        if isinstance(value, list):
            if any(text.strip() for row in value for text in row.values()):
                return True
        elif isinstance(value, str):
            if value.strip():
                return True
        elif isinstance(value, bool) or value:
            return True
    return False


def _opening_check(attempts: dict) -> dict | None:
    opening = as_dict(as_dict(attempts.get("stages")).get("opening_check"))
    saved = as_dict(opening.get("preview"))
    preview = {"text": safe_text(saved.get("text")), "characters": number(saved.get("characters")),
               "sample_count": number(saved.get("sample_count"))}
    warnings = [{"detail": text} for row in objects(opening.get("warnings"))
                if (text := public_note(row.get("detail")).strip())]
    if not warnings and not preview["text"] and preview["characters"] is None and preview["sample_count"] is None:
        return None
    return {"preview": preview, "warnings": warnings}


def _pitch_text(run: GenerationRun, pitch: dict, stage: dict) -> str:
    source = safe_text(pitch.get("source"))
    label = {"origin": "作者指定讲法", "selected": "选定角度", "fallback": "按题直写", "model": "模型构思"}.get(source)
    selected = json_dict(run.selected_angle_json)
    lines = [s for s in (label, safe_text(pitch.get("text") or selected.get("title"))) if s]
    for key in ("audience", "stance", "opening", "development", "question", "answer", "payoff"):
        text = safe_text(pitch.get(key))
        if text and text not in lines:
            lines.append(text)
    for row in objects(stage.get("candidates")) + objects(json_list(run.angles_json)):
        text = safe_text(row.get("stance") or row.get("title"))
        if text and text not in lines:
            lines.append("备选讲法 · " + text)
    return "\n".join(lines)


def _generation_steps(record: _Record, run: GenerationRun, parent: str | None, evidence: dict,
                      *, quality: dict | None = None) -> dict:
    attempts, data = json_dict(run.attempts_json), json_dict(run.draft_json)
    trace = json_dict(run.model_trace_json)
    stages = as_dict(attempts.get("stages"))
    inputs = json_dict(run.input_context)
    writing = as_dict(stages.get("writing"))
    reused = inputs.get("review_only") or writing.get("reused_from")
    if "reused_from" in writing and parent != f"generation:{number(writing['reused_from'])}":
        parent = None
    raw_reviews = json_list(run.reviews_json)
    reviews = objects(raw_reviews)
    if quality is not None:
        quality["opening_check"] = _opening_check(attempts)
    revision = as_dict(data.get("duration_revision")) if record.summary["has_revision"] else {}
    steps: list[dict] = []

    def add(kind: str, text: str, role: str, *, review: dict | None = None, reuse: bool = False) -> None:
        stage = as_dict(stages.get(kind))
        status = ("reused" if parent else "unknown") if reuse else "completed"
        if not reuse and run.stage == kind and record.summary["status"] in ("failed", "interrupted", "running"):
            status = record.summary["status"]
        steps.append(_step(kind, text, actor=role, status=status,
                           at=_time(stage.get("completed_at")), model=None if reuse else _model(as_dict(trace.get(kind))),
                           reused=parent if reuse else None, review=review))

    if stages.get("assets") or run.stage == "assets":
        add("assets", "查找本人素材与相关依据", "system")
    if not reused:
        pitch = _pitch_text(run, as_dict(evidence.get("pitch")), as_dict(stages.get("pitch")))
        if pitch or trace.get("pitch") or run.stage == "pitch":
            add("pitch", pitch, "writer")
    if data.get("script") or writing or attempts.get("write_count") or run.stage == "writing":
        add("writing", "" if revision else safe_text(data.get("script")), "writer", reuse=bool(reused))
    if not reused and (revision or attempts.get("expand_count") or run.stage == "expand"):
        outcome = {"running": "正在补写", "accepted": "补写稿已选为送审稿", "too_short": "补写后仍不足，待补充",
                   "needs_input": "待补充信息", "failed": "补写失败，保留初稿", "interrupted": "补写中断"}
        state = safe_text(revision.get("state"))
        add("expand", outcome.get(state, ""), "writer")
        if state in ("failed", "interrupted"):
            steps[-1]["status"] = state
    for review in reviews:
        report = _review(review)
        add("review", "", "reviewer", review=report)
        # 仅原列表末项能作为末审。损坏的末项不可用上一份可读报告替代。
        if quality is not None and review is raw_reviews[-1] and _has_review_data(report):
            quality["review_step_index"] = len(steps) - 1
            body = data.get("script")
            eligible = _edits(review, body) if isinstance(body, str) else {}
            quality["edit_indices"] = [i if i in eligible else None
                                       for i, item in enumerate(array(review.get("edits"))) if isinstance(item, dict)]
    if not reviews and (attempts.get("review_count") or run.stage == "review"):
        add("review", "", "reviewer")
    elif not reviews and run.status not in _RUNNING:
        steps.append(_step("note", "未审稿"))
    for question in array(evidence.get("questions")):
        if safe_text(question):
            steps.append(_step("question", safe_text(question)))
    stats = as_dict(data.get("duration"))
    summary = {k: stats[k] for k in ("chars", "seconds", "min_chars", "missing_chars", "met")
               if type(stats.get(k)) in (int, float, bool)}
    return {"steps": steps, "rounds": None, "rounds_done": None, "degraded": None,
            "duration": summary or None, "notice": record.summary.get("notice")}


def _discussion(record: _Record) -> dict:
    steps = []
    for raw in record.messages:
        msg = _message(raw)
        steps.append(_step(msg["kind"], msg["content"], actor=msg["actor"], at=msg["created_at"],
                           round_no=msg["round"], model=msg["model_label"] or None))
    header = record.header
    return {"steps": steps, "configured": _configured(header), "rounds": number(header.get("rounds")),
            "rounds_done": number(header.get("rounds_done")), "degraded": header.get("degraded") is True,
            "duration": None, "notice": record.summary.get("notice")}


def _revision(run: GenerationRun | None) -> dict:
    data = as_dict(json_dict(run.draft_json).get("duration_revision")) if run else {}
    state = safe_text(data.get("state"))
    if state not in ("running", "accepted", "too_short", "needs_input", "failed", "interrupted"):
        state = ""
    result: dict[str, Any] = {"state": state or None, "notice": None if data else "本次未记录补写"}
    for prefix in ("original", "expanded"):
        body = safe_text(data.get(prefix + "_script"))
        result[prefix + "_script"] = body or None
        result[prefix + "_duration"] = None
        if body:
            result[prefix + "_duration"] = duration(body)
    return result


def _sources(record: _Record, parent: str | None, evidence: dict) -> dict:
    run = record.run
    if not run:
        return source_view(as_dict(record.header.get("search")), legacy=record.old,
                           running=record.summary["status"] in _RUNNING)
    search = as_dict(evidence.get("search"))
    if search.get("mode") == "reuse" and parent != f"generation:{number(search.get('parent_run_id'))}":
        return source_view({})
    stages = as_dict(json_dict(run.attempts_json).get("stages"))
    reviews = objects(json_list(run.reviews_json))
    return source_view(search, evidence=evidence, data=json_dict(run.draft_json),
                       facts_done=as_dict(stages.get("facts")).get("status") == "completed",
                       review=reviews[-1] if reviews else None, current=record.summary["current"],
                       parent_key=parent, running=run.status in _RUNNING)


def history_detail(db: Session, draft: Draft, key: str, view: str) -> dict:
    if not _KEY.fullmatch(key) or any(int(part) > 2**63 - 1 for part in re.findall(r"\d+", key)):
        raise HTTPException(422, "无效的创作记录编号")
    parent = None
    if key.startswith("generation:"):
        runs = db.query(GenerationRun).filter(GenerationRun.draft_id == draft.id,
            GenerationRun.creator_id == draft.creator_id, GenerationRun.status != "legacy")
        row = runs.filter(GenerationRun.id == int(key.split(":")[1])).first()
        if row is None:
            raise HTTPException(404, "未找到本篇创作记录")
        record = _generation(row, draft_hash(draft))
        pid = number(json_dict(row.input_context).get("parent_run_id"))
        if pid and pid < row.id and runs.with_entities(GenerationRun.id).filter(GenerationRun.id == pid).first():
            parent = f"generation:{pid}"
    else:
        groups = _records(db, draft, discussions_only=True)
        found = next((r for r in groups if r.summary["record_key"] == key), None)
        if found is None:
            raise HTTPException(404, "未找到本篇创作记录")
        record = found
    run = record.run
    evidence = json_dict(run.evidence_json) if run and view != "revision" else {}
    if view == "revision":
        data = _revision(run if record.summary["has_revision"] else None)
    elif view == "sources":
        data = _sources(record, parent, evidence)
    else:
        quality: dict | None = None
        if view == "thinking":
            quality = {"review_step_index": None, "opening_check": None, "edit_indices": []}
        data = _generation_steps(record, run, parent, evidence, quality=quality) if run else _discussion(record)
        if quality is not None:
            basis = basis_view(evidence, json_dict(run.input_context) if run else {},
                               json_dict(run.selected_angle_json) if run else {}, record.legacy,
                               record.summary["notice"] if key == "snapshot" else None)
            data = {"basis": basis, "sources": _sources(record, parent, evidence), "discussion": data, "quality": quality}
    return {"draft_id": draft.id, "record": record.summary, "view": view, "data": data}


def public_state(state: dict | None) -> dict | None:
    if not state:
        return None
    return {**state, "note": public_note(state.get("note")), "actor": safe_text(state.get("actor"))}


def public_quality(quality: dict) -> dict:
    """旧接口只保留原公开字段，内部关联和新增快照只供历史服务读取。"""
    result = {k: v for k, v in quality.items() if k not in (
        "unassigned_search", "discussion_header_id", "search", "duration_revision", "error")}
    if number(quality.get("discussion_header_id")):
        result["discussion_header_id"] = quality["discussion_header_id"]
    if quality.get("error"):
        result["error"] = "本次创作未完成，请查看AI思考"
    for key in _OLD_SOURCES:
        if key in quality:
            result[key] = [public_search_row(s, key == "search_queries") for s in objects(quality[key])]
    return result


def public_search_row(row: dict, query: bool) -> dict:
    from .history_safety import safe_query, safe_url

    if query:
        return {"provider": safe_text(row.get("provider")), "query": safe_query(row.get("query")),
                **{k: number(row.get(k)) for k in ("count", "raw_count", "kept_count", "elapsed_ms")}}
    item = {k: safe_text(row[k]) for k in ("title", "site", "provider", "date", "reason") if k in row}
    return {**item, "url": safe_url(row.get("url")),
            "providers": [safe_text(p) for p in array(row.get("providers"))],
            "picked": row.get("picked") is True, "content_chars": number(row.get("content_chars"))}


def public_latest(result: dict) -> dict:
    """当前稿可编辑，原编辑面板所需的阶段与模型信息仍保留。"""
    attempts = as_dict(result.get("attempts"))
    result["attempts"] = {k: attempts[k] for k in (
        "pipeline_version", "composition_version", "watch_version", "write_count", "expand_count",
        "review_count", "revision_count") if type(attempts.get(k)) in (int, str)}
    if opening := _opening_check(attempts):
        result["attempts"]["stages"] = {"opening_check": opening}
    result["review"] = _review(as_dict(result.get("review")))
    result["models"] = {
        stage: {k: safe_text(info[k]) for k in ("model", "vendor", "used_slot") if k in info}
        for stage, info in as_dict(result.get("models")).items()
        if stage in ("pitch", "writing", "expand", "review") and isinstance(info, dict)
    }
    if result.get("status") == "failed":
        result["error"] = ("补写失败，初稿已保留" if result.get("stage") == "expand"
                           else "本次创作未完成，请查看AI思考")
    else:
        result["error"] = public_note(result.get("error"))
    return result
