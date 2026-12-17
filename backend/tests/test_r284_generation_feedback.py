"""同版定稿晋升只使用能回查到本人手改的候选。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.models import AuthorAsset, Creator, Draft, DraftVersion
from app.services import generation_feedback as feedback
from app.services.draft_versions import snapshot_version


@pytest.fixture()
def edit(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Session, Draft, list[str]]]:
    engine = create_engine("sqlite://")
    tables = [Base.metadata.tables[m.__tablename__] for m in (Creator, Draft, DraftVersion, AuthorAsset)]
    Base.metadata.create_all(engine, tables=tables)
    calls: list[str] = []

    class Model:
        def chat_json(self, messages: list[dict[str, str]], **kwargs: Any) -> dict[str, Any]:
            calls.append(messages[-1]["content"])
            return {"assets": [{"asset_kind": "expression", "content": "从反问开始",
                               "context": {"learning_key": "不可采信"}, "quote": "谁签的字？"}]}

    monkeypatch.setattr(feedback.llm_router, "primary_llm", lambda *_: Model())
    monkeypatch.setattr(feedback, "get_prompt", lambda *_: "提取原句")
    with Session(engine) as db:
        db.add(Creator(id=1, name="作者", kind="owner", is_current=True))
        draft = Draft(creator_id=1, original_script="先核对流程。", script="先看看，谁签的字？", source="ai")
        db.add(draft)
        db.commit()
        snapshot_version(db, draft, source="manual")
        yield db, draft, calls


def test_same_version_promotes_once_without_relearning(edit: tuple[Session, Draft, list[str]]) -> None:
    db, draft, calls = edit
    assert feedback.learn_from_draft(db, draft)["created"] == 1
    asset = db.query(AuthorAsset).one()
    key, = json.loads(draft.quality)["learned_edits"]
    assert json.loads(asset.context_json)["learning_key"] == key
    assert asset.status == "candidate"
    draft.status = "done"
    db.commit()
    assert feedback.learn_from_draft(db, draft)["promoted"] == 1
    assert asset.status == "active" and asset.source_kind == "draft_edit"
    assert feedback.learn_from_draft(db, draft)["skipped"] == 1
    assert len(calls) == 1


def test_unambiguous_legacy_candidate_can_recover_its_key(edit: tuple[Session, Draft, list[str]]) -> None:
    db, draft, calls = edit
    feedback.learn_from_draft(db, draft)
    asset = db.query(AuthorAsset).one()
    asset.context_json = "{}"
    draft.status = "done"
    db.commit()
    assert feedback.learn_from_draft(db, draft)["promoted"] == 1
    assert json.loads(asset.context_json)["learning_key"] == json.loads(draft.quality)["learned_edits"][0]
    assert len(calls) == 1


def test_same_batch_duplicate_and_archived_content_are_rejected(
    edit: tuple[Session, Draft, list[str]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, draft, _ = edit

    class Duplicate:
        def chat_json(self, *args: Any, **kwargs: Any) -> dict:
            return {"assets": [{"asset_kind": "expression", "content": text, "quote": "谁签的字？"}
                               for text in ("反问", "反 问")]}

    monkeypatch.setattr(feedback.llm_router, "primary_llm", lambda *_: Duplicate())
    stats = feedback.learn_from_draft(db, draft)
    assert stats["created"] == stats["rejected"] == 1
    asset = db.query(AuthorAsset).one()
    asset.status = "archived"
    db.commit()
    stats = feedback.learn_from_draft(db, draft, comment="换一种问法")
    assert stats["created"] == 0 and stats["rejected"] == 2 and asset.status == "archived"


@pytest.mark.parametrize("changed", ["key", "owner", "reference", "version", "archived", "old_ambiguous", "content"])
def test_candidate_must_match_exact_edit(
    edit: tuple[Session, Draft, list[str]], changed: str,
) -> None:
    db, draft, calls = edit
    feedback.learn_from_draft(db, draft)
    asset = db.query(AuthorAsset).one()
    if changed == "key":
        asset.context_json = '{"learning_key":"different"}'
    elif changed == "owner":
        db.add(Creator(id=2, name="他人", kind="owner"))
        draft.creator_id = 2
    elif changed == "reference":
        asset.evidence_refs = json.dumps([{**json.loads(asset.evidence_refs)[0], "quote": "不存在的句子"}])
    elif changed == "version":
        snapshot_version(db, draft, source="manual")
    elif changed == "archived":
        asset.status = "archived"
    elif changed == "old_ambiguous":
        asset.context_json = "{}"
        draft.quality = json.dumps({"learned_edits": [*json.loads(draft.quality)["learned_edits"], "another"]})
    else:
        asset.content = "后来改过的提炼"
    draft.status = "done"
    db.commit()
    assert feedback.learn_from_draft(db, draft)["skipped"] == 1
    assert len(calls) == 1 and asset.status != "active"


@pytest.mark.parametrize("invalid", ["no_version", "model", "note", "outdated", "copied"])
def test_comment_cannot_turn_ai_or_stale_version_into_a_hand_edit(
    edit: tuple[Session, Draft, list[str]], invalid: str,
) -> None:
    db, draft, calls = edit
    version = db.query(DraftVersion).one()
    if invalid == "no_version":
        db.delete(version)
    elif invalid == "model":
        version.source = "ai_rewrite"
    elif invalid == "note":
        version.note = "应用审稿建议"
    elif invalid == "outdated":
        draft.script += "这里改过了。"
    else:
        version.source = "ai_rewrite"
        snapshot_version(db, draft, source="manual")
    draft.status = "done"
    db.commit()
    assert feedback.learn_from_draft(db, draft, comment="这样的表达好")["skipped"] == 1
    assert not calls and db.query(AuthorAsset).count() == 0


def test_changed_while_learning_does_not_save_stale_evidence(
    edit: tuple[Session, Draft, list[str]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    db, draft, _ = edit

    class Delayed:
        def chat_json(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            draft.script = "新稿里没有那句话。"
            db.commit()
            return {"assets": [{"asset_kind": "expression", "content": "从反问开始", "quote": "谁签的字？"}]}

    monkeypatch.setattr(feedback.llm_router, "primary_llm", lambda *_: Delayed())
    assert feedback.learn_from_draft(db, draft)["skipped"] == 1
    assert db.query(AuthorAsset).count() == 0
    assert not json.loads(draft.quality).get("learned_edits")


def test_binding_snapshot_does_not_hide_the_manual_version(edit: tuple[Session, Draft, list[str]]) -> None:
    db, draft, calls = edit
    feedback.learn_from_draft(db, draft)
    snapshot_version(db, draft, source="manual", note="发布时快照")
    draft.status = "done"
    db.commit()
    assert feedback.learn_from_draft(db, draft)["promoted"] == 1
    assert len(calls) == 1
