"""单处应用和撤销均绑定同一位作者、同一篇草稿、同一份审稿与当前版本。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api import drafts
from app.db import Base, get_db
from app.models import AuthorAsset, BackgroundTask, Creator, Draft, DraftVersion, GenerationRun, Kv
from app.services.generation_validators import draft_hash, script_hash

Case = tuple[Session, TestClient, Draft, GenerationRun, dict[str, Any]]
URL = "/api/drafts/1/review-edit"
BODY = "第一步怎么做？先看签名。然后再找他。"
CHANGED = "第一步怎么做？这字谁签的？然后再找他。"


@pytest.fixture()
def case() -> Iterator[Case]:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    tables = (Creator, Draft, DraftVersion, AuthorAsset, GenerationRun, BackgroundTask, Kv)
    Base.metadata.create_all(engine, tables=[Base.metadata.tables[m.__tablename__] for m in tables])
    with Session(engine, autoflush=False) as db:
        db.add(Creator(id=1, name="作者", kind="owner", is_current=True))
        draft = Draft(id=1, creator_id=1, script=BODY, original_script=BODY, source="ai", version=3, title="找谁")
        db.add(draft)
        db.flush()
        review = {"executed": True, "content_hash": draft_hash(draft), "script_hash": script_hash(BODY),
                  "edits": [{"quote": "先看签名。", "replacement": "这字谁签的？", "reason": "接上追问"}]}
        run = GenerationRun(
            id=1, draft_id=1, creator_id=1, topic="找谁", status="succeeded", stage="done", quality_passed=True,
            input_context=json.dumps({"base_version": 3}), draft_json=json.dumps({"script": BODY}),
            attempts_json=json.dumps({"composition_version": "R-284", "write_count": 1,
                                      "stages": {"writing": {"status": "completed"}, "review": {"status": "completed"}}}),
            model_trace_json=json.dumps({"writing": {"prompt_key": "creator_voice"}}),
            reviews_json=json.dumps([review]), final_script_hash=script_hash(BODY),
        )
        db.add(run)
        draft.quality = json.dumps({"run_id": 1, "content_hash": draft_hash(draft), "passed": True,
                                    "quality_passed": True, "learned_edits": ["保留"]})
        db.commit()
        app = FastAPI()
        app.include_router(drafts.router, prefix="/api/drafts")
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as client:
            yield db, client, draft, run, {"run_id": 1, "base_hash": draft_hash(draft), "base_version": 3}


def test_apply_then_undo_never_revives_old_assessment(case: Case) -> None:
    db, client, draft, run, request = case
    response = client.post(URL, json={**request, "edit_index": 0})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["script"] == CHANGED and result["version"] == 4 and not result["quality_passed"]
    assert draft.script == CHANGED and draft.original_script == BODY and draft_hash(draft) == result["hash"]
    from app.services.review_edit import edit_state

    state = edit_state(db, run, draft)
    assert state["edited"] and not state["can_apply_edit"] and state["undo_version_id"] == result["version_id"]
    assert client.post(URL, json={**request, "edit_index": 0}).status_code == 409
    undo = {"run_id": 1, "base_hash": result["hash"], "base_version": 4, "undo_version_id": result["version_id"]}
    assert client.post(URL, json={**undo, "undo_version_id": result["version_id"] - 1}).status_code == 409
    assert client.post(URL, json=undo).status_code == 200
    assert draft.script == BODY and draft.version == 5 and draft_hash(draft) == request["base_hash"]
    state = edit_state(db, run, draft)
    assert state["edited"] and not state["can_apply_edit"] and state["undo_version_id"] is None
    assert client.post(URL, json={**undo, "base_version": 5, "base_hash": draft_hash(draft)}).status_code == 409
    assert client.post(URL, json={**request, "base_version": 5, "edit_index": 0}).status_code == 409
    quality = json.loads(draft.quality)
    assert not quality["passed"] and not quality["quality_passed"] and quality["learned_edits"] == ["保留"]
    assert run.quality_passed and json.loads(run.draft_json)["script"] == BODY
    versions = db.query(DraftVersion).order_by(DraftVersion.id).all()
    assert [v.script for v in versions] == [BODY, CHANGED, BODY]
    assert all(v.source != "manual" and v.note for v in versions)


@pytest.mark.parametrize("action", [
    {}, {"edit_index": 0, "undo_version_id": 1}, {"edit_index": True}, {"edit_index": -1},
    {"edit_index": 0, "replacement": "客户端伪造"}, {"undo_version_id": 0},
])
def test_no_client_supplied_replacements_or_combined_actions(case: Case, action: dict[str, Any]) -> None:
    db, client, draft, _, request = case
    assert client.post(URL, json={**request, **action}).status_code == 422
    assert draft.script == BODY and not db.query(DraftVersion).count()


@pytest.mark.parametrize("problem", [
    "legacy", "hash", "version", "not_current", "newer", "pending", "review_failed", "wrong_source",
    "duplicate", "owner", "missing", "index", "title", "changed", "draft_deleted",
])
def test_stale_or_untrusted_edit_never_touches_draft(case: Case, problem: str) -> None:
    db, client, draft, run, request = case
    code = 409
    if problem == "legacy":
        run.attempts_json = json.dumps({"composition_version": "R-283"})
    elif problem == "hash":
        request["base_hash"] = "0" * 64
    elif problem == "version":
        request["base_version"] -= 1
    elif problem == "not_current":
        run.status = "running"
    elif problem == "newer":
        db.add(GenerationRun(draft_id=1, creator_id=1, topic="新的", status="queued"))
    elif problem == "pending":
        db.add(BackgroundTask(kind="generate_draft", status="pending", payload='{"draft_id":1}'))
    elif problem == "review_failed":
        run.status = "failed"
    elif problem == "wrong_source":
        run.draft_id = 2
        code = 404
    elif problem == "duplicate":
        reviews = json.loads(run.reviews_json)
        reviews[0]["edits"][0]["quote"] = "。"
        run.reviews_json = json.dumps(reviews)
    elif problem == "owner":
        draft.creator_id = 2
        code = 403
    elif problem == "missing":
        request["run_id"] = 99
        code = 404
    elif problem == "title":
        draft.title = "作者修改过标题"
        request["base_hash"] = draft_hash(draft)
    elif problem == "changed":
        draft.version = 4
        request["base_version"] = 4
    elif problem == "draft_deleted":
        draft.status = "deleted"
    db.commit()
    response = client.post(URL, json={**request, "edit_index": int(problem == "index")})
    assert response.status_code == code, response.text
    assert draft.script == BODY and not db.query(DraftVersion).count()


def test_same_text_with_later_snapshot_cannot_undo_old_edit(case: Case) -> None:
    db, client, draft, _, request = case
    changed = client.post(URL, json={**request, "edit_index": 0}).json()
    db.add(DraftVersion(draft_id=1, source="manual", script=CHANGED))
    db.commit()
    response = client.post(URL, json={"run_id": 1, "base_hash": draft_hash(draft), "base_version": draft.version,
                                     "undo_version_id": changed["version_id"]})
    assert response.status_code == 409 and draft.script == CHANGED


def test_manual_save_and_restore_invalidates_undo_even_if_text_matches(case: Case) -> None:
    _, client, draft, _, request = case
    changed = client.post(URL, json={**request, "edit_index": 0}).json()
    for body, version in ((CHANGED, 4), ("作者手改。", 5), (CHANGED, 6)):
        response = client.patch("/api/drafts/1", json={"script": body})
        assert response.status_code == 200 and response.json()["version"] == version
    response = client.post(URL, json={"run_id": 1, "base_hash": draft_hash(draft), "base_version": 6,
                                     "undo_version_id": changed["version_id"]})
    assert response.status_code == 409 and draft.script == CHANGED


def test_refresh_uses_current_edit_permissions_instead_of_old_scores(case: Case) -> None:
    _, client, _, run, request = case
    latest = "/api/drafts/1/generation-runs/latest"
    before = client.get(latest).json()
    assert before["current"] and before["can_apply_edit"] and before["base_hash"] == request["base_hash"]
    result = client.post(URL, json={**request, "edit_index": 0}).json()
    after = client.get(latest).json()
    assert after["can_review"] and not after["current"] and not after["can_apply_edit"]
    assert after["candidate"] is None and after["undo_version_id"] == result["version_id"]
    assert not after["quality_passed"] and after["base_version"] == result["version"]
    assert client.post(URL, json={"run_id": run.id, "base_hash": result["hash"], "base_version": result["version"],
                                  "undo_version_id": result["version_id"]}).status_code == 200
    restored = client.get(latest).json()
    assert restored["base_hash"] == request["base_hash"] and not restored["quality_passed"]
    assert not restored["current"] and not restored["can_apply_edit"] and restored["undo_version_id"] is None
