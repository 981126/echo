"""R-287 对现有创作链路做写入侧验证。所有检索、选文、写稿均为本地替身。"""
from __future__ import annotations

import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from conftest import fresh_engine
from sqlalchemy.orm import Session
from test_r263_generation_pipeline import _run, responses  # noqa: F401

from app.models.discussion import DraftDiscussion
from app.models.draft import Draft
from app.models.platform import Creator
from app.models.task import BackgroundTask
from app.services import deepseek_search, draft_flow, evidence, generation_pipeline, rewrite_debate, web_search
from app.services.benchmark import rewrite_worker


@pytest.fixture
def db() -> Iterator[Session]:
    evidence._reset_evidence_cache()
    with Session(fresh_engine(), autoflush=False) as session:
        yield session
    evidence._reset_evidence_cache()


def _draft(db: Session) -> Draft:
    owner = Creator(kind="owner", name="作者", is_current=True)
    db.add(owner)
    db.flush()
    draft = Draft(creator_id=owner.id, title="投简历", script="作者的稿子",
                  quality=json.dumps({"sources": [{"title": "早期文章", "content": "旧网页正文"}]}))
    db.add(draft)
    db.commit()
    return draft


def _online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(web_search, "enabled", lambda: True)
    monkeypatch.setattr(deepseek_search, "enabled", lambda: True)
    monkeypatch.setattr(evidence, "_fill_content", lambda *args: None)


def _article(i: int = 1) -> dict:
    return {"title": f"工资数据 {i:04d}号稿件", "url": f"https://example.org/{i}", "summary": "工资数据"}


def test_capture_full_candidates_selection_cache_and_owner(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    _online(monkeypatch)
    db.add_all([Creator(id=i, name="作者", kind="owner") for i in (3, 4)])
    db.commit()
    calls: list[int] = []

    def search(*args: Any) -> list[dict]:
        calls.append(1)
        return [_article(i) for i in range(26)]

    monkeypatch.setattr(web_search, "search", search)
    monkeypatch.setattr(deepseek_search, "search", lambda *args: [_article(0)])
    monkeypatch.setattr(evidence, "_title_similar", lambda a, b: a == b)
    first = evidence.gather_online_cached(db, "工资数据", creator_id=3, count=30)
    record = first["search"]
    assert record["state"] == "ready" and record["mode"] == "live"
    assert len(record["candidates"]) == 26 and record["complete"]
    assert len([c for c in record["candidates"] if len(c["providers"]) == 2]) == 1
    assert [s["evidence_id"] for s in record["selected"]] == ["online:1", "online:2", "online:3"]
    record["candidates"][0]["providers"].clear()
    cached = evidence.gather_online_cached(db, "工资数据", creator_id=3, count=30)
    assert not cached["log_ids"] and cached["search"]["mode"] == "cache"
    assert all(p["cached"] for p in cached["search"]["providers"])
    assert cached["search"]["candidates"][0]["providers"]
    evidence.gather_online_cached(db, "工资数据", creator_id=4, count=30)
    assert len(calls) == 2


@pytest.mark.parametrize(("first", "second", "expected"), [
    ("ok", "timeout", "ready"), ("empty", "failed", "empty"),
    ("failed", "timeout", "failed"), ("filtered", "empty", "filtered"),
])
def test_provider_results(db: Session, monkeypatch: pytest.MonkeyPatch, first: str, second: str, expected: str) -> None:
    _online(monkeypatch)

    def result(state: str) -> list[dict]:
        if state == "failed":
            raise ValueError("供应方内部错误")
        if state == "timeout":
            raise TimeoutError()
        if state == "filtered":
            return [{"url": "https://example.org/", "title": "天气很好"}]
        return [_article()] if state == "ok" else []

    monkeypatch.setattr(web_search, "search", lambda *args: result(first))
    monkeypatch.setattr(deepseek_search, "search", lambda *args: result(second))
    record = evidence.gather_online_cached(db, "工资数据")["search"]
    assert record["state"] == expected
    assert {p["provider"]: p["state"] for p in record["providers"]} == {
        "doubao": "ok" if first == "filtered" else first, "deepseek": second,
    }


def test_real_adapters_separate_body_from_summary_and_timeout(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    _online(monkeypatch)

    def timeout(*args: Any, **kwargs: Any) -> None:
        raise httpx.ReadTimeout("未返回")

    response = SimpleNamespace(status_code=200, json=lambda: {"Result": {"WebResults": [
        {"Title": "工资数据", "Url": "https://example.org/salary", "Content": "网页正文不能进快照"}
    ]}})
    monkeypatch.setattr(web_search, "get_client", lambda *a, **k: SimpleNamespace(post=lambda *a, **k: response))
    monkeypatch.setattr(deepseek_search, "get_client", lambda *a, **k: SimpleNamespace(post=timeout))
    monkeypatch.setattr(web_search, "_CACHE", {})
    monkeypatch.setattr(deepseek_search, "_CACHE", {})
    result = evidence.gather_online_cached(db, "工资数据")
    assert "网页正文" in result["block"]
    assert "网页正文" not in str(result["search"])
    assert {p["provider"]: p["state"] for p in result["search"]["providers"]}["deepseek"] == "timeout"


def test_generation_and_review_reuse_without_cross_run_claims(
    db: Session, monkeypatch: pytest.MonkeyPatch, responses: Any,  # noqa: F811
) -> None:
    draft = _draft(db)
    _online(monkeypatch)
    monkeypatch.setattr(web_search, "search", lambda *args: [_article()])
    monkeypatch.setattr(deepseek_search, "search", lambda *args: [])
    run = _run(db, draft, "工资数据")
    generation_pipeline.run_generation_pipeline(db, run, draft)
    first = json.loads(run.evidence_json)
    assert first["search"]["mode"] == "live"
    assert first["online_sources"][0]["id"] == first["search"]["selected"][0]["evidence_id"]
    first["search"]["initial_cited_ids"] = [1]
    run.evidence_json = json.dumps(first)
    db.commit()
    monkeypatch.setattr(generation_pipeline, "gather_online_cached", lambda *a, **k: pytest.fail("不应联网"))
    check = _run(db, draft, "工资数据", parent_run_id=run.id, review_only=True)
    generation_pipeline.run_generation_pipeline(db, check, draft)
    copy = json.loads(check.evidence_json)["search"]
    assert copy["mode"] == "reuse" and copy["parent_run_id"] == run.id
    assert copy["initial_cited_ids"] is None and copy["candidates"] == first["search"]["candidates"]
    assert responses.calls == ["pitch", "writing", "review", "review"]
    assert json.loads(draft.quality)["unassigned_search"]["sources"] == [{"title": "早期文章"}]


def _fake_debate(monkeypatch: pytest.MonkeyPatch) -> None:
    class Client:
        used_slot = "model1"
        used_vendor = "test"
        used_model = "sample"
        degraded = False

        def chat_json(self, *args: Any, **kwargs: Any) -> dict:
            return {"script": "新初稿", "sources": [1, 1, 99, False, 2.9]}

        def routing(self) -> dict:
            return {"used": "sample"}

    monkeypatch.setattr(rewrite_debate, "_side_llm", lambda *a: Client())
    monkeypatch.setattr(rewrite_debate, "debate_rounds", lambda *a: 2)
    monkeypatch.setattr(rewrite_debate, "_retrieve_station_side", lambda *a: ({}, {}))
    monkeypatch.setattr(rewrite_debate, "_chat_once", lambda *a: "修订内容")


def _task(db: Session, kind: str, payload: dict) -> dict:
    row = BackgroundTask(kind=kind, status="running", payload=json.dumps(payload))
    db.add(row)
    db.commit()
    return {**payload, "task_id": row.id}


def test_rewrite_retains_search_and_completed_rounds(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = _draft(db)
    _fake_debate(monkeypatch)
    _online(monkeypatch)
    monkeypatch.setattr(web_search, "search", lambda *a: [_article(), _article(2)])
    monkeypatch.setattr(deepseek_search, "search", lambda *a: [])
    monkeypatch.setattr(evidence, "select_references", lambda picker, kept, **kw: list(reversed(kept)))
    rounds = iter(["评审", "改稿"])
    monkeypatch.setattr(rewrite_debate, "_chat_once", lambda *a: next(rounds))
    payload = _task(db, "benchmark_rewrite", {"owner_id": draft.creator_id, "title": "工资数据", "text": "工资数据"})
    result = rewrite_worker(db, payload)
    header = db.query(DraftDiscussion).filter_by(kind="run").one()
    record = json.loads(header.content)
    assert record["entry"] == "rewrite" and record["task_id"] == payload["task_id"]
    assert record["rounds_done"] == 1 and record["status"] == "interrupted"
    assert record["message_ids"] == [r.id for r in db.query(DraftDiscussion).filter(
        DraftDiscussion.kind != "run").order_by(DraftDiscussion.id)]
    assert record["search"]["initial_cited_ids"] == [record["search"]["selected"][0]["id"]]
    assert json.loads(db.get(Draft, result["draft_id"]).quality)["discussion_header_id"] == header.id


def test_failed_discussion_stays_grouped_preserves_snapshot_and_rejects_other_owner(
    db: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft = _draft(db)
    _fake_debate(monkeypatch)
    payload = _task(db, "draft_discuss", {"creator_id": draft.creator_id, "draft_id": draft.id, "source_text": "原文"})
    other = Creator(kind="owner", name="其他", is_current=True)
    db.add(other)
    db.get(Creator, draft.creator_id).is_current = False
    db.commit()
    monkeypatch.setattr(rewrite_debate, "_side_llm", lambda *a: object())
    with pytest.raises(rewrite_debate.LLMError):
        draft_flow.discussion_task(db, payload)
    header = db.query(DraftDiscussion).filter_by(kind="run").one()
    record = json.loads(header.content)
    assert record["status"] == "failed" and record["creator_id"] == draft.creator_id
    assert record["search"]["state"] == "disabled" and record["message_ids"]
    quality = json.loads(draft.quality)
    assert quality["unassigned_search"]["sources"] == [{"title": "早期文章"}]
    assert quality["discussion_header_id"] == header.id
    with pytest.raises(ValueError):
        draft_flow.discussion_task(db, {**payload, "creator_id": other.id})
    assert db.query(DraftDiscussion).filter_by(kind="run").count() == 1


def test_interleaved_headers_revert_and_interrupt_only_the_associated_task(db: Session) -> None:
    from app.services.discussion_service import DiscussionRun, interrupt_discussions, mark_latest_run_reverted

    draft = _draft(db)
    runs = []
    for _ in range(2):
        payload = _task(db, "draft_discuss", {"draft_id": draft.id, "creator_id": draft.creator_id})
        history = DiscussionRun(db, "discuss", draft.creator_id, payload["task_id"], draft.id)
        history.start(draft.id, {}, {}, 2)
        runs.append(history)
    first, second = runs
    second.note(0, "下一次任务")
    first.message(1, "model1", "critique", "第一轮评审")
    first.message(1, "model2", "revise", "第一轮完成")
    draft.quality = json.dumps({"discussion_header_id": first.header_id})
    db.commit()
    assert mark_latest_run_reverted(db, draft.id)
    task = db.get(BackgroundTask, first.task_id)
    task.status = "failed"
    interrupt_discussions(db, [task])
    db.commit()
    first_data, second_data = [json.loads(db.get(DraftDiscussion, r.header_id).content) for r in runs]
    assert first_data["status"] == "interrupted" and first_data["rounds_done"] == 1 and first_data["reverted"]
    assert second_data["status"] == "running" and "reverted" not in second_data
    assert [db.get(DraftDiscussion, mid).content for mid in first_data["message_ids"]] == ["第一轮评审", "第一轮完成"]
    assert len(second_data["message_ids"]) == 1
    with pytest.raises(ValueError):
        first.note(2, "任务已失效")


def test_deadline_and_disabled_are_distinct(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    assert evidence.gather_online_cached(db, "")["search"]["state"] == "not_needed"
    assert evidence.gather_online_cached(db, "工资数据")["search"]["state"] == "disabled"
    _online(monkeypatch)
    monkeypatch.setattr(web_search, "search", lambda *a: [])
    monkeypatch.setattr(deepseek_search, "search", lambda *a: [])

    def deadline(*args: Any, **kwargs: Any) -> None:
        raise TimeoutError()

    monkeypatch.setattr(evidence, "as_completed", deadline)
    record = evidence.gather_online_cached(db, "工资数据")["search"]
    assert record["state"] == "failed"
    assert all(p["state"] == "timeout" and p["raw_count"] is None for p in record["providers"])


def test_worker_injects_only_a_runtime_copy(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app import tasks

    monkeypatch.setattr(tasks, "_notify", lambda *args, **kwargs: None)
    for kind in ("draft_discuss", "benchmark_rewrite", "generate_draft"):
        original = {"draft_id": 33}
        task = _task(db, kind, original)
        db.get_one(BackgroundTask, task["task_id"]).status = "pending"
        db.commit()
        received: dict = {}

        def capture(session: Session, payload: dict) -> None:
            received.update(payload)

        tasks._run_worker(task["task_id"], kind, original, capture)
        assert received == (original if kind == "generate_draft" else task)
        db.expire_all()
        assert db.get(BackgroundTask, task["task_id"]).payload_dict() == original == {"draft_id": 33}


def test_query_state_progress_and_public_fields(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    _online(monkeypatch)
    monkeypatch.setattr(web_search, "search", lambda *args: [
        {**_article(), "url": "https://user:pass@example.org/article", "summary": "工资数据" * 100}
    ])
    monkeypatch.setattr(deepseek_search, "search", lambda *args: [])
    snapshots: list[dict] = []
    evidence.gather_online_cached(db, "工资数据 password=private", on_search=snapshots.append)
    assert snapshots[0]["state"] == "searching"
    assert snapshots[-1]["state"] == "ready"
    assert all(p["query"] is None for p in snapshots[-1]["providers"])
    item = snapshots[-1]["candidates"][0]
    assert not item["url"] and len(item["summary"]) == 200
    assert any(
        sum(p["state"] == "running" for p in s["providers"]) == 1 for s in snapshots
    ), "需及时保留已返回渠道"
    assert snapshots[-1]["selected"] is None, "选文尚未完成不应显示为 0"


def test_rewrite_header_exists_before_evidence_even_on_failure(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = _draft(db)
    _fake_debate(monkeypatch)
    payload = _task(db, "benchmark_rewrite", {"owner_id": draft.creator_id, "title": "题目", "text": "素材"})

    def before_search(*args: Any, **kwargs: Any) -> None:
        header = db.query(DraftDiscussion).filter_by(kind="run").one()
        assert json.loads(header.content)["phase"] == "evidence"
        raise ValueError("检索失败")

    monkeypatch.setattr(rewrite_debate, "_evidence_and_station", before_search)
    with pytest.raises(ValueError, match="检索失败"):
        rewrite_worker(db, payload)
    assert json.loads(db.query(DraftDiscussion).one().content)["status"] == "failed"


def test_generation_never_overwrites_a_deleted_or_foreign_draft(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    draft = _draft(db)
    run = _run(db, draft)
    old_quality = draft.quality
    draft.status = "deleted"
    db.commit()
    monkeypatch.setattr(generation_pipeline, "gather_online_cached", lambda *a, **k: pytest.fail("不能重新检索"))
    monkeypatch.setattr(generation_pipeline, "_persona", lambda *a, **k: pytest.fail("不能重新生成"))
    with pytest.raises(ValueError):
        draft_flow.generation_task(db, {"draft_id": draft.id, "run_id": run.id})
    assert draft.quality == old_quality


def test_inspiration_short_draft_and_citations_share_one_run(
    db: Session, monkeypatch: pytest.MonkeyPatch, responses: Any,  # noqa: F811
) -> None:
    from app.services import draft_history

    draft = _draft(db)
    _online(monkeypatch)
    searches = []
    monkeypatch.setattr(web_search, "search", lambda *args: searches.append(args) or [_article()])
    monkeypatch.setattr(deepseek_search, "search", lambda *args: [])
    initial = responses.body
    final = initial.ljust(280, "乙")
    responses.review["claims"] = [{"text": "先确定目标", "type": "external_fact", "evidence_ids": ["online:1"]}]
    call = generation_pipeline._call_model

    def writer(*args: Any, **kwargs: Any) -> dict:
        if kwargs["stage"] == "expand":
            responses.body = final
        return call(*args, **kwargs)

    monkeypatch.setattr(generation_pipeline, "_call_model", writer)
    run = _run(db, draft, "工资数据", duration_rule={"entry": "inspiration", "source_id": "1",
                                                 "min_chars": 240, "chars_per_second": 4})
    draft_flow.generation_task(db, {"draft_id": draft.id, "run_id": run.id})
    key = f"generation:{run.id}"
    index = draft_history.list_history(db, draft)
    assert index["items"][0]["has_revision"] and index["items"][0]["quality_passed"]
    steps = draft_history.history_detail(db, draft, key, "discussion")["data"]["steps"]
    assert [s["kind"] for s in steps] == ["assets", "pitch", "writing", "expand", "review"]
    revision = draft_history.history_detail(db, draft, key, "revision")["data"]
    assert revision["original_script"] == initial and revision["expanded_script"] == final
    sources = draft_history.history_detail(db, draft, key, "sources")["data"]
    assert sources["counts"] == {"candidate": 1, "selected": 1, "cited": 1}
    assert sources["items"][0]["quotes"] == [{"field": "script", "text": "先确定目标", "location": "unique"}]
    assert responses.calls == ["pitch", "writing", "writing", "review"] and len(searches) == 1
