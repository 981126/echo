"""R-280 从本人口播中选择表现可比的参考作品，指标只描述整条作品。"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, defer

from ..core.ideas import GENERIC_WORDS
from ..core.style_profile import STOP_PHRASES, sentence_spans
from ..models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostStat
from ..models.video import Video
from ..models.video_review import DouyinPostMetric
from .douyin_dashboard import _overview_values, post_status
from .post_meta import duration_bucket, parse_duration_seconds

_FOCUS = ("finish_5s_rate", "finish_rate", "follower_per_1k", "comments_per_1k")
_GENERIC = GENERIC_WORDS | STOP_PHRASES | {
    "怎样", "怎么办", "要不要", "该不该", "到底", "哪些", "哪里", "我想", "你能", "问题",
    "回答", "需要", "切入", "说明", "判断", "条件", "视频", "分享", "建议", "技巧", "讲讲",
    "越来越", "反而", "反倒", "只是", "结果", "以后", "经常", "总是", "明明", "突然", "一直",
    "更加", "甚至", "反复", "这么多", "很多人", "越来越多", "越来越少",
}
_NOISE = re.compile("|".join(sorted(_GENERIC, key=len, reverse=True)))
_BROAD = {"上班", "工作", "职场", "面试", "求职", "公司", "生活", "个人", "老板", "员工", "行业"}


def reference_topics(query: str) -> set[str]:
    """短主题保留整词，长句要求连续四字，不把重叠的两个二元词当成两条证据。"""
    text = re.sub(r"越[\u4e00-\u9fff]{1,2}越", " ", _NOISE.sub(" ", query.lower()))
    terms: set[str] = set()
    for part in re.findall(r"[\u4e00-\u9fff]{2,}|[a-z][a-z0-9_]+", text):
        if part.isascii():
            terms.add(part)
        else:
            for i in range(max(1, len(part) - 3)):
                phrase = part[i:i+4]
                if len(set(phrase)) >= min(3, len(phrase)):
                    terms.add(phrase)
    return terms - _BROAD or {term for term in terms if term == query.strip()}


def _quote(text: str, title: str, terms: set[str], opening: bool) -> tuple[int, str]:
    """开场允许先铺垫，其他位置要求引用本身切题。只按整句取连续原文。"""
    material = (text + (" " + title if opening else "")).lower()
    hits = {word for word in terms if word in material}
    if not hits:
        return 0, ""
    spans = sentence_spans(text)
    best: tuple[int, int, str] = (0, 0, "")
    for i, (start, _) in enumerate(spans):
        if opening and i:
            break
        if not opening and not i:
            continue
        for _, end in spans[i:i + (2 if opening else 3)]:
            if end - start > 110:
                break
            quote = text[start:end]
            normalized = quote.lower()
            matched = sum(word in normalized for word in hits)
            if len(quote) < 8 or (not opening and not matched):
                continue
            score = (matched, -abs(len(quote) - (24 if opening else 55)))
            if not best[2] or score > best[:2]:
                best = (*score, quote)
    return best[0], best[2]


def script_references(
    db: Session, creator_id: int, query: str, corpus: list[tuple[Video, str]],
) -> list[dict[str, Any]]:
    terms = reference_topics(query)
    videos = {v.id: (v, text) for v, text in corpus if v.creator_id == creator_id and not v.is_ad and text.strip()}
    if not terms or not videos:
        return []

    # 只取最新私有快照。公开统计可以更晚，只允许用同日数字回填原始指标缺项。
    latest = (select(func.max(DouyinPostMetric.snapshot_date))
              .where(DouyinPostMetric.post_id == PlatformPost.id).correlate(PlatformPost).scalar_subquery())
    rows = (db.query(PlatformPost, DouyinPostMetric, PlatformPostStat)
            .options(defer(DouyinPostMetric.retention_trend), defer(DouyinPostMetric.like_trend),
                     defer(DouyinPostMetric.bounce_trend), defer(DouyinPostMetric.similar_author_trend),
                     defer(DouyinPostMetric.audience_portrait), defer(DouyinPostMetric.audience_others))
            .join(CreatorAccount, CreatorAccount.id == PlatformPost.account_id)
            .join(Creator, Creator.id == CreatorAccount.creator_id)
            .join(DouyinPostMetric, DouyinPostMetric.post_id == PlatformPost.id)
            .outerjoin(PlatformPostStat, and_(PlatformPostStat.post_id == PlatformPost.id,
                                             PlatformPostStat.stat_date == DouyinPostMetric.snapshot_date))
            .filter(Creator.id == creator_id, Creator.kind == "owner", CreatorAccount.enabled.is_(True),
                    Creator.deleted_at.is_(None), CreatorAccount.deleted_at.is_(None),
                    CreatorAccount.platform == "douyin", PlatformPost.platform == "douyin",
                    PlatformPost.local_video_id.in_(list(videos)), PlatformPost.is_ad.is_(False),
                    DouyinPostMetric.snapshot_date == latest)
            .order_by(PlatformPost.publish_time.desc().nullslast(), PlatformPost.id.desc()))
    pools: dict[tuple[str, int, str], list[tuple[float, PlatformPost, str]]] = defaultdict(list)
    seen_videos: set[int] = set()
    seen_works: set[int] = set()
    for post, metric, stat in rows:
        video, _ = videos[int(post.local_video_id or 0)]
        works = {key for key in (video.work_id, post.work_id) if key}
        if video.id in seen_videos or works & seen_works or post_status(metric)[0] in ("private", "rejected"):
            continue
        values = _overview_values(metric, stat)
        plays = values["plays"]
        if plays is None or plays < 1000:
            continue
        seen_videos.add(video.id)
        seen_works.update(works)
        duration = post.duration_seconds or parse_duration_seconds(post.raw) or parse_duration_seconds(metric.raw)
        for focus, raw in zip(_FOCUS[2:], ("follower_gain", "comments")):
            count = values[raw]
            values[focus] = count * 1000 / plays if count is not None and count >= 0 else None
        for focus in _FOCUS:
            value = values[focus]
            if value is None or (focus.endswith("_rate") and not 0 <= value <= 1):
                continue
            bucket = duration_bucket(duration) if focus == "finish_rate" else ""
            if (focus == "finish_rate" and not bucket) or (focus == "finish_5s_rate" and duration and duration < 5):
                continue
            pools[focus, post.account_id, bucket].append((value, post, metric.snapshot_date))

    chosen: list[dict[str, Any]] = []
    used: set[int] = set()
    for focus in _FOCUS:
        candidates: list[tuple[tuple, dict[str, Any]]] = []
        for (key, _, _), pool in pools.items():
            if key != focus or len(pool) < 5:
                continue
            scores = sorted(item[0] for item in pool)
            for value, post, day in pool:
                video, text = videos[int(post.local_video_id or 0)]
                # 与复盘一致，并列取中秩。每组仅排序一次，避免逐条扫描整个账号。
                midrank = (bisect_left(scores, value) + bisect_right(scores, value)) / 2
                percentile = round(midrank / len(scores) * 100, 1)
                if percentile < 75 or video.id in used:
                    continue
                title = video.title or post.title
                matches, quote = _quote(text, title, terms, focus == "finish_5s_rate")
                if not quote:
                    continue
                rank = (matches, percentile, post.publish_time or datetime.min, post.id)
                candidates.append((rank, {
                    "video_id": video.id, "post_id": post.id, "title": title, "quote": quote, "focus": focus,
                    "value": value, "percentile": percentile, "comparison_count": len(pool), "snapshot_date": day,
                }))
        if candidates:
            ref = max(candidates, key=lambda pair: pair[0])[1]
            chosen.append(ref)
            used.add(ref["video_id"])
    return chosen
