"""R-266：质量门禁（吸引力降权/开头必过）与「只改开头」重写。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.author_generation import GenerationRun
from app.services import generation_pipeline as pipeline
from app.services.generation_validators import compute_quality_passed

REQUIRED = ("assets", "angles", "blueprint", "writing", "review")


def _run(*, opening: bool | None = True, attraction: float = 3, author: float = 4, logic: bool = True) -> GenerationRun:
    run = GenerationRun(creator_id=1, topic="主题", status="succeeded", quality_passed=True)
    run.final_script_hash = "hash-1"
    stages = {name: {"status": "completed"} for name in REQUIRED}
    if opening is not None:
        stages["opening_check"] = {"status": "completed", "passed": opening}
    run.attempts_json = json.dumps(
        {"stages": stages, "write_count": 1, "review_count": 1, "revision_count": 0}
    )
    run.reviews_json = json.dumps(
        [
            {
                "executed": True,
                "script_hash": "hash-1",
                "logic_passed": logic,
                "hard_issues": [],
                "attraction_score": attraction,
                "author_score": author,
            }
        ]
    )
    return run


def test_attraction_is_diagnostic_only():
    assert compute_quality_passed(_run(opening=True, attraction=3)) is True
    assert compute_quality_passed(_run(opening=True, attraction=1)) is True


def test_opening_check_is_required():
    assert compute_quality_passed(_run(opening=False)) is False
    assert compute_quality_passed(_run(opening=None)) is False


def test_logic_still_blocks():
    assert compute_quality_passed(_run(opening=True, logic=False)) is False


def test_format_rules_do_not_rewrite_or_block_personal_opening():
    script = "大家好，我是小明，今天想聊面试这件事里面很多值得说的细节问题。正文第二句。"
    stage = pipeline.evaluate_opening(script)
    assert stage["passed"]
    assert {item["rule"] for item in stage["warnings"]} >= {"first_too_long", "banned_opener"}


def test_copied_opening_still_blocks():
    head = "投简历被拒后该怎么开口"
    result = pipeline.evaluate_opening(head + "？我有不同想法。", samples=[head])
    assert not result["passed"]
    assert result["issues"][0]["rule"] == "opening_sample_overlap"
