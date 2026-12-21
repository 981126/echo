"""R-282 从复盘采用一项改动，并核对绑定作品的同周期数据。"""

from __future__ import annotations

import re
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..core.timeutil import now
from ..models.author_generation import GenerationRun
from ..models.draft import Draft
from ..models.platform import PlatformPost, PlatformPostStat
from ..models.video import Video
from ..models.video_review import DouyinPostMetric, VideoReview, VideoTopicRecommendation
from .creator_service import get_visible_account
from .post_meta import duration_bucket
from .video_review_comparison import SPEC_MAP, _post_duration, _values, dumps, loads
from .video_review_media import source


def resolve_origin(
    db: Session, creator_id: int, source_id: str, angle: str, experiment: str
) -> dict[str, Any]:
    if not re.fullmatch(r"[1-9]\d{0,9}", source_id) or int(source_id) > 2147483647:
        raise HTTPException(422, "复盘编号无效")
    review = db.get(VideoReview, int(source_id))
    account = get_visible_account(db, review.account_id) if review else None
    post = db.get(PlatformPost, review.post_id) if review else None
    if (
        not review
        or not post
        or not account
        or post.account_id != account.id
        or not account.enabled
        or account.creator_id != creator_id
        or post.platform != "douyin"
    ):
        raise HTTPException(404, "未找到当前博主的来源复盘")
    evidence = loads(review.metrics_snapshot, {}).get("evidence_review")
    if review.status not in ("done", "partial") or not evidence:
        raise HTTPException(409, "来源复盘未就绪，请先按新规则分析")
    if evidence.get("source_version") and source(db, post)[1] != evidence["source_version"]:
        raise HTTPException(409, "原片已变更，请重新复盘")
    plan = evidence.get("experiment") or {}
    use_plan = bool(angle) and plan.get("action") == angle
    topics = db.query(VideoTopicRecommendation).filter_by(review_id=review.id, topic=angle).all()
    if len(topics) + int(use_plan) != 1 or experiment and (not use_plan or experiment != angle):
        raise HTTPException(409, "请重新选择一项有效的复盘建议")
    segment: dict = next(
        (s for s in evidence["segments"] if use_plan and s["id"] == plan.get("segment_id")), {}
    )
    return {
        "review_id": review.id,
        "post_id": post.id,
        "title": post.title,
        "target_metric": plan["target_metric"] if use_plan else topics[0].target_metric,
        "observation": plan["observation"] if use_plan else topics[0].reason,
        "topic_evidence": [] if use_plan else loads(topics[0].evidence, []),
        "author_basis": "" if use_plan else topics[0].fit_reason,
        "quote": plan["quote"] if use_plan else None,
        "start_ms": segment.get("start_ms"),
        "end_ms": segment.get("end_ms"),
        "limitations": evidence.get("limitations", []),
    }


def _by_age(db: Session, post: PlatformPost, key: str) -> dict[int, float]:
    if not post.publish_time:
        return {}
    from datetime import date

    stats = {s.stat_date: s for s in db.query(PlatformPostStat).filter_by(post_id=post.id)}
    private = {s.snapshot_date: s for s in db.query(DouyinPostMetric).filter_by(post_id=post.id)}
    result = {}
    for day in stats.keys() | private.keys():
        value = _values(stats.get(day), private.get(day)).get(key)
        try:
            age = (date.fromisoformat(day) - post.publish_time.date()).days
        except ValueError:
            continue
        if value is not None and age >= 0:
            result[age] = float(value)
    return result


def _compare(db: Session, review: VideoReview, post: PlatformPost, key: str) -> dict:
    original = db.get(PlatformPost, review.post_id)
    if (
        not original
        or original.id == post.id
        or original.is_ad
        or post.is_ad
        or original.account_id != post.account_id
    ):
        return {"limitations": ["须绑定同账号的另一条非广告作品"]}
    if (
        original.platform != post.platform
        or not original.publish_time
        or not post.publish_time
        or post.publish_time <= original.publish_time
        or original.local_video_id == post.local_video_id
    ):
        return {"limitations": ["需要另一条发布时间更晚、可以核对原片的同平台作品"]}
    version = (loads(review.metrics_snapshot, {}).get("evidence_review") or {}).get(
        "source_version"
    )
    if version and source(db, original)[1] != version:
        return {"limitations": ["原片已变更，不能比较"]}
    bucket = duration_bucket(_post_duration(original))
    if not bucket or bucket != duration_bucket(_post_duration(post)):
        return {"limitations": ["时长未知或不在同一时长组"]}
    account = get_visible_account(db, original.account_id)

    def topics(item: PlatformPost) -> set[str]:
        video = db.get(Video, item.local_video_id) if item.local_video_id else None
        if not account or not video or video.creator_id != account.creator_id or video.is_ad:
            return set()
        return set(loads(video.main_topics, [])) - {"其他", "知识", ""}

    if not topics(original) & topics(post):
        return {"limitations": ["未核实两条作品属于同一主题"]}
    before, after = _by_age(db, original, key), _by_age(db, post, key)
    common = before.keys() & after.keys()
    if not common:
        return {"limitations": ["没有发布后相同天数的指标快照"]}
    age = max(common)
    delta = after[age] - before[age]
    improved = delta < 0 if SPEC_MAP[key].lower_better else delta > 0
    return {
        "age_days": age,
        "before": before[age],
        "after": after[age],
        "delta": delta,
        "limitations": [
            "本次观察"
            + ("持平" if not delta else "有所改善" if improved else "未改善")
            + "，不能据此判断因果"
        ],
    }


def _result(db: Session, review: VideoReview, run: GenerationRun, draft: Draft) -> dict:
    context = loads(run.input_context, {})
    origin = context.get("origin") or {}
    info = context.get("review_verification") or {}
    adoption = (
        info.get("adoption", "unknown") if info.get("post_id") == draft.post_id else "unknown"
    )
    key = (origin.get("evidence") or {}).get("target_metric", "")
    spec = SPEC_MAP.get(key)
    result = {
        "run_id": run.id,
        "draft_id": draft.id,
        "post_id": draft.post_id,
        "adoption": adoption,
        "action": origin.get("experiment") or origin.get("angle"),
        "target_metric": key,
        "label": spec.label if spec else "",
        "unit": spec.unit if spec else "",
        "age_days": None,
        "before": None,
        "after": None,
        "delta": None,
    }
    post = db.get(PlatformPost, draft.post_id) if draft.post_id else None
    if not post:
        return {**result, "limitations": ["还未关联发布作品"]}
    if adoption != "applied" or not spec:
        return {
            **result,
            "limitations": [
                "未采用这项建议" if adoption == "not_applied" else "尚未确认采用或没有可比指标"
            ],
        }
    return {**result, **_compare(db, review, post, key)}


def verification_rows(db: Session, review: VideoReview) -> list[dict]:
    account = get_visible_account(db, review.account_id)
    if not account:
        return []
    rows = (
        db.query(GenerationRun, Draft)
        .join(Draft, Draft.id == GenerationRun.draft_id)
        .filter(
            GenerationRun.creator_id == account.creator_id,
            Draft.creator_id == account.creator_id,
            Draft.status != "deleted",
            GenerationRun.input_context.contains('"review"'),
        )
        .order_by(GenerationRun.id.desc())
    )
    results = {}
    for run, draft in rows:
        origin = loads(run.input_context, {}).get("origin") or {}
        if (
            origin.get("kind") == "review"
            and origin.get("source_id") == str(review.id)
            and draft.id not in results
        ):
            results[draft.id] = _result(db, review, run, draft)
    return list(results.values())


def confirm(db: Session, review: VideoReview, run_id: int, post_id: int, adoption: str) -> dict:
    account = get_visible_account(db, review.account_id)
    run = db.get(GenerationRun, run_id, with_for_update=True)
    draft = db.get(Draft, run.draft_id) if run and run.draft_id else None
    post = db.get(PlatformPost, post_id)
    if (
        not account
        or not run
        or not draft
        or not post
        or draft.creator_id != account.creator_id
        or run.creator_id != account.creator_id
        or post.account_id != account.id
    ):
        raise LookupError("未找到当前作者的草稿或作品")
    context = loads(run.input_context, {})
    origin = context.get("origin") or {}
    if (
        origin.get("kind") != "review"
        or origin.get("source_id") != str(review.id)
        or draft.post_id != post.id
        or post.id == review.post_id
        or draft.status == "deleted"
    ):
        raise RuntimeError("来源或发布绑定已变化，请重新核对")
    context["review_verification"] = {
        "post_id": post_id,
        "adoption": adoption,
        "updated_at": now().isoformat(),
    }
    run.input_context = dumps(context)
    db.commit()
    return _result(db, review, run, draft)
