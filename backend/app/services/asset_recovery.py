"""R-284 预览及手动恢复本人作品的归档素材。读取不改状态、不调用模型。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..core.timeutil import now
from ..models import AuthorAsset, BackgroundTask, Creator, PersonaTag, Video
from .author_assets import _transcript_map, covered_video_ids, resolve_evidence, source_videos
from .generation_validators import json_dict, json_list


def _redlines(db: Session, creator_id: int) -> set[str]:
    query = db.query(PersonaTag.label).filter(
        PersonaTag.creator_id == creator_id, PersonaTag.status == "confirmed",
        or_(PersonaTag.category == "redline", PersonaTag.layer == "forbidden"),
    )
    return {label.strip() for (label,) in query if label.strip()}


def _check(
    asset: AuthorAsset, sources: dict[int, Video], redlines: set[str],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    refs = json_list(asset.evidence_refs)
    item: dict[str, Any] = {
        "id": asset.id, "video_id": None, "title": "", "content": asset.content,
        "quote": "", "eligible": False, "reason": "作品或转写已不可用", "digest": "",
    }
    if not refs or not asset.content.strip() or any(
        not isinstance(r, dict) or type(r.get("video_id")) is not int or r["video_id"] not in sources
        or type(r.get("transcript_id")) is not int for r in refs
    ):
        return item, []
    videos = [sources[r["video_id"]] for r in refs]
    transcripts = _transcript_map(videos)
    checked = resolve_evidence(refs, transcripts)
    item.update(video_id=videos[0].id, title=videos[0].title)
    if len(checked) != len(refs):
        item["reason"] = "转写已更换、原话已失效或无法确定唯一位置"
        return item, []
    item["quote"] = checked[0]["quote"]
    if any(word in text for word in redlines for text in [asset.content, *(r["quote"] for r in checked)]):
        item["reason"] = "与已确认的禁区冲突"
        return item, []
    snapshot = [
        asset.creator_id, asset.id, asset.asset_kind, asset.status, asset.content, asset.content_hash,
        asset.source_kind, asset.source_id, asset.context_json, asset.evidence_refs, asset.updated_at.isoformat(),
        [(v.id, v.title, transcripts[v.id][0].id, transcripts[v.id][1]) for v in videos],
    ]
    digest = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False).encode()).hexdigest()
    item.update(eligible=True, reason="", digest=digest)
    return item, checked


def _rebuild_task_id(db: Session, creator_id: int) -> int | None:
    rows = (db.query(BackgroundTask.id, BackgroundTask.payload)
            .filter(BackgroundTask.kind == "author_assets").order_by(BackgroundTask.id.desc()))
    for task_id, raw in rows:
        payload = json_dict(raw)
        if payload.get("creator_id") == creator_id and "video_id" not in payload:
            return task_id
    return None


def preview(db: Session, creator_id: int, offset: int, limit: int, q: str = "") -> dict[str, Any]:
    videos = source_videos(db, creator_id)
    sources = {v.id: v for v in videos}
    redlines = _redlines(db, creator_id)
    rows = db.query(AuthorAsset).filter(
        AuthorAsset.creator_id == creator_id, AuthorAsset.status == "archived",
        AuthorAsset.source_kind.in_(["asr", "published"]),
    ).order_by(AuthorAsset.id.desc()).populate_existing()
    items = [_check(row, sources, redlines)[0] for row in rows]
    recoverable = sum(1 for item in items if item["eligible"])
    needle = q.strip().casefold()
    if needle:
        items = [item for item in items if any(needle in item[k].casefold() for k in ("title", "quote", "content"))]
    return {
        "total_videos": len(videos), "covered_videos": len(covered_video_ids(db, creator_id, videos)),
        "recoverable_count": recoverable,
        "total": len(items), "items": items[offset:offset + limit], "rebuild_task_id": _rebuild_task_id(db, creator_id),
    }


def restore(db: Session, creator_id: int, selected: dict[int, str]) -> dict[str, Any]:
    try:
        owner = db.query(Creator.id).filter(
            Creator.id == creator_id, Creator.kind == "owner", Creator.is_current.is_(True),
        ).with_for_update().first()
        if not owner:
            raise HTTPException(409, "主博主已切换，请刷新后重试")
        rows = db.query(AuthorAsset).filter(
            AuthorAsset.creator_id == creator_id, AuthorAsset.id.in_(selected.keys()),
        ).order_by(AuthorAsset.id).with_for_update().populate_existing().all()
        if len(rows) != len(selected):
            raise HTTPException(404, "素材不存在")
        video_ids = {r["video_id"] for row in rows for r in json_list(row.evidence_refs)
                     if isinstance(r, dict) and type(r.get("video_id")) is int}
        videos = {v.id: v for v in source_videos(db, creator_id, video_ids, lock=True)}
        redlines = _redlines(db, creator_id)
        checked = {}
        for row in rows:
            if row.status != "archived" or row.source_kind not in ("asr", "published"):
                raise HTTPException(409, "素材状态已变化，请刷新后重试")
            item, refs = _check(row, videos, redlines)
            if not item["eligible"] or item["digest"] != selected[row.id]:
                raise HTTPException(409, "原话或素材已变化，请刷新后重试")
            checked[row.id] = refs
        stamp = now()
        for row in rows:
            context = json_dict(row.context_json)
            context["recovery"] = {"from_status": row.status, "confirmed_at": stamp.isoformat()}
            row.context_json = json.dumps(context, ensure_ascii=False)
            row.evidence_refs = json.dumps(checked[row.id], ensure_ascii=False)
            row.status, row.updated_at = "active", stamp
        db.commit()
    except Exception:
        db.rollback()
        raise
    counts = preview(db, creator_id, 0, 0)
    return {"restored_ids": list(selected), **{k: counts[k] for k in ("total_videos", "covered_videos", "recoverable_count")}}
