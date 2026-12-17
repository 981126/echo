"""R-283 精简写稿格式与可核验的本人样本。"""

import pytest

from app.services import generation_pipeline as pipeline
from app.services.generation_validators import GenerationValidationError, validate_claims


def test_spoken_response_only_accepts_real_text_or_a_single_question() -> None:
    body = "你一请假，全公司都在找你。你一面试，怎么又成打杂的了？"
    assert pipeline._spoken_response("  " + body + "\n") == {"script": body}
    assert pipeline._spoken_response('{"script":"' + body + '","claims":["不可信"]}') == {"script": body}
    assert pipeline._spoken_response('{"questions":["你当时怎么处理的？"]}') == {"questions": ["你当时怎么处理的？"]}
    for invalid in ('', '{}', '{"script":"还没写完', '["稿子"]', '```json\n{"script":', '{"script":null}', "标题：日常工作"):
        with pytest.raises(GenerationValidationError):
            pipeline._spoken_response(invalid)


def test_samples_sent_to_writer_are_distinct_and_bounded() -> None:
    a = {"video_id": 1, "quote": "平时谁找你来着？" * 20}
    b = {"video_id": 2, "quote": "自己动手做一次就明白了。" * 15}
    c = {"video_id": 3, "quote": "重新检查到底是哪一行。" * 12}
    assert pipeline._voice_samples([a, {**a, "video_id": 4}], [b, c]) == [a, b]
    assert pipeline._voice_samples([a], [{**c, "video_id": 1}, b]) == [a, b]
    assert pipeline._voice_samples([], [{**c, "quote": "甲" * 521}, a]) == [a]
    assert pipeline._voice_samples([], []) == []


@pytest.mark.parametrize("line", ["我以前在公司负责给大家报销。", "上周我面试的时候，面试官当场就约了二面。"])
def test_no_unverified_autobiography(line: str) -> None:
    with pytest.raises(GenerationValidationError, match="经历"):
        validate_claims({"script": line, "claims": []}, asset_kinds={}, online_source_ids=set(), evidence_text="")


def test_measured_improvement_needs_evidence_even_in_chinese_numerals() -> None:
    with pytest.raises(GenerationValidationError, match="数字"):
        validate_claims(
            {"script": "报销从每月人均跑三趟，降到一趟。", "claims": []},
            asset_kinds={}, online_source_ids=set(), evidence_text="我负责整理报销单。",
        )
    validate_claims(
        {"script": "你愿不愿意再跑一趟？", "claims": []},
        asset_kinds={}, online_source_ids=set(), evidence_text="",
    )


def test_example_with_a_quoted_requirement_is_not_a_personal_claim() -> None:
    example = "比如岗位写“对接”，你就说“我做过一次对接，对方改时间，我重新约了地方”。"
    validate_claims({"script": example, "claims": []}, asset_kinds={}, online_source_ids=set(), evidence_text="")
    with pytest.raises(GenerationValidationError, match="经历"):
        validate_claims(
            {"script": example + "我做过销售。", "claims": []},
            asset_kinds={}, online_source_ids=set(), evidence_text="",
        )
