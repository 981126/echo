"""R-280 本人连续口播窗口。只在本地筛选，不调用模型或写回使用次数。"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sqlalchemy import or_
from sqlalchemy.orm import Session, selectinload

from ..core.retrieval import tokenize
from ..core.style_profile import sentence_spans
from ..models.author_generation import GenerationRun
from ..models.draft import Draft
from ..models.draft_version import DraftVersion
from ..models.kv import Kv
from ..models.platform import CreatorAccount, PlatformPost
from ..models.video import Video
from .author_assets import _cosine
from .author_style import _style_anchor_ids
from .generation_validators import json_dict, json_list

_SCENES = {
    "还原对话": r'“.+?”|「.+?」|".+?"|他问|你问|他说|我说|怎么回',
    "讲经历": r"有一次|当时|后来|亲历|经历",
    "拆解判断": r"为什么|到底|值不值|该不该|凭什么|要不要|是不是|该怎么选|还是|怎么决定|怎么判断|更合适|怎么办|该.{1,10}吗",
    "给方法": r"怎么(?!回)|怎样|如何|办法|步骤|先.{1,10}再|哪些|哪里|把握",
}


def _scenes(text: str) -> list[str]:
    return [name for name, pattern in _SCENES.items() if re.search(pattern, text)]


def bigrams(text: str) -> set[str]:
    plain = re.sub(r"[\W_]", "", text.lower())
    return {plain[i:i + 2] for i in range(len(plain) - 1)}


def near_duplicate(left: set[str], right: set[str]) -> bool:
    return bool(left and right and len(left & right) / len(left | right) >= 0.75)


def published_texts(db: Session, creator_id: int, exclude: set[int] | None = None) -> list[tuple[Video, str]]:
    linked = (db.query(PlatformPost.local_video_id)
              .join(CreatorAccount, PlatformPost.account_id == CreatorAccount.id)
              .filter(CreatorAccount.creator_id == creator_id, PlatformPost.local_video_id.isnot(None)))
    rows = (db.query(Video).options(selectinload(Video.transcript))
            .filter(Video.creator_id == creator_id, Video.is_ad.is_(False),
                    or_(Video.status == "published", Video.published_at.isnot(None), Video.id.in_(linked)))
            .order_by(Video.published_at.desc().nullslast(), Video.id).all())
    pairs: list[tuple[Video, str]] = []
    seen: set[str] = set()
    for video in sorted(rows, key=lambda v: not bool(v.transcript and v.transcript.corrected_text.strip())):
        tr = video.transcript
        if tr is None or tr.asr_provider == "mock":
            continue
        text = tr.corrected_text if tr.corrected_text.strip() else tr.transcript_text
        if text.strip():
            pairs.append((video, text))
    held = {key for v, t in pairs if exclude and v.id in exclude for key in _keys(v, t)}
    # 盲评先隔离同作品及近似版本，再做窗口检索。正常写稿不执行两两对比。
    if exclude:
        originals = [bigrams(t) for v, t in pairs if _keys(v, t) & held]
        for v, t in pairs:
            tokens = bigrams(t)
            if any(near_duplicate(tokens, item) for item in originals):
                held.update(_keys(v, t))
    out = []
    for video, text in pairs:
        keys = _keys(video, text)
        if not keys.intersection(seen | held):
            out.append((video, text))
            seen.update(keys)
    return out


def _keys(video: Video, text: str) -> set[str]:
    keys = {"text:" + re.sub(r"[\W_]", "", text.lower())}
    if video.work_id:
        keys.add(f"work:{video.work_id}")
    return keys


def _windows(text: str) -> list[tuple[int, int]]:
    spans = sentence_spans(text)
    if not re.search(r"[。！？!?…]", text) and len(text) >= 30:
        return [(0, min(len(text), 150))]
    windows: list[tuple[int, int]] = []
    for i, (start, _) in enumerate(spans):
        ends = [b for _, b in spans[i + 1:i + 5] if 30 <= b - start <= 260]
        if ends:
            windows.append((start, min(ends, key=lambda b: (not 60 <= b-start <= 220, abs(b-start-150)))))
    return windows


def _recent_edit(db: Session, creator_id: int, draft_id: int | None) -> dict[str, Any] | None:
    rows = (db.query(DraftVersion).join(Draft).filter(
        Draft.creator_id == creator_id, Draft.id != draft_id, Draft.status.in_(["used", "done"])
    ).order_by(DraftVersion.id.desc()).limit(100).all())
    newer: dict[int, DraftVersion] = {}
    for v in rows:
        author = newer.get(v.draft_id)
        if (author and author.source == "manual" and not author.note and v.source.startswith("ai_")
                and v.script.strip() and author.script.strip() and v.script != author.script):
            pos = next((i for i, (x, y) in enumerate(zip(v.script, author.script)) if x != y),
                       min(len(v.script), len(author.script)))
            a = max(0, pos-40)
            return {"before_id": v.id, "after_id": author.id, "before": v.script[a:a+120],
                    "after": author.script[a:a+120]}
        newer[v.draft_id] = v
    return None


def collect_samples(
    db: Session, creator_id: int, query: str, *, draft_id: int | None = None,
    limit: int | None = None, exclude: set[int] | None = None,
    corpus: list[tuple[Video, str]] | None = None,
) -> dict[str, Any]:
    anchors = _style_anchor_ids(db) if exclude is None else []
    setting = db.get(Kv, "style_sample_count")
    cap = limit or (max(3, min(8, int(setting.value))) if setting and setting.value.isdigit() else 5)
    query = re.sub(r"从「([^」]+)」切入，(?:说明需要先判断的条件。)?", r"\1 ", query)
    scenes = set(_scenes(query))
    subject = re.sub(r"为什么|怎么办|怎么|怎样|如何|要不要|该不该|是不是|到底|还是|哪些|哪里|我想|不是|你能", " ", query)
    keywords = set(tokenize(subject)) - set("你我他她它的了在是都要有能也就还吗呢啊")
    prior = (db.query(GenerationRun.evidence_json)
             .filter(GenerationRun.creator_id == creator_id, GenerationRun.status == "succeeded")
             .order_by(GenerationRun.id.desc()).first()) if exclude is None else None
    previous = {x.get("quote") for x in (json_dict(prior[0]).get("samples") or [])} if prior else set()
    candidates: list[tuple[tuple, dict[str, Any]]] = []
    scene_only: list[tuple[tuple, dict[str, Any]]] = []
    if corpus is None or exclude is not None:
        corpus = published_texts(db, creator_id, exclude)
    for video, text in corpus:
        if video.creator_id != creator_id:
            continue
        tr = video.transcript
        if not tr:
            continue
        anchor = video.id in anchors
        tags = [str(t) for t in json_list(video.main_topics) if t not in ("其他", "知识", "未分类")]
        topic_hit = any(tag and tag in query for tag in tags)
        for a, b in _windows(text):
            quote = text[a:b]
            labels = _scenes(quote)
            match = bool(scenes.intersection(labels))
            coverage = len(keywords.intersection(tokenize(quote))) / max(1, len(keywords))
            r = _cosine(subject, " ".join([video.title, *tags, quote]))
            relevant = bool(coverage or r >= 0.08)
            if not (match or anchor or relevant):
                continue
            score = round(0.50*coverage + 0.30*r + 0.10*match + 0.10*topic_hit, 4)
            reason = "本人指定范本" if anchor else "原话切题" if coverage else "话题相关" if relevant else "仅场景相同"
            if not re.search(r"[。！？!?…]", quote):
                reason += "，断句不明"
            row = {
                "video_id": video.id, "transcript_id": tr.id, "title": video.title,
                "field": "corrected_text" if tr.corrected_text.strip() else "transcript_text",
                "start_char": a, "end_char": b, "quote": quote,
                "scene": next((label for label in labels if label in scenes), (labels or ["未分类"])[0]), "reason": reason,
                "score": score, "purpose": "仅参考表达和节奏",
            }
            penalty = 0.05 if not anchor and match and quote in previous else 0
            key = (anchors.index(video.id) if anchor else len(anchors), -(score-penalty), bool(penalty),
                   -((video.published_at or datetime.min) - datetime.min).total_seconds(), video.id, a)
            pool = candidates if anchor or relevant else scene_only
            pool.append((key, row))
    if not candidates and scene_only:
        candidates = [min(scene_only, key=lambda item: item[0])]
    # 有精准原话时，别用只沾到一个泛词的旧故事填满剩余名额。
    best = max((row["score"] for _, row in candidates if row["video_id"] not in anchors), default=0)
    selected: list[dict[str, Any]] = []
    ids: set[int] = set()
    terms: list[set[str]] = []
    remaining = 1000
    for _, sample in sorted(candidates, key=lambda x: x[0]):
        if sample["video_id"] not in anchors and sample["score"] < best * 0.5:
            continue
        if sample["video_id"] in ids or len(sample["quote"]) > remaining:
            continue
        tokens = bigrams(sample["quote"])
        if not tokens or any(near_duplicate(tokens, words) for words in terms):
            continue
        terms.append(tokens)
        remaining -= len(sample["quote"])
        ids.add(sample["video_id"])
        selected.append(sample)
        if len(selected) >= cap:
            break
    limitations = [] if selected else ["没有可核实的同场景口播，仅依据已确认人设和可用事实写作"]
    if set(anchors) - ids:
        limitations.append("部分指定范本缺少有效口播、重复或超出本次取样范围")
    return {"samples": selected, "limitations": limitations,
            "edit_pair": None if exclude is not None or limit == 1 else _recent_edit(db, creator_id, draft_id)}
