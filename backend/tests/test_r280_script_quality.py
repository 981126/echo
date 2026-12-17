"""R-280 本地取材、质量约束与来源隔离。"""
from __future__ import annotations

import json

import pytest
from conftest import fresh_engine
from sqlalchemy.orm import Session

from app.core.style_profile import build_style_profile
from app.models.platform import Creator
from app.models.video import Transcript, Video
from app.services.generation_validators import GenerationValidationError, extract_numbers, validate_claims
from app.services.opening_checks import evaluate_opening
from app.services.opening_sample import classify_opening, first_sentence


def test_style_counts_punctuation_once_and_preserves_question() -> None:
    profile = build_style_profile(["敢问吗？！“真敢问？”\n我试试! 还没完", "只有文字无法判断"])
    assert profile["sentence_count"] == 4
    assert profile["question_ratio"] == 0.5
    assert profile["exclaim_ratio"] == 0.5
    assert profile["unpunctuated_count"] == 1
    assert build_style_profile(["没有标点"])["question_ratio"] is None
    assert classify_opening(first_sentence("这也行？听我讲。")) == "question"
    assert classify_opening("今天聊聊面试。") != "number"


def test_opening_keywords_only_warn() -> None:
    empty = evaluate_opening("")
    assert not empty["passed"]
    filler = evaluate_opening("今天我们来聊聊面试。希望能够对大家有所帮助。")
    assert not filler["metrics"]["hits"]
    assert filler["warnings"]
    direct = evaluate_opening("面试官问你还有什么想问的。你敢问他，上一个坐这儿的人为什么辞职吗？")
    assert direct["passed"] and not direct["issues"]
    assert not evaluate_opening("面试官问你还有什么想问的。", samples=["面试官问你还有什么想问的"])["passed"]
    quote = "面试官问你还有什么想问的。"
    assert evaluate_opening(quote, samples=[quote], allowed_quotes=[quote])["passed"]
    assert not evaluate_opening(quote + quote, samples=[quote], allowed_quotes=[quote])["passed"]


def test_number_substrings_and_missing_source() -> None:
    with pytest.raises(GenerationValidationError):
        validate_claims({"script": "涨了10元", "claims": []}, asset_kinds={}, online_source_ids=set(), evidence_text="100元")
    with pytest.raises(GenerationValidationError):
        validate_claims({"script": "我试过", "claims": [{"type": "author_experience", "text": "我试过",
                         "evidence_ids": ["input:topic"]}]}, asset_kinds={}, online_source_ids=set(), evidence_text="")


def test_hypothetical_interview_line_is_not_the_authors_experience() -> None:
    example = "假设你每周要把几个表拼成一张。那几句就换成：“我做过一件每周拼表的事，后来改成自动更新。”"

    def check(body: str, title: str = "") -> None:
        validate_claims({"title": title, "script": body, "claims": []}, asset_kinds={},
                        online_source_ids=set(), evidence_text="")

    check(example)
    check("把每句“我做过”后面的话读完。")
    with pytest.raises(GenerationValidationError, match="第一人称经历"):
        check("把每句“我做过”后面的话读完。我做过会计。")
    check("比如你负责对账，你可以说：「我做过自动对账。」")
    check("出门前别背简历，先打开手机录音，只说一句“我叫某某，我做过的某件事是……”，然后立刻关掉。")
    with pytest.raises(GenerationValidationError, match="第一人称经历"):
        check("我先打开手机录音，只说一句“我做过自动对账。”")
    with pytest.raises(GenerationValidationError, match="第一人称经历"):
        check("你打开手机录音，只说一句“我做过自动对账。”我做过报销审核。")
    for body in ("“我做过自动对账。”", "假设你要面试。我做过自动对账。", "我当年说：“我做过自动对账。”",
                 example + "我做过同样的事。", "假设你要面试，我说：“我做过销售。”"):
        with pytest.raises(GenerationValidationError, match="第一人称经历"):
            check(body)
    with pytest.raises(GenerationValidationError, match="第一人称经历"):
        check("正文。", title=example)
    with pytest.raises(GenerationValidationError, match="数字无证据"):
        check(example.replace("自动更新", "每天节约30分钟"))


def test_scenes_are_personal_contiguous_and_isolated() -> None:
    from app.services.author_samples import collect_samples

    with Session(fresh_engine()) as db:
        owner = Creator(kind="owner", name="测试", is_current=True)
        other = Creator(kind="benchmark", name="同行")
        db.add_all([owner, other])
        db.flush()
        for n, (creator, text) in enumerate([
            (owner, "你问我该怎么跟面试官聊？我说你先别着急表态。准备好怎么回答，再把问题抛给他。"),
            (owner, "我有一次出门去买东西。走到一半才发现自己没拿钱，后来回家取钱发现已经关门了。"),
            (owner, "他说这是广告。你问我买不买，我也说不准呀，可千万不要把这件事当作自己的故事。"),
            (other, "你问我这是怎么做到的。其实做法非常容易。请不要把同行的故事当成是自己的经历。"),
        ]):
            db.add(Video(creator_id=creator.id, filename=f"{n}.mp4", title=f"案例{n}", is_ad=n == 2,
                         status="published", transcript=Transcript(corrected_text=text, asr_status="done")))
        db.commit()
        a = collect_samples(db, owner.id, "你问我该怎么回")
        b = collect_samples(db, owner.id, "有一次")
        assert a["samples"][0]["title"] == "案例0"
        assert b["samples"][0]["title"] == "案例1"
        for item in a["samples"] + b["samples"]:
            assert item["title"] in ("案例0", "案例1")
            tr = db.get(Transcript, item["transcript_id"])
            assert tr.corrected_text[item["start_char"]:item["end_char"]] == item["quote"]
        assert all(i["video_id"] != a["samples"][0]["video_id"]
                   for i in collect_samples(db, owner.id, "怎么回", exclude={a["samples"][0]["video_id"]})["samples"])


def test_strict_origin_does_not_trust_client_evidence() -> None:
    from pydantic import ValidationError

    from app.api.drafts import GenerateIn

    source = {"kind": "topic", "source_id": "task:123:0", "angle": "怎么回答"}
    assert GenerateIn.model_validate({"topic": "面试", "origin": source}).origin.angle == "怎么回答"
    for invalid in [{"evidence": {"quotes": ["伪造"]}}, {"source_id": "task:0:1"}, {"angle": " "},
                    {"kind": "review"}, {"kind": "unknown"}]:
        with pytest.raises(ValidationError):
            GenerateIn.model_validate({"topic": "面试", "origin": {**source, **invalid}})
    assert GenerateIn.model_validate({"topic": "面试", "query_source": "原始材料"}).origin is None


def test_direct_demonstration_beats_generic_scene_and_unrelated_examples() -> None:
    from app.services.author_samples import collect_samples

    with Session(fresh_engine()) as db:
        owner = Creator(kind="owner", name="测试", is_current=True)
        db.add(owner)
        db.flush()
        for title, body in (
            ("面试", "面试碰到老乡怎么聊？我跟你说啊，面试这个东西有时候是得靠点运气。"),
            ("进门以后", "自我介绍刚说完，你就坐那儿等别人提问啊？人家要招人干活，你倒是说说你干了什么呀。"),
            ("买菜", "买西瓜怎么挑？你问我，怎么天天都有人来问我怎么挑西瓜？拿起来敲一下听听响。"),
        ):
            db.add(Video(creator_id=owner.id, filename=title + ".mp4", title=title, status="published",
                         transcript=Transcript(corrected_text=body, asr_status="done")))
        db.commit()
        for query in ("面试怎么自我介绍", "从「面试怎么自我介绍」切入，说明需要先判断的条件。"):
            selected = collect_samples(db, owner.id, query)["samples"]
            assert [s["title"] for s in selected] == ["进门以后", "面试"]
        fallback = collect_samples(db, owner.id, "滑雪怎么学")["samples"]
        assert len(fallback) == 1 and "仅场景" in fallback[0]["reason"]


def test_origin_is_resolved_before_creating_a_draft(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from app.models.author_generation import GenerationRun
    from app.models.draft import Draft
    from app.services import draft_flow, opportunity

    with Session(fresh_engine()) as db:
        owner = Creator(kind="owner", name="作者", is_current=True)
        db.add(owner)
        db.commit()
        payload = {"kind": "topic", "source_id": "task:10:0", "angle": "给个反例"}
        with pytest.raises(HTTPException):
            draft_flow.start_generation(db, "原题", origin=payload)
        assert db.query(Draft).count() == 0
        monkeypatch.setattr(opportunity, "resolve_topic_source", lambda _db, cid, sid: {"title": "榜单标题", "id": sid, "creator": cid})
        monkeypatch.setattr(draft_flow, "start_task", lambda *_args: 21)
        _, _, run_id = draft_flow.start_generation(db, "原题", origin=payload)
        run = db.get(GenerationRun, run_id)
        assert run
        origin = json.loads(run.input_context)["origin"]
        assert origin["evidence"] == {"title": "榜单标题", "id": "task:10:0", "creator": owner.id}


def test_spoken_idioms_are_not_unverified_numbers() -> None:
    assert extract_numbers("千万别这么说。万一没回你呢？十有八九是忙。我给你一两句建议。") == []
    assert extract_numbers("本金一千万元，手续费两百元。") == ["一千万元", "两百元"]
    assert extract_numbers("单笔千万级交易") == ["千万"]
    assert extract_numbers("万一一开始就错了呢？月薪一万一。") == ["一万一"]


def test_experience_needs_the_actual_claim_in_the_cited_source() -> None:
    original = "我当年没签这份合同。"
    for text in ("我当年签了这份合同", "我之前开过餐馆", "签这份合同"):
        with pytest.raises(GenerationValidationError, match="经历原话"):
            validate_claims({"script": text, "claims": [{"text": text, "type": "author_experience", "evidence_ids": [1]}]},
                            asset_kinds={1: "experience", 2: "experience"}, online_source_ids=set(), evidence_text=text,
                            experience_quotes={1: [original], 2: [text]})
    validate_claims({"script": original, "claims": [{"text": original[:-1], "type": "author_experience", "evidence_ids": [1]}]},
                    asset_kinds={1: "experience"}, online_source_ids=set(), evidence_text=original, experience_quotes={1: [original]})
