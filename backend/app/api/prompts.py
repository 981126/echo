"""AI 提示词版本管理接口（R-021）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..core.log import get_logger
from ..db import get_db
from ..models.prompt import AiPrompt, AiPromptDef
from ..services import prompt_service
from ..tasks import find_running_task, start_task

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)
log = get_logger("prompts")


class PromptSaveIn(BaseModel):
    content: str


class PromptEnableIn(BaseModel):
    version: int


class PromptOptimizeIn(BaseModel):
    material: str = ""


def _out(row: AiPrompt) -> dict:
    return {
        "id": row.id,
        "key": row.key,
        "version": row.version,
        "content": row.content,
        "status": row.status,
        "note": row.note,
        "created_at": row.created_at.isoformat(),
    }


def _eval_out(row) -> dict | None:
    """评测结果摘要（R-129 M115）。"""
    if row is None:
        return None
    import json

    try:
        detail = json.loads(row.detail or "{}")
    except (TypeError, ValueError):
        detail = {}
    return {
        "candidate_version": row.candidate_version,
        "base_version": row.base_version,
        "candidate_score": row.candidate_score,
        "base_score": row.base_score,
        "supported": row.supported,
        "reason": row.reason,
        "detail": detail,
        "created_at": row.created_at.isoformat(),
    }


def _meta_out(spec, row: AiPromptDef | None) -> dict:
    """R-255 注册表元数据（优先 DB 行，未迁移时用代码注册表兜底）。"""
    title = (row.title if row is not None else spec.title) or spec.title
    return {
        "key": spec.key,
        "title": title,
        "label": title,
        "module": (row.module if row is not None else spec.module) or spec.module,
        "module_label": (row.module_label if row is not None else spec.module_label) or spec.module_label,
        "purpose": (row.purpose if row is not None else spec.purpose) or spec.purpose,
        "category": (row.category if row is not None else spec.category) or spec.category,
        "editable": bool(row.editable if row is not None else spec.editable),
        "optimizable": bool(row.optimizable if row is not None else spec.optimizable),
        "llm_feature": (row.llm_feature if row is not None else spec.llm_feature) or "",
        "entry": (row.entry if row is not None else spec.entry) or "",
        "code_ref": (row.code_ref if row is not None else spec.code_ref) or "",
        "sort_order": int(row.sort_order if row is not None else spec.sort_order),
        "group": prompt_service.prompt_group(spec.key),
    }


@router.get("/keys", response_model=list[dict])
def list_keys(db: Session = Depends(get_db)):
    """全部提示词（R-255）：元数据（中文名/模块/用途/可编辑）+ 启用版本 + 候选 + 评测 + 版本效果。"""
    from ..services import prompt_eval

    defs: dict[str, AiPromptDef] = {}
    try:
        for row in db.query(AiPromptDef).all():
            defs[row.key] = row
    except Exception:  # noqa: BLE001 表未迁移时用代码注册表兜底，页面不空
        defs = {}
    by_key: dict[str, list[AiPrompt]] = {}
    for r in db.query(AiPrompt).order_by(AiPrompt.key, AiPrompt.version.desc()).all():
        by_key.setdefault(r.key, []).append(r)

    out: list[dict] = []
    for spec in prompt_service.sorted_specs():
        versions = [_out(r) for r in by_key.get(spec.key, [])]
        enabled = next((v for v in versions if v["status"] == "enabled"), None)
        candidate = next((v for v in versions if v["status"] == "candidate"), None)
        meta = _meta_out(spec, defs.get(spec.key))
        fallback_content = (
            defs[spec.key].default_content
            if spec.key in defs
            else prompt_service.default_content(spec.key)
        ) or ""
        if meta["category"] == "contract":
            out.append(
                {
                    **meta,
                    "enabled_version": 0,
                    "content": fallback_content,
                    "has_candidate": False,
                    "candidate_version": 0,
                    "candidate_content": "",
                    "candidate_note": "",
                    "eval": None,
                    "effect": [],
                    "versions": [],
                }
            )
            continue
        out.append(
            {
                **meta,
                "enabled_version": enabled["version"] if enabled else 0,
                "content": enabled["content"] if enabled else fallback_content,
                "has_candidate": candidate is not None,
                "candidate_version": candidate["version"] if candidate else 0,
                "candidate_content": candidate["content"] if candidate else "",
                "candidate_note": candidate["note"] if candidate else "",
                "eval": _eval_out(prompt_eval.latest_eval(db, spec.key)) if meta["optimizable"] else None,
                "effect": prompt_service.version_effect(db, spec.key),
                "versions": versions[:30],
            }
        )
    return out


@router.get("/{key}/versions", response_model=list[dict])
def list_versions(key: str, db: Session = Depends(get_db)):
    rows = (
        db.query(AiPrompt)
        .filter(AiPrompt.key == key)
        .order_by(AiPrompt.version.desc())
        .all()
    )
    return [_out(r) for r in rows]


@router.post("/{key}/save", response_model=dict)
def save_prompt(key: str, payload: PromptSaveIn, db: Session = Depends(get_db)):
    spec = prompt_service.get_spec(key)
    if spec is None:
        raise HTTPException(status_code=404, detail="未知提示词类别")
    if not spec.editable:
        raise HTTPException(status_code=400, detail="该提示词为程序固定，不可编辑")
    if not (payload.content or "").strip():
        raise HTTPException(status_code=400, detail="提示词正文不能为空")
    row = prompt_service.save_new_version(db, key, payload.content)
    return _out(row)


@router.post("/{key}/enable", response_model=dict)
def enable_prompt(key: str, payload: PromptEnableIn, db: Session = Depends(get_db)):
    spec = prompt_service.get_spec(key)
    if spec is None:
        raise HTTPException(status_code=404, detail="未知提示词类别")
    if not spec.editable:
        raise HTTPException(status_code=400, detail="该提示词为程序固定，不可启用")
    row = prompt_service.enable_version(db, key, payload.version)
    if row is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    return _out(row)


@router.post("/{key}/optimize", response_model=dict)
def optimize_prompt(key: str, payload: PromptOptimizeIn, db: Session = Depends(get_db)):
    """产出候选（R-129：按 key 语料 + 契约自检 + 自动排队金样本评测）。

    R-202：改为后台任务，点完返回 `task_id`；失败原因在 `task.error`（前端任务态提示）。
    """
    spec = prompt_service.get_spec(key)
    if spec is None:
        raise HTTPException(status_code=404, detail="未知提示词类别")
    if not spec.optimizable:
        raise HTTPException(status_code=400, detail="该提示词暂未开放 AI 优化")
    tid = find_running_task("prompt_optimize", {"key": key})
    if tid:
        return {"task_id": tid}
    return {"task_id": start_task("prompt_optimize", {"key": key, "material": payload.material or ""}, prompt_service.optimize_task)}


@router.post("/optimize-rules", response_model=dict)
def optimize_rule_keys(db: Session = Depends(get_db)):
    """一键为规则型提示词（预打标/校对/改稿差异/复盘）产出候选（R-131；自动触发已取消）。"""
    from ..models.task import BackgroundTask

    dup = (
        db.query(BackgroundTask)
        .filter(BackgroundTask.kind == "prompt_rule_optimize", BackgroundTask.status.in_(["pending", "running"]))
        .first()
    )
    if dup is not None:
        raise HTTPException(status_code=409, detail="已有规则型提示词优化任务进行中，请稍候再试")
    task_id = start_task("prompt_rule_optimize", {"keys": list(prompt_service.RULE_KEYS)}, prompt_service.optimize_rule_keys_task)
    return {"task_id": task_id}


@router.post("/{key}/candidates/{version}/reject", response_model=dict)
def reject_candidate(key: str, version: int, db: Session = Depends(get_db)):
    """拒绝候选（R-129 M116）：留痕为 rejected，不再占用「待启用」入口。"""
    row = prompt_service.reject_candidate(db, key, version)
    if row is None:
        raise HTTPException(status_code=404, detail="候选不存在或已被处理")
    return _out(row)


@router.post("/{key}/eval/rerun", response_model=dict)
def rerun_eval(key: str, payload: PromptEnableIn, db: Session = Depends(get_db)):
    """重跑某候选版的金样本回放评分（R-129 M115）。"""
    from ..services import prompt_eval

    row = (
        db.query(AiPrompt)
        .filter(AiPrompt.key == key, AiPrompt.version == payload.version)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="版本不存在")
    task_id = prompt_eval.start_prompt_eval(db, key, payload.version)
    return {"task_id": task_id}
