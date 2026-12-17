"""普通回炉带上当前稿的修改重点，不把旧稿当作事实来源。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import fresh_engine
from sqlalchemy.orm import Session

from app.models.author_generation import GenerationRun
from app.models.draft import Draft
from app.models.platform import Creator
from app.services import draft_flow


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(draft_flow, "start_task", lambda *_args: 42)
    with Session(fresh_engine()) as session:
        session.add(Creator(kind="owner", name="作者", is_current=True))
        session.commit()
        yield session


def _draft(db: Session, script: str, original: str = "") -> Draft:
    draft = Draft(creator_id=db.query(Creator).one().id, title="试用期", script=script,
                  original_script=original, source="ai" if original else "manual")
    db.add(draft)
    db.commit()
    return draft


def _queue(db: Session, draft: Draft, **options: Any) -> tuple[GenerationRun, dict[str, Any]]:
    _, run_id = draft_flow.start_rework(db, draft.id, **options)
    run = db.get(GenerationRun, run_id)
    assert run is not None
    return run, json.loads(run.input_context)


def test_rework_does_not_lose_edits_in_the_middle_or_repeat_stale_issues(db: Session) -> None:
    body = "".join(f"今天是试用期的第{i}天。" for i in range(280))
    old = body[:900] + "请务必关注个人成长。" + body[900:1900] + "建立反馈闭环。" + body[1900:]
    current = old.replace("请务必关注个人成长。", "我当场问他，谁来带我？").replace("建立反馈闭环。", "我说，要不咱现在就约个时间？")
    draft = _draft(db, current, old)
    review = {
        "executed": True,
        "hard_issues": [{"quote": "请务必关注个人成长。", "problem": "过期问题"}],
        "issues": [
            {"quote": "今天是试用期", "problem": "位置不明确"},
            {"quote": "我当场问他，谁来带我？", "problem": "前后称呼不一致", "fix": "交代对方身份"},
            {"quote": "", "problem": "没有原话"},
        ],
    }
    db.add(GenerationRun(draft_id=draft.id, creator_id=draft.creator_id, topic=draft.title,
                         status="needs_review", reviews_json=json.dumps([review])))
    db.commit()
    _, context = _queue(db, draft)
    snapshot = context["rework"]
    assert "不能作为事实" in snapshot["purpose"]
    excerpts = snapshot["excerpts"]
    assert all(item["quote"] in current for item in excerpts)
    assert sum(len(item["quote"]) for item in excerpts) <= 1000
    edits = "".join(item["quote"] for item in excerpts if item["kind"] == "edit")
    assert "我当场问他，谁来带我？" in edits and "我说，要不咱现在就约个时间？" in edits
    assert snapshot["issues"] == [{"quote": "我当场问他，谁来带我？", "problem": "前后称呼不一致", "fix": "交代对方身份"}]
    assert "supplement" not in context and not context["query_source"]


def test_manual_rework_and_retry_keep_the_same_snapshot(db: Session) -> None:
    draft = _draft(db, "第一个月，没人告诉我谁带我。")
    run, context = _queue(db, draft)
    assert context["rework"]["excerpts"] == [{"kind": "current", "quote": draft.script}]
    assert not context["rework"]["issues"]
    run.status = "failed"
    draft.script = "失败之后，作者又写了不同的内容。"
    db.commit()
    _, retry = _queue(db, draft, retry=True)
    assert retry["rework"] == context["rework"]


def test_long_manual_draft_keeps_the_middle(db: Session) -> None:
    draft = _draft(db, "开头。" + "问问同事。" * 200 + "关键的转折在这儿。" + "后来我才知道。" * 143 + "结尾。")
    _, context = _queue(db, draft)
    items = context["rework"]["excerpts"]
    assert any("关键的转折在这儿。" in item["quote"] for item in items)
    assert sum(len(item["quote"]) for item in items) <= 1000


@pytest.mark.parametrize("options", [{"angle_id": "a1"}, {"review_only": True}, {"supplement": "补充本人背景"}])
def test_other_actions_do_not_copy_an_old_rework_snapshot(
    db: Session, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any],
) -> None:
    draft = _draft(db, "已有草稿。")
    db.add(GenerationRun(draft_id=draft.id, creator_id=draft.creator_id, topic=draft.title, status="succeeded",
                         input_context=json.dumps({"rework": {"purpose": "过期"}}),
                         angles_json=json.dumps([{"angle_id": "a1", "total_score": 80}])))
    db.commit()
    monkeypatch.setattr(draft_flow, "_verified_writer", lambda _db, run: run)
    _, context = _queue(db, draft, **options)
    assert "rework" not in context
    for key, value in options.items():
        assert context[key] == value
