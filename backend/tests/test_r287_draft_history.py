"""R-287：按次回看，区分选用和已引用，历史读取不写库。"""
from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from typing import Any

import pytest
from conftest import fresh_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import drafts
from app.db import get_db
from app.models.author_generation import GenerationRun
from app.models.discussion import DraftDiscussion
from app.models.draft import Draft
from app.models.platform import Creator
from app.services.generation_validators import draft_hash

Client = tuple[TestClient, Session, Draft]
ROOT = "/api/drafts/1"
HISTORY = ROOT + "/history"


@pytest.fixture()
def client() -> Iterator[Client]:
    with Session(fresh_engine(), expire_on_commit=False) as db:
        db.add(Creator(name="作者", kind="owner", is_current=True))
        db.flush()
        draft = Draft(creator_id=1, title="标题", cover_text="封面", script="原句。一句。一句。")
        db.add(draft)
        db.commit()
        app = FastAPI()
        app.include_router(drafts.router, prefix="/api/drafts")
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as c:
            yield c, db, draft


def run(db: Session, status: str = "succeeded", **kwargs: Any) -> GenerationRun:
    row = GenerationRun(draft_id=1, creator_id=1, topic="选题", status=status, **kwargs)
    db.add(row)
    db.flush()
    return row


def detail(c: TestClient, key: str, view: str = "discussion") -> dict[str, Any]:
    resp = c.get(f"{HISTORY}/{key}", params={"view": view})
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]


def test_history_empty_and_permissions(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    c, db, d = client
    assert c.get(HISTORY).json() == {"draft_id": d.id, "active_key": None, "items": []}
    assert c.get(HISTORY + "/generation:0").status_code == 422
    assert c.get(HISTORY + "/generation:999").status_code == 404
    assert c.get(HISTORY + "/snapshot?view=raw").status_code == 422
    db.add(Creator(name="其他", kind="owner"))
    db.flush()
    db.add(GenerationRun(creator_id=2, draft_id=d.id, topic="其他博主", status="failed"))
    db.commit()
    assert c.get(HISTORY).json()["items"] == []
    assert c.get(ROOT + "/generation-runs/latest").status_code == 404
    monkeypatch.setattr(drafts.draft_flow, "start_discussion", lambda *_: pytest.fail("不得触发讨论"))
    for creator_id, status, code in [(2, "draft", 403), (None, "draft", 403), (1, "deleted", 404)]:
        d.creator_id, d.status = creator_id, status
        db.commit()
        for suffix in ("", "/versions", "/debate-status", "/discussions", "/generation-runs/latest",
                       "/history", "/history/generation:1"):
            assert c.get(ROOT + suffix).status_code == code
        assert c.post(ROOT + "/discuss").status_code == code
    db.query(Creator).update({Creator.is_current: False})
    d.status = "draft"
    db.commit()
    assert c.get("/api/drafts").json() == []
    assert c.get(HISTORY).status_code == 403


def test_mixed_history_keeps_old_groups_and_declared_messages(client: Client) -> None:
    c, db, draft = client
    migrated = [
        {"id": 71, "kind": "note", "content": "更早消息"},
        {"id": 72, "kind": "run", "content": "{}", "created_at": "2019-02-03T11:20:00"},
        {"id": 73, "kind": "draft", "content": "当时的正文", "actor": "model1", "round": 0},
        {"id": 74, "kind": "run", "content": "not-json"},
        {"id": 75, "kind": "revise", "content": "第二次修订"},
    ]
    run(db, status="legacy", attempts_json=json.dumps({"legacy_discussions": migrated}))
    run(db, status="failed", error="secret_key=NOT_FOR_UI", stage="writing")
    run(db, status="running", stage="review")
    header = {"message_ids": [4], "entry": "rewrite", "creator_id": 1, "task_id": 999,
              "rounds": 4, "rounds_done": 1, "reverted": True, "status": "interrupted",
              "gen": {"label": "旧配置", "key": "NOT_FOR_UI"}, "search": {"state": "disabled"}}
    for kind, content in [("draft", "无头旧记录"), ("run", json.dumps(header)),
                          ("run", '{"message_ids":[5]}'), ("critique", "属于第一组"), ("revise", "属于第二组")]:
        db.add(DraftDiscussion(draft_id=1, kind=kind, actor="model1", content=content, model_id="实际模型"))
    draft.quality = json.dumps({"unassigned_search": {"sources": [{"title": "旧参考"}]}})
    db.commit()
    index = c.get(HISTORY).json()
    assert index["active_key"] == "generation:3"
    rows = {item["record_key"]: item for item in index["items"]}
    assert set(rows) == {"legacy:1:71", "legacy:1:72", "legacy:1:74", "generation:2", "generation:3",
                         "orphan:1", "discussion:2", "discussion:3", "snapshot"}
    assert rows["legacy:1:72"]["created_at"].startswith("2019-")
    assert rows["legacy:1:74"]["created_at"] is None
    assert detail(c, "legacy:1:74")["steps"][0]["text"] == "第二次修订"
    assert detail(c, "legacy:1:72")["steps"][0]["model_label"] is None
    assert "NOT_FOR_UI" not in str(index)
    assert "NOT_FOR_UI" not in str(detail(c, "generation:2"))
    assert "NOT_FOR_UI" not in c.get(ROOT + "/discussions").text
    assert "unassigned_search" not in c.get(ROOT).text
    record = detail(c, "discussion:2")
    assert record["rounds_done"] == 1 and record["configured"]["gen"] == "旧配置"
    assert [s["text"] for s in record["steps"]] == ["属于第一组"]
    assert record["steps"][0]["model_label"] == "实际模型"
    assert detail(c, "discussion:3")["steps"][0]["text"] == "属于第二组"
    assert detail(c, "discussion:2", "sources")["state"] == "disabled"
    assert detail(c, "snapshot", "sources")["items"][0]["title"] == "旧参考"
    assert not db.dirty and not db.new


def test_generation_sources_checked_against_run_and_visible_text(client: Client) -> None:
    c, db, d = client
    search = {"state": "ready", "mode": "cache", "complete": True,
              "providers": [{"provider": "doubao", "state": "ok", "query": "口播选题", "raw_count": 7},
                            {"provider": "deepseek", "state": "timeout", "query": "token=NOT_FOR_UI"}],
              "candidates": [{"id": 1, "title": "候选", "url": "javascript:alert(1)"},
                             {"id": 2, "title": "选用", "summary": "简短摘要", "url": "https://x.test/a"},
                             {"id": 3, "title": "引用", "providers": ["doubao", "deepseek"]}],
              "selected": [{"id": 2, "evidence_id": "online:1", "reason": "相关"},
                           {"id": 3, "evidence_id": "online:2"}]}
    evidence = {"search": search, "online_sources": [{"id": "online:1"}, {"id": "online:2"}],
                "author_assets": [{"content": "NOT_FOR_UI"}]}
    data = {"title": d.title, "cover_text": d.cover_text, "script": d.script, "claims": [
        {"field": "title", "text": "标题", "evidence_ids": ["online:2"]},
        {"text": "原句", "evidence_ids": ["online:2", "online:2"]},
        {"text": "一句", "evidence_ids": ["online:2"]},
        {"text": "不存在", "evidence_ids": ["online:1"]},
        {"text": "原句", "evidence_ids": [3, "online:500", "input:topic"]}]}
    row = run(db, draft_json=json.dumps(data), evidence_json=json.dumps(evidence),
              reviews_json=json.dumps([{"content_hash": draft_hash(d), "executed": True}]),
              attempts_json='{"stages":{"facts":{"status":"completed"}}}')
    db.commit()
    sources = detail(c, "generation:1", "sources")
    assert sources["counts"] == {"candidate": 3, "selected": 2, "cited": 1}
    assert sources["partial"] and sources["mode"] == "cache" and "NOT_FOR_UI" not in str(sources)
    cited, picked, candidate = sources["items"]
    assert cited["title"] == "引用" and cited["cited"] and cited["selected"]
    assert [q["location"] for q in cited["quotes"]] == ["unique", "unique", "multiple"]
    assert picked["selected"] and not picked["cited"] and picked["summary"] == "简短摘要"
    assert candidate["url"] is None and not candidate["selected"]
    d.cover_text = "新封面"
    db.commit()
    assert detail(c, "generation:1", "sources")["items"][0]["quotes"][0]["location"] == "changed"
    row.attempts_json = "{}"
    db.commit()
    sources = detail(c, "generation:1", "sources")
    assert sources["counts"]["cited"] is None and not any(i["cited"] for i in sources["items"])


def test_legacy_sources_and_isolated_initial_citations(client: Client) -> None:
    c, db, d = client
    item = {"title": "旧资料", "url": "https://foo.test/p", "summary": "NOT_FOR_UI"}
    run(db, evidence_json=json.dumps({"online_sources": [{**item, "id": "online:1"}]}))
    d.quality = json.dumps({"online_sources": [item], "references": [item], "sources": [item]})
    search = {"state": "ready", "mode": "live", "complete": True, "candidates": [{"id": 1, **item}],
              "selected": [{"id": 1, "evidence_id": "online:1"}], "initial_cited_ids": [1, 99]}
    db.add(DraftDiscussion(draft_id=1, kind="run", actor="system", content=json.dumps({"search": search})))
    db.commit()
    old = detail(c, "generation:1", "sources")
    assert old["counts"]["candidate"] is None and old["counts"]["selected"] == 1
    assert "NOT_FOR_UI" not in str(old) and old["counts"]["cited"] is None
    for key in ("snapshot", "discussion:1"):
        sources = detail(c, key, "sources")
        assert sources["citation_state"] == "initial" and sources["counts"]["cited"] == 1
        assert len(sources["items"]) == 1 and sources["items"][0]["quotes"] == []


def test_revision_review_and_readonly_history(client: Client) -> None:
    c, db, d = client
    initial, expanded = "初" * 200, "稿" * 242
    data = {"script": expanded, "title": d.title, "cover_text": d.cover_text,
            "duration_revision": {"state": "accepted", "original_script": initial, "expanded_script": expanded}}
    run(db, stage="done", draft_json=json.dumps(data), created_at=datetime(2024, 4, 3),
        model_trace_json=json.dumps({"writing": {"model": "作者模型"}, "expand": {"model": "补写模型"}}),
        evidence_json=json.dumps({"pitch": {"text": "作者讲法", "source": "origin"}}))
    run(db, stage="done", input_context='{"parent_run_id":1,"review_only":true}',
        draft_json=json.dumps({"script": d.script, "title": d.title, "cover_text": d.cover_text}),
        model_trace_json='{"review":{"model":"Reviewer","prompt":"NOT_FOR_UI"}}',
        reviews_json=json.dumps([{"executed": True, "logic_passed": True, "author_score": 4,
                                   "raw": "NOT_FOR_UI", "issues": [{"problem": "缺理由", "prompt": "NOT_FOR_UI"}]}]))
    db.commit()
    listing = c.get(HISTORY)
    assert expanded not in listing.text and initial not in listing.text
    assert [r["record_key"] for r in listing.json()["items"]] == ["generation:2", "generation:1"]
    assert listing.json()["items"][0]["action"] == "review"
    assert detail(c, "generation:2", "revision")["original_script"] is None
    steps = detail(c, "generation:2")["steps"]
    assert not any(s["kind"] == "pitch" for s in steps)
    assert steps[0]["status"] == "reused" and steps[0]["reused_from"] == "generation:1"
    assert steps[-1]["review"]["author_score"] == 4 and "NOT_FOR_UI" not in str(steps)
    out = detail(c, "generation:1")
    assert any(s["kind"] == "expand" and s["model_label"] == "补写模型" for s in out["steps"])
    assert initial not in str(out)
    revision = detail(c, "generation:1", "revision")
    assert revision["original_duration"]["missing_chars"] == 40
    assert revision["expanded_duration"]["seconds"] == 60.5
    assert revision["expanded_script"] == expanded
    assert d.script == "原句。一句。一句。"


def test_safe_public_fields() -> None:
    from app.services.history_safety import safe_query, safe_text, safe_url

    assert safe_url("https://host.test/path?q=abc") == "https://host.test/path?q=abc"
    for invalid in ("javascript:run()", "//host.test", "https://bad@host.test", "https://host.test/\nx",
                    "https://host.test:wrong", "https://host.test?q=1&access_token=NOT_FOR_UI"):
        assert safe_url(invalid) is None
    assert safe_query("授权 Bearer NOT_FOR_UI") is None
    assert "NOT_FOR_UI" not in safe_text("网关异常 Authorization: Bearer NOT_FOR_UI")


def test_update_cannot_bypass_hidden_history(client: Client) -> None:
    c, db, d = client
    db.add(Creator(kind="owner", name="另一个主博主"))
    db.flush()
    d.creator_id = 2
    db.commit()
    assert c.patch(ROOT, json={}).status_code == 403
    assert c.patch(ROOT, json={"script": "不应覆盖"}).status_code == 403
    db.refresh(d)
    assert d.script == "原句。一句。一句。"


def test_failed_bound_task_only_interrupts_its_own_header(client: Client) -> None:
    from app.models.task import BackgroundTask

    c, db, d = client
    for draft_id in (d.id, 99):
        task = BackgroundTask(kind="draft_discuss", status="failed",
                              payload=json.dumps({"creator_id": d.creator_id, "draft_id": draft_id}))
        db.add(task)
        db.flush()
        header: dict = {"entry": "discuss", "creator_id": d.creator_id, "task_id": task.id, "status": "running",
                  "phase": "evidence", "content_hash": draft_hash(d), "message_ids": [],
                  "search": {"state": "searching", "providers": [{"provider": "doubao", "state": "running"}]}}
        db.add(DraftDiscussion(draft_id=d.id, kind="run", actor="system", content=json.dumps(header)))
    db.commit()
    listing = c.get(HISTORY).json()
    rows = {r["record_key"]: r for r in listing["items"]}
    assert rows["discussion:1"]["status"] == "interrupted" and rows["discussion:1"]["current"]
    assert rows["discussion:2"]["status"] == "running"
    view = detail(c, "discussion:1", "sources")
    assert view["state"] == "failed" and view["providers"][0]["state"] == "failed"


def test_bad_historical_json_and_private_fields_are_isolated(client: Client) -> None:
    c, db, d = client
    row = run(db, status="failed", draft_json="{bad", reviews_json='["bad"]',
              model_trace_json='{"writing":{"model":"作者","system_prompt":"NOT_FOR_UI"}}',
              attempts_json='{"stages":{"writing":null},"legacy_discussions":[{"raw":"NOT_FOR_UI"}]}',
              evidence_json='{"search":{"providers":[5,null],"candidates":[{}],"selected":[null]}}')
    db.add(DraftDiscussion(draft_id=d.id, kind="run", actor="system",
                           content='{"creator_id":42,"message_ids":[2]}'))
    db.add(DraftDiscussion(draft_id=d.id, kind="draft", actor="model2", content="NOT_FOR_UI"))
    db.commit()
    assert "NOT_FOR_UI" not in c.get(HISTORY).text
    assert c.get(ROOT + "/discussions").json() == []
    assert "NOT_FOR_UI" not in str(detail(c, "generation:1"))
    assert detail(c, "generation:1", "sources")["counts"]["candidate"] is None
    assert c.get(HISTORY + "/discussion:1").status_code == 404
    row.reviews_json = "[]"
    db.commit()
    assert "NOT_FOR_UI" not in c.get(ROOT + "/generation-runs/latest").text


def test_projection_does_not_replay_prior_expansion_or_expose_internal_review(client: Client) -> None:
    c, db, d = client
    prior = run(db)
    inputs = {"parent_run_id": prior.id, "review_only": True}
    copy = {"title": d.title, "cover_text": d.cover_text, "script": d.script,
            "duration_revision": {"state": "accepted", "original_script": "上次初稿", "expanded_script": "上次补写"}}
    row = run(db, input_context=json.dumps(inputs), draft_json=json.dumps(copy),
              reviews_json=json.dumps([{"executed": True, "content_hash": draft_hash(d),
                                         "issues": [{"problem": "缺少例子", "raw": "NOT_FOR_UI"}],
                                         "promise_quote": "原句", "prompt": "NOT_FOR_UI"}]))
    db.commit()
    key = f"generation:{row.id}"
    assert not c.get(f"{HISTORY}/{key}").json()["record"]["has_revision"]
    assert detail(c, key, "revision")["original_script"] is None
    part = detail(c, key)["steps"][0]
    assert part["status"] == "reused" and part["text"] == d.script
    latest = c.get(ROOT + "/generation-runs/latest")
    assert "NOT_FOR_UI" not in latest.text
    assert latest.json()["review"]["promise_quote"] == "原句"
    assert latest.json()["review"]["issues"][0]["problem"] == "缺少例子"


def test_correct_source_cannot_be_borrowed_from_foreign_parent(client: Client) -> None:
    c, db, draft = client
    other = Draft(creator_id=1, script="另一篇稿件")
    db.add(other)
    db.flush()
    db.add(GenerationRun(creator_id=1, draft_id=other.id, topic="其他稿", status="succeeded"))
    db.flush()
    run(db, input_context='{"review_only":true,"parent_run_id":1}',
        evidence_json='{"search":{"state":"ready","mode":"reuse","parent_run_id":1,"candidates":'
                      '[{"id":1,"title":"其他稿"}],"selected":[{"id":1,"evidence_id":"online:1"}]}}')
    db.commit()
    assert draft.id == 1
    assert c.get(HISTORY + "/generation:1").status_code == 404
    sources = detail(c, "generation:2", "sources")
    assert sources["reused_from"] is None and not sources["items"]
