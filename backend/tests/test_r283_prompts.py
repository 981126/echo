"""R-283 构思、口播、审稿三套独立模板和普通文本请求。"""

from __future__ import annotations

from typing import Any

import pytest

from app.services import llm_router, prompt_catalog
from app.services.llm import OpenAIClient


def test_spoken_prompts_keep_legacy_templates_separate() -> None:
    pitch, spoken, check = (prompt_catalog.default_content(key) for key in (
        "creator_pitch", "creator_spoken", "creator_check",
    ))
    assert '"pitch"' in pitch and '"questions"' in pitch
    assert "纯文本" in spoken and '"questions"' in spoken
    assert all(key not in spoken for key in ("author_fit", "claims", "blueprint", "selected_angle_id"))
    assert "五秒" in check and "硬问题" in check
    for key in ("creator_script", "creator_review", "author_script_compose", "author_script_verify"):
        assert "历史" in prompt_catalog.SPEC_BY_KEY[key].entry
        assert prompt_catalog.default_content(key) not in (pitch, spoken, check, "")


@pytest.mark.parametrize(("vendor", "purpose", "disabled"), [
    ("deepseek", "writer", True), ("deepseek", "reviewer", True),
    ("deepseek", "generation", False), ("kimi", "writer", False),
])
def test_text_completion_respects_the_selected_purpose(
    monkeypatch: pytest.MonkeyPatch, vendor: str, purpose: str, disabled: bool,
) -> None:
    requests: list[dict[str, Any]] = []

    def request(self: OpenAIClient, payload: dict[str, Any], path: str) -> dict[str, Any]:
        assert path == "chat/completions"
        requests.append(payload)
        return {"choices": [{"message": {"content": "你先听我把这件事讲完。"}}]}

    monkeypatch.setattr(OpenAIClient, "_request", request)
    slot = {"slot": "model1", "model": "example", "vendor": vendor, "supports_temperature": vendor != "kimi"}
    route = llm_router.RouteSnapshot({"model1": slot}, "model1", "model1")
    client = llm_router.RoutedLLM("generation", route, primary="model1", fallback=None, retry=False, purpose=purpose)
    messages = [{"role": "user", "content": "给我一条语音"}]
    assert client.chat(messages, temperature=0.85, max_tokens=900) == "你先听我把这件事讲完。"
    expected: dict[str, Any] = {"model": "example", "messages": messages, "max_tokens": 900}
    if vendor == "deepseek":
        expected["temperature"] = 0.85
    if disabled:
        expected["thinking"] = {"type": "disabled"}
    assert requests == [expected]
