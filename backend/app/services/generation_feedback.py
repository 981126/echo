"""作者改稿、状态与发布反馈学习（R-263）。"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from ..models.author_generation import AuthorAsset
from ..models.draft import Draft
from ..models.draft_version import DraftVersion
from . import llm_router
from .author_assets import ASSET_KINDS, content_hash, upsert_asset
from .generation_validators import json_dict, json_list, script_hash
from .prompt_service import get_prompt

AUTHOR_EDIT_LEARN_SYSTEM = """你在学习作者真实的改稿与反馈，不是在创作，也不能修改人设档案。
只从作者最终稿与亲笔评价中提取可复用的事实、观点、经历、结构或表达；负面反馈只说明应避免什么，不能反推作者稳定事实。
每条资产必须附最终稿中逐字连续的 quote；没有可靠内容就返回空数组。
只输出 JSON：{"assets":[{"asset_kind":"fact|viewpoint|experience|structure|expression","content":"一条资产",
"context":{"conditions":"适用条件","signal":"完成|不采用|评价|回退"},"quote":"最终稿原文片段"}]}。
不得补充原文没有的数字、身份、结果或因果。"""


def _manual_version(db: Session, draft: Draft) -> int | None:
    versions = db.query(DraftVersion).populate_existing().filter_by(draft_id=draft.id)
    latest = versions.filter(~((DraftVersion.source == "manual") & (DraftVersion.note == "发布时快照")
                               & (DraftVersion.script == draft.script))).order_by(DraftVersion.id.desc()).first()
    if not latest or latest.source != "manual" or latest.note or latest.script.strip() != draft.script.strip():
        return None
    # 一键采用再原样点定稿，不能把模型替换句当成作者改法。
    if versions.filter(DraftVersion.script == latest.script, DraftVersion.source.like("ai%")).first():
        return None
    return latest.id


def _promote(db: Session, draft: Draft, version_id: int, key: str, learned: list[str]) -> int:
    candidates = db.query(AuthorAsset).filter_by(
        creator_id=draft.creator_id, source_kind="feedback", source_id=f"draft:{draft.id}", status="candidate",
    ).populate_existing().with_for_update().all()
    promoted = 0
    for asset in candidates:
        context = json_dict(asset.context_json)
        # 旧候选只有一个学习摘要、一处有效版本证据时才能补全对应关系。
        if context.get("learning_key", key if learned == [key] else None) != key:
            continue
        refs = json_list(asset.evidence_refs)
        if len(refs) != 1 or not isinstance(refs[0], dict):
            continue
        ref = refs[0]
        quote = ref.get("quote")
        if (ref.get("draft_id") != draft.id or ref.get("version_id") != version_id
                or not isinstance(quote, str) or not quote.strip() or draft.script.count(quote) != 1
                or asset.content_hash != content_hash(asset.creator_id, asset.asset_kind, asset.content)):
            continue
        asset.context_json = json.dumps({**context, "learning_key": key}, ensure_ascii=False)
        asset.source_kind, asset.status, asset.quality_score = "draft_edit", "active", 0.9
        promoted += 1
    return promoted


def learn_from_draft(db: Session, draft: Draft, *, comment: str = "") -> dict[str, int]:
    final = (draft.script or "").strip()
    original = (draft.original_script or "").strip()
    owner = draft.creator_id
    skipped = {"created": 0, "rejected": 0, "skipped": 1, "promoted": 0}
    if not final or not original or original == final or owner is None or draft.status in {"archived", "deleted"}:
        return skipped
    version_id = _manual_version(db, draft)
    if not version_id:
        return skipped
    learning_key = script_hash(json.dumps([original, final, comment.strip()], ensure_ascii=False))
    quality = json_dict(draft.quality)
    if learning_key in quality.get("learned_edits", []):
        if draft.status != "done":
            return skipped
        db.refresh(draft, with_for_update=True)
        learned = json_dict(draft.quality).get("learned_edits", [])
        if (draft.status != "done" or draft.creator_id != owner or draft.script.strip() != final
                or draft.original_script.strip() != original or _manual_version(db, draft) != version_id
                or learning_key not in learned):
            return skipped
        promoted = _promote(db, draft, version_id, learning_key, learned)
        db.commit()
        return {**skipped, "promoted": promoted, "skipped": int(not promoted)}
    client = llm_router.primary_llm(db, "feedback_analysis")
    data = client.chat_json(
        [
            {"role": "system", "content": get_prompt("author_edit_learn", db)},
            {
                "role": "user",
                "content": (
                    f"状态：{draft.status}\nAI/上一版：\n{original}\n\n作者最终稿：\n{final}\n\n"
                    f"作者亲笔评价：{comment or '无'}"
                ),
            },
        ],
        temperature=0.2,
        max_tokens=4000,
        require=(),
    )
    if not isinstance(data.get("assets"), list):
        raise ValueError("学习结果缺少资产列表")
    db.refresh(draft, with_for_update=True)
    quality = json_dict(draft.quality)
    if (draft.creator_id != owner or draft.script.strip() != final or draft.original_script.strip() != original
            or draft.status in {"archived", "deleted"} or _manual_version(db, draft) != version_id
            or learning_key in quality.get("learned_edits", [])):
        return skipped
    stats = {**skipped, "skipped": 0}
    seen: set[str] = set()
    for item in data.get("assets") or []:
        if not isinstance(item, dict):
            stats["rejected"] += 1
            continue
        kind = str(item.get("asset_kind") or "")
        content = str(item.get("content") or "").strip()
        quote = str(item.get("quote") or "").strip()
        digest = content_hash(owner, kind, content)
        if kind not in ASSET_KINDS or not content or not quote or quote not in final or digest in seen:
            stats["rejected"] += 1
            continue
        seen.add(digest)
        raw_context = item.get("context")
        context: dict[str, Any] = raw_context if isinstance(raw_context, dict) else {}
        saved = upsert_asset(
            db,
            creator_id=owner,
            asset_kind=kind,
            source_kind="draft_edit" if draft.status == "done" else "feedback",
            source_id=f"draft:{draft.id}",
            content=content,
            context={**context, "learning_key": learning_key},
            evidence_refs=[{"draft_id": draft.id, "version_id": version_id, "quote": quote}],
            status="active" if draft.status == "done" else "candidate",
            quality_score=0.9 if draft.status == "done" else 0.4,
        )
        stats["rejected" if saved.status == "archived" else "created"] += 1
    quality.setdefault("learned_edits", []).append(learning_key)
    draft.quality = json.dumps(quality, ensure_ascii=False)
    db.commit()
    return stats


def generation_feedback_task(db: Session, payload: dict[str, Any]) -> dict[str, int]:
    draft = db.get(Draft, int(payload.get("draft_id") or 0))
    if draft is None:
        raise ValueError("草稿不存在")
    return learn_from_draft(db, draft, comment=str(payload.get("comment") or ""))


__all__ = ["AUTHOR_EDIT_LEARN_SYSTEM", "generation_feedback_task", "learn_from_draft"]
