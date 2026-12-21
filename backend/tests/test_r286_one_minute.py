"""R-286 时间按默认提词速度计算，补写只允许一次。"""

import json
from typing import Any

import pytest
import test_r263_generation_pipeline as fixtures
from sqlalchemy.orm import Session
from test_r263_generation_pipeline import _Responses, _run

from app.models.author_generation import GenerationRun
from app.models.draft import Draft
from app.services import draft_flow, generation_pipeline as pipeline
from app.services.generation_validators import compute_quality_passed
from app.services.llm import LLMError

db, draft, responses = fixtures.db, fixtures.draft, fixtures.responses
RULE = {"entry": "inspiration", "source_id": "1", "min_chars": 240, "chars_per_second": 4}


def test_prompter_count() -> None:
    from app.services.script_duration import duration

    for n in (0, 1, 200, 236, 237, 238, 239, 240, 241, 280, 380, 381):
        assert duration("字" * n) == dict(chars=n, seconds=n / 4, min_chars=240,
                                         missing_chars=max(0, 240 - n), met=n >= 240)
    assert duration('# **说** \n- [话](https://example.org)\n|甲|乙|\n|:--|--:|\n<em>！</em>😀')['chars'] == 7
    assert not duration(' \n---\n<https://example.org>\n```')['chars']


def _simulate(monkeypatch: pytest.MonkeyPatch, output: str | Exception) -> list[str]:
    stages: list[str] = []
    original = pipeline._call_model

    def call(db: Session, run: GenerationRun, **kw: Any) -> dict[str, Any]:
        stages.append(kw['stage'])
        if kw['stage'] == 'expand':
            assert json.loads(run.attempts_json)['expand_count'] == 1
            assert json.loads(run.draft_json)['duration_revision']['state'] == 'running'
            if isinstance(output, Exception):
                raise output
            monkeypatch.setattr(kw['client'], 'chat', lambda *a, **k: output)
        return original(db, run, **kw)

    monkeypatch.setattr(pipeline, '_call_model', call)
    return stages


@pytest.mark.parametrize("n", [239, 240, 381])
def test_review_only_final(db: Session, draft: Draft, responses: _Responses,
                           monkeypatch: pytest.MonkeyPatch, n: int) -> None:
    final = responses.body.ljust(280, "乙")
    responses.body = responses.body.ljust(n, "甲")
    stages = _simulate(monkeypatch, final)
    run = _run(db, draft, duration_rule=RULE)
    result = pipeline.run_generation_pipeline(db, run, draft)
    assert result["status"] == "succeeded"
    assert stages == ["pitch", "writing"] + (["expand"] if n < 240 else []) + ["review"]
    assert "280" in responses.prompts["writing"] and "240" in responses.prompts["writing"]
    assert draft.script == (final if n < 240 else responses.body) and draft.original_script == draft.script
    assert "duration_revision" not in responses.prompts["review"]
    if n < 240:
        assert "甲" not in responses.prompts["review"]
    assert compute_quality_passed(run)
    assert json.loads(draft.quality)["duration"]["chars"] == len(draft.script)
    if n < 240:
        run.attempts_json = json.dumps({**json.loads(run.attempts_json), "expand_count": 2})
        assert not compute_quality_passed(run)


@pytest.mark.parametrize("output,state", [("乙" * 235, "too_short"), ('{"questions":["当时怎么做的？"]}', "needs_input"),
                                          (LLMError("超时"), "failed"), ("", "failed")],
                         ids=["too_short", "needs_input", "timeout", "empty"])
def test_short_preserved(db: Session, draft: Draft, responses: _Responses, monkeypatch: pytest.MonkeyPatch,
                         output: str | Exception, state: str) -> None:
    stages = _simulate(monkeypatch, output)
    run = _run(db, draft, duration_rule=RULE)
    payload = {"run_id": run.id, "draft_id": draft.id}
    if state == "failed":
        with pytest.raises(LLMError, match="补写失败"):
            draft_flow.generation_task(db, payload)
    else:
        assert draft_flow.generation_task(db, payload)["status"] == "needs_input"
    assert stages == ["pitch", "writing", "expand"]
    assert draft.script == responses.body and not run.quality_passed
    assert not json.loads(run.reviews_json)
    detail = pipeline.generation_run_payload(run, draft)
    assert detail["duration"]["chars"] == len(responses.body) and detail["expand_state"] == state
    assert 'expanded_script' not in json.dumps(detail) and 'original_script' not in json.dumps(detail)


def test_short_review_and_duplicate_task(db: Session, draft: Draft, responses: _Responses,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(draft_flow, 'start_task', lambda *_: 1)
    short = responses.body
    responses.body = short.ljust(240, "甲")
    run = _run(db, draft, duration_rule=RULE)
    payload = {"run_id": run.id, "draft_id": draft.id}
    notes: list[str] = []
    draft_flow.generation_task(db, payload, lambda _pct, text: notes.append(text))
    assert len(notes) == 4 and any("写" in note for note in notes)
    draft_flow.generation_task(db, payload)
    assert responses.calls == ["pitch", "writing", "review"]
    draft.script = short
    db.commit()
    _, child = draft_flow.start_rework(db, draft.id, review_only=True)
    result = draft_flow.generation_task(db, {**payload, "run_id": child})
    assert result["status"] == "needs_input" and draft.script == short
    assert responses.calls == ["pitch", "writing", "review", "review"]


def test_existing_draft_untouched_and_retry_review(db: Session, draft: Draft, responses: _Responses,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(draft_flow, 'start_task', lambda *_: 1)
    draft.script = "我的手改"
    db.commit()
    final = responses.body.ljust(280, "甲")
    stages = _simulate(monkeypatch, final)
    run = _run(db, draft, duration_rule=RULE)
    responses.fail_review = True
    with pytest.raises(LLMError):
        draft_flow.generation_task(db, {"run_id": run.id, "draft_id": draft.id})
    assert draft.script == "我的手改"
    preview = pipeline.generation_run_payload(run, draft)["candidate"]
    assert preview["script"] == final and "duration_revision" not in preview
    responses.fail_review = False
    _, child = draft_flow.start_rework(db, draft.id, retry=True)
    draft_flow.generation_task(db, {"run_id": child, "draft_id": draft.id})
    assert stages == ["pitch", "writing", "expand", "review", "review"]
    assert draft.script == final
    assert "duration_revision" not in json.loads(db.get(GenerationRun, child).draft_json)


def test_generation_entries_and_owner(db: Session, draft: Draft, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.api import drafts, inspiration, platform
    from app.db import get_db
    from app.models.hot_topic import TopicIdea
    from app.models.inspiration import InspirationNote
    from app.models.platform import Creator, CreatorAccount, PlatformPost

    app = FastAPI()
    for router, prefix in [(inspiration.router, 'inspiration'), (platform.router, 'platform'), (drafts.router, 'drafts')]:
        app.include_router(router, prefix=f"/api/{prefix}")
    app.dependency_overrides[get_db] = lambda: db
    monkeypatch.setattr(inspiration, "refine_topic", lambda _, text: text)
    monkeypatch.setattr(draft_flow, "start_task", lambda *_: 1)
    account = CreatorAccount(creator_id=draft.creator_id, platform="douyin")
    other = Creator(name="其他博主", kind="owner")
    db.add_all([account, other])
    db.flush()
    post = PlatformPost(account_id=account.id, platform="douyin", platform_post_id="test")
    db.add(post)
    db.flush()
    item = TopicIdea(source="comment", platform="douyin", creator_id=draft.creator_id, post_id=post.id,
                     title="怎么说清项目？", snapshot_date="2026-12-22")
    note = InspirationNote(creator_id=draft.creator_id, text="面试被问项目怎么办")
    forbidden = InspirationNote(creator_id=other.id, text="其他人的灵感")
    db.add_all([item, note, forbidden])
    db.commit()
    with TestClient(app) as client:
        assert client.post(f"/api/inspiration/{forbidden.id}/develop").status_code == 404
        for entry, url, payload in [
            ("inspiration", f"/api/inspiration/{note.id}/develop", None),
            ("topic", "/api/drafts/generate-async", {"topic": item.title, "origin": {
                "kind": "topic", "source_id": f"comment:{item.id}", "angle": "用例子讲清楚"}}),
            ("topic_pool", f"/api/platform/topic-pool/{item.id}/generate", None),
            ("", "/api/drafts/generate-async", {"topic": item.title, "query_source": note.text}),
        ]:
            response = client.post(url, json=payload)
            assert response.status_code == 200, response.text
            run = db.get(GenerationRun, response.json()["run_id"])
            rule = json.loads(run.input_context).get("duration_rule", {})
            assert rule.get("entry", "") == entry
            if entry:
                assert rule["min_chars"] == 240 and rule["chars_per_second"] == 4
