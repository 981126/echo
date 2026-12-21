from __future__ import annotations

from typing import Any, Callable

from sqlalchemy.orm import Session

from ..core.timeutil import now as _app_now
from ..models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostComment, PlatformPostStat
from ..models.video import Video
from ..models.video_review import (
    VideoReview,
    DouyinPostMetric,
    VideoReviewFinding,
    VideoTopicRecommendation,
)
from .creator_service import get_current_creator, get_visible_account, visible_accounts
from .douyin_creator_sync import CredentialError, sync_post_creator_data
from .douyin_references import refresh_references
from .video_review_comparison import build_comparison, dumps, loads, low_fan_references, peer_references
from . import video_review_media as media
from .video_review_evidence import diagnose
from .prompt_service import get_prompt_version
from .llm_router import primary_llm
from ..models.persona import PersonaTag
from ..models.task import BackgroundTask
from .video_review_rules import comment_questions, homepage_analysis, summary_for
from .video_review_timeline import align_drops, review_segments
from .video_review_topics import recommend_topics
from .video_review_verification import verification_rows, resolve_origin

RULE_VERSION = "3"  # R-282：逐段证据、时间对照和可见的音画覆盖。


def current_owner(db: Session) -> Creator:
    owner = get_current_creator(db)
    if owner is None:
        raise ValueError("请先创建并切换到主博主")
    return owner


def own_account(db: Session, owner: Creator, account_id: int | None = None) -> CreatorAccount:
    query = visible_accounts(db).filter_by(creator_id=owner.id, platform="douyin", enabled=True)
    account = query.filter(CreatorAccount.id == account_id).first() if account_id else query.first()
    if account is None or account.creator_id != owner.id or account.platform != "douyin" or not account.enabled:
        raise ValueError("请先绑定当前主博主的抖音账号")
    return account


def own_post(db: Session, owner: Creator, post_id: int) -> tuple[CreatorAccount, PlatformPost]:
    post = db.get(PlatformPost, post_id)
    if post is None or post.platform != "douyin":
        raise LookupError("视频不存在")
    account = get_visible_account(db, post.account_id)
    if not account or not account.enabled or account.creator_id != owner.id or account.platform != "douyin":
        raise LookupError("视频不属于当前主博主")
    if post.account_id != account.id:
        raise LookupError("视频不属于当前主博主")
    return account, post


def _transcript_row(db: Session, post: PlatformPost, creator_id: int) -> Any:
    video = db.get(Video, post.local_video_id) if post.local_video_id else None
    if video and video.creator_id == creator_id and video.transcript and video.transcript.asr_status == "done":
        return video.transcript
    return None


def _apply_timeline(comparison: dict, transcript) -> None:
    """把曲线掉点与句子对齐结果写进 charts.retention（R-265）。"""
    retention = comparison["charts"]["retention"]
    sentences = loads(transcript.sentences, []) if transcript is not None else []
    precision = (transcript.timeline_precision if transcript is not None else "none") or "none"
    drops, reason = align_drops(
        retention.get("points") or [],
        sentences,
        precision,
        retention.get("plays"),
        bool(retention.get("reliable")),
        comparison.get("duration_seconds"),
    )
    retention["drops"] = drops
    retention["timeline_precision"] = precision
    retention["has_timed_transcript"] = precision == "sentence" and bool(sentences)
    if reason != "ok":
        retention["drops_reason"] = reason


def fingerprint_for(db: Session, post: PlatformPost, comparison: dict | None = None) -> str:
    account = get_visible_account(db, post.account_id)
    if not account:
        raise LookupError("作品账号已失效")
    row = _transcript_row(db, post, account.creator_id)
    comments = db.query(PlatformPostComment).filter_by(post_id=post.id).order_by(PlatformPostComment.id).all()
    persona = db.query(PersonaTag).filter_by(creator_id=account.creator_id, status="confirmed").order_by(PersonaTag.id).all()
    route = primary_llm(db, "video_review")
    slot = route.route.slot(route.primary_slot_name)
    return media.digest([
        account.id, post.id, post.title, post.publish_time, media.source(db, post)[1],
        comparison or build_comparison(db, post),
        [row.corrected_text, row.transcript_text, row.timeline_precision, row.sentences] if row else None,
        [(c.id, c.text, c.likes) for c in comments],
        [(t.id, t.version, t.layer, t.label, t.description) for t in persona],
        get_prompt_version("video_review", db), RULE_VERSION, route.used_vendor, route.used_model,
        bool(slot.get("api_key")),
    ])


def matched_review(db: Session, post: PlatformPost, fingerprint: str) -> VideoReview | None:
    return (
        db.query(VideoReview)
        .filter(VideoReview.post_id == post.id, VideoReview.account_id == post.account_id,
                VideoReview.input_fingerprint == fingerprint, VideoReview.status.in_(("done", "partial")))
        .order_by(VideoReview.id.desc()).first()
    )


def resolve_review_origin(
    db: Session, *, creator_id: int, source_id: str, angle: str, experiment: str = "",
) -> dict[str, Any]:
    return resolve_origin(db, creator_id, source_id, angle, experiment)


def require_review(db: Session, review_id: int) -> VideoReview:
    review = db.get(VideoReview, review_id)
    if review:
        account, _ = own_post(db, current_owner(db), review.post_id)
        if account.id == review.account_id:
            return review
    raise LookupError("复盘不存在")


def running_tasks(db: Session, kind: str, post_id: int) -> list[BackgroundTask]:
    return [
        task for task in db.query(BackgroundTask).filter(
            BackgroundTask.kind == kind, BackgroundTask.status.in_(("running", "pending")),
        ).all() if task.payload_dict().get("post_id") == post_id
    ]


def start_review(db: Session, post: PlatformPost, refresh: bool, dependency: int | None, retry_id: int | None) -> dict:
    from ..tasks import start_task

    if dependency is not None:
        task = db.get(BackgroundTask, dependency)
        if not task or not post.local_video_id or task.kind != "import_video" or task.payload_dict().get("video_id") != post.local_video_id:
            raise LookupError("找不到该作品的转写任务")
    if retry_id is not None:
        old = require_review(db, retry_id)
        if old.post_id != post.id or old.status not in ("failed", "partial"):
            raise RuntimeError("没有可重试的失败项")
    fingerprint = fingerprint_for(db, post) if not refresh and not dependency else ""
    db.query(PlatformPost).filter_by(id=post.id).with_for_update().one()
    scope = {"post_id":post.id, "account_id":post.account_id, "refresh":refresh,
             "media_task_id":dependency, "retry_review_id":retry_id}
    for task in running_tasks(db, "douyin_review_analyze", post.id):
        params = task.payload_dict()
        if any(params.get(k) != v for k, v in scope.items()):
            raise RuntimeError("该作品正在执行另一项分析")
        return {"task_id":task.id, "review_id":params["review_id"], "reused":True}
    if fingerprint and not retry_id:
        found = matched_review(db, post, fingerprint)
        if found:
            db.commit()
            return {"review_id":found.id, "review":review_out(db, found), "reused":True}
    review = VideoReview(account_id=post.account_id, post_id=post.id, rule_version=RULE_VERSION, input_fingerprint=fingerprint)
    db.add(review)
    db.flush()
    payload = {**scope, "review_id":review.id}
    task_id = start_task("douyin_review_analyze", payload, run_analysis, session=db, dedupe=False)
    return {"task_id":task_id, "review_id":payload["review_id"], "reused":False}


def _post_out(post: PlatformPost) -> dict:
    from .post_meta import parse_duration_seconds

    duration = post.duration_seconds or parse_duration_seconds(post.raw)
    return {
        "post_id": post.id,
        "title": post.title,
        "cover_url": post.cover_url_local,
        "publish_time": post.publish_time,
        "video_url": post.video_url or f"https://www.douyin.com/video/{post.platform_post_id}",
        "duration_seconds": duration,
    }


def list_videos(db: Session, owner: Creator, account_id: int | None, query: str, cursor: int, limit: int) -> dict:
    account = own_account(db, owner, account_id)
    q = db.query(PlatformPost).filter_by(account_id=account.id, platform="douyin")
    if query:
        q = q.filter(PlatformPost.title.contains(query))
    if cursor:
        q = q.filter(PlatformPost.id < cursor)
    # v30：按发布时间倒序（与数据看板一致，默认选中最新一条，避免默认落到同名的私密旧视频）
    rows = q.order_by(PlatformPost.publish_time.desc().nulls_last(), PlatformPost.id.desc()).limit(limit + 1).all()
    page = rows[:limit]
    latest_map: dict[int, VideoReview] = {}
    status_map: dict[int, tuple[str, str]] = {}
    stat_map: dict[int, PlatformPostStat] = {}
    if page:
        from sqlalchemy import and_, func

        from ..models.video_review import DouyinPostMetric
        from .douyin_dashboard import post_status

        sub = (
            db.query(DouyinPostMetric.post_id, func.max(DouyinPostMetric.snapshot_date).label("d"))
            .filter(DouyinPostMetric.post_id.in_([post.id for post in page]))
            .group_by(DouyinPostMetric.post_id)
            .subquery()
        )
        for metric in (
            db.query(DouyinPostMetric)
            .join(sub, and_(DouyinPostMetric.post_id == sub.c.post_id, DouyinPostMetric.snapshot_date == sub.c.d))
            .all()
        ):
            status_map[metric.post_id] = post_status(metric)

        stat_sub = (
            db.query(PlatformPostStat.post_id, func.max(PlatformPostStat.stat_date).label("d"))
            .filter(PlatformPostStat.post_id.in_([post.id for post in page]))
            .group_by(PlatformPostStat.post_id)
            .subquery()
        )
        for stat_row in (
            db.query(PlatformPostStat)
            .join(stat_sub, and_(PlatformPostStat.post_id == stat_sub.c.post_id, PlatformPostStat.stat_date == stat_sub.c.d))
            .all()
        ):
            stat_map[stat_row.post_id] = stat_row
    if page:
        # R-240 S6：一次批量取每帖最新 review（按 id 升序覆盖 → 最大 id 即最新）
        for review in (
            db.query(VideoReview)
            .filter(VideoReview.post_id.in_([post.id for post in page]))
            .order_by(VideoReview.id)
            .all()
        ):
            latest_map[review.post_id] = review
    items = []
    for post in page:
        latest = latest_map.get(post.id)
        status, status_label = status_map.get(post.id, ("unknown", "—"))
        latest_stat = stat_map.get(post.id)
        items.append({
            **_post_out(post),
            "status": status,
            "status_label": status_label,
            "plays": latest_stat.plays if latest_stat else None,
            "likes": latest_stat.likes if latest_stat else None,
            "favorites": latest_stat.favorites if latest_stat else None,
            "shares": latest_stat.shares if latest_stat else None,
            "latest_review_id": latest.id if latest else None,
            "review_status": latest.status if latest else None,
            "latest_sync_at": latest.created_at if latest else post.updated_at,
            "running_task_id": latest.task_id if latest and latest.status == "running" else None,
        })
    from .douyin_account_policy import credential_summary, resolve_data_policy

    policy = resolve_data_policy(db, account)
    return {
        "account": {"id": account.id, "nickname": account.nickname, "avatar": account.avatar},
        "items": items,
        "next_cursor": rows[limit - 1].id if len(rows) > limit else None,
        "credential_status": policy.status,
        "credential": credential_summary(db, account),
        "data_source": policy.source,
    }



def refresh_post_by_policy(db: Session, account: CreatorAccount, post: PlatformPost) -> str:
    """按账号策略刷新一条作品指标（R-239）。

    返回 "creator" / "public"；账号 Cookie 失效抛 CredentialError，不发起任何请求。
    """
    from .douyin_account_policy import resolve_data_policy

    policy = resolve_data_policy(db, account)
    if policy.is_blocked:
        raise CredentialError(policy.reason)
    if policy.is_creator:
        sync_post_creator_data(db, account, post)
        return "creator"
    from .platform.budget import charge_legacy
    from .platform.tikhub import make_client
    from .platform_sync import _write_stat

    client = make_client()
    stats = client.fetch_post_stats("douyin", post.platform_post_id, account)
    charge_legacy(db, client)
    _write_stat(db, post, stats, source=str(stats.get("source") or "tikhub"))
    return "public"


def run_analysis(db: Session, payload: dict, update: Callable) -> dict:
    review_id = int(payload["review_id"])
    review = db.get(VideoReview, review_id)
    if review is None:
        raise LookupError("复盘任务不存在")
    account = get_visible_account(db, review.account_id)
    post = db.get(PlatformPost, review.post_id)
    if account is None or post is None:
        raise LookupError("复盘账号或视频不存在")
    owner = db.get(Creator, account.creator_id)
    if owner is None:
        raise LookupError("主博主不存在")
    try:
        if not account.enabled or account.id != post.account_id or owner.id != current_owner(db).id:
            raise LookupError("作品与当前主博主不一致")
        update(10, "检查账号和已有转写")
        refresh_source = "local"
        media_info: dict = {"status":"skip"}
        extra_warnings: list[str] = []
        if payload.get("media_task_id"):
            dependency = db.get(BackgroundTask, payload["media_task_id"])
            if not dependency or dependency.status != "done":
                extra_warnings.append("补转写未完成，已使用原有数据")
        if payload.get("refresh"):
            update(20, "更新抖音数据")
            try:
                refresh_source = refresh_post_by_policy(db, account, post)
            except Exception:
                db.rollback()
                extra_warnings.append("本次平台刷新失败，以下使用最近一次已保存的数据")
        update(40, "核对同一时段的留存和原句")
        comparison = build_comparison(db, post)
        fingerprint = fingerprint_for(db, post, comparison)
        previous = matched_review(db, post, fingerprint)
        review.input_fingerprint = fingerprint
        review.rule_version = RULE_VERSION
        review.prompt_version = get_prompt_version("video_review", db)
        row = _transcript_row(db, post, owner.id)
        _apply_timeline(comparison, row)
        transcript = (row.corrected_text or row.transcript_text or "").strip() if row else ""
        comments = db.query(PlatformPostComment).filter_by(post_id=post.id).order_by(
            PlatformPostComment.likes.desc(), PlatformPostComment.id
        ).all()
        retention = comparison["charts"]["retention"]
        extra_warnings.extend(retention.get("warnings", []))
        if retention.get("drops_reason"):
            extra_warnings.append("有效留存数据不足，仅供回看开场，不能判断异常。")
        if not retention.get("has_timed_transcript"):
            extra_warnings.append("没有逐句时间轴，不能归因到具体台词。")
        metric = db.query(DouyinPostMetric).filter_by(post_id=post.id).order_by(DouyinPostMetric.snapshot_date.desc()).first()
        stat = db.query(PlatformPostStat).filter_by(post_id=post.id).order_by(PlatformPostStat.stat_date.desc()).first()
        data_at = metric.captured_at if metric else (stat.updated_at if stat else None)
        evidence: dict[str, Any] = {
            "data_at": data_at.isoformat() if data_at else None,
            "source_version": media.source(db, post)[1], "text_ranges": [], "text_length":len(transcript),
            "sources": [{"kind":"computed", "status":"done", "processed_at":_app_now().isoformat(), "reused":False}],
            "segments": review_segments(retention["drops"], loads(row.sentences, []) if row else [],
                                        retention["timeline_precision"], comparison["duration_seconds"]),
            "experiment": None,
        }
        media.reuse_segments(db, post, evidence)
        comparison["charts"]["comment_questions"] = comment_questions(comments)
        update(60, "按本片追问核对可讲的选题")
        recommendations = recommend_topics(db, owner, post, comparison, comments, [], [])
        update(75, "核对文字依据和下一条可验证的改动")
        prior = loads(previous.metrics_snapshot, {}).get("evidence_review") if previous else None
        if previous and prior and not (payload.get("retry_review_id") and prior.get("retryable")):
            for key in ("text_ranges", "experiment", "sources", "text_warning", "retryable"):
                evidence[key] = prior.get(key)
            for source in evidence["sources"]:
                source["reused"] = True
            model_name, llm_warning = previous.model_name, prior.get("text_warning", "")
            findings = [_finding_out(f) for f in db.query(VideoReviewFinding).filter_by(review_id=previous.id).order_by(VideoReviewFinding.sort_order).all()]
        else:
            context = [item["fit_reason"] for item in [recommendations["primary"], *recommendations["backups"]] if item]
            findings, model_name, llm_warning = diagnose(db, post.title or "", transcript, comments, comparison, evidence, context)
            evidence["text_warning"] = llm_warning
            evidence["retryable"] = bool(llm_warning and transcript and any(f["value"] is not None for f in comparison["metrics"]))
        comparison["evidence_review"] = evidence
        comparison["advices"] = []
        update(90, "保存报告与可核对的证据")
        for index, finding in enumerate(findings):
            finding["comparison_post_ids"] = comparison["comparison"]["post_ids"]
            # metric_evidence/content_evidence/comparison_post_ids 是 JSON 结构，模型列是 Text，必须显式序列化
            db.add(VideoReviewFinding(
                review_id=review.id,
                sort_order=index,
                dimension=finding["dimension"],
                rule_key=finding["rule_key"],
                title=finding["title"],
                judgement_type=finding["judgement_type"],
                verdict=finding.get("verdict", ""),
                conclusion=finding["conclusion"],
                suggestion=finding.get("suggestion", ""),
                target_metric=finding.get("target_metric", "plays"),
                metric_evidence=dumps(finding.get("metric_evidence", [])),
                content_evidence=dumps(finding.get("content_evidence", [])),
                comparison_post_ids=dumps(finding.get("comparison_post_ids", [])),
            ))
        primary = recommendations["primary"]
        primary_row: VideoTopicRecommendation | None = None
        if primary:
            primary_row = VideoTopicRecommendation(review_id=review.id, role="primary", rank=1, **_topic_fields(primary))
            db.add(primary_row)
            db.flush()
        for index, item in enumerate(recommendations["backups"], 1):
            db.add(VideoTopicRecommendation(review_id=review.id, role="backup", rank=index, **_topic_fields(item)))
        for item in recommendations["follow_ups"]:
            db.add(VideoTopicRecommendation(
                review_id=review.id,
                parent_id=primary_row.id if primary_row else None,
                role="follow_up",
                rank=int(item["rank"]),
                **_topic_fields(item),
            ))
        recent = db.query(PlatformPost).filter_by(account_id=account.id).order_by(PlatformPost.publish_time.desc()).limit(10).all()
        comparison["charts"]["follower_topics"] = _follower_topics(db, account)
        review.comparison_count = comparison["comparison"]["count"]
        review.comparison_post_ids = dumps(comparison["comparison"]["post_ids"])
        review.summary = summary_for(comparison, findings)
        review.overall_result = comparison["overall"]
        review.homepage_analysis = dumps(homepage_analysis(account, recent))
        review.new_topics = dumps(recommendations["new_topics"])
        warnings = comparison["warnings"] + ([llm_warning] if llm_warning else [])
        warnings.extend(extra_warnings)
        notes = (comparison.get("charts", {}).get("triage") or {}).get("notes") or []
        for note in notes:
            if note not in warnings:
                warnings.append(note)
        if refresh_source == "public":
            warnings.append("当前账号未启用创作者数据，播放量/完播等私有指标暂缺，已使用公开数据")
        if not transcript:
            warnings.append("这条视频暂无转写，暂时不能精细分析具体台词")
        if not primary:
            warnings.append("目前没有足够依据给出可靠首选，可补充评论、转写或同行数据")
        elif recommendations.get("primary_note"):
            warnings.append(str(recommendations["primary_note"]))
        evidence["limitations"] = list(dict.fromkeys(warnings))
        review.metrics_snapshot = dumps(comparison)
        review.warnings = dumps(evidence["limitations"])
        review.model_name = model_name
        review.status = "partial" if warnings else "done"
        review.completed_at = _app_now()
        db.commit()
        update(100, "复盘完成")
        return {
            "review_id": review.id,
            "post_id": post.id,
            "title": post.title,
            "status": review.status,
            "media": media_info,
            "media_task_id": (media_info or {}).get("task_id"),
        }
    except Exception:
        db.rollback()
        failed = db.get(VideoReview, review_id)
        if failed:
            failed.status = "failed"
            failed.error = "复盘未完成，请检查数据和转写状态后重试。"
            failed.completed_at = _app_now()
            db.commit()
        raise RuntimeError("复盘未完成，请检查数据和转写状态后重试。") from None


def _topic_fields(item: dict) -> dict:
    return {
        "topic": item["topic"], "reason": item.get("reason", ""), "fit_reason": item.get("fit_reason", ""),
        "evidence": dumps(item.get("evidence", [])), "outline": dumps(item.get("outline", [])),
        "opening_line": item.get("opening_line", ""), "target_metric": item.get("target_metric", "plays"),
        "follow_up_role": item.get("follow_up_role", ""), "source_types": dumps(item.get("source_types", [])),
        "score": item.get("score", 0), "score_detail": dumps(item.get("score_detail", {})),
    }


def _follower_sort(item: dict) -> float:
    value = item.get("follower_per_1k")
    return float(value) if isinstance(value, (int, float)) else 0.0


def _follower_topics(db: Session, account: CreatorAccount) -> list[dict]:
    """R-240 S6：一次批量取 30 条作品的私有指标与最新统计（内存内取最新），不再逐条查库。"""
    from ..models.video_review import DouyinPostMetric

    posts = db.query(PlatformPost).filter_by(account_id=account.id).order_by(PlatformPost.publish_time.desc()).limit(30).all()
    post_ids = [post.id for post in posts]
    if not post_ids:
        return []
    metrics: dict[int, DouyinPostMetric] = {}
    for row_metric in (
        db.query(DouyinPostMetric)
        .filter(DouyinPostMetric.post_id.in_(post_ids))
        .order_by(DouyinPostMetric.snapshot_date)
        .all()
    ):
        metrics[row_metric.post_id] = row_metric
    stats: dict[int, PlatformPostStat] = {}
    for row_stat in (
        db.query(PlatformPostStat)
        .filter(PlatformPostStat.post_id.in_(post_ids))
        .order_by(PlatformPostStat.stat_date)
        .all()
    ):
        stats[row_stat.post_id] = row_stat
    rows = []
    for post in posts:
        metric = metrics.get(post.id)
        stat = stats.get(post.id)
        if not metric or metric.follower_gain is None:
            continue
        rows.append({
            "topic": post.title,
            "follower_gain": metric.follower_gain,
            "follower_per_1k": metric.follower_gain / stat.plays * 1000 if stat and stat.plays else None,
            "sample_count": 1,
        })
    return sorted(rows, key=_follower_sort, reverse=True)[:8]


def _finding_out(row: VideoReviewFinding) -> dict:
    return {
        "id": row.id, "dimension": row.dimension, "rule_key": row.rule_key, "title": row.title,
        "judgement_type": row.judgement_type, "verdict": row.verdict, "conclusion": row.conclusion,
        "suggestion": row.suggestion, "target_metric": row.target_metric,
        "metric_evidence": loads(row.metric_evidence, []), "content_evidence": loads(row.content_evidence, []),
        "comparison_post_ids": loads(row.comparison_post_ids, []),
    }


def _topic_out(row: VideoTopicRecommendation) -> dict:
    return {
        "id": row.id, "role": row.role, "rank": row.rank, "topic": row.topic, "reason": row.reason,
        "fit_reason": row.fit_reason, "evidence": loads(row.evidence, []), "outline": loads(row.outline, []),
        "opening_line": row.opening_line, "target_metric": row.target_metric, "follow_up_role": row.follow_up_role,
        "source_types": loads(row.source_types, []), "score": row.score, "score_detail": loads(row.score_detail, {}),
    }


_EMPTY_CHARTS: dict = {
    "comparison": [],
    "retention": {
        "points": [],
        "reliable": False,
        "plays": None,
        "has_timed_transcript": False,
        "timeline_precision": "none",
        "drops": [],
    },
    "triage": None,
    "traffic": [],
    "search_terms": [],
    "comment_questions": [],
    "follower_topics": [],
    "peer_comparisons": [],
}


def review_out(db: Session, review: VideoReview) -> dict:
    post = db.get(PlatformPost, review.post_id)
    snapshot = loads(review.metrics_snapshot, {})
    topics = db.query(VideoTopicRecommendation).filter_by(review_id=review.id).order_by(VideoTopicRecommendation.id).all()
    # 失败/历史复盘可能没有图表快照，也必须返回完整 charts 结构，避免前端 undefined.filter 崩溃
    charts = {**_EMPTY_CHARTS, **(snapshot.get("charts") or {})}
    # 历史快照可能缺 R-265 字段：按空态补齐，避免前端 undefined
    charts["retention"] = {**_EMPTY_CHARTS["retention"], **(charts.get("retention") or {})}
    # R-247：改进计划已删除，历史快照里可能残留 plan 键，读取侧统一去掉（不清理历史 JSON）
    charts.pop("plan", None)
    evidence = snapshot.get("evidence_review")
    segment_tasks = [
        {"id":t.id, "segment_id":t.payload_dict().get("segment_id"), "progress":t.progress, "note":t.note}
        for t in running_tasks(db, media.MEDIA_TASK, review.post_id) if t.payload_dict().get("review_id")==review.id
    ] if evidence else []
    return {
        "id": review.id,
        "status": review.status,
        "error": review.error,
        "rule_version": review.rule_version or "",
        "rule_version_stale": (review.rule_version or "") != RULE_VERSION,
        "post": _post_out(post) if post else None,
        "data_time": review.created_at,
        "evidence_review": evidence, "segment_tasks": segment_tasks,
        "local_video_url": media.local_url(db, post, evidence) if post else None,
        "verification": verification_rows(db, review) if evidence else [],
        "baseline_note": snapshot.get("baseline", {}).get("note", ""),
        "summary": review.summary,
        "overall_result": review.overall_result,
        "comparison": {
            "count": review.comparison_count,
            "post_ids": loads(review.comparison_post_ids, []),
            "sample_note": snapshot.get("comparison", {}).get("sample_note", ""),
        },
        "metrics": snapshot.get("metrics", []),
        "advices": snapshot.get("advices", []),
        "findings": [_finding_out(x) for x in db.query(VideoReviewFinding).filter_by(review_id=review.id).order_by(VideoReviewFinding.sort_order).all()],
        "follower_analysis": {"strong_topics": charts.get("follower_topics", []), "homepage": loads(review.homepage_analysis, {})},
        "recommendations": {
            "primary": next((_topic_out(x) for x in topics if x.role == "primary"), None),
            "backups": [_topic_out(x) for x in topics if x.role == "backup"],
            "follow_ups": [_topic_out(x) for x in topics if x.role == "follow_up"],
        },
        "new_topics": loads(review.new_topics, []),
        "charts": charts,
        "warnings": loads(review.warnings, []),
        "model_name": review.model_name,
        "created_at": review.created_at,
        "completed_at": review.completed_at,
    }


def refresh_reference_worker(db: Session, payload: dict, update) -> dict:
    owner = db.get(Creator, int(payload["owner_id"]))
    if owner is None:
        raise LookupError("主博主不存在")
    update(20, "获取低粉爆款")
    result = refresh_references(db, owner, payload.get("filters") or {})
    update(70, "补齐同行作品播放量")
    from .douyin_creator_sync import backfill_peer_plays

    peer = backfill_peer_plays(db, owner)
    warnings = list(result.get("warnings") or []) + list(peer.get("warnings") or [])
    update(100, "参考视频已更新")
    return {**result, "peer_plays": peer, "warnings": warnings}


def reference_items(db: Session, owner: Creator, kind: str, keyword: str, limit: int) -> list[dict]:
    if kind == "peer":
        return peer_references(db, owner, limit)[0]
    return low_fan_references(db, owner, keyword, limit)
