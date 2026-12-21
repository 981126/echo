"""仅从所选创作记录的快照提取可公开依据，不读取现时素材。"""
from __future__ import annotations

from math import isfinite
from typing import Any

from .history_safety import array, as_dict, number, objects, safe_text, safe_url


def _fields(raw: object, *keys: str) -> dict[str, Any]:
    row = as_dict(raw)
    result: dict[str, Any] = {}
    for key in keys:
        value = row.get(key)
        if key in ("id", "video_id", "post_id", "idea_id"):
            if (identifier := number(value)) and identifier <= 2**63 - 1:
                result[key] = identifier
        elif key in ("start_char", "comparison_count", "start_ms", "end_ms"):
            if number(value) is not None:
                result[key] = value
        elif key in ("value", "percentile"):
            if type(value) is int or (type(value) is float and isfinite(value)):
                result[key] = value
        elif key == "url":
            if url := safe_url(value):
                result[key] = url
        elif text := safe_text(value).strip():
            result[key] = text
    return result


def _rows(raw: object, *keys: str) -> list[dict]:
    return [item for row in objects(raw) if (item := _fields(row, *keys))]


def _texts(raw: object) -> list[str]:
    return [s for value in array(raw) if (s := safe_text(value).strip())]


def legacy_basis(quality: dict) -> dict | None:
    outlines = [r for r in _rows(quality.get("outlines"), "claim", "support") if r.get("claim")]
    outline = safe_text(quality.get("outline")).strip()
    station = as_dict(quality.get("station"))
    author = _rows(station.get("author"), "kind", "title", "platform")
    benchmark = _rows(station.get("benchmark"), "title", "blogger")
    if not (outlines or outline or author or benchmark):
        return None
    return {"outlines": outlines, "outline": outline, "station": {"author": author, "benchmark": benchmark},
            "outline_drift": quality.get("outline_drift") is True}


def _origin(raw: dict) -> dict | None:
    origin = _fields(raw, "kind", "angle", "experiment")
    if origin.get("kind") not in ("topic", "review"):
        return None
    saved = as_dict(raw.get("evidence"))
    evidence = _fields(saved, "title", "reason", "observation", "quote", "target_metric")
    times = _fields(saved, "start_ms", "end_ms")
    if len(times) == 2 and times["end_ms"] >= times["start_ms"]:
        evidence.update(times)
    if limits := _texts(saved.get("limitations")):
        evidence["limitations"] = limits
    sources = _rows(saved.get("sources"), "kind", "id", "title", "platform", "date", "url", "heat",
                    "source_kind", "creator_name")
    sources = [s for s in sources if s.get("id") and s.get("kind") in ("hot", "comment")]
    if sources:
        evidence["sources"] = sources
        comment_ids = {s["id"] for s in sources if s["kind"] == "comment"}
        evidence["quotes"] = [q for q in _rows(saved.get("quotes"), "idea_id", "text", "side")
                              if q.get("idea_id") in comment_ids and q.get("text") and q.get("side") in ("mine", "peer")]
    refs = _rows(saved.get("author_refs"), "kind", "id", "text", "video_id")
    if refs:
        evidence["author_refs"] = [r for r in refs if r.get("id") and r.get("text")
                                   and r.get("kind") in ("asset", "tag", "video")]
    return {**origin, "evidence": evidence} if evidence or len(origin) > 1 else None


def basis_view(evidence: dict, inputs: dict, angle: dict, legacy: dict | None, notice: str | None) -> dict:
    selected = _fields(angle, "title", "promise")
    pitch = _fields(evidence.get("pitch"), "source", "text", "question", "answer", "audience",
                    "stance", "opening", "development", "payoff")
    if pitch.get("source") not in ("model", "selected", "origin", "fallback"):
        pitch.pop("source", None)
    if selected.get("title"):
        pitch.setdefault("text", selected["title"])
    voice = as_dict(evidence.get("voice"))
    mode = safe_text(voice.get("mode")).strip()
    dimensions = [d for d in _rows(voice.get("dimensions"), "label", "source_id", "quote", "purpose")
                  if d.get("label") and d.get("source_id") and d.get("quote")]
    pair = _fields(evidence.get("edit_pair"), "before", "after")
    assets = []
    for row in objects(evidence.get("author_assets")):
        asset = _fields(row, "id", "kind", "content")
        refs = _rows(row.get("evidence_refs"), "video_id", "quote")
        asset["evidence_refs"] = [ref for ref in refs if ref.get("quote")]
        if asset.get("content") or asset["evidence_refs"]:
            assets.append(asset)
    result: dict[str, Any] = {
        "pitch": pitch or None, "selected_angle": selected or None,
        "voice": {"mode": mode, "dimensions": dimensions} if mode or dimensions else None,
        "edit_pair": pair if len(pair) == 2 else None,
        "origin": _origin(as_dict(inputs.get("origin"))), "legacy": legacy,
        "references": _rows(evidence.get("references"), "video_id", "post_id", "title", "quote", "focus",
                            "value", "percentile", "comparison_count", "snapshot_date"),
        "samples": _rows(evidence.get("samples"), "video_id", "title", "quote", "scene", "reason", "start_char"),
        "author_assets": assets, "limitations": _texts(evidence.get("limitations")),
        "questions": _texts(evidence.get("questions")),
    }
    result["notice"] = notice if any(result.values()) else "本次未记录创作依据"
    return result
