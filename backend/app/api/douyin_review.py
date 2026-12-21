from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..db import get_db
from ..models.platform import PlatformPost
from ..models.video_review import VideoReview
from ..schemas.douyin_review import (
    AnalyzeIn,
    SegmentIn,
    VerificationIn,
    HomepageIn,
    ReferenceRefreshIn,
)
from ..services import video_review_service as service
from ..services import video_review_media as media, video_review_verification as verification
from ..services.douyin_account_policy import resolve_data_policy
from ..services.douyin_creator_sync import CredentialError
from ..tasks import find_running_task, start_task

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


def _call(fn):
    try:
        return fn()
    except CredentialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/videos", response_model=dict)
def videos(
    account_id: int | None = None,
    query: str = Query(default="", max_length=100),
    cursor: int = 0,
    limit: int = Query(default=20, ge=1, le=50),
    db: Session = Depends(get_db),
):
    return _call(lambda: service.list_videos(db, service.current_owner(db), account_id, query, cursor, limit))


@router.post("/analyze", response_model=dict)
def analyze(payload: AnalyzeIn, db: Session = Depends(get_db)):
    def run():
        owner = service.current_owner(db)
        account, post = service.own_post(db, owner, payload.post_id)
        if payload.refresh:
            policy = resolve_data_policy(db, account)
            if policy.is_blocked:
                raise CredentialError(policy.reason)
        result = service.start_review(db, post, payload.refresh, payload.media_task_id, payload.retry_review_id)
        return result if "review" in result else JSONResponse(status_code=202, content=result)
    return _call(run)


@router.post("/reviews/{review_id}/segments/{segment_id}/analyze", response_model=dict)
def analyze_segment(review_id: int, segment_id: str, payload: SegmentIn, db: Session = Depends(get_db)):
    def run():
        if not payload.preview_only and not payload.modalities:
            raise HTTPException(status_code=422, detail="请选择画面或原声")
        result = media.request_segment(db, service.require_review(db, review_id), segment_id,
                                       sorted(payload.modalities), payload.preview_only, payload.confirmation)
        return JSONResponse(status_code=202, content=result) if "task_id" in result else result
    return _call(run)


@router.put("/reviews/{review_id}/verification", response_model=dict)
def verify_adoption(review_id: int, payload: VerificationIn, db: Session = Depends(get_db)) -> dict:
    return _call(lambda: verification.confirm(db, service.require_review(db, review_id),
                                               payload.run_id, payload.post_id, payload.adoption))


@router.get("/reviews/{review_id}", response_model=dict)
def get_review(review_id: int, db: Session = Depends(get_db)):
    def run():
        review = db.get(VideoReview, review_id)
        if review is None:
            raise LookupError("复盘不存在")
        service.own_post(db, service.current_owner(db), review.post_id)
        return service.review_out(db, review)

    return _call(run)


@router.get("/posts/{post_id}/latest-review", response_model=dict)
def latest_review(post_id: int, db: Session = Depends(get_db)):
    def run():
        service.own_post(db, service.current_owner(db), post_id)
        latest = db.query(VideoReview).filter_by(post_id=post_id).order_by(VideoReview.id.desc()).first()
        running = find_running_task("douyin_review_analyze", {"post_id": post_id})
        failed = latest if latest is not None and latest.status == "failed" else None
        review = latest
        if latest is not None and latest.status in ("failed", "running"):
            # 失败不覆盖上一次成功分析：返回上一次成功结果 + 本次失败原因
            review = (
                db.query(VideoReview)
                .filter(VideoReview.post_id == post_id, VideoReview.status.in_(("done", "partial")))
                .order_by(VideoReview.id.desc())
                .first()
            )
        payload = {
            "review": service.review_out(db, review) if review else None,
            "running_task_id": running,
            "failed_review": {"id": failed.id, "error": failed.error, "created_at": failed.created_at, "task_id": failed.task_id} if failed else None,
        }
        return payload

    return _call(run)


@router.get("/references", response_model=dict)
def references(
    kind: str,
    keyword: str = "",
    category_id: str = "0",
    date_days: int = 7,
    duration_type: int = 0,
    limit: int = Query(default=20, ge=1, le=50),
    db: Session = Depends(get_db),
):
    if kind not in ("peer", "low_fan"):
        raise HTTPException(status_code=422, detail="kind 只支持 peer 或 low_fan")
    owner = service.current_owner(db)
    items = service.reference_items(db, owner, kind, keyword, limit)
    warnings: list[str] = []
    # 低粉榜是「近 N 天热门」榜，作品发布时间可能更早，不能按发布时间二次过滤（真实联调会误删大部分条目）
    if not items:
        if kind == "peer":
            warnings.append("暂无符合规则的同行爆款：请先在博主管理添加抖音同行并同步数据；同行作品播放量需要在「低粉爆款 → 更新」时一并补齐")
        else:
            warnings.append("当前条件下暂无低粉爆款，可点击更新获取")
    return {"items": items, "warnings": warnings}


@router.post("/references/refresh", response_model=dict)
def refresh_references(payload: ReferenceRefreshIn, db: Session = Depends(get_db)):
    if payload.date_window not in (1, 24, 72, 168):
        raise HTTPException(status_code=400, detail="时间窗口只支持1/24/72/168小时")
    if payload.duration_type not in (0, 1, 6, 7, 8, 9):
        raise HTTPException(status_code=400, detail="时长筛选只支持0/1/6/7/8/9")
    if payload.tags and any(not isinstance(tag, dict) or "value" not in tag for tag in payload.tags):
        raise HTTPException(status_code=400, detail="tags 必须是 [{value, children}] 结构")
    owner = service.current_owner(db)
    filters = payload.model_dump()
    task_id = find_running_task("douyin_review_references", {"owner_id": owner.id})
    reused = bool(task_id)
    if not task_id:
        task_id = start_task(
            "douyin_review_references",
            {"owner_id": owner.id, "filters": filters},
            service.refresh_reference_worker,
        )
    return JSONResponse(status_code=202, content={"task_id": task_id, "reused": reused})


@router.put("/homepage", response_model=dict)
def homepage(payload: HomepageIn, db: Session = Depends(get_db)):
    account = service.own_account(db, service.current_owner(db), payload.account_id)
    for post_id in payload.pinned_post_ids:
        post = db.get(PlatformPost, post_id)
        if post is None or post.account_id != account.id:
            raise HTTPException(status_code=400, detail="置顶视频必须属于当前抖音账号")
    extra = account.extra()
    extra["review_homepage"] = {
        "bio": payload.bio,
        "pinned_post_ids": payload.pinned_post_ids,
        "direction_note": payload.direction_note,
    }
    account.extra_config = json.dumps(extra, ensure_ascii=False)
    db.commit()
    return {**extra["review_homepage"], "account_id": account.id, "source": "author", "updated_at": account.last_sync_at}
