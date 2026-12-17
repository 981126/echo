"""不能把泛泛的高分或正文后段当作前五秒与观众价值的依据。"""
from __future__ import annotations

from typing import Any

import pytest

from app.services.generation_validators import watch_problem

HEAD = "你最不想被问的那句，偏偏写在简历第一行。"
TAIL = "你说细心，我拿两张图让你找不同吗？把你对账时发现的重名讲给他听。"
BODY = HEAD + TAIL


def _review() -> dict[str, Any]:
    return {"attraction_score": 4, "promise_quote": HEAD, "payoff_quote": TAIL, "watch": {
        key: {"score": 4, "quote": quote, "reason": "观众听到了面试官可能接的话。"}
        for key, quote in {"first5": HEAD, "hold": "我拿两张图让你找不同吗？",
                           "follow": "把你对账时发现的重名讲给他听。", "response": "你说细心"}.items()
    }}


@pytest.mark.parametrize(("key", "change"), [
    ("first5", {"quote": TAIL}), ("hold", {"quote": HEAD}), ("response", {"quote": "没出现的例子"}),
    ("follow", {"reason": ""}), ("hold", {"score": 3}), ("first5", {"score": 3}),
    ("response", {"score": 2}), ("follow", {"score": True}), ("follow", {"score": 6}),
])
def test_watch_needs_real_evidence_and_minimum_quality(key: str, change: dict[str, Any]) -> None:
    review = _review()
    assert not watch_problem(review, BODY, HEAD)
    review["watch"][key].update(change)
    assert watch_problem(review, BODY, HEAD)


def test_review_cannot_miss_or_repeat_the_payoff() -> None:
    for change in ({"promise_quote": TAIL}, {"payoff_quote": HEAD}, {"watch": {}}, {"attraction_score": 3}):
        assert watch_problem({**_review(), **change}, BODY + HEAD, HEAD)


@pytest.mark.parametrize(("vendor", "purpose", "disable"), [
    ("deepseek", "writer", True), ("deepseek", "reviewer", True),
    ("deepseek", "generation", False), ("kimi", "reviewer", False),
])
def test_keep_deepseek_output_for_script_only(
    vendor: str, purpose: str, disable: bool, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import llm_router
    from app.services.llm import OpenAIClient

    requests: list[dict] = []

    def post(self: OpenAIClient, payload: dict) -> dict:
        requests.append(payload)
        if disable and payload.get("thinking") != {"type": "disabled"}:
            return {"content": "", "reasoning_content": "推理耗尽"}
        return {"content": '{"script":"正文"}'}

    monkeypatch.setattr(OpenAIClient, "_post", post)
    slot = {"slot": "model1", "vendor": vendor, "model": "deepseek-flash" if vendor == "deepseek" else "kimi-k2.6"}
    route = llm_router.RouteSnapshot({"model1": slot}, "model1", "model1")
    client = llm_router.RoutedLLM("generation", route, primary="model1", fallback=None, retry=False, purpose=purpose)
    assert client.chat_json([{"role": "user", "content": "写口播"}])["script"] == "正文"
    assert len(requests) == 1
    assert ("thinking" in requests[0]) is disable


def test_repeating_the_opening_or_quoting_punctuation_is_not_progress() -> None:
    for quote in (HEAD[1:], "。"):
        assert watch_problem({**_review(), "payoff_quote": quote}, BODY + HEAD, HEAD)
        review = _review()
        review["watch"]["hold"]["quote"] = quote
        assert watch_problem(review, BODY + HEAD, HEAD)
    for value in ("很好", float("nan"), 6):
        assert watch_problem({**_review(), "attraction_score": value}, BODY, HEAD)
