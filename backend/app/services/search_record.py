"""R-287 在原检索和选文时保存轻量结果，不根据日志反推所属稿件。"""

from __future__ import annotations

from copy import deepcopy
from urllib.parse import urlsplit

from .generation_validators import json_dict
from .history_safety import objects, safe_query, safe_text, safe_url


class SearchItems(list[dict]):
    """兼容原有列表调用，区分渠道未启用、失败和成功的空列表。"""

    def __init__(self, items: list[dict] | None = None, *, state: str = "", cached: bool = False,
                 raw_count: int | None = None) -> None:
        super().__init__(items or [])
        self.raw_count = len(self) if raw_count is None else raw_count
        self.state = state or ("ok" if self.raw_count else "empty")
        self.cached = cached


def search_record(state: str, providers: list[dict] | None = None, candidates: list[dict] | None = None) -> dict:
    active = [p for p in providers or [] if p["state"] != "disabled"]
    mode = "unknown" if not active else "cache" if all(p["cached"] for p in active) else "live"
    return {
        "state": state, "mode": mode, "parent_run_id": None, "providers": providers or [],
        "candidates": candidates or [], "selected": None, "initial_cited_ids": None,
        "complete": state in {"empty", "filtered", "ready"},
    }


def provider_record(provider: str, state: str, query: str, *, cached: bool = False,
                    raw_count: int | None = None, kept_count: int | None = None) -> dict:
    return {"provider": provider, "state": state, "cached": cached,
            "query": safe_query(query) if state != "disabled" else None,
            "raw_count": raw_count, "kept_count": kept_count}


def candidates_record(items: list[dict], providers: list[dict]) -> dict:
    candidates = []
    for i, item in enumerate(items, 1):
        item["_candidate_id"] = i
        url = safe_url(item.get("url"))
        summary = item.get("_public_summary", item.get("summary") or item.get("snippet"))
        candidates.append({
            "id": i, "title": safe_text(item.get("title")), "url": url,
            "site": safe_text(item.get("site")) or (urlsplit(url).hostname if url else None),
            "date": safe_text(item.get("date")), "providers": list(item["providers"]),
            "summary": safe_text(summary)[:200],
        })
    if candidates:
        state = "ready"
    elif any(p["state"] in {"ok", "empty"} for p in providers):
        state = "filtered" if any(p["raw_count"] for p in providers) else "empty"
    else:
        state = "failed"
    return search_record(state, providers, candidates)


def reused_search(old: dict, parent_id: int) -> dict:
    previous = old.get("search")
    if isinstance(previous, dict):
        record = {k: deepcopy(previous[k]) for k in ("state", "providers", "candidates", "selected", "complete")
                  if k in previous}
    else:
        # 旧运行的 online_sources 只有入选项，缺完整的候选清单和可靠的公开摘要。
        selected = objects(old.get("online_sources"))
        rows = [{**s, "_public_summary": "", "providers": s.get("providers") or [s.get("provider")]} for s in selected]
        record = candidates_record(rows, []) if rows else search_record("unknown")
        record["complete"] = False
        record["selected"] = [{"id": i, "evidence_id": s.get("id"), "reason": safe_text(s.get("reason"))}
                              for i, s in enumerate(selected, 1)]
    return {**record, "mode": "reuse", "parent_run_id": parent_id, "initial_cited_ids": None}


def preserve_unassigned(raw: str) -> dict:
    """旧 quality 没有轮次时仅保护可查证的原字段。已有的快照不重复归属。"""
    quality = json_dict(raw)
    if isinstance(quality.get("unassigned_search"), dict):
        return {"unassigned_search": quality["unassigned_search"]}
    if quality.get("discussion_header_id"):
        return {}
    snapshot: dict = {}
    for field in ("online_sources", "references", "sources", "search_queries"):
        rows = quality.get(field)
        if not isinstance(rows, list):
            continue
        saved = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if field == "search_queries":
                saved.append({**{k: row[k] for k in ("provider", "raw_count", "kept_count") if k in row},
                              "query": safe_query(row.get("query"))})
            else:
                info: dict = {k: safe_text(row[k]) for k in ("title", "site", "date", "reason", "provider") if k in row}
                if "providers" in row and isinstance(row["providers"], list):
                    info["providers"] = [safe_text(p) for p in row["providers"]]
                if "url" in row:
                    info["url"] = safe_url(row["url"])
                saved.append(info)
        snapshot[field] = saved
    if not any(snapshot.values()):
        return {}
    if isinstance(quality.get("outline_drift"), bool):
        snapshot["outline_drift"] = quality["outline_drift"]
    return {"unassigned_search": snapshot}
