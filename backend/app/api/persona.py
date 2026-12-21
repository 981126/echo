"""人设档案接口：查看/手动添加/确认或拒绝 AI 建议/触发初始化。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from ..db import get_db
from ..services import asset_recovery
from ..services.creator_service import current_creator_id
from ..models.persona import PersonaCheck, PersonaTag
from ..schemas.persona import (
    PersonaCheckOut,
    PersonaDecision,
    PersonaTagCreate,
    PersonaTagOut,
    PersonaTagUpdate,
)
from ..services.ingest import (
    persona_auto_confirm_backlog_task,
    persona_init_task,
    persona_incremental_task,
    persona_rebuild_task,
)
from ..tasks import start_task

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


class AssetSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(strict=True, gt=0, le=2147483647)
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")


class AssetRecovery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AssetSelection] = Field(min_length=1, max_length=50)

    @field_validator("items")
    @classmethod
    def unique(cls, items: list[AssetSelection]) -> list[AssetSelection]:
        if len({row.id for row in items}) != len(items):
            raise ValueError("不能重复勾选同一份素材")
        return items


def _asset_owner(db: Session) -> int:
    creator_id = current_creator_id(db)
    if not creator_id:
        raise HTTPException(400, "请先选择主博主")
    return creator_id


@router.get("/author-assets/recovery")
def preview_assets(
    offset: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=50),
    q: str = Query("", max_length=100), db: Session = Depends(get_db),
) -> dict[str, Any]:
    return asset_recovery.preview(db, _asset_owner(db), offset, limit, q)


@router.post("/author-assets/recovery")
def restore_assets(payload: AssetRecovery, db: Session = Depends(get_db)) -> dict[str, Any]:
    return asset_recovery.restore(db, _asset_owner(db), {item.id: item.digest for item in payload.items})


@router.get("", response_model=list[PersonaTagOut])
def list_persona(status: str = "", db: Session = Depends(get_db)):
    q = db.query(PersonaTag)
    cid = current_creator_id(db)
    if cid:
        q = q.filter(PersonaTag.creator_id == cid)
    if status:
        q = q.filter(PersonaTag.status == status)
    return q.order_by(PersonaTag.category, PersonaTag.id).all()



@router.post("/confirm-all", response_model=dict)
def confirm_all_suggested(db: Session = Depends(get_db)):
    """一键把当前博主的全部「待确认建议」标记为已确认。"""
    q = db.query(PersonaTag).filter(PersonaTag.status == "suggested")
    cid = current_creator_id(db)
    if cid:
        q = q.filter(PersonaTag.creator_id == cid)
    count = q.update({"status": "confirmed"}, synchronize_session=False)
    db.commit()
    return {"ok": True, "count": count}


@router.post("/reject-all", response_model=dict)
def reject_all_suggested(db: Session = Depends(get_db)):
    """一键把当前博主的全部「待确认建议」标记为已拒绝（R-123，与单条拒绝同语义留痕）。"""
    q = db.query(PersonaTag).filter(PersonaTag.status == "suggested")
    cid = current_creator_id(db)
    if cid:
        q = q.filter(PersonaTag.creator_id == cid)
    count = q.update({"status": "rejected"}, synchronize_session=False)
    db.commit()
    return {"ok": True, "count": count}

@router.post("/tags", response_model=PersonaTagOut)
def add_manual_tag(payload: PersonaTagCreate, db: Session = Depends(get_db)):
    data = {k: v for k, v in payload.model_dump().items() if k != "source"}
    tag = PersonaTag(**data, source="manual", status="confirmed", confirm_strength=3, creator_id=current_creator_id(db))
    db.add(tag)
    db.commit()
    db.refresh(tag)
    return tag


@router.post("/tags/{tag_id}/decision", response_model=PersonaTagOut)
def decide_tag(tag_id: int, payload: PersonaDecision, db: Session = Depends(get_db)):
    tag = db.get(PersonaTag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")
    tag.status = payload.status
    if payload.status == "confirmed":
        tag.confirm_strength = 3  # R-182：作者确认 = 强度最高
    db.commit()
    db.refresh(tag)
    return tag


@router.patch("/tags/{tag_id}", response_model=PersonaTagOut)
def update_tag(tag_id: int, payload: PersonaTagUpdate, db: Session = Depends(get_db)):
    """编辑人设标签（标签/描述/类别/分层/证据）。"""
    tag = db.get(PersonaTag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")
    if payload.label.strip():
        tag.label = payload.label.strip()
    tag.description = payload.description
    tag.dimension = (payload.dimension or "").strip()[:30]
    tag.category = payload.category
    tag.layer = payload.layer
    tag.evidence = payload.evidence
    db.commit()
    db.refresh(tag)
    return tag


@router.delete("/tags/{tag_id}", response_model=dict)
def delete_tag(tag_id: int, db: Session = Depends(get_db)):
    """删除人设标签。"""
    tag = db.get(PersonaTag, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="标签不存在")
    db.delete(tag)
    db.commit()
    return {"ok": True}


class BatchDeleteIn(BaseModel):
    ids: list[int] = []


@router.post("/tags/batch-delete", response_model=dict)
def batch_delete_tags(payload: BatchDeleteIn, db: Session = Depends(get_db)):
    """批量删除人设标签（已确认档案多选删除，R-123）。只删当前博主的标签，找不到的忽略。"""
    ids = [int(x) for x in (payload.ids or [])]
    if not ids:
        return {"ok": True, "deleted": 0}
    q = db.query(PersonaTag).filter(PersonaTag.id.in_(ids))
    cid = current_creator_id(db)
    if cid:
        q = q.filter(PersonaTag.creator_id == cid)
    rows = q.all()
    for tag in rows:
        db.delete(tag)
    db.commit()
    return {"ok": True, "deleted": len(rows)}


@router.get("/phrases/suggest", response_model=dict)
def suggest_phrases(limit: int = 12, db: Session = Depends(get_db)):
    """像我金句库（R-030③）：从高表现素材提取短句候选，供作者一键收为风格锚点。"""
    from ..services.persona import suggest_phrase_candidates

    items = suggest_phrase_candidates(db, limit=max(1, min(limit, 30)))
    return {"items": items}


@router.post("/init")
def init_persona(db: Session = Depends(get_db)):
    """用全部历史转写稿初始化/刷新人设档案（后台任务，建议非广告视频转写完成后调用）。

    R-125：已有进行中(pending/running)的 persona_init 时拒绝重复入队，防连点/重复点击重复生成。
    """
    from ..models.task import BackgroundTask

    dup = (
        db.query(BackgroundTask)
        .filter(BackgroundTask.kind == "persona_init", BackgroundTask.status.in_(["pending", "running"]))
        .order_by(BackgroundTask.id.desc())
        .first()
    )
    if dup is not None:
        raise HTTPException(status_code=409, detail="已有「用历史转写稿初始化人设」任务进行中，请稍候再试")
    cid = current_creator_id(db)
    task_id = start_task("persona_init", {"creator_id": cid}, persona_init_task)
    return {"task_id": task_id}


@router.post("/rebuild")
def rebuild_persona(db: Session = Depends(get_db)):
    """R-182 方案B：推倒重建人设档案（清空旧档案 → 四层全量重建为待确认建议）。

    已有重建/初始化任务进行中时拒绝重复入队，防连点。
    """
    from ..models.task import BackgroundTask

    dup = (
        db.query(BackgroundTask)
        .filter(
            BackgroundTask.kind.in_(["persona_rebuild", "persona_init"]),
            BackgroundTask.status.in_(["pending", "running"]),
        )
        .order_by(BackgroundTask.id.desc())
        .first()
    )
    if dup is not None:
        raise HTTPException(status_code=409, detail="已有人设重建/初始化任务进行中，请稍候再试")
    cid = current_creator_id(db)
    task_id = start_task("persona_rebuild", {"creator_id": cid}, persona_rebuild_task)
    return {"task_id": task_id}


@router.post("/auto-confirm-backlog")
def auto_confirm_backlog(db: Session = Depends(get_db)):
    """R-208：按同规则批量处理历史积压的待确认建议（后台任务，非禁区+高置信自动进档）。"""
    from ..models.task import BackgroundTask

    dup = (
        db.query(BackgroundTask)
        .filter(
            BackgroundTask.kind == "persona_auto_confirm_backlog",
            BackgroundTask.status.in_(["pending", "running"]),
        )
        .order_by(BackgroundTask.id.desc())
        .first()
    )
    if dup is not None:
        raise HTTPException(status_code=409, detail="已有「待确认建议清理」任务进行中，请稍候再试")
    cid = current_creator_id(db)
    task_id = start_task("persona_auto_confirm_backlog", {"creator_id": cid}, persona_auto_confirm_backlog_task)
    return {"task_id": task_id}


# ---------- 增量 vs 全量 5% 对齐校验（R-128） ----------
@router.get("/check/latest", response_model=PersonaCheckOut | None)
def latest_persona_check(db: Session = Depends(get_db)):
    """返回当前博主最近一次「增量 vs 全量」对齐校验结果（无则 null）。"""
    q = db.query(PersonaCheck)
    cid = current_creator_id(db)
    if cid:
        q = q.filter(PersonaCheck.creator_id == cid)
    return q.order_by(PersonaCheck.id.desc()).first()


@router.post("/recheck", response_model=dict)
def recheck_persona(db: Session = Depends(get_db)):
    """手动重跑一次增量人设校验（增量 + 全量重算对照），进行中拒绝重复入队（R-128）。"""
    from ..models.task import BackgroundTask

    dup = (
        db.query(BackgroundTask)
        .filter(BackgroundTask.kind == "persona_incremental", BackgroundTask.status.in_(["pending", "running"]))
        .order_by(BackgroundTask.id.desc())
        .first()
    )
    if dup is not None:
        raise HTTPException(status_code=409, detail="已有「人设增量校验」任务进行中，请稍候再试")
    cid = current_creator_id(db)
    task_id = start_task(
        "persona_incremental", {"creator_id": cid, "video_id": 0, "manual": True}, persona_incremental_task
    )
    return {"task_id": task_id}


# ---------- 表达风格（R-057）：画像查看 + AI 腔禁用词编辑 ----------
@router.get("/style", response_model=dict)
def style_overview(db: Session = Depends(get_db)):
    """返回自动统计的作者语言习惯 + 当前 AI 腔禁用词清单 + 表现最好的素材节选。"""
    import json

    from ..core.style_profile import build_style_profile, default_avoid_words, format_style_profile
    from ..services.author_style import _weight_map
    from ..services.author_samples import published_texts
    from ..models.kv import Kv

    rows = published_texts(db, current_creator_id(db) or 0)
    texts = [t for _, t in rows]
    profile = build_style_profile(texts)
    row = db.get(Kv, "ai_no_words")
    avoid = []
    if row is not None:
        try:
            avoid = [str(x).strip() for x in json.loads(row.value or "[]") if str(x).strip()]
        except (TypeError, ValueError):
            avoid = []
    # R-240 S3：一次批量算权重 + 只排一次序（原来两个 sorted 各逐条查一遍指标）
    weights = _weight_map(db, [v for v, _ in rows])
    ordered = sorted(rows, key=lambda vt: weights.get(vt[0].id, 0.0), reverse=True)
    weighted = ordered[:3]
    # R-131：风格范本（必定注入生成上下文）+ 风格样本条数
    from ..services.author_style import _style_anchor_ids

    available = {v.id for v, _ in rows}
    anchor_ids = [i for i in _style_anchor_ids(db) if i in available]
    candidates = ordered[:20] + [(v, t) for v, t in ordered[20:] if v.id in anchor_ids]
    count_row = db.get(Kv, "style_sample_count")
    try:
        sample_count = int(count_row.value) if count_row is not None and count_row.value else 5
    except (TypeError, ValueError):
        sample_count = 5
    return {
        "count": len(texts),
        "profile": format_style_profile(profile),
        **{key: profile.get(key) for key in ("sentence_count", "question_ratio", "exclaim_ratio", "unpunctuated_count")},
        "avoid_words": avoid or default_avoid_words(),
        "top_weighted": [
            {"title": v.title or "", "text": text[:300]} for v, text in weighted
        ],
        "anchor_ids": anchor_ids,
        "anchor_candidates": [
            {"id": v.id, "title": v.title or f"素材#{v.id}", "text": text[:80]} for v, text in candidates
        ],
        "sample_count": max(3, min(8, sample_count)),
    }


@router.put("/style", response_model=dict)
def save_style_words(payload: dict, db: Session = Depends(get_db)):
    """保存 AI 腔禁用词 / 风格范本素材 / 风格样本条数（R-057 / R-131）。"""
    import json

    from ..models.kv import Kv

    def _set(key: str, value: str) -> None:
        row = db.get(Kv, key)
        if row is None:
            db.add(Kv(key=key, value=value))
        else:
            row.value = value

    if "avoid_words" in payload:
        words = payload.get("avoid_words")
        if not isinstance(words, list):
            raise HTTPException(status_code=400, detail="avoid_words 必须是数组")
        cleaned = [str(x).strip() for x in words if str(x).strip()]
        _set("ai_no_words", json.dumps(cleaned, ensure_ascii=False))
    if "anchor_ids" in payload:
        ids = payload.get("anchor_ids")
        if not isinstance(ids, list):
            raise HTTPException(status_code=400, detail="anchor_ids 必须是数组")
        cleaned_ids: list[int] = []
        for x in ids:
            try:
                cleaned_ids.append(int(x))
            except (TypeError, ValueError):
                continue
        from ..services.author_samples import published_texts
        if set(cleaned_ids) - {v.id for v, _ in published_texts(db, current_creator_id(db) or 0)}:
            raise HTTPException(status_code=404, detail="范本不属于当前主博主或缺少有效口播")
        _set("style_anchor_video_ids", json.dumps(cleaned_ids, ensure_ascii=False))
    if "sample_count" in payload:
        raw = payload.get("sample_count")
        try:
            n = int(raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="sample_count 必须是数字") from None
        _set("style_sample_count", str(max(3, min(8, n))))
    db.commit()
    from ..services.author_style import _style_anchor_ids

    return {"ok": True, "avoid_words": _avoid_words_out(db), "anchor_ids": _style_anchor_ids(db)}


def _avoid_words_out(db: Session) -> list[str]:
    import json

    from ..core.style_profile import default_avoid_words
    from ..models.kv import Kv

    row = db.get(Kv, "ai_no_words")
    if row is None:
        return default_avoid_words()
    try:
        data = json.loads(row.value or "[]")
    except (TypeError, ValueError):
        return default_avoid_words()
    return [str(x).strip() for x in data if str(x).strip()] or default_avoid_words()

