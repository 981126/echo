"""每日流水线接口：手动触发 + 状态查看。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..models.pipeline import PipelineRun
from ..core.pipeline import today_key
from ..services.pipeline import daily_active, run_daily_pipeline
from ..tasks import find_running_task, start_task

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


class RunIn(BaseModel):
    force: bool = False


def _pipeline_task(db: Session, payload: dict) -> dict:
    run = run_daily_pipeline(db, force=bool(payload.get("force")))
    if run.status == "running":
        return {"status": "running", "message": "当日流水线正在运行，请查看最新进度"}
    if run.status != "done":
        raise RuntimeError(run.error or "当日流水线未完成")
    # R-140：把「邮件没发出去」等次要问题带进完成通知，避免只有日志里能看到
    message = f"已生成 {run.generated_count} 篇脚本（候选 {run.candidates_count} 条）"
    if run.error:
        message += f"；注意：{run.error}"
    return {"message": message}


@router.post("/run")
def trigger_pipeline(payload: RunIn = RunIn(), db: Session = Depends(get_db)):
    running = find_running_task("daily_pipeline", {"force": payload.force})
    if running:
        return {"task_id": running}
    current = db.query(PipelineRun).filter_by(run_date=today_key()).first()
    if current and daily_active(db, current):
        raise HTTPException(status_code=409, detail="当日流水线正在运行，请查询流水线状态")
    task_id = start_task("daily_pipeline", {"force": payload.force}, _pipeline_task)
    return {"task_id": task_id}


@router.get("/status")
def pipeline_status(db: Session = Depends(get_db)):
    run = db.query(PipelineRun).order_by(PipelineRun.id.desc()).first()
    if run is None:
        return {"run_date": "", "status": "never", "generated_count": 0, "error": ""}
    return {
        "run_date": run.run_date,
        "status": run.status,
        "candidates_count": run.candidates_count,
        "generated_count": run.generated_count,
        "error": run.error,
    }
