from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from statistics import median
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session, load_only

from ..core.timeutil import now as _app_now
from ..models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostStat
from .creator_service import visible_accounts
from ..models.video import Video
from ..models.video_review import DouyinPostMetric, DouyinReferenceVideo
from .douyin_references import _owner_keywords, reference_out, relevance_for
from .post_meta import build_triage, duration_bucket, parse_duration_seconds


@dataclass(frozen=True)
class MetricSpec:
    key: str
    label: str
    unit: str
    lower_better: bool = False
    rate: bool = False


SPECS = [
    MetricSpec("plays", "播放量", "次"),
    MetricSpec("likes", "点赞量", "次"),
    MetricSpec("comments", "评论量", "条"),
    MetricSpec("favorites", "收藏量", "次"),
    MetricSpec("shares", "转发量", "次"),
    MetricSpec("like_rate", "点赞率", "ratio", rate=True),
    MetricSpec("bounce_2s_rate", "2秒跳出率", "ratio", lower_better=True, rate=True),
    MetricSpec("finish_5s_rate", "5秒完播率", "ratio", rate=True),
    MetricSpec("finish_rate", "完整完播率", "ratio", rate=True),
    MetricSpec("avg_play_seconds", "平均播放时长", "秒"),
    MetricSpec("cover_click_rate", "封面点击率", "ratio", rate=True),
    MetricSpec("profile_visits", "主页访问量", "次"),
    MetricSpec("follower_gain", "粉丝增量", "人"),
    MetricSpec("follower_per_1k", "每1000次播放带来的关注", "人"),
    MetricSpec("avg_view_proportion", "平均播放占比", "ratio", rate=True),
    MetricSpec("favorite_rate", "收藏率", "ratio", rate=True),
]
SPEC_MAP = {x.key: x for x in SPECS}

# R-248：低粉爆款方向词——当前主博主最近 30 条作品 main_topics 前 3（排除泛化类目），空则兜底
DIRECTION_FALLBACK = ("求职", "面试", "赚钱")
MAX_DIRECTION_TERMS = 3
# 「其他/知识」是泛化留存类目而非内容方向（按「知识」抓低粉会返回科普/情感等无关内容），
# 选方向词时排除；若账号只有泛化类目，则回退到原始排序，保证仍有词可搜。
GENERIC_DIRECTION_TOPICS = {"其他", "知识"}
# 只用于「标题命中」的高信号词：泛化词（赚钱/打工/上班/知识/学习/经验等）会让虫草、乌鸦、二婚
# 这类标题也命中，故不作为匹配词；抓取仍可用方向词本身。
# 方向词本身默认也算匹配词（如未来的「摄影」这类具体方向），但下面这组泛化词除外。
BROAD_MATCH_TERMS = {"赚钱"}
DIRECTION_SYNONYMS: dict[str, tuple[str, ...]] = {
    "求职": (
        "求职", "找工作", "招聘", "简历", "面试", "面经", "offer", "秋招", "校招",
        "跳槽", "转行", "职场", "背调", "求职者",
    ),
    "面试": ("面试", "面经", "hr", "群面", "终面", "背调", "面试官", "候选人"),
    "赚钱": ("收入", "工资", "月入", "副业", "搞钱", "存钱", "存款", "理财", "薪资", "年薪", "年终奖", "涨薪"),
    "知识": ("学习", "干货", "教程"),
}


def loads(value: str | None, fallback: Any) -> Any:
    try:
        data = json.loads(value or "null")
        return fallback if data is None else data
    except (json.JSONDecodeError, TypeError):
        return fallback


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", (text or "").lower())


def _sim(a: str, b: str) -> float:
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    def bigrams(s: str) -> set[str]:
        return {s[i:i + 2] for i in range(max(1, len(s) - 1))}

    aa, bb = bigrams(a), bigrams(b)
    return max(len(aa & bb) / max(1, len(aa | bb)), SequenceMatcher(None, a, b).ratio())


def _stats_by_post(db: Session, post_ids: list[int]) -> dict[int, list[PlatformPostStat]]:
    """R-240 S6：一次 IN 取多条作品的统计历史（stat_date 升序），供内存内按 cutoff 取最后一条。"""
    out: dict[int, list[PlatformPostStat]] = {}
    if not post_ids:
        return out
    for row in (
        db.query(PlatformPostStat)
        .filter(PlatformPostStat.post_id.in_(post_ids))
        .order_by(PlatformPostStat.stat_date)
        .all()
    ):
        out.setdefault(row.post_id, []).append(row)
    return out


def _metrics_by_post(db: Session, post_ids: list[int]) -> dict[int, list[DouyinPostMetric]]:
    """R-240 S6：一次 IN 取多条作品的抖音私有指标历史（snapshot_date 升序）。"""
    out: dict[int, list[DouyinPostMetric]] = {}
    if not post_ids:
        return out
    for row in (
        db.query(DouyinPostMetric)
        .filter(DouyinPostMetric.post_id.in_(post_ids))
        .order_by(DouyinPostMetric.snapshot_date)
        .all()
    ):
        out.setdefault(row.post_id, []).append(row)
    return out


def _latest_stat(rows: list[PlatformPostStat]) -> PlatformPostStat | None:
    return rows[-1] if rows else None


def _latest_private(rows: list[DouyinPostMetric]) -> DouyinPostMetric | None:
    return rows[-1] if rows else None


def _stat_at(post: PlatformPost, age: int, stats: dict[int, list[PlatformPostStat]]) -> PlatformPostStat | None:
    """与逐条 `stat_date <= cutoff ORDER BY stat_date DESC LIMIT 1` 等价的内存筛选。"""
    if not post.publish_time:
        return None
    cutoff = (post.publish_time + timedelta(days=age)).date().isoformat()
    rows = [row for row in stats.get(post.id, []) if row.stat_date <= cutoff]
    if rows:
        return rows[-1]
    # 历史快照起始晚于「发布+天数」时，退回最早可用快照（页面 sample_note 已说明）
    all_rows = stats.get(post.id, [])
    return all_rows[0] if all_rows else None


def _private_at(post: PlatformPost, age: int, metrics: dict[int, list[DouyinPostMetric]]) -> DouyinPostMetric | None:
    if not post.publish_time:
        return None
    cutoff = (post.publish_time + timedelta(days=age)).date().isoformat()
    rows = [row for row in metrics.get(post.id, []) if row.snapshot_date <= cutoff]
    if rows:
        return rows[-1]
    # 私有指标历史短于作品发布时间时，退回最早可用快照作参考（页面 sample_note 已说明）
    all_rows = metrics.get(post.id, [])
    return all_rows[0] if all_rows else None


def _raw_metrics(private: DouyinPostMetric | None) -> dict:
    """douyin_post_metrics.raw.item.metrics（创作者接口原始指标，未落列的指标从这里取）。"""
    if private is None:
        return {}
    try:
        payload = json.loads(private.raw or "{}")
    except (json.JSONDecodeError, TypeError):
        return {}
    item = payload.get("item") if isinstance(payload, dict) else None
    metrics = item.get("metrics") if isinstance(item, dict) else None
    return metrics if isinstance(metrics, dict) else {}


def _raw_int(private: DouyinPostMetric | None, key: str) -> int | None:
    value = _raw_metrics(private).get(key)
    try:
        return int(float(value)) if value is not None else None
    except (TypeError, ValueError):
        return None


def _raw_rate(private: DouyinPostMetric | None, key: str) -> float | None:
    value = _raw_metrics(private).get(key)
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _values(stat: PlatformPostStat | None, private: DouyinPostMetric | None) -> dict[str, float | int | None]:
    out: dict[str, float | int | None] = {key: None for key in SPEC_MAP}
    if stat:
        for key in ("plays", "likes", "comments", "favorites", "shares"):
            out[key] = getattr(stat, key)
    if private:
        for key in (
            "bounce_2s_rate",
            "finish_5s_rate",
            "finish_rate",
            "avg_play_seconds",
            "cover_click_rate",
            "profile_visits",
            "follower_gain",
        ):
            out[key] = getattr(private, key)
        out["avg_view_proportion"] = _raw_rate(private, "avg_view_proportion")
    # 公开统计缺播/赞/藏时，用创作者原始 raw 指标补齐（否则比率型基准算不出来）
    if not out["plays"]:
        out["plays"] = _raw_int(private, "view_count")
    if out["likes"] is None:
        out["likes"] = _raw_int(private, "like_count")
    if out["favorites"] is None:
        out["favorites"] = _raw_int(private, "favorite_count")
    plays = out["plays"]
    if plays:
        out["like_rate"] = float(out["likes"] or 0) / float(plays)
        out["follower_per_1k"] = float(out["follower_gain"] or 0) / float(plays) * 1000 if out["follower_gain"] is not None else None
        official_favorite_rate = _raw_rate(private, "favorite_rate")
        out["favorite_rate"] = (
            official_favorite_rate
            if official_favorite_rate is not None
            else (float(out["favorites"] or 0) / float(plays) if out["favorites"] is not None else None)
        )
    return out


def _percentile(values: list[float], target: float) -> float:
    less = sum(1 for x in values if x < target)
    equal = sum(1 for x in values if x == target)
    return round((less + equal * 0.5) / len(values) * 100, 1)


def _state(spec: MetricSpec, value: float, baseline: float, percentile: float, sample: int) -> str:
    if sample < 5:
        return "limited"
    if spec.rate:
        if abs(value - baseline) < 0.03:
            return "normal"
    elif baseline and abs(value - baseline) / abs(baseline) < 0.2:
        return "normal"
    elif spec.key == "follower_gain" and abs(value - baseline) < 1:
        return "normal"
    high = percentile >= 75
    low = percentile <= 25
    if spec.lower_better:
        high, low = low, high
    return "high" if high else "low" if low else "normal"


def _topic_score(
    db: Session,
    target: PlatformPost,
    candidate: PlatformPost,
    videos: dict[int, Video] | None = None,
) -> float:
    score = _sim(target.title, candidate.title) * 0.4
    if target.local_video_id and candidate.local_video_id:
        if videos is not None:
            a = videos.get(target.local_video_id)
            b = videos.get(candidate.local_video_id)
        else:
            a = db.get(Video, target.local_video_id)
            b = db.get(Video, candidate.local_video_id)
        if a and b:
            at, bt = set(loads(a.main_topics, [])), set(loads(b.main_topics, []))
            ag, bg = set(loads(a.tags, [])), set(loads(b.tags, []))
            if at & bt:
                score += 1.0
            if ag and bg and len(ag & bg) / len(ag | bg) >= 0.5:
                score += 0.6
            if a.main_topics == b.main_topics:
                score += 0.1
    return score


def build_comparison(db: Session, post: PlatformPost, *, publish_rates: bool = False) -> dict:
    """R-240 S6：指标对比一次批量预取（统计/私有指标各 1 条 IN，内存内按 cutoff 取最后一条）。"""
    age = max(0, (_app_now().date() - post.publish_time.date()).days) if post.publish_time else 0
    candidates = (
        db.query(PlatformPost)
        .filter(PlatformPost.account_id == post.account_id, PlatformPost.id != post.id, PlatformPost.is_ad.is_(False))
        .order_by(PlatformPost.publish_time.desc())
        .limit(30)
        .all()
    )
    video_ids = {p.local_video_id for p in [post, *candidates] if p.local_video_id}
    videos = {v.id: v for v in db.query(Video).filter(Video.id.in_(video_ids)).all()} if video_ids else {}
    ranked = sorted(
        candidates,
        key=lambda p: (_topic_score(db, post, p, videos=videos), p.publish_time or datetime.min),
        reverse=True,
    )
    comparison = ranked[:10]
    ids = [p.id for p in comparison]
    # R-265：时长分层——同桶样本 ≥5 才用同桶基线，否则退回全部同题作品并标注
    current_duration = _post_duration(post)
    current_bucket = duration_bucket(current_duration)
    same_bucket = (
        [c for c in comparison if duration_bucket(_post_duration(c)) == current_bucket]
        if current_bucket
        else []
    )
    stratified = len(same_bucket) >= 5
    baseline_posts = same_bucket if stratified else comparison
    stat_post_ids = [post.id, *ids]
    stat_map = _stats_by_post(db, stat_post_ids)
    private_map = _metrics_by_post(db, stat_post_ids)
    current_stat = _latest_stat(stat_map.get(post.id, []))
    current_private = _latest_private(private_map.get(post.id, []))

    def values(item: PlatformPost, stat: PlatformPostStat | None, private: DouyinPostMetric | None) -> dict:
        result = _values(stat, private)
        if publish_rates:
            from .douyin_dashboard import _overview_values

            # 同一作品的分子分母取同日，私有快照缺项时不能拼用另一天的播放量。
            same_day = stat
            if private and (not stat or stat.stat_date != private.snapshot_date):
                same_day = next((s for s in stat_map.get(item.id, []) if s.stat_date == private.snapshot_date), None)
            raw = _overview_values(private, same_day)
            for key, source in (("follower_per_1k", "follower_gain"), ("comments_per_1k", "comments")):
                plays, count = raw["plays"], raw[source]
                if source == "comments" and stat and (count is None or plays is None):
                    plays, count = stat.plays, stat.comments
                result[key] = count * 1000 / plays if plays and plays > 0 and count is not None and count >= 0 else None
        return result

    current = values(post, current_stat, current_private)
    past = [values(p, _stat_at(p, age, stat_map), _private_at(p, age, private_map)) for p in baseline_posts]
    metrics: list[dict] = []
    facts: dict[str, dict] = {}
    specs = [*SPECS, MetricSpec("comments_per_1k", "每1000次播放带来的评论", "条")] if publish_rates else SPECS
    for spec in specs:
        history = [float(row[spec.key]) for row in past if row[spec.key] is not None]
        value = current[spec.key]
        baseline = float(median(history)) if history else None
        percentile = _percentile(history, float(value)) if history and value is not None else None
        state = "missing" if value is None else "limited"
        if value is not None and baseline is not None and percentile is not None:
            state = _state(spec, float(value), baseline, percentile, len(history))
        item = {
            "key": spec.key,
            "label": spec.label,
            "unit": spec.unit,
            "value": value,
            "baseline": baseline,
            "percentile": percentile,
            "state": state,
            "sample_count": len(history),
            "missing": value is None,
        }
        metrics.append(item)
        facts[spec.key] = item
    dims = {
        "plays": facts["plays"]["state"],
        "engagement": facts["like_rate"]["state"],
        "completion": "low" if "low" in (facts["finish_rate"]["state"], facts["finish_5s_rate"]["state"]) else "high" if "high" in (facts["finish_rate"]["state"], facts["finish_5s_rate"]["state"]) else "normal",
        "followers": facts["follower_per_1k"]["state"],
    }
    low = sum(x == "low" for x in dims.values())
    high = sum(x == "high" for x in dims.values())
    valid_sample = int(facts["plays"]["sample_count"])
    if valid_sample < 5:
        overall = "unknown"
    elif low >= 2:
        overall = "needs_improvement"
    elif high >= 2 and low == 0:
        overall = "good"
    else:
        overall = "mixed"
    warnings = [] if valid_sample >= 5 else ["可比较的历史视频较少，暂时不做整体好坏判断"]
    baseline_note = (
        f"同类（{current_bucket} 秒）样本 {len(same_bucket)} 条"
        if stratified
        else (f"同类样本不足，已退回全部同题作品（{len(comparison)} 条）" if current_bucket else "时长未知，未按时长分层")
    )
    triage = build_triage(current_duration, current_private.traffic_sources if current_private else "[]", facts)
    charts = _charts(current_stat, current_private, metrics, triage)
    latest = charts["retention"]
    if not latest["reliable"] or len(latest["points"]) < 5:
        stats = {s.stat_date: s for s in stat_map.get(post.id, [])}
        for prior in reversed(private_map.get(post.id, [])[:-1]):
            if not prior.trend_reliable:
                continue
            historical = _retention(stats.get(prior.snapshot_date), prior)
            if len(historical["points"]) < 5 or (historical["plays"] or 0) < 200:
                continue
            historical["historical"] = True
            historical["warnings"].append(
                f"最新快照缺少可靠曲线。留存和同类对照取自 {prior.snapshot_date}，其他指标仍用最新快照。"
            )
            charts["retention"] = historical
            break
    return {
        "metrics": metrics,
        "facts": facts,
        "comparison": {
            "count": len(comparison),
            "post_ids": ids,
            "sample_note": (
                "按相近主题、时长和发布天数比较；私有指标历史较短时用最早可用快照作参考"
                if comparison
                else "暂无可比较视频"
            ),
            "age_days": age,
        },
        "overall": overall,
        "warnings": warnings,
        "duration_seconds": current_duration,
        "baseline": {
            "bucket": current_bucket,
            "stratified": stratified,
            "sample": len(baseline_posts),
            "note": baseline_note,
        },
        "charts": charts,
    }


def _post_duration(post: PlatformPost) -> int | None:
    """作品时长：优先列，其次 raw（同步漏写/老数据兜底）。"""
    if post.duration_seconds:
        return int(post.duration_seconds)
    return parse_duration_seconds(post.raw)


def curve_points(current: list, similar: list) -> tuple[list[dict], list[str]]:
    """平台曲线必须按时刻对齐。缺参考的点保持 null。"""
    warnings: list[str] = []

    def index(rows: list) -> dict[int, float]:
        values: dict[int, float] = {}
        conflicts: set[int] = set()
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            label = str(row.get("key") or row.get("time") or "")
            value = row.get("value")
            match = re.fullmatch(r"(\d+):([0-5]?\d)(?:\.(\d{1,3}))?", label)
            if (not match or not isinstance(value, (int, float)) or isinstance(value, bool)
                    or not math.isfinite(value) or not 0 <= value <= 1):
                if "已略过无效留存点" not in warnings:
                    warnings.append("已略过无效留存点")
                continue
            ms = (int(match[1]) * 60 + int(match[2])) * 1000 + int((match[3] or "").ljust(3, "0"))
            if ms in values and values[ms] != value:
                conflicts.add(ms)
            values[ms] = value
        if conflicts:
            warnings.append("同一时刻存在冲突的留存值，已略过该点")
        return {k: v for k, v in values.items() if k not in conflicts}

    own, ref = index(current), index(similar)
    return [
        {
            "time_seconds": ms / 1000,
            "time_label": f"{ms//60000:02d}:{ms//1000%60:02d}" + (f".{ms%1000:03d}" if ms % 1000 else ""),
            "current": own[ms],
            "similar_author": ref.get(ms),
        }
        for ms in sorted(own)
    ], warnings


def _retention(stat: PlatformPostStat | None, private: DouyinPostMetric | None) -> dict:
    """本片与同类曲线始终来自同一份快照，不按下标或跨天补点。"""
    similar = loads(private.similar_author_trend, {}) if private else {}
    ref = similar.get("retention") if isinstance(similar, dict) else None
    points, warnings = curve_points(
        loads(private.retention_trend, []) if private else [], ref if isinstance(ref, list) else []
    )
    plays = _raw_int(private, "view_count")
    if plays is None and stat and private and stat.stat_date == private.snapshot_date:
        plays = stat.plays
    return {
        "points": points, "warnings": warnings, "historical": False, "plays": plays,
        "data_at": private.snapshot_date if private else None,
        "reliable": bool(private and private.trend_reliable), "has_timed_transcript": False,
    }


def _charts(stat: PlatformPostStat | None, private: DouyinPostMetric | None, metrics: list[dict], triage: dict | None = None) -> dict:
    traffic = loads(private.traffic_sources, {}) if private else {}
    if isinstance(traffic, dict):
        traffic_items = []
        total = sum(float(v) for v in traffic.values() if isinstance(v, (int, float)))
        for name, value in traffic.items():
            if isinstance(value, (int, float)):
                ratio = float(value) / total if total > 1 else float(value)
                traffic_items.append({"name": name, "value": value, "ratio": ratio})
    else:
        traffic_items = traffic if isinstance(traffic, list) else []
    return {
        "comparison": metrics,
        "retention": _retention(stat, private),
        "traffic": traffic_items,
        "triage": triage or {},
        "search_terms": loads(private.search_terms, []) if private else [],
        "comment_questions": [],
        "follower_topics": [],
        "peer_comparisons": [],
    }


def _post_stats(db: Session, post_ids: list[int]) -> dict[int, PlatformPostStat]:
    rows = db.query(PlatformPostStat).filter(PlatformPostStat.post_id.in_(post_ids)).order_by(PlatformPostStat.stat_date).all() if post_ids else []
    return {row.post_id: row for row in rows}


# R-240 S6：同行参考榜只需展示字段；不加载 raw（约 19KB/行，逐账号 × 30 条会白搬数 MB）
_PEER_POST_FIELDS = load_only(
    PlatformPost.id,
    PlatformPost.account_id,
    PlatformPost.title,
    PlatformPost.cover_url,
    PlatformPost.cover_path,
    PlatformPost.publish_time,
    PlatformPost.video_url,
)


def _peer_posts_by_account(
    db: Session, account_ids: list[int], per_account: int = 30
) -> dict[int, list[PlatformPost]]:
    """R-240 S6：窗口函数一次取各同行账号最新 N 条非广告作品（替代逐账号 2 条查询）。"""
    if not account_ids:
        return {}
    numbered = (
        db.query(
            PlatformPost.id.label("post_id"),
            func.row_number()
            .over(
                partition_by=PlatformPost.account_id,
                order_by=(PlatformPost.publish_time.desc(), PlatformPost.id.desc()),
            )
            .label("rn"),
        )
        .filter(PlatformPost.account_id.in_(account_ids), PlatformPost.is_ad.is_(False))
        .subquery()
    )
    post_ids = [row.post_id for row in db.query(numbered.c.post_id).filter(numbered.c.rn <= per_account).all()]
    if not post_ids:
        return {}
    rows = (
        db.query(PlatformPost)
        .options(_PEER_POST_FIELDS)
        .filter(PlatformPost.id.in_(post_ids))
        .order_by(PlatformPost.account_id, PlatformPost.publish_time.desc(), PlatformPost.id.desc())
        .all()
    )
    grouped: dict[int, list[PlatformPost]] = {}
    for post in rows:
        grouped.setdefault(post.account_id, []).append(post)
    return grouped


def peer_references(db: Session, owner: Creator, limit: int = 20) -> tuple[list[dict], list[dict]]:
    """R-240 S6：同行参考榜批量预取（账号/各账号最新 30 帖/统计各 1 条 SQL），口径不变。"""
    accounts = (
        visible_accounts(db)
        .join(Creator, CreatorAccount.creator_id == Creator.id)
        .filter(Creator.parent_id == owner.id, Creator.kind == "benchmark", CreatorAccount.platform == "douyin", CreatorAccount.enabled.is_(True))
        .all()
    )
    items: list[dict] = []
    charts: list[dict] = []
    cutoff = _app_now() - timedelta(days=30)
    posts_by_account = _peer_posts_by_account(db, [account.id for account in accounts])
    all_posts = [post for posts in posts_by_account.values() for post in posts]
    all_stats = _post_stats(db, [post.id for post in all_posts])
    for account in accounts:
        posts = posts_by_account.get(account.id, [])
        stats = {post.id: all_stats[post.id] for post in posts if post.id in all_stats}
        plays = [float(stats[p.id].plays) for p in posts if p.id in stats and stats[p.id].plays > 0]
        if not plays:
            continue
        base = float(median(plays))
        for post in posts:
            stat = stats.get(post.id)
            if not stat or not post.publish_time or post.publish_time < cutoff or stat.plays <= 0 or base <= 0:
                continue
            percentile = _percentile(plays, float(stat.plays))
            multiple = stat.plays / base
            formal = len(plays) >= 5 and percentile >= 75 and multiple >= 2
            recent_high = 2 <= len(plays) < 5 and multiple >= 2
            if not (formal or recent_high):
                continue
            verdict = "同行爆款" if formal else "高于该同行平时"
            evidence = {"baseline_plays": base, "play_multiple": round(multiple, 2), "sample_count": len(plays)}
            items.append({
                "id": f"peer:{post.id}", "kind": "peer", "title": post.title,
                "cover_url": post.cover_url_local, "author_nickname": account.nickname,
                "author_followers": None, "publish_time": post.publish_time,
                "plays": stat.plays, "likes": stat.likes, "comments": stat.comments,
                "video_url": post.video_url, "verdict": verdict,
                "verdict_evidence": evidence, "relevance": 100, "analysis": None,
            })
            charts.append({"post_id": post.id, "title": post.title, "plays": stat.plays, "baseline": base, "play_multiple": round(multiple, 2), "sample_count": len(plays)})
    items.sort(key=lambda x: x["verdict_evidence"]["play_multiple"], reverse=True)
    charts.sort(key=lambda x: x["play_multiple"], reverse=True)
    return items[:limit], charts[:limit]


def owner_direction_terms(db: Session, owner: Creator) -> list[str]:
    """R-248：低粉爆款方向词——最近 30 条作品 main_topics 按次数前 3（排除泛化类目），空则兜底。

    取数口径与 `_owner_keywords` 一致（主博主 videos），只取当前主博主自己的最近作品；
    排除「其他/知识」等泛化类目（搜「知识」会返回科普/情感等无关内容），若全被排除则回退原始词；
    不足 3 个时仅用已有词，不强行补满。
    """
    rows = (
        db.query(Video.main_topics)
        .filter(Video.creator_id == owner.id)
        .order_by(Video.id.desc())
        .limit(30)
        .all()
    )
    counts: dict[str, int] = {}
    for (main_topics,) in rows:
        values = loads(main_topics, [])
        if not isinstance(values, list):
            continue
        for value in values:
            topic = str(value).strip()
            if topic:
                counts[topic] = counts.get(topic, 0) + 1
    ranked = [
        topic
        for topic, _ in sorted(counts.items(), key=lambda item: item[1], reverse=True)
        if topic != "其他"
    ]
    specific = [topic for topic in ranked if topic not in GENERIC_DIRECTION_TOPICS]
    chosen = specific or ranked or list(DIRECTION_FALLBACK)
    return chosen[:MAX_DIRECTION_TERMS]


def direction_keywords(terms: list[str]) -> set[str]:
    """方向词 + 同义扩展（小写）→ 标题/抓取关键词匹配用集合。"""
    words: set[str] = set()
    for term in terms:
        name = str(term).strip().lower()
        if name and name not in BROAD_MATCH_TERMS:
            words.add(name)
        words.update(str(word).strip().lower() for word in DIRECTION_SYNONYMS.get(str(term).strip(), ()))
    return {word for word in words if word}


def low_fan_references(db: Session, owner: Creator, keyword: str = "", limit: int = 20) -> list[dict]:
    query = db.query(DouyinReferenceVideo).order_by(DouyinReferenceVideo.last_seen_at.desc())
    if keyword:
        query = query.filter(DouyinReferenceVideo.title.contains(keyword))
    rows = query.limit(300).all()
    keywords = _owner_keywords(db, owner)  # R-240 S6：关键词一次算好，避免逐行重复查库
    words = direction_keywords(owner_direction_terms(db, owner))
    scored: list[tuple[int, int, datetime, DouyinReferenceVideo]] = []
    for row in rows:
        # R-248：只看标题是否命中主赛道方向词/同义扩展（抓取关键词字段不算，避免「按词搜回来但标题跑题」混入）；
        # 不相关赛道（搞笑/宠物/演唱会/花草等）不展示
        hits = sum(1 for word in words if word in (row.title or "").lower())
        if hits == 0:
            continue
        scored.append((hits, relevance_for(db, owner, row, keywords=keywords), row.last_seen_at or datetime.min, row))
    # 最近出现（点「更新」后新抓的带新封面）→ 方向命中数 → 相关度
    scored.sort(key=lambda item: (item[2], item[0], item[1]), reverse=True)
    return [reference_out(db, owner, row, keywords=keywords) for _, _, _, row in scored[:limit]]
