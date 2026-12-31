"""R-267：草稿 → 云端作品绑定、发布后效果回填与资产效果回流。

- 绑定：显式选作品（必填）+ 本地视频（可选），写入 post_id/work_id/video_id/发布信息；
- 回填：复用 `build_comparison` 的同话题同时长基线，写 `drafts.performance`；
- 回流：按绑定定稿和成片逐句核对，只有实际采用的开头才关联五秒分位。
"""

from __future__ import annotations

import json
import re
from statistics import median
from typing import Any

from sqlalchemy.orm import Session

from ..core.timeutil import now as _app_now
from ..models.author_generation import AuthorAsset, GenerationRun
from ..models.draft import Draft
from ..models.draft_version import DraftVersion
from ..core.style_profile import sentence_spans
from .author_assets import validate_asset_evidence
from .generation_validators import json_list, matches_experience, script_hash
from ..models.platform import CreatorAccount, PlatformPost, PlatformPostStat
from ..models.video import Video
from .video_query import display_posts, post_bindings_match_creator
from ..models.video_review import DouyinPostMetric
from .creator_service import current_creator_id, get_visible_account, visible_accounts
from .video_review_comparison import build_comparison

CACHE_HOURS = 6
RECENT_PERCENTILES = 5
METRIC_KEYS = (
    "plays",
    "likes",
    "favorites",
    "comments",
    "shares",
    "finish_5s_rate",
    "bounce_2s_rate",
    "finish_rate",
    "avg_view_proportion",
    "follower_per_1k",
    "comments_per_1k",
)


def _loads(text: str | None) -> dict:
    try:
        data = json.loads(text or "{}")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _hours_since(iso: str) -> float:
    from datetime import datetime

    try:
        moment = datetime.fromisoformat(str(iso))
    except ValueError:
        return 10**9
    return (_app_now() - moment).total_seconds() / 3600


def owner_account_ids(db: Session, creator_id: int) -> list[int]:
    rows = visible_accounts(db).with_entities(CreatorAccount.id).filter(CreatorAccount.creator_id == creator_id).all()
    return [int(row[0]) for row in rows]


def candidates(db: Session, query: str = "", limit: int = 20) -> list[dict]:
    """当前主博主账号下的作品（按发布时间倒序），供绑定选择器搜索。"""
    creator_id = current_creator_id(db)
    if creator_id is None:
        raise ValueError("请先选择当前主博主")
    account_ids = owner_account_ids(db, creator_id)
    if not account_ids:
        raise ValueError("请先绑定当前主博主的平台账号")
    q = db.query(PlatformPost).filter(PlatformPost.account_id.in_(account_ids))
    if query.strip():
        q = q.filter(PlatformPost.title.contains(query.strip()))
    rows = display_posts(
        q.order_by(PlatformPost.publish_time.desc().nulls_last(), PlatformPost.id.desc())
        .limit(max(1, min(int(limit), 50)))
    )
    post_ids = [row.id for row in rows]
    stats: dict[int, PlatformPostStat] = {}
    if post_ids:
        for stat in (
            db.query(PlatformPostStat)
            .filter(PlatformPostStat.post_id.in_(post_ids))
            .order_by(PlatformPostStat.stat_date)
            .all()
        ):
            stats[int(stat.post_id)] = stat
    return [
        {
            "post_id": row.id,
            "platform": row.platform,
            "title": row.title,
            "publish_time": row.publish_time.isoformat() if row.publish_time else None,
            "plays": int(stats[row.id].plays or 0) if row.id in stats else None,
            "video_id": row.local_video_id,
            "has_local_video": bool(row.local_video_id),
        }
        for row in rows
    ]


def bind(
    db: Session,
    draft: Draft,
    *,
    post_id: int,
    video_id: int | None = None,
    publish_url: str = "",
) -> dict:
    """绑定作品并立即回填；返回 performance。"""
    post = db.query(PlatformPost).filter(
        PlatformPost.id == post_id, post_bindings_match_creator(),
    ).with_for_update().first()
    db.refresh(draft, with_for_update=True)
    if post is None:
        raise ValueError("作品不存在")
    account = get_visible_account(db, post.account_id)
    if account is None or account.creator_id != draft.creator_id:
        raise ValueError("该作品不属于当前主博主")
    if video_id is not None:
        video = db.get(Video, video_id)
        if video is None or video.creator_id != draft.creator_id:
            raise ValueError("视频不属于当前主博主")
        draft.video_id = video_id
    elif post.local_video_id:
        draft.video_id = post.local_video_id
    if draft.post_id != post.id or not _loads(draft.performance).get("adoption"):
        version = DraftVersion(draft_id=draft.id, title=draft.title, cover_text=draft.cover_text,
                               script=draft.script, tags=draft.tags, source="manual", note="发布时快照")
        db.add(version)
        db.flush()
        draft.performance = json.dumps({"adoption": {"version_id": version.id}})
    draft.post_id = post.id
    draft.work_id = post.work_id
    draft.publish_platform = post.platform or ""
    draft.publish_url = (publish_url or post.video_url or "").strip()[:500]
    draft.published_at = post.publish_time or _app_now()
    db.commit()
    return refresh(db, draft, force=True) or {}


def unbind(db: Session, draft: Draft) -> None:
    """解除绑定：清空作品与发布信息，performance 一并清空；保留手动关联的 video_id。"""
    draft.post_id = None
    draft.work_id = None
    draft.publish_platform = ""
    draft.publish_url = ""
    draft.published_at = None
    draft.performance = "{}"
    db.commit()


def _data_time(db: Session, post_id: int) -> str | None:
    metric = (
        db.query(DouyinPostMetric)
        .filter(DouyinPostMetric.post_id == post_id)
        .order_by(DouyinPostMetric.snapshot_date.desc())
        .first()
    )
    if metric is not None:
        return metric.captured_at.isoformat() if metric.captured_at else None
    stat = (
        db.query(PlatformPostStat)
        .filter(PlatformPostStat.post_id == post_id)
        .order_by(PlatformPostStat.stat_date.desc())
        .first()
    )
    return stat.stat_date if stat is not None else None


def refresh(db: Session, draft: Draft, *, force: bool = False) -> dict | None:
    """按绑定作品回填指标与基线；6 小时缓存，force 忽略缓存。"""
    if not draft.post_id:
        return None
    current = _loads(draft.performance)
    if (not force and current.get("refreshed_at") and _hours_since(current["refreshed_at"]) < CACHE_HOURS
            and all(key in (current.get("metrics") or {}) for key in METRIC_KEYS)):
        return current
    post = db.get(PlatformPost, draft.post_id)
    if not post or not draft.creator_id or post.account_id not in owner_account_ids(db, draft.creator_id):
        return None
    comparison = build_comparison(db, post, publish_rates=True)
    facts: dict[str, dict] = comparison.get("facts") or {}
    metrics: dict[str, dict] = {}
    for key in METRIC_KEYS:
        item = facts.get(key) or {}
        value = item.get("value")
        metrics[key] = {
            "value": value,
            "baseline": item.get("baseline"),
            "percentile": item.get("percentile"),
            "state": item.get("state"),
            "sample_count": item.get("sample_count"),
            "unit": item.get("unit"),
            "missing": value is None,
        }
    private = any(metrics[key]["value"] is not None for key in ("finish_5s_rate", "bounce_2s_rate", "finish_rate"))
    payload: dict[str, Any] = {
        "post_id": post.id,
        "platform": post.platform,
        "post_title": post.title,
        "published_at": post.publish_time.isoformat() if post.publish_time else None,
        "private_metrics": private,
        "metrics": metrics,
        "baseline_note": (comparison.get("baseline") or {}).get("note", ""),
        "data_time": _data_time(db, post.id),
        "refreshed_at": _app_now().isoformat(),
    }
    adoption = _adoption(db, draft, post, metrics["finish_5s_rate"], (current.get("adoption") or {}).get("version_id"))
    adoption["opening_history"] = _opening_history(db, draft, adoption)
    payload["adoption"] = adoption
    draft.performance = json.dumps(payload, ensure_ascii=False)
    db.commit()
    return payload


def _normalize(text: str) -> str:
    return re.sub(r"[\W_]", "", text.lower())


def _sentences(text: str) -> list[str]:
    return [_normalize(text[a:b]) for a, b in sentence_spans(text)]


def _adoption(db: Session, draft: Draft, post: PlatformPost, metric: dict, version_id: int | None) -> dict:
    result: dict[str, Any] = {
        "post_id": post.id, "version_id": version_id, "video_id": post.local_video_id, "run_id": None,
        "state": "unavailable", "segments": [], "checked_at": _app_now().isoformat(),
    }
    final = db.get(DraftVersion, version_id) if version_id else None
    if not final or final.draft_id != draft.id:
        return {**result, "reason": "未找到发布时的定稿版本"}
    generated = (db.query(DraftVersion).filter(DraftVersion.draft_id == draft.id, DraftVersion.id <= final.id,
                 DraftVersion.source == "ai_generate").order_by(DraftVersion.id.desc()).first())
    if not generated:
        return {**result, "reason": "缺少对应的生成原稿，暂时只展示作品指标"}
    runs = (db.query(GenerationRun).filter(
        GenerationRun.creator_id == draft.creator_id, GenerationRun.draft_id == draft.id,
        GenerationRun.final_script_hash == script_hash(generated.script), GenerationRun.status == "succeeded",
        GenerationRun.created_at <= generated.created_at).all())
    runs = [r for r in runs if not _loads(r.input_context).get("review_only")]
    if len(runs) != 1:
        return {**result, "reason": "无法唯一确定对应的生成记录"}
    run = runs[0]
    result["run_id"] = run.id
    video = db.get(Video, post.local_video_id) if post.local_video_id else None
    if video and video.creator_id != draft.creator_id:
        video = None
    if not video or video.creator_id != draft.creator_id or not video.transcript or video.transcript.asr_provider == "mock":
        return {**result, "reason": "缺少该作品对应的本人口播转写"}
    tr = video.transcript
    text = tr.corrected_text if tr.corrected_text.strip() else tr.transcript_text
    if not text.strip():
        return {**result, "reason": "成片尚未转写"}
    original = generated.script
    keys = _sentences(original)
    final_keys, video_keys = _sentences(final.script), _sentences(text)
    timeline = json_list(tr.sentences) if tr.timeline_precision == "sentence" else []
    claims = [c for c in _loads(run.draft_json).get("claims", []) if isinstance(c, dict) and
              c.get("field", "script") == "script" and c.get("text") and c["text"] in original]
    used = {i for c in claims for i in c.get("evidence_ids", []) if isinstance(i, int)}
    selected = {item.get("id") for item in _loads(run.evidence_json).get("author_assets", [])}
    valid = {a.id: a for a in db.query(AuthorAsset).filter(AuthorAsset.id.in_(used & selected),
             AuthorAsset.creator_id == draft.creator_id, AuthorAsset.status == "active",
             AuthorAsset.asset_kind.in_(["experience", "viewpoint", "fact"])).all()
             if validate_asset_evidence(db, a)} if used else {}

    def verified(asset_id: int, sentence: str) -> bool:
        asset = valid.get(asset_id)
        if not asset:
            return False
        if asset.asset_kind == "experience":
            return matches_experience(sentence, [r["quote"] for r in json_list(asset.evidence_refs)])
        return True

    for start, end in sentence_spans(original):
        quote = original[start:end]
        key = _normalize(quote)
        if len(key) < 8:
            continue
        unique = keys.count(key) == 1
        kept = unique and final_keys.count(key) == 1
        recorded = unique and video_keys.count(key) == 1
        ids = sorted({i for c in claims if c["text"] in quote and original.count(c["text"]) == 1
                      for i in c["evidence_ids"] if isinstance(i, int) and verified(i, quote)}) if kept and recorded else []
        times = [s for s in timeline if isinstance(s, dict) and _normalize(str(s.get("text", ""))) == key]
        begin = finish = percentile = None
        reason = "定稿或成片没有唯一的完整原句，待判断"
        if kept and recorded:
            reason = "稿片原句一致，缺少可靠逐句时间"
            if len(times) == 1:
                t0, t1 = times[0].get("start_ms"), times[0].get("end_ms")
                if isinstance(t0, int) and isinstance(t1, int) and 0 <= t0 < t1:
                    begin, finish = t0, t1
                    reason = "匹配句超出前五秒" if finish > 5000 else "五秒指标或可比样本不足"
                    if finish <= 5000 and (metric.get("sample_count") or 0) >= 5 and metric.get("value") is not None:
                        percentile = metric.get("percentile")
                        if percentile is not None:
                            reason = "原句完整出现在前五秒，仅供对照"
        result["segments"].append({"quote": quote, "in_final": kept, "in_video": recorded, "asset_ids": ids,
            "start_ms": begin, "end_ms": finish, "opening_percentile": percentile, "reason": reason})
    matches = sum(s["in_final"] and s["in_video"] for s in result["segments"])
    result["state"] = "unknown" if not matches else "matched" if matches == len(result["segments"]) else "partial"
    if not result["segments"]:
        result["reason"] = "缺少可逐句核对的长句"
    return result


def _opening_history(db: Session, draft: Draft, current: dict) -> dict:
    """按当前有效绑定计算，刷新不追加计数，同一作品对应多个原稿时跳过。"""
    rows = (db.query(Draft.id, Draft.post_id, Draft.performance).filter(
            Draft.creator_id == draft.creator_id, Draft.post_id.isnot(None))
            .order_by(Draft.published_at.desc().nullslast(), Draft.post_id.desc()).all())
    grouped: dict[int, list[dict]] = {}
    for draft_id, post_id, raw in rows:
        if post_id is None:
            continue
        snapshot = current if draft_id == draft.id else _loads(raw).get("adoption") or {}
        grouped.setdefault(post_id, []).append(snapshot)
    history: dict[int, list[float]] = {}
    for post_id, group in grouped.items():
        if len(group) > 1 and (not group[0].get("run_id") or len({r.get("run_id") for r in group}) > 1):
            if draft.post_id == post_id:
                current.update(state="unknown", reason="同一作品有多篇相关草稿，暂不归因", segments=[])
            continue
        once = {i: s["opening_percentile"] for s in group[0].get("segments", [])
                if s.get("opening_percentile") is not None for i in s.get("asset_ids", [])}
        for i, value in once.items():
            history.setdefault(i, []).append(value)
    relevant = {i for s in current["segments"] for i in s["asset_ids"]}
    return {str(i): {"count": len(values[:RECENT_PERCENTILES]), "median": median(values[:RECENT_PERCENTILES])}
            for i, values in history.items() if i in relevant}


def refresh_all(db: Session, limit: int = 200) -> int:
    """刷新全部已绑定草稿（每日任务用）；单条失败不影响其它。"""
    rows = db.query(Draft).filter(Draft.post_id.isnot(None)).order_by(Draft.id.desc()).limit(limit).all()
    updated = 0
    for draft in rows:
        try:
            if refresh(db, draft, force=False) is not None:
                updated += 1
        except Exception:  # noqa: BLE001 单条失败不拖垮整批
            db.rollback()
    return updated
