"""按本次创作快照核实候选、选用和引用。旧日志没有运行 ID，禁止用时间猜配。"""
from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from .evidence import _norm_url
from .generation_validators import content_hash
from .history_safety import array, as_dict, number, objects, safe_query, safe_text, safe_url


def _provider(info: dict) -> dict:
    state = safe_text(info.get("state"))
    return {
        "provider": safe_text(info.get("provider")),
        "state": state if state in ("disabled", "running", "ok", "empty", "failed", "timeout") else "unknown",
        "cached": info.get("cached") is True,
        "query": safe_query(info.get("query")),
        "raw_count": number(info.get("raw_count")),
        "kept_count": number(info.get("kept_count")),
    }


def _item(key: str, source: dict, *, snapshot: bool = False) -> dict[str, Any]:
    url = safe_url(source.get("url"))
    names = array(source.get("providers")) or [source.get("provider")]
    return {
        "id": key, "title": safe_text(source.get("title")), "url": url,
        "site": safe_text(source.get("site")) or (urlsplit(url).hostname if url else ""),
        "date": safe_text(source.get("date")),
        "providers": list(dict.fromkeys(safe_text(name) for name in names if safe_text(name))),
        # 老 online_sources.summary 有时直接存放网页正文。
        "summary": safe_text(source.get("summary"))[:200] if snapshot else "",
        "selected": False, "cited": None, "reason": safe_text(source.get("reason"))[:200], "quotes": [],
    }


def _legacy_items(snapshot: dict) -> tuple[list[dict], bool]:
    """历史三份清单只在本快照内按唯一 URL 合并，无链接时仍保留原条目。"""
    rows: list[dict] = []
    by_url: dict[str, dict] = {}
    uncertain = False
    for field in ("online_sources", "references", "sources"):
        sources = objects(snapshot.get(field))
        urls = [_norm_url(safe_url(source.get("url")) or "") for source in sources]
        for source, url in zip(sources, urls):
            unique = bool(url and urls.count(url) == 1)
            row = by_url.get(url) if unique else None
            if row is None:
                row = _item(str(len(rows) + 1), source)
                row["selected"] = None
                rows.append(row)
                if unique:
                    by_url[url] = row
                else:
                    uncertain = True
            if field != "online_sources":
                row["selected"] = True
                row["reason"] = safe_text(source.get("reason"))[:200] or row["reason"]
            if field == "sources":
                row["cited"] = True
    return rows, uncertain


def _quotes(
    data: dict, sources: dict[str, dict], current: bool | None,
) -> None:
    for claim in objects(data.get("claims")):
        field, text = claim.get("field", "script"), claim.get("text")
        if field not in ("title", "cover_text", "script") or not isinstance(text, str) or not text.strip():
            continue
        body = data.get(field)
        if not isinstance(body, str) or text not in body or safe_text(text) != text:
            continue
        location = "unknown"
        if current is False:
            location = "changed"
        elif current is True:
            location = "unique" if body.find(text) == body.rfind(text) else "multiple"
        quote = {"field": field, "text": text, "location": location}
        for key in array(claim.get("evidence_ids")):
            row = sources.get(key) if isinstance(key, str) else None
            if row is not None and quote not in row["quotes"]:
                row["cited"] = True
                row["quotes"].append(quote)


def source_view(
    search: dict, *, legacy: dict | None = None, evidence: dict | None = None,
    data: dict | None = None, facts_done: bool = False, review: dict | None = None,
    current: bool | None = None, parent_key: str | None = None, running: bool = False,
) -> dict[str, Any]:
    """缺失的历史计数使用 null，不能把未完成的核验当作已证明零引用。"""
    old = legacy or {}
    data = data or {}
    providers = [_provider(p) for p in objects(search.get("providers") or old.get("search_queries"))]
    states = {p["state"] for p in providers}
    if not running:
        for provider in providers:
            if provider["state"] == "running":
                provider["state"] = "failed"
        states = {p["state"] for p in providers}
    partial = bool(states & {"failed", "timeout"} and states & {"ok", "empty"})
    complete = search.get("complete") is True
    chosen: dict[str, dict] = {}
    items: list[dict] = []
    uncertain = False
    initial = search.get("initial_cited_ids")
    selected_known = isinstance(search.get("selected"), list)
    cited_state = "pending" if running else "unknown"
    online = objects(as_dict(evidence).get("online_sources"))
    online_ids = [x["id"] for x in online if isinstance(x.get("id"), str)]
    if old:
        items, uncertain = _legacy_items(old)
        selected_known = isinstance(old.get("references"), list)
        if isinstance(old.get("sources"), list):
            cited_state = "initial"
    elif search:
        ranks: dict[int, dict] = {}
        for candidate in objects(search.get("candidates")):
            rank = number(candidate.get("id"))
            if not rank or rank in ranks:
                uncertain = True
                continue
            ranks[rank] = _item(str(rank), candidate, snapshot=True)
        items = list(ranks.values())
        selected = objects(search.get("selected"))
        evidence_ids = [s.get("evidence_id") for s in selected]
        for picked in selected:
            key = picked.get("evidence_id")
            rank = number(picked.get("id"))
            if not rank or rank not in ranks or not isinstance(key, str) or evidence_ids.count(key) != 1:
                uncertain = True
                continue
            row = ranks[rank]
            row.update(selected=True, reason=safe_text(picked.get("reason"))[:200])
            chosen[key] = row
            if evidence is None and isinstance(initial, list) and selected_known:
                row["cited"] = any(number(i) == rank for i in initial)
        if evidence is None and isinstance(initial, list):
            cited_state = "initial"
    elif online:
        selected_known = True
        for source in online:
            row = _item(str(len(items) + 1), source)
            row["selected"] = True
            items.append(row)
            key = source.get("id")
            if isinstance(key, str) and online_ids.count(key) == 1:
                chosen[key] = row

    if evidence is not None:
        digest = (review or {}).get("content_hash")
        valid_review = not digest or digest == content_hash(data.get("title"), data.get("cover_text"), data.get("script"))
        if facts_done and valid_review and isinstance(data.get("claims"), list):
            cited_state = "confirmed"
            checked = {k: v for k, v in chosen.items() if k.startswith("online:") and k[7:].isdigit()
                       and k[7:8] != "0" and online_ids.count(k) == 1}
            _quotes(data, checked, current)
        elif selected_known and items:
            cited_state = "pending" if running or not data.get("claims") else "unknown"

    cited_known = cited_state in ("initial", "confirmed")
    if cited_known and not uncertain:
        for row in items:
            if row["cited"] is None:
                row["cited"] = False
    order = {row["id"]: i for i, row in enumerate(chosen.values())}
    items.sort(key=lambda row: (not row["cited"], not row["selected"], order.get(row["id"], len(order))))
    state = safe_text(search.get("state"))
    if state == "searching" and not running:
        state = "ready" if items else "failed"
    if state not in ("not_needed", "disabled", "searching", "failed", "empty", "filtered", "ready"):
        state = "ready" if items else "unknown"
    mode = safe_text(search.get("mode"))
    notices = []
    if old:
        notices.append("历史来源，未记录所属轮次")
    if cited_state == "initial":
        notices.append("初稿引用，可能与后来的成稿不同")
    if uncertain:
        notices.append("部分来源无法对应，数量未核实")
    return {
        "state": state, "mode": mode if mode in ("live", "cache", "reuse") else "unknown",
        "providers": providers, "partial": partial, "complete": complete and not uncertain,
        "reused_from": parent_key if mode == "reuse" else None, "items": items,
        "citation_state": cited_state, "notice": "。".join(notices) or None,
        "counts": {
            "candidate": len(items) if complete and not uncertain else None,
            "selected": sum(bool(i["selected"]) for i in items) if selected_known and not uncertain else None,
            "cited": sum(bool(i["cited"]) for i in items) if cited_known and not uncertain else None,
        },
    }
