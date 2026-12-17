"""本人五秒估读和未选开头都由本地计算，不需要已发布数据或模型。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from app.services.opening_checks import alternative_openings, opening_pace, opening_preview

if TYPE_CHECKING:
    from app.models.video import Video


def _video(rows: Any, precision: str = "sentence") -> tuple[Video, str]:
    raw = rows if isinstance(rows, str) else json.dumps(rows, ensure_ascii=False)
    transcript = SimpleNamespace(timeline_precision=precision, sentences=raw)
    return cast("Video", SimpleNamespace(transcript=transcript)), "校对后的全文不带时间，不能直接用来估读。"


def _row(start: int, end: int, text: str) -> dict[str, Any]:
    return {"start_ms": start, "end_ms": end, "text": text}


def test_pace_counts_silence_and_partial_sentences_before_five_seconds() -> None:
    corpus = [
        _video([_row(0, 5000, "字" * 10), _row(5000, 9000, "之后的内容不计入。")]),
        _video([_row(1000, 3000, "中文，A b 12！"), _row(4000, 6000, "字" * 12)]),
        _video([_row(0, 7000, "字" * 28)]),
    ]
    assert opening_pace(corpus) == (12, 3)
    assert opening_pace(corpus[:2]) == (20, 0)
    assert opening_pace(corpus + [_video([_row(0, 5000, "字" * 17)])]) == (15, 4)


def test_bad_timelines_and_abnormal_speeds_do_not_inflate_the_sample_count() -> None:
    valid = _video([_row(0, 5000, "字" * 15)])
    invalid = [
        _video("bad json"), _video({}), _video([None]),
        _video([_row(0, 5000, "字" * 25)], "chunk"),
        _video([_row(0, 4999, "字" * 15)]),
        _video([_row(-1, 5000, "字" * 25)]),
        _video([_row(0, 3000, "字" * 10), _row(2900, 6000, "字" * 12)]),
        _video([_row(0, 4000, "字" * 15), _row(6000, 5000, "坏时间")]),
        _video([_row(0, 5000, "字" * 15), _row(5000, 5000, "零时长")]),
        _video([_row(0, 5000, "字" * 100)]), _video([_row(0, 5000, "啊")]),
        _video([{"start_ms": False, "end_ms": 5000, "text": "字" * 15}]),
        _video([{"start_ms": 0, "end_ms": 5000, "text": 1234567890}]),
    ]
    assert opening_pace([]) == (20, 0)
    assert opening_pace([valid, valid, *invalid]) == (20, 0)


def test_preview_preserves_punctuation_and_reports_the_budget_even_on_short_text() -> None:
    assert opening_preview("他说：“A 组，3 人？！”然后呢？", (6, 4)) == {
        "text": "他说：“A 组，3 人？！”", "characters": 6, "sample_count": 4,
    }
    assert opening_preview("试一试，后面再聊。", (3, 4))["text"] == "试一试"
    assert opening_preview("一句话。", (20, 0)) == {"text": "一句话。", "characters": 20, "sample_count": 0}
    assert opening_preview("", (20, 0))["text"] == ""


def test_alternatives_remove_actual_opening_sample_copies_and_near_duplicates() -> None:
    script = "面试官没看你的简历。你怎么接这句话？"
    first = "你先听听这句话哪儿不对。"
    second = "部门里，究竟谁最怕你离开？"
    raw = [
        None, {"text": first}, "", "……", "说" * 61, "面试官没看，你的简历！",
        "面试官没看过你的简历。", "话说回来，你该怎么拒绝？", "  " + first + " ",
        "你先听听这句话哪儿不对呀。", second, "再好的项目，能分到你手里吗？",
    ]
    assert alternative_openings(raw, script, ["话说回来你该怎么"]) == [first, second]
    assert alternative_openings(["话说回来你该怎么做？"], script, ["话说回来你该怎"]) == ["话说回来你该怎么做？"]
    assert alternative_openings(first, script, []) == []
