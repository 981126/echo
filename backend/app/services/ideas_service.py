"""从当前主博主的已确认立场和发布内容提取具体话题，按需核对作者原话。"""

from __future__ import annotations

import re
import unicodedata

from sqlalchemy.orm import Session

from ..core.ideas import GENERIC_WORDS, score_title, topic_expansion, words_of
from ..models.author_generation import AuthorAsset
from ..models.persona import PersonaTag
from ..models.video import Transcript, Video
from .creator_service import current_creator_id
from .generation_validators import json_list


def persona_profile(db: Session, owner_id: int | None = None, *, with_quotes: bool = False) -> dict:
    """只读，选题检索不写入作者资产的使用次数。"""
    cid = owner_id or current_creator_id(db)
    avoid: set[str] = set()
    keywords: set[str] = set()
    refs: list[dict] = []

    def add(kind: str, row_id: int, text: str, words: list[str], video_id: int | None = None) -> None:
        terms = sorted({w.lower() for w in words if 2 <= len(w) <= 12 and w not in GENERIC_WORDS})
        if terms and text:
            keywords.update(terms)
            refs.append({"kind": kind, "id": row_id, "text": text, "video_id": video_id, "terms": terms})

    if cid:
        tags = (db.query(PersonaTag)
                .filter(PersonaTag.creator_id == cid, PersonaTag.status == "confirmed")
                .order_by(PersonaTag.id).all())
        for tag in tags:
            text = f"{tag.label or ''} {tag.description or ''}".strip()
            if tag.category == "redline" or tag.layer == "forbidden":
                avoid.update(words_of(text))
            elif tag.layer == "stance" or tag.category == "topic":
                add("tag", tag.id, text, topic_expansion(words_of(text)))

        videos = (db.query(Video)
                  .filter(Video.creator_id == cid, Video.is_ad.is_(False), Video.status == "published")
                  .order_by(Video.published_at.desc().nullslast(), Video.id.desc()).limit(30).all())
        for v in videos:
            topics = json_list(v.main_topics) + (json_list(v.tags) if v.tags_confirmed else [])
            add("video", v.id, v.title or "、".join(map(str, topics)),
                topic_expansion([str(x) for x in topics]), v.id)

        if with_quotes:
            rows = (db.query(AuthorAsset.id, AuthorAsset.evidence_refs)
                    .filter(AuthorAsset.creator_id == cid, AuthorAsset.status == "active",
                            AuthorAsset.asset_kind.in_(["viewpoint", "experience"]))
                    .order_by(AuthorAsset.id).all())
            by_asset = [(aid, ref) for aid, raw in rows for ref in json_list(raw)
                        if isinstance(ref, dict) and isinstance(ref.get("video_id"), int)]
            ids = {ref["video_id"] for _, ref in by_asset}
            originals = {
                v: corrected or raw or ""
                for v, corrected, raw in db.query(Video.id, Transcript.corrected_text, Transcript.transcript_text)
                .join(Transcript, Transcript.video_id == Video.id)
                .filter(Video.id.in_(ids), Video.creator_id == cid, Video.status == "published", Video.is_ad.is_(False))
            } if ids else {}
            for aid, ref in by_asset:
                v = ref["video_id"]
                quote = ref.get("quote")
                if not isinstance(quote, str) or not quote or quote not in originals.get(v, ""):
                    continue
                # 资产原文可能有数百字。只引用命中问题的完整句，并保留逐字回查能力。
                for sentence in re.split(r"(?<=[。？！!?\n])", quote):
                    sentence = sentence.strip()
                    if 8 <= len(sentence) <= 180 and not blocked(sentence, {"avoid": avoid}):
                        refs.append({"kind": "asset", "id": aid, "text": sentence, "video_id": v, "terms": []})
    return {"keywords": sorted(keywords), "avoid": sorted(avoid), "active": bool(keywords), "refs": refs}


def annotate_items(db: Session, items: list[dict], profile: dict | None = None) -> list[dict]:
    """保留旧 matched 的中性兜底。选题页只以明确的 match_state 渲染相关性。"""
    p = profile or persona_profile(db)
    out: list[dict] = []
    for it in items:
        sc = score_title(it.get("title", ""), keywords=p["keywords"], avoid=p["avoid"])
        state = "unknown" if not p["active"] else "related" if sc > 0 else "low"
        out.append({**it, "score": max(0, sc), "matched": state != "low",
                    "match_state": state, "redlined": sc < 0})
    return out


def blocked(text: str, profile: dict) -> bool:
    plain = unicodedata.normalize("NFKC", text).lower()
    return any(term in plain for term in profile["avoid"])
