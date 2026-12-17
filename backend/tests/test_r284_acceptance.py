"""本地验证匿名包、留出集和作者验收门槛，不连接外部服务。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sqlalchemy.orm import Session

from app.models import Transcript, Video
from app.services import llm_router
from scripts import r284_acceptance as trial


def _manifest() -> list[dict[str, Any]]:
    return [{"topic": f"全新选题{i}", "video_id": i + 1, "kind": trial.KINDS[i % 4]} for i in range(10)]


def test_manifest_rejects_duplicate_unbalanced_or_tuned_topics() -> None:
    trial.validate_manifest(_manifest())
    for bad in ({"topic": "全新选题1"}, {"video_id": 2}, {"kind": "自选"}, {"topic": "面试怎么自我介绍？"}):
        cases = _manifest()
        cases[0].update(bad)
        with pytest.raises(ValueError):
            trial.validate_manifest(cases)
    with pytest.raises(ValueError):
        trial.validate_manifest(_manifest()[:-1])
    with pytest.raises(ValueError):
        trial.validate_manifest([{**row, "kind": "实用"} for row in _manifest()])


def test_missing_private_fact_cannot_be_replaced_by_a_story() -> None:
    task = {"选题": "说说我那次拒绝合作的经历", "表达场景": "亲历", "经历边界": trial.BOUNDARY}
    assert not trial._writing_input({}, task, {"candidates": []}, False)
    assert not trial._writing_input({}, task, {"questions": ["当时你做了什么？"]}, True)


def test_no_leaked_sample_or_invalid_source_may_reach_generation(monkeypatch: pytest.MonkeyPatch) -> None:
    original = [(Video(id=i + 1, creator_id=4, title=f"原作{i}"), f"留出的第{i}篇原稿。") for i in range(10)]
    allowed = [(Video(id=15, creator_id=4, title="允许使用"), "这份原话只供合法取样。")]
    blocked = set(range(1, 11))

    def corpus(db: Any, owner: int, exclude: set[int] | None = None) -> list[tuple[Video, str]]:
        assert owner == 4 and exclude in (None, blocked)
        return allowed if exclude else original + allowed

    def samples(*args: Any, **kwargs: Any) -> dict[str, Any]:
        assert kwargs["exclude"] == blocked
        return {"samples": [{"video_id": 2, "quote": original[1][1], "start_char": 0}]}

    monkeypatch.setattr(trial, "published_texts", corpus)
    monkeypatch.setattr(trial, "collect_samples", samples)
    with Session() as db:
        with pytest.raises(ValueError, match="隔离"):
            trial.prepare(db, 4, _manifest())
        with pytest.raises(ValueError, match="原作"):
            trial.prepare(db, 4, [{**row, "video_id": row["video_id"] + 100} for row in _manifest()])


def test_prepare_does_not_reuse_held_pace_or_derived_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = _manifest()
    manifest[0]["topic"] = "面试时如何谈工资"
    body = "面试时怎么谈工资？你得问清楚发薪日。"
    v = Video(id=15, creator_id=4, main_topics="[]", title="面试谈工资")
    v.transcript = Transcript(id=17, corrected_text=body)
    original = [(Video(id=i + 1), f"原作秘密{i}。") for i in range(10)]

    def corpus(db: Any, owner: int, exclude: set[int] | None = None) -> list[tuple[Video, str]]:
        return [(v, body)] if exclude == set(range(1, 11)) else original + [(v, body)]

    def pace(rows: list[tuple[Video, str]]) -> tuple[int, int]:
        assert rows == [(v, body)]
        return 23, 3

    monkeypatch.setattr(trial, "published_texts", corpus)
    monkeypatch.setattr(trial, "opening_pace", pace)
    monkeypatch.setattr(trial, "collect_samples", lambda *a, **kw: {
        "samples": [{"video_id": 15, "start_char": 0, "quote": body}], "edit_pair": "原作秘密",
    })
    with Session() as db:
        cases, originals = trial.prepare(db, 4, manifest)
    assert len(originals) == 10 and "原作秘密" not in str(cases)
    assert body in str(cases[0]["task"])
    with pytest.raises(ValueError, match="隔离"):
        trial._check_refs({"voice": {"dimensions": [{"source_id": "video:10", "quote": body}]}}, {15: body})


def _graded() -> tuple[list[dict], dict]:
    scripts = [{"R-283": "固定旧稿", "R-284": "甲乙丙丁戊己庚辛壬癸", "本人原作": "本人稿"} for _ in range(10)]
    rows, state = trial.packet(_manifest(), scripts)
    for row in rows:
        for label in "ABC":
            row[label].update({"像本人": True, "虚构经历": False, "录制": "直接录"})
    return rows, state


def _new(rows: list[dict], state: dict, index: int) -> dict:
    key = next(k for k, arm in state["keys"][index].items() if arm == "R-284")
    return rows[index][key]


def test_blind_scores_need_every_judgment_and_unchanged_script() -> None:
    rows, state = _graded()
    assert trial.score(rows, state)["通过"] is True
    assert "通过" not in trial.score(rows[:-1], state)
    rows[0]["A"]["像本人"] = None
    assert "通过" not in trial.score(rows, state)
    rows[0]["A"]["正文"] = "被改了"
    with pytest.raises(ValueError, match="变更"):
        trial.score(rows, state)


def test_edit_distance_is_strict_under_twenty_percent_and_all_may_be_rejected() -> None:
    rows, state = _graded()
    for i in range(10):
        _new(rows, state, i).update({"像本人": i < 8, "录制": "轻改", "违和原句": "甲乙", "原因": "太硬",
                                    "本人改法": "丁乙", "修改稿": ("丁 乙" if i < 7 else "丁丁") + "丙丁戊己庚辛壬癸"})
    result = trial.score(rows, state)
    assert result["通过"] and result["组别"]["R-284"]["可录"] == 7
    row = _new(rows, state, 0)
    row["虚构经历"] = True
    assert not trial.score(rows, state)["通过"]
    row.update({"虚构经历": False, "像本人": False})
    assert not trial.score(rows, state)["通过"]
    row.update({"像本人": True, "修改稿": "丁丁丙丁戊己庚辛壬癸"})
    assert not trial.score(rows, state)["通过"]
    row["违和原句"] = "没有这句"
    with pytest.raises(ValueError, match="违和"):
        trial.score(rows, state)
    for item in rows:
        for label in "ABC":
            item[label].update({"录制": "弃用", "违和原句": item[label]["正文"], "原因": "没有依据", "本人改法": "删掉"})
    assert not trial.score(rows, state)["通过"]


@pytest.mark.parametrize("compare_models", [False, True])
def test_generation_never_sends_originals_and_resumes_in_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, compare_models: bool,
) -> None:
    calls: list[str] = []
    slots: list[str] = []

    def ask(self: Any, messages: list[dict], **kwargs: Any) -> dict:
        assert "原作秘密" not in str(messages)
        assert not self.retry and self.fallback_slot_name is None
        slots.append(self.used_slot)
        calls.append(messages[0]["content"])
        return {"pitch": "先看谁有决定权。"}

    def write(self: Any, messages: list[dict], **kwargs: Any) -> str:
        assert "原作秘密" not in str(messages)
        calls.append(messages[0]["content"])
        return "先看看，谁签的字？"

    monkeypatch.setattr(llm_router.RoutedLLM, "chat_json", ask)
    monkeypatch.setattr(llm_router.RoutedLLM, "chat", write)
    route = llm_router.RouteSnapshot(
        {k: {"slot": k, "model": "sample-" + k, "vendor": "local"} for k in ("model1", "model2")}, "model1", "model1",
    )
    cases = [{**r, "task": {"选题": r["topic"]}, "pace": [20, 0], "quotes": []} for r in _manifest()]
    prompts = {k: k for k in trial.PROMPTS}
    for _ in range(2):
        trial.generate(tmp_path, cases, ["原作秘密"] * 10, route, prompts, compare_models, 2800)
    assert len(calls) == 40 and calls.count("creator_decision") == (20 if compare_models else 10)
    assert slots.count("model2") == (10 if compare_models else 0)
    blind = (tmp_path / "blind.json").read_text()
    rows = json.loads(blind)
    assert len(rows) == 10 and all(sum(row[k]["正文"] == "原作秘密" for k in "ABC") == 1 for row in rows)
    assert not any(tag in blind for tag in ("video_id", "R-28", "creator_decision", "model1"))
    with pytest.raises(ValueError, match="变更"):
        trial.generate(tmp_path, cases, ["改过的原作"] * 10, route, prompts, compare_models, 2800)
