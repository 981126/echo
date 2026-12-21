"""R-281：在本地核对来源、归属与去重，供选题页和写稿共用。"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from datetime import date, timedelta
from difflib import SequenceMatcher
from typing import Any

from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..core.timeutil import today
from ..models.hot_topic import HotTopic, TopicIdea
from ..models.platform import Creator, CreatorAccount, PlatformPost
from ..models.task import BackgroundTask
from .generation_validators import json_dict
from .ideas_service import blocked, persona_profile

_EMOJI_TAG = re.compile(r"\[[^\]]{1,8}\]")
_AT_RE = re.compile(r"@\S+")
_QUESTION_HINTS = ("怎么", "如何", "能不能", "是不是", "为什么", "吗", "？", "?", "求", "想问", "请教", "咋办")
_PRAISE_HINTS = ("支持", "含金量", "点赞", "沙发", "哈哈", "加油", "感谢", "好听", "三连", "关注了", "666", "学到了", "牛", "不错", "笑死", "爱了")


def clean(text: str) -> str:
    t = _EMOJI_TAG.sub("", unicodedata.normalize("NFKC", text or ""))
    return _AT_RE.sub("", t).strip(" \t\r\n，。！？!?、,.~—·")


def norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", clean(text).lower())


def is_question(text: str) -> bool:
    return any(h in text for h in _QUESTION_HINTS)


_SERVICE_REQUEST = re.compile(
    r"(?:给我|帮我|替我|代写|代改|求一份|求个).{0,10}(?:写|改|做|总结|一份|模板|推荐|发|看看)"
    r"|(?:主[播包]|博主|老师|帮忙|收费|改简历|改文案|代写|咨询).{0,16}(?:多少|收费|怎么收|费用|价格|多少钱|收[米钱]|付费|免费|怎么付)"
    r"|(?:收[米钱]|出个价|什么价|求帮忙|求指导|求一份|求[个张]?模板|蹲后续|看下我的|求看|能否帮|能不能帮)"
    r"|(?:评论区|评论里|视频下面|弹幕).{0,15}(?:一堆|都在|都说|全是|咋都|那么多)"
    r"|(?:私信|加个?微|联系方式|求链接|蹲一个|求分享|求更新|可以发我|求带|来晚了)"
    r"|(?:找你|找您|联系你|联系您|你们?公司|去你那|去您那|收徒|求内推|求捞|求带|帮忙改|给个联系方式)"
    r"|(?:没看[到见]|没赶上|没刷到|找不到|想看).{0,14}(?:视频|直播|上一期|回放)"
)


def low_value(text: str) -> bool:
    t = clean(text)
    return (len(norm(t)) < 4 or bool(_SERVICE_REQUEST.search(t))
            or (not is_question(text) and len(t) <= 14 and any(p in t for p in _PRAISE_HINTS)))


def sim(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a in b or b in a:
        return 1.0
    if set(a).isdisjoint(b):
        return 0.0
    ba = {a[i:i+2] for i in range(len(a)-1)}
    bb = {b[i:i+2] for i in range(len(b)-1)}
    return max(len(ba & bb) / max(1, len(ba | bb)), SequenceMatcher(None, a, b).ratio())


def similar(a: str, b: str) -> bool:
    return a == b or (min(len(a), len(b)) >= 8 and sim(a, b) >= 0.75)


def counts() -> dict:
    return {**{k: {"raw": 0, "unique": 0, "selected": 0} for k in ("mine", "peer", "hot")},
            "excluded": {}}


def exclude(stats: dict, reason: str) -> None:
    d = stats["excluded"]
    d[reason] = d.get(reason, 0) + 1


def hot_source(row: HotTopic) -> dict:
    kind = json_dict(row.raw).get("source_kind", "unknown")
    if row.url == "https://example.com/hot":
        kind = "mock"
    return {"kind": "hot", "id": row.id, "platform": row.platform, "date": row.topic_date,
            "title": row.title, "heat": row.heat, "url": row.url, "source_kind": kind}


def hot_rows(db: Session, profile: dict, stats: dict, *, day: str | None = None) -> list[dict]:
    """同平台同日排序、跨平台仅归并出处。灵感池可按日查看模拟数据。"""
    start = day or (today() - timedelta(days=6)).isoformat()
    end = day or today().isoformat()
    rows = (db.query(HotTopic).filter(HotTopic.topic_date.between(start, end))
            .order_by(HotTopic.topic_date.desc(), HotTopic.id.desc()).all())
    stats["hot"]["raw"] = len(rows)
    ranks: dict[tuple, list[tuple[float, int]]] = defaultdict(list)
    unique: dict[tuple, dict] = {}
    for row in rows:
        source = hot_source(row)
        key = norm(row.title)
        if not key or (not day and source["source_kind"] == "mock") or blocked(row.title, profile):
            exclude(stats, "无效或禁区热点")
            continue
        group = row.platform, row.topic_date, source["source_kind"]
        if (*group, key) in unique:
            exclude(stats, "重复热点")
            continue
        unique[(*group, key)] = source
        try:
            heat = float((row.heat or "").replace(",", ""))
        except ValueError:
            continue
        if math.isfinite(heat) and heat >= 0:
            ranks[group].append((-heat, row.id))
    top = {pk for group in ranks.values() if len(group) >= 5
           for _, pk in sorted(group)[:math.ceil(len(group) / 5)]}
    groups: dict[str, dict[str, dict]] = defaultdict(dict)
    for (platform, _, _, key), src in unique.items():
        if platform in groups[key]:
            exclude(stats, "重复热点")
        else:
            groups[key][platform] = src
    stats["hot"]["unique"] = len(groups)
    return [{**next(iter(by_platform.values())), "sources": list(by_platform.values()),
             "top": any(s["id"] in top for s in by_platform.values())}
            for by_platform in groups.values()]


def _comment_rows(db: Session, cid: int, *, ids: set[int] | None = None, day: str | None = None) -> list:
    query = (db.query(TopicIdea, Creator.name, PlatformPost.title, PlatformPost.is_ad, CreatorAccount.creator_id)
             .join(Creator, Creator.id == TopicIdea.creator_id)
             .outerjoin(PlatformPost, PlatformPost.id == TopicIdea.post_id)
             .outerjoin(CreatorAccount, CreatorAccount.id == PlatformPost.account_id)
             .filter(TopicIdea.source == "comment", Creator.deleted_at.is_(None), CreatorAccount.deleted_at.is_(None),
                     ((Creator.id == cid) & (Creator.kind == "owner")) |
                     ((Creator.kind == "benchmark") & (Creator.parent_id == cid))))
    if ids is not None:
        query = query.filter(TopicIdea.id.in_(ids))
    else:
        start = day or (today() - timedelta(days=29)).isoformat()
        query = query.filter(TopicIdea.used.is_(False), TopicIdea.snapshot_date.between(start, day or today().isoformat()))
        if day:
            query = query.filter(TopicIdea.creator_id == cid)
    return query.order_by(TopicIdea.snapshot_date.desc(), TopicIdea.id.desc()).all()


def _pair(row: Any, cid: int) -> tuple[dict, dict]:
    idea, name, title, _, _ = row
    source = {"kind": "comment", "id": idea.id, "platform": idea.platform, "title": title or "",
              "post_id": idea.post_id, "date": idea.snapshot_date, "creator_name": name}
    quote = {"idea_id": idea.id, "creator_id": idea.creator_id, "post_id": idea.post_id,
             "side": "mine" if idea.creator_id == cid else "peer", "text": idea.title}
    return source, quote


def comments(db: Session, cid: int, profile: dict, stats: dict, *, day: str | None = None) -> list[dict]:
    """同作品跨次采集按最大点赞折叠。相同说法仍保留各作品的引用。"""
    groups: dict[tuple, dict] = {}
    seen: set[tuple] = set()
    for row in _comment_rows(db, cid, day=day):
        idea, _, _, is_ad, actual_creator = row
        side = "mine" if idea.creator_id == cid else "peer"
        stats[side]["raw"] += 1
        if is_ad or actual_creator != idea.creator_id:
            exclude(stats, "缺作品或归属不符")
            continue
        if not norm(idea.title) or (not day and low_value(idea.title)) or blocked(idea.title, profile):
            exclude(stats, "无效或禁区评论")
            continue
        key = (side, norm(idea.title))
        group = groups.setdefault(key, {
            "id": idea.id, "title": idea.title, "side": side, "sources": [], "quotes": [], "likes": 0,
            "source": "comment", "platform": idea.platform, "post_title": row[2] or "",
            "post_id": idea.post_id, "date": idea.snapshot_date, "detail": idea.detail,
        })
        group["likes"] = max(group["likes"], idea.likes or 0)
        ref = (idea.post_id, key)
        if ref in seen:
            exclude(stats, "重复收录评论")
            continue
        seen.add(ref)
        source, quote = _pair(row, cid)
        group["sources"].append(source)
        group["quotes"].append(quote)
    for g in groups.values():
        stats[g["side"]]["unique"] += 1
    return sorted(groups.values(), key=lambda g: (
        not is_question(g["title"]), -len(g["quotes"]), -date.fromisoformat(g["date"]).toordinal(),
        -g["likes"], g["id"],
    ))


def _task_card(db: Session, cid: int, task_id: int, index: int) -> dict:
    task = db.get(BackgroundTask, task_id)
    keys = {"opportunity_weekly": "items", "opportunity_gap": "items", "opportunity_clusters": "clusters"}
    if not task or task.kind not in keys or task.payload_dict().get("owner_id") != cid:
        raise HTTPException(404, "选题来源不存在")
    if task.status != "done":
        raise HTTPException(409, "请等待选题任务完成")
    result = json_dict(task.result)
    rows = result.get(keys[task.kind])
    if result.get("owner_id") != cid or not isinstance(rows, list) or index >= len(rows):
        raise HTTPException(404, "选题来源不存在")
    if not isinstance(rows[index], dict) or not rows[index].get("sources"):
        raise HTTPException(409, "选题缺少可核实的来源，请刷新")
    return rows[index]


def resolve_topic_source(db: Session, creator_id: int, source_id: str) -> dict[str, Any]:
    """来源由服务端重读，调用方不能传入原话或借用其他主博主的推荐。"""
    if not re.fullmatch(r"(?:task:[1-9]\d{0,9}:(?:0|[1-9]\d{0,8})|(?:hot|comment):[1-9]\d{0,9})", source_id, re.ASCII):
        raise HTTPException(422, "选题来源编号格式不正确")
    kind, pk, *index = source_id.split(":")
    if int(pk) > 2147483647:
        raise HTTPException(422, "选题来源编号超出范围")
    card = _task_card(db, creator_id, int(pk), int(index[0])) if kind == "task" else {}
    sources = card.get("sources", [{"id": int(pk), "kind": kind}])
    missing = HTTPException(409 if card else 404, "原始选题已失效，请重新选择")
    if not isinstance(sources, list) or not all(
        isinstance(s, dict) and s.get("kind") in ("hot", "comment") and isinstance(s.get("id"), int)
        for s in sources
    ):
        raise missing
    profile = persona_profile(db, creator_id, with_quotes=bool(card))
    hot_ids = {s["id"] for s in sources if s["kind"] == "hot"}
    ids = {s["id"] for s in sources if s["kind"] == "comment"}
    hots = {r.id: hot_source(r) for r in db.query(HotTopic).filter(HotTopic.id.in_(hot_ids))} if hot_ids else {}
    pairs = {r[0].id: _pair(r, creator_id) for r in _comment_rows(db, creator_id, ids=ids)
             if not r[3] and r[4] == r[0].creator_id} if ids else {}
    checked, quotes = [], []
    for s in sources:
        if s["kind"] == "hot":
            source = hots.get(s["id"])
            if not source or source["source_kind"] == "mock":
                raise missing
        else:
            pair = pairs.get(s["id"])
            if not pair or (not card and pair[1]["side"] != "mine"):
                raise missing
            source, quote = pair
            quotes.append(quote)
        if card and any(source.get(k) != s.get(k) for k in ("title", "platform", "date", "post_id")):
            raise missing
        checked.append(source)
    refs = card.get("author_refs", [])
    available = [{k: v for k, v in ref.items() if k != "terms"} for ref in profile["refs"]]
    if quotes != card.get("quotes", quotes) or not isinstance(refs, list) or any(ref not in available for ref in refs):
        raise missing
    title = card.get("title") or (quotes[0]["text"] if quotes else checked[0]["title"])
    angle = card.get("angle") or title
    if any(blocked(s, profile) for s in [title, angle, *(q["text"] for q in quotes), *(s["title"] for s in checked)]):
        raise HTTPException(409, "来源已触及当前作者禁区，请更换选题")
    return {"title": title, "angle": angle, "sources": checked, "quotes": quotes, "author_refs": refs,
            "track": card.get("track", "raw"), "reason": card.get("reason", "作者自选")}
