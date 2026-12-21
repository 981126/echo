"""内容机会引擎接口（R-185）：观众提问榜 / 每周灵感包 / 选题账本。

R-202：慢的、会调 LLM 的接口（提问榜/周包/缺口）改为**后台任务**，点完立即返回 `task_id`，
结果落 `task.result`（前端切页/刷新回来回填）；轻量快读（账本/已讲/归因）保持同步。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..db import get_db
from ..services import opportunity
from ..services.creator_service import current_creator_id
from ..tasks import find_running_task, start_task

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


def _start(db: Session, kind: str, **params: int | bool) -> dict[str, int]:
    cid = current_creator_id(db)
    if not cid:
        raise HTTPException(409, "请先选择主博主")
    payload = {"owner_id": cid, **params}
    worker = {"opportunity_clusters": opportunity.clusters_task,
              "opportunity_weekly": opportunity.weekly_task, "opportunity_gap": opportunity.gap_task}[kind]
    return {"task_id": find_running_task(kind, payload) or start_task(kind, payload, worker)}


@router.post("/comments", response_model=dict)
def comment_clusters(limit: int = 15, use_llm: bool = True, db: Session = Depends(get_db)):
    """观众提问榜（后台任务）：未使用评论聚类，按需求分排序；R-192 默认用模型1 语义聚类。"""
    return _start(db, "opportunity_clusters", limit=max(1, min(limit, 50)), use_llm=bool(use_llm))


@router.post("/weekly", response_model=dict)
def weekly_pack(limit: int = 20, db: Session = Depends(get_db)):
    """每周灵感补给包（后台任务）：需求 × 人设 × 热度 × 缺口 综合打分，去重去已讲。"""
    return _start(db, "opportunity_weekly", limit=max(1, min(limit, 40)))


@router.get("/ledger", response_model=dict)
def topic_ledger(limit: int = 50, db: Session = Depends(get_db)):
    """选题账本：已讲过的话题与「可能已讲」的池中灵感。"""
    return opportunity.ledger(db, limit=max(1, min(limit, 200)))


@router.post("/gap", response_model=dict)
def gap_suggestions(limit: int = 6, db: Session = Depends(get_db)):
    """缺口选题（后台任务，R-187）：AI 基于「已讲话题 + 人设」给出该讲但没讲过的选题。"""
    return _start(db, "opportunity_gap", limit=max(1, min(limit, 12)))


@router.get("/covered", response_model=dict)
def covered_titles(limit: int = 300, db: Session = Depends(get_db)):
    """已讲过的话题标题（R-191，轻量）：供前端给灵感列表标「可能已讲」。"""
    return opportunity.covered(db, limit=max(1, min(limit, 800)))


@router.get("/attribution", response_model=dict)
def topic_attribution(limit: int = 15, db: Session = Depends(get_db)):
    """选题归因（R-192）：按标签聚合已发布稿件的表现，看出哪类选题数据好。"""
    return opportunity.topic_attribution(db, limit=max(1, min(limit, 50)))
