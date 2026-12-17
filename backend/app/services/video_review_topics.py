from __future__ import annotations

import math

from sqlalchemy.orm import Session

from ..core.ideas import topic_expansion, words_of
from ..models.persona import PersonaTag
from ..models.platform import Creator, PlatformPost, PlatformPostComment
from ..models.video import Transcript, Video
from .topic_evidence import low_value
from .video_review_comparison import loads
from .video_review_rules import comment_questions


def _keywords(db: Session, owner: Creator) -> set[str]:
    topics: set[str] = set()
    for video in (
        db.query(Video).filter_by(creator_id=owner.id, is_ad=False)
        .order_by(Video.published_at.desc().nulls_last(), Video.id.desc()).limit(30)
    ):
        topics.update(loads(video.main_topics, []))
        if video.tags_confirmed:
            topics.update(loads(video.tags, []))
    return set(topic_expansion(topics - {"知识", "其他"})) - _GENERIC


_GENERIC = {"如何", "怎么", "为什么", "知识", "经验", "教程", "干货", "方法", "其他"}


def _has_material(db: Session, owner: Creator) -> list[tuple[int, str]]:
    """仅匹配实际转写中出现的话题，避免任何一条转写给所有候选加分。"""
    return [
        (v, corrected or text)
        for v, corrected, text in (
            db.query(Video.id, Transcript.corrected_text, Transcript.transcript_text)
            .join(Transcript, Video.id == Transcript.video_id)
            .filter(Video.creator_id == owner.id, Video.is_ad.is_(False), Transcript.asr_status == "done", Transcript.asr_provider != "mock")
            .order_by(Video.published_at.desc().nulls_last(), Video.id.desc()).limit(30)
        ) if corrected or text
    ]


def _fit(
    db: Session,
    owner: Creator,
    topic: str,
    *,
    keywords: set[str] | None = None,
    has_material: list[tuple[int, str]] | None = None,
    persona: list[PersonaTag] | None = None,
) -> tuple[int, list[str]]:
    """人设契合度打分（R-240 S6：循环外预算好的 keywords/has_material/persona 可直接传入）。"""
    words = _keywords(db, owner) if keywords is None else keywords
    confirmed = persona if persona is not None else db.query(PersonaTag).filter_by(creator_id=owner.id, status="confirmed").all()
    reasons = []
    score = 0
    for tag in confirmed:
        terms = set(words_of(f"{tag.label} {tag.description}")) - _GENERIC
        if tag.layer == "forbidden" or tag.category == "redline":
            if any(term in topic.lower() for term in terms | {tag.label.lower()} if term):
                return 0, ["命中人设禁区"]
        elif (tag.layer == "stance" or tag.category == "topic") and any(t in topic.lower() for t in terms):
            score = 10
            reasons.append(f"已确认的本人立场或话题「{tag.label}」")
    related = sorted((w for w in words - _GENERIC if len(w) >= 2 and w.lower() in topic.lower()), key=lambda w: (-len(w), w))
    if related:
        score += 8
        reasons.append(f"与本人内容主题「{related[0]}」相关")
        materials = _has_material(db, owner) if has_material is None else has_material
        for video_id, text in materials:
            word = next((w for w in related if w in text.lower()), "")
            if word:
                pos = text.lower().index(word)
                reasons.append(f"本人作品 #{video_id} 原话「{text[max(0,pos-12):pos+len(word)+14]}」")
                score += 6
                break
    return score, reasons


def _candidate(topic: str, source_types: list[str], evidence: list[dict], target_metric: str = "plays") -> dict:
    return {"topic": topic.strip(), "source_types": source_types, "evidence": evidence, "target_metric": target_metric}


def _score(
    db: Session,
    owner: Creator,
    candidate: dict,
    facts: dict,
    comment_count: int,
    comment_likes: int,
    *,
    keywords: set[str] | None = None,
    has_material: list[tuple[int, str]] | None = None,
    persona: list[PersonaTag] | None = None,
) -> dict:
    follower = 0
    if "own_results" in candidate["source_types"]:
        if facts["follower_per_1k"]["state"] == "high":
            follower += 20
        if facts["follower_gain"]["state"] == "high":
            follower += 10
    demand = 0
    if "audience_comment" in candidate["source_types"]:
        demand = min(15, round(3 * math.log2(1 + comment_count))) + min(5, round(math.log2(1 + comment_likes)))
    fit, fit_reasons = _fit(
        db,
        owner,
        candidate["topic"],
        keywords=keywords,
        has_material=has_material,
        persona=persona,
    )
    public = min(10, sum(1 for x in candidate["source_types"] if x == "peer") * 5) + min(5, sum(1 for x in candidate["source_types"] if x == "low_fan") * 2)
    fresh = 10 if candidate["source_types"] else 0
    score = max(0, follower + demand + fit + public + fresh)
    return {
        "follower": follower,
        "demand": demand,
        "fit": fit,
        "public": public,
        "freshness": fresh,
        "total": score,
        "fit_reasons": fit_reasons,
    }


def recommend_topics(
    db: Session,
    owner: Creator,
    post: PlatformPost,
    comparison: dict,
    comments: list[PlatformPostComment],
    peer_items: list[dict],
    low_fan_items: list[dict],
) -> dict:
    facts = comparison["facts"]
    keywords = _keywords(db, owner)
    materials = _has_material(db, owner)
    persona = db.query(PersonaTag).filter_by(creator_id=owner.id, status="confirmed").all()
    scored: list[dict] = []
    # 同行榜单只供独立参考。复盘推荐必须能回到本片的一个具体追问。
    for question in comment_questions(comments):
        ids = sorted(set(question["comment_ids"]))
        quote = str(question["comments"][0]["text"])
        if low_value(quote):
            continue
        item = _candidate(
            quote[:500], ["audience_comment", "own_content"],
            [{"evidence_id": f"comment:{ids[0]}", "comments": question["comments"],
              "reason": f"本片有 {len(ids)} 条评论追问，合计 {question['likes']} 赞"}],
            "follower_per_1k" if facts["follower_per_1k"].get("value") is not None else "plays",
        )
        detail = _score(db, owner, item, facts, len(ids), question["likes"],
                        keywords=keywords, has_material=materials, persona=persona)
        if detail["fit"] < 10:
            continue
        item.update(score_detail=detail, score=detail["total"], fit_reason="；".join(detail["fit_reasons"]),
                    reason=item["evidence"][0]["reason"],
                    sort_key=(-int(detail["fit"] >= 10), -len(ids), -question["likes"], ids[0]))
        scored.append(item)
    scored.sort(key=lambda x: x["sort_key"])
    return {"primary": scored[0] if scored else None, "backups": scored[1:3],
            "follow_ups": [], "new_topics": [], "primary_note": ""}
