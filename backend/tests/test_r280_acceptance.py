from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.services import llm_router
from app.services.author_samples import _scenes, bigrams, near_duplicate
from scripts.r280_acceptance import FIELDS, TRIAL, generate, old_rejected, score


def test_old_rules_and_scene_recall() -> None:
    assert not old_rejected("今天讲个道理。")
    assert old_rejected("面试官问你还有什么问题。")
    assert "拆解判断" in _scenes("要不要换手机？")
    assert "给方法" in _scenes("怎样安排一天的优先级？")
    original = "手机拍照总是不好看，先换手机还是先学构图？"
    assert near_duplicate(bigrams(original), bigrams(original + "呀！"))
    assert not near_duplicate(bigrams(original), bigrams("怎样安排时间？"))


def test_blind_materials_resume_and_score(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def fake(self: Any, messages: list[dict], **_: Any) -> dict:
        stage = messages[0]["content"].splitlines()[0]
        calls.append(stage)
        if stage == "creator_script":
            assert "openers" in messages[0]["content"] and "五秒估读" in messages[1]["content"]
        return {"script": stage}

    monkeypatch.setattr(llm_router.RoutedLLM, "chat_json", fake)
    route = llm_router.RouteSnapshot(
        {"model1": {"slot": "model1", "model": "sample", "vendor": "local"}}, "model1", "model1"
    )
    prompts = {k: k for k in ("author_script_compose", "creator_script")}
    cases = [{"topic": t, "samples": [], "pace": (5, 3)} for t in TRIAL]
    for _ in range(2):
        generate(tmp_path, cases, route, prompts)
    assert calls == ["author_script_compose", "creator_script"] * len(TRIAL)
    rows = json.loads((tmp_path / "blind.json").read_text())
    keys = json.loads((tmp_path / "private.json").read_text())["keys"]
    with pytest.raises(ValueError):
        score(rows, keys, TRIAL)
    for row in rows:
        row["偏好"] = keys[row["topic"]]
        assert row[row["偏好"]]["五秒估读"] == "creat"
        for label in ("A", "B"):
            row[label].update({**dict.fromkeys(FIELDS, 4), "关键错误": False})
    assert score(rows, keys, TRIAL)["通过"]
    rows[0][keys[TRIAL[0]]]["关键错误"] = True
    assert not score(rows, keys, TRIAL)["通过"]
    with pytest.raises(ValueError):
        score(rows[:-1], keys, TRIAL)
