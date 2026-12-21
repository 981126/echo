"""质量检查绑定所选记录的原始末审，公开列表下标不能充当写入下标。"""
from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any
from uuid import uuid4

import pytest
from conftest import fresh_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import drafts
from app.models import Creator, Draft, DraftDiscussion, DraftVersion, GenerationRun
from app.services.generation_validators import draft_hash, script_hash

app = FastAPI()
app.include_router(drafts.router, prefix="/api/drafts")
client = TestClient(app)
PATH = "/api/drafts/1"
LATEST = PATH + "/generation-runs/latest"
EDIT = PATH + "/review-edit"
EMPTY: dict = {"review_step_index": None, "opening_check": None, "edit_indices": []}
BODY = "开头有疑问。重复。重复。唯一原句。"
CHANGE = {"quote": "唯一原句", "replacement": "解开疑问", "reason": "呼应开头"}


@pytest.fixture()
def db() -> Iterator[Session]:
    with Session(fresh_engine(), expire_on_commit=False) as session:
        session.add_all([Creator(name="甲", kind="owner", is_current=True), Creator(name="乙", kind="owner")])
        session.flush()
        session.add(Draft(creator_id=1, title="题", cover_text="封面", script=BODY))
        session.commit()
        yield session


def generation(db: Session, reviews: list[Any], **kwargs: Any) -> GenerationRun:
    draft = db.get_one(Draft, 1)
    data = {"script": draft.script, "title": draft.title, "cover_text": draft.cover_text}
    row = GenerationRun(draft_id=1, creator_id=1, topic="题", draft_json=json.dumps(data),
                        input_context=json.dumps({"base_version": draft.version}),
                        reviews_json=json.dumps(reviews), final_script_hash=script_hash(BODY),
                        **{"status": "succeeded", "stage": "done", "quality_passed": True, **kwargs})
    db.add(row)
    db.flush()
    draft.quality = json.dumps({"run_id": row.id, "content_hash": draft_hash(draft), "quality_passed": True})
    db.commit()
    return row


def detail(key: str = "generation:1", view: str = "thinking") -> dict:
    result = client.get(f"{PATH}/history/{key}", params={"view": view})
    assert result.status_code == 200, result.text
    return result.json()["data"]


def test_same_text_reviews_use_selected_run_and_original_last_step_only(db: Session) -> None:
    first = {"executed": True, "author_score": 1, "edits": [CHANGE]}
    last = {"executed": True, "logic_passed": False, "author_score": 5, "attraction_score": True,
            "watch": {"first5": {"score": 4, "reason": "清晰"}, "hold": {"score": 6}, "follow": {"score": False}},
            "promise_quote": "开头有疑问", "internal": "PRIVATE", "edits": [None, CHANGE, CHANGE]}
    opening = {"preview": {"text": "本轮估读", "characters": 4, "sample_count": 0, "raw": "PRIVATE"},
               "warnings": [{"detail": "开场略长", "prompt": "PRIVATE"}, 1, {}, {"detail": 2}]}
    generation(db, [first, None, last], attempts_json=json.dumps({"stages": {"opening_check": opening}}),
               evidence_json=json.dumps({"questions": ["末审之后的步骤"]}))
    generation(db, [{"executed": False}], status="needs_review", quality_passed=False)
    payload = detail()
    assert "PRIVATE" not in str(payload)
    assert payload["quality"] == {
        "review_step_index": 2, "edit_indices": [1, None],
        "opening_check": {"preview": {"text": "本轮估读", "characters": 4, "sample_count": 0},
                          "warnings": [{"detail": "开场略长"}]},
    }
    steps = payload["discussion"]["steps"]
    assert steps[1]["review"]["author_score"] == 1 and steps[3]["kind"] == "question"
    report = steps[2]["review"]
    assert report["author_score"] == 5 and "attraction_score" not in report
    assert list(report["watch"]) == ["first5"] and report["logic_passed"] is False
    assert payload["discussion"] == detail(view="discussion")
    assert payload["sources"] == detail(view="sources")
    assert "quality" not in detail(view="revision")
    other = detail("generation:2")
    assert other["quality"] == {**EMPTY, "review_step_index": 1}
    assert other["discussion"]["steps"][1]["review"]["executed"] is False
    assert "本轮估读" not in str(other)
    assert detail() == payload


def test_malformed_tail_never_promotes_earlier_report_or_legacy_message(db: Session) -> None:
    valid = {"executed": True, "author_score": 4, "edits": [CHANGE]}
    row = generation(db, [valid])
    invalid: list[Any] = [None, "broken", [], {}, {"raw": "PRIVATE"}, {"edits": [{"internal": "PRIVATE"}]},
                          {"promise_quote": " ", "hard_issues": [{"problem": 2}]}]
    for tail in invalid:
        row.reviews_json = json.dumps([valid, tail])
        db.commit()
        view = detail()
        assert view["quality"] == EMPTY and "PRIVATE" not in str(view)
        assert view["discussion"]["steps"][1]["review"]["author_score"] == 4
    row.reviews_json, row.stage, row.status = "{bad", "review", "running"
    db.add(DraftDiscussion(actor="system", kind="run", content="{}", draft_id=1))
    db.add(DraftDiscussion(actor="model1", kind="review", content="旧发言", draft_id=1))
    db.commit()
    running = detail()
    assert running["quality"] == EMPTY and running["discussion"]["steps"][-1]["status"] == "running"
    old = detail("discussion:1")
    assert old["quality"] == EMPTY and old["discussion"]["steps"][0]["text"] == "旧发言"


def test_opening_fields_are_safe_and_shared_with_latest(db: Session) -> None:
    opening = {"preview": {"text": "API_KEY=PRIVATE", "characters": True, "sample_count": -2},
               "warnings": [{"detail": "Traceback: PRIVATE"}, {"detail": "token=PRIVATE"}], "error": "PRIVATE"}
    row = generation(db, [], attempts_json=json.dumps({"stages": {"opening_check": opening}}))
    check = detail()["quality"]["opening_check"]
    assert check == client.get(LATEST).json()["attempts"]["stages"]["opening_check"]
    assert "PRIVATE" not in str(check)
    assert check["preview"]["sample_count"] is None and check["preview"]["characters"] is None
    row.attempts_json = '{"stages":{"opening_check":{"preview":[],"warnings":[1,{}]}}}'
    db.commit()
    assert detail()["quality"] == EMPTY


def test_eligibility_preserves_positions_and_rejects_hidden_edits(db: Session) -> None:
    draft = db.get_one(Draft, 1)
    review = {"executed": True, "script_hash": script_hash(BODY), "content_hash": draft_hash(draft)}
    row = generation(db, [], attempts_json='{"composition_version":"R-284"}')
    for invalid in ({"quote": "重复"}, {"replacement": "变成999元"}, {"replacement": CHANGE["quote"]},
                    {"reason": " "}, {"replacement": "secret=PRIVATE"}, {"reason": "Bearer PRIVATE"}):
        row.reviews_json = json.dumps([{**review, "edits": [CHANGE, {**CHANGE, **invalid}, CHANGE]}])
        db.commit()
        payload = detail()
        assert payload["quality"]["edit_indices"] == [0, None, None] and "PRIVATE" not in str(payload)
        request = {"run_id": row.id, "base_hash": draft_hash(draft), "base_version": draft.version, "edit_index": 1}
        assert client.post(EDIT, json=request).status_code == 409
    assert db.query(DraftVersion).count() == 0


def test_second_raw_index_apply_replay_then_undo_does_not_restore_latest_pass(db: Session) -> None:
    draft = db.get_one(Draft, 1)
    review = {"executed": True, "script_hash": script_hash(BODY), "content_hash": draft_hash(draft),
              "edits": ["bad", CHANGE]}
    row = generation(db, [review], attempts_json='{"composition_version":"R-284"}')
    quality = detail()["quality"]
    assert quality["edit_indices"] == [1]
    headers = {"Idempotency-Key": str(uuid4()), "X-Expected-Draft-Revision": draft.edit_revision}
    request = {"run_id": row.id, "base_hash": draft_hash(draft), "base_version": draft.version,
               "edit_index": quality["edit_indices"][0]}
    assert client.post(EDIT, json={**request, "edit_index": 0}).status_code == 409
    applied = client.post(EDIT, headers=headers, json=request)
    assert applied.status_code == 200, applied.text
    replayed = client.post(EDIT, headers=headers, json=request)
    assert replayed.headers["Idempotency-Replayed"] == "true"
    assert replayed.json()["script"] == applied.json()["script"] == BODY.replace("唯一原句", "解开疑问")
    assert db.query(DraftVersion).count() == 2
    latest = client.get(LATEST).json()
    assert latest["undo_version_id"] == applied.json()["version_id"] and not latest["current"]
    undo = {k: latest[k] for k in ("run_id", "base_version", "base_hash", "undo_version_id")}
    stale = {**headers, "Idempotency-Key": str(uuid4())}
    assert client.post(EDIT, headers=stale, json=undo).status_code == 409
    valid = {"Idempotency-Key": str(uuid4()), "X-Expected-Draft-Revision": applied.json()["edit_revision"]}
    assert client.post(EDIT, headers=valid, json=undo).json()["script"] == BODY
    assert not client.get(LATEST).json()["quality_passed"]
    assert detail()["quality"] == quality and db.query(DraftVersion).count() == 3


def test_review_at_first_step_and_opening_without_saved_warnings(db: Session) -> None:
    row = generation(db, [{"executed": False}], attempts_json=json.dumps({
        "stages": {"opening_check": {"preview": {"text": "开头", "characters": 2, "sample_count": 6}}}
    }))
    row.draft_json = "{}"
    db.commit()
    assert detail()["quality"] == {
        "review_step_index": 0, "edit_indices": [],
        "opening_check": {"preview": {"text": "开头", "characters": 2, "sample_count": 6}, "warnings": []},
    }
