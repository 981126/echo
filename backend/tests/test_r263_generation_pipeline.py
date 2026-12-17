"""R-263：作者资产证据、生成阶段与真实质量门禁。"""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import pytest
from conftest import fresh_engine
from sqlalchemy.orm import Session, sessionmaker

from app.models.author_generation import AuthorAsset, GenerationRun
from app.models.draft import Draft
from app.models.platform import Creator
from app.models.video import Transcript, Video
from app.services import generation_pipeline as pipeline
from app.services import llm_router
from app.services.author_assets import (
    content_hash,
    extract_assets_from_videos,
    resolve_evidence,
    retrieve_author_assets,
)
from app.services.generation_validators import (
    GenerationValidationError,
    compute_quality_passed,
    extract_numbers,
    validate_angles,
    validate_blueprint,
    validate_claims,
)
from app.services.llm import LLMError


@pytest.fixture()
def db():
    engine = fresh_engine()
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    yield session
    session.close()


def _owner(db) -> Creator:
    owner = Creator(kind="owner", name="作者", is_current=True)
    db.add(owner)
    db.commit()
    db.refresh(owner)
    return owner


def _video(db, owner: Creator, text: str, title: str = "原文") -> Video:
    video = Video(creator_id=owner.id, filename=f"{title}-{text[:4]}.mp4", title=title)
    db.add(video)
    db.flush()
    db.add(Transcript(video_id=video.id, transcript_text=text, corrected_text=text))
    db.commit()
    db.refresh(video)
    return video


def _asset(db, owner: Creator, video: Video, content: str, quote: str, kind: str = "viewpoint") -> AuthorAsset:
    transcript = video.transcript
    assert transcript is not None
    text = transcript.corrected_text or transcript.transcript_text
    start = text.index(quote)
    asset = AuthorAsset(
        creator_id=owner.id,
        asset_kind=kind,
        source_kind="asr",
        source_id=f"video:{video.id}",
        content=content,
        evidence_refs=json.dumps([
            {
                "video_id": video.id,
                "transcript_id": transcript.id,
                "start_char": start,
                "end_char": start + len(quote),
                "quote": quote,
            }
        ], ensure_ascii=False),
        content_hash=content_hash(owner.id, kind, content),
        status="active",
        quality_score=0.8,
    )
    db.add(asset)
    db.commit()
    return asset


def test_asset_quote_is_exact_and_cross_creator_is_rejected(db):
    owner = _owner(db)
    other = Creator(kind="owner", name="别人", is_current=False)
    db.add(other)
    db.commit()
    video = _video(db, owner, "我认为慢就是快，但只适用于长期积累。")
    transcripts = {video.id: (video.transcript, video.transcript.corrected_text)}
    refs = resolve_evidence(
        [{"video_id": video.id, "quote": "只适用于长期积累"}],
        transcripts,
    )
    assert refs[0]["start_char"] == 9
    assert resolve_evidence([{"video_id": video.id, "quote": "一年赚一百万"}], transcripts) == []
    asset = _asset(db, owner, video, "慢就是快只适合长期积累", "只适用于长期积累")
    asset.creator_id = other.id
    assert retrieve_author_assets(db, owner.id, "长期积累") == []


def test_asset_extraction_stores_only_verified_quotes(db):
    owner = _owner(db)
    video = _video(db, owner, "我去年换了三次工作，最后学会先确认目标。")

    class _Client:
        def chat_json(self, *_args, **_kwargs):
            return {
                "assets": [
                    {
                        "asset_kind": "experience",
                        "content": "作者换过三次工作",
                        "context": {},
                        "evidence": [{"video_id": video.id, "quote": "我去年换了三次工作"}],
                    },
                    {
                        "asset_kind": "experience",
                        "content": "作者月入十万",
                        "context": {},
                        "evidence": [{"video_id": video.id, "quote": "我月入十万"}],
                    },
                ]
            }

    result = extract_assets_from_videos(db, [video], llm=_Client())
    assert result == {"created": 1, "rejected": 1}
    row = db.query(AuthorAsset).one()
    assert row.status == "active"
    assert "三次" in row.evidence_refs


_TOPIC = "投简历总是被拒，怎么改"
_SCRIPT = "投简历一直被拒。你把同一个岗位的要求拿出来，和原稿对一遍。先确定目标，再检查必要条件。"
_PITCH = "别忙着重新排版，先看用人方要什么，再对照简历。"
_QUESTIONS = ["这篇内容最希望读者采取什么行动？"]


class _Responses:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.prompts: dict[str, str] = {}
        self.pitch: dict[str, Any] = {"candidates": [{"stance": _PITCH}]}
        self.body = _SCRIPT
        self.fail_review = False
        self.review: dict[str, Any] = {
            "logic_passed": True, "hard_issues": [], "attraction_score": 4, "author_score": 4, "issues": [],
            "title": "先确认目标", "cover_text": "别急着选", "shells": {},
            "claims": [{"text": "先确定目标", "type": "opinion", "evidence_ids": []}],
            "edits": [
                {"quote": "投简历一直被拒。", "replacement": "投了四十多份简历。", "reason": "补数字"},
                {"quote": "投简历一直被拒。", "replacement": "简历又被拒了？", "reason": "换个开场"},
            ],
            "watch": {
                k: {"quote": v, "score": 4, "reason": "用岗位要求对照原稿，具体回答投递问题"}
                for k, v in {"first5": "投简历一直被拒。", "hold": "对一遍。",
                             "follow": "和原稿对一遍", "response": "投简历一直被拒。"}.items()
            },
            "promise_quote": "投简历一直被拒。", "payoff_quote": "先确定目标，再检查必要条件。",
        }


@pytest.fixture()
def responses(monkeypatch: pytest.MonkeyPatch) -> _Responses:
    answers = _Responses()

    class _Client:
        def __init__(self, _feature: str, _route: Any, *, primary: str, fallback: str | None,
                     purpose: str, retry: bool) -> None:
            assert retry is False and fallback is None
            self.purpose = purpose
            self.primary = self.used_slot = primary
            self.used_vendor = "fake"
            self.used_model = "model-x"
            self.degraded = False

        def routing(self) -> dict[str, Any]:
            return {"used": self.used_model, "degraded": False}

        def chat_json(self, messages: list[dict[str, str]], **_kwargs: Any) -> dict[str, Any]:
            key = "review" if self.purpose == "reviewer" else "pitch"
            answers.calls.append(key)
            answers.prompts[key] = messages[1]["content"]
            if key == "review" and answers.fail_review:
                raise LLMError("评审超时")
            return deepcopy(answers.review if key == "review" else answers.pitch)

        def chat(self, messages: list[dict[str, str]], **_kwargs: Any) -> str:
            assert self.purpose == "writer"
            answers.calls.append("writing")
            answers.prompts["writing"] = messages[1]["content"]
            return answers.body

    monkeypatch.setattr(llm_router, "RoutedLLM", _Client)
    return answers


@pytest.fixture()
def draft(db: Session) -> Draft:
    item = Draft(creator_id=_owner(db).id, title=_TOPIC, script=pipeline.GENERATION_PLACEHOLDER, source="ai")
    db.add(item)
    db.commit()
    return item


def _run(db: Session, draft: Draft, topic: str = _TOPIC, **context: Any) -> GenerationRun:
    assert draft.creator_id is not None
    return pipeline.create_generation_run(
        db, creator_id=draft.creator_id, draft_id=draft.id, topic=topic, context=context,
    )


@pytest.mark.parametrize("wrapped", [False, True])
def test_pitch_spoken_review_protocol(db: Session, draft: Draft, responses: _Responses, wrapped: bool) -> None:
    if wrapped:
        responses.body = json.dumps({"script": _SCRIPT, "title": "写稿者不决定标题", "claims": []})
    run = _run(db, draft)
    assert pipeline.run_generation_pipeline(db, run, draft)["status"] == "succeeded"
    assert responses.calls == ["pitch", "writing", "review"]
    assert _PITCH in responses.prompts["writing"] and _SCRIPT in responses.prompts["review"]
    assert draft.script == _SCRIPT and draft.title == responses.review["title"]
    assert run.quality_passed is True and compute_quality_passed(run)
    assert [edit["replacement"] for edit in json.loads(run.reviews_json)[-1]["edits"]] == ["简历又被拒了？"]
    assert not json.loads(run.blueprint_json) and not json.loads(run.angles_json)
    trace = json.loads(run.model_trace_json)
    assert {k: v["prompt_key"] for k, v in trace.items()} == {
        "pitch": "creator_decision", "writing": "creator_voice", "review": "creator_audit",
    }
    attempts = json.loads(run.attempts_json)
    assert attempts["composition_version"] == "R-284"
    assert not {"angles", "blueprint"}.intersection(attempts["stages"])
    assert attempts["stages"]["opening_check"]["preview"]["text"].startswith("投简历")
    pitch = json.loads(run.evidence_json)["pitch"]
    assert pitch["text"] == _PITCH and pitch["source"]
    assert json.loads(draft.quality)["passed"] is True
    assert "rounds" not in json.loads(draft.quality)


def test_pitch_questions_stop_before_writing(db: Session, draft: Draft, responses: _Responses) -> None:
    responses.pitch = {"questions": _QUESTIONS}
    run = _run(db, draft)
    result = pipeline.run_generation_pipeline(db, run, draft)
    assert result["status"] == "needs_input" and result["questions"] == _QUESTIONS
    assert responses.calls == ["pitch"] and not run.quality_passed
    assert json.loads(run.reviews_json) == [] and draft.script == ""


@pytest.mark.parametrize("body", ["", '{"script":"不完整', '{"title":"只有标题"}'])
def test_invalid_or_incomplete_spoken_response_never_becomes_a_draft(
    db: Session, draft: Draft, responses: _Responses, body: str,
) -> None:
    from app.services import draft_flow

    responses.body = body
    run = _run(db, draft)
    try:
        draft_flow.generation_task(db, {"draft_id": draft.id, "run_id": run.id})
    except (GenerationValidationError, LLMError):
        pass
    assert run.status in {"failed", "needs_review"} and not run.quality_passed
    assert responses.calls == ["pitch", "writing"] and draft.script == ""
    assert not json.loads(run.draft_json).get("script")


def test_review_only_requires_verified_writer_and_keeps_author_title(
    db: Session, draft: Draft, responses: _Responses,
) -> None:
    run = _run(db, draft)
    assert pipeline.run_generation_pipeline(db, run, draft)["status"] == "succeeded"
    draft.title = "给求职者的建议"
    db.commit()
    assert not pipeline.generation_run_payload(run, draft)["quality_passed"]
    next_run = _run(db, draft, parent_run_id=run.id, review_only=True)
    assert pipeline.run_generation_pipeline(db, next_run, draft)["status"] == "succeeded"
    assert draft.title == "给求职者的建议"
    assert responses.calls == ["pitch", "writing", "review", "review"]
    assert json.loads(next_run.attempts_json)["write_count"] == 0
    assert not compute_quality_passed(next_run)
    assert compute_quality_passed(next_run, verified_parent_id=run.id)
    assert not compute_quality_passed(next_run, verified_parent_id=run.id + 1)


def test_review_only_rejects_forged_writer_chain(db: Session, draft: Draft) -> None:
    fake = _run(db, draft)
    fake.status = "succeeded"
    fake.quality_passed = True
    fake.draft_json = json.dumps({"script": _SCRIPT})
    fake.attempts_json = json.dumps({"composition_version": "R-283", "write_count": 1, "stages": {}})
    draft.script = _SCRIPT
    db.commit()
    assert not pipeline.generation_run_payload(fake, draft)["can_review"]
    assert not compute_quality_passed(fake)


@pytest.mark.parametrize("fresh", [False, True])
def test_review_retry_reuses_saved_body_without_pitch_or_write(
    db: Session, draft: Draft, responses: _Responses, fresh: bool,
) -> None:
    from app.services import draft_flow

    if not fresh:
        draft.title, draft.script = "作者标题", "作者修改过的正文。"
        db.commit()
    responses.fail_review = True
    failed = _run(db, draft)
    with pytest.raises(LLMError, match="评审超时"):
        draft_flow.generation_task(db, {"draft_id": draft.id, "run_id": failed.id})
    assert failed.stage == "review" and failed.status == "failed"
    assert json.loads(failed.draft_json)["script"] == _SCRIPT
    if fresh:
        assert draft.script == _SCRIPT
        assert not json.loads(draft.quality)["passed"] and not json.loads(draft.quality)["review_executed"]
    else:
        assert draft.title == "作者标题" and draft.script == "作者修改过的正文。"
    responses.fail_review = False
    retry = _run(db, draft, parent_run_id=failed.id, retry=True)
    assert pipeline.run_generation_pipeline(db, retry, draft)["status"] == "succeeded"
    assert responses.calls == ["pitch", "writing", "review", "review"]
    assert draft.script == _SCRIPT


def test_origin_skips_pitch_and_requires_real_angle_and_experiment_quotes(
    db: Session, draft: Draft, responses: _Responses,
) -> None:
    origin = {"kind": "review", "source_id": "5", "angle": "先确认目标", "experiment": "用投简历的场景开头"}
    request = _run(db, draft, origin=origin)
    assert pipeline.run_generation_pipeline(db, request, draft)["status"] == "needs_review"
    assert "讲法" in request.error

    responses.review.update(angle_quote="先确定目标", experiment_quote="正文里没有这句")
    bad_experiment = _run(db, draft, origin=origin)
    assert pipeline.run_generation_pipeline(db, bad_experiment, draft)["status"] == "needs_review"
    assert "待验证改动" in bad_experiment.error

    responses.review["experiment_quote"] = "投简历一直被拒。"
    aligned = _run(db, draft, origin=origin)
    assert pipeline.run_generation_pipeline(db, aligned, draft)["status"] == "succeeded"
    assert responses.calls == ["writing", "review"] * 3
    for prompt in responses.prompts.values():
        assert origin["angle"] in prompt and origin["experiment"] in prompt
    assert json.loads(aligned.evidence_json)["pitch"]["text"] == origin["angle"]
    assert "pitch" not in json.loads(aligned.model_trace_json)


@pytest.mark.parametrize("missing_claims", [True, False])
def test_missing_claims_and_fabricated_achievement_never_pass(
    db: Session, draft: Draft, responses: _Responses, missing_claims: bool,
) -> None:
    if missing_claims:
        del responses.review["claims"]
    else:
        responses.body += "我之前在深圳找工作的时候被拒过。"
        responses.review["claims"] = []
    run = _run(db, draft)
    assert pipeline.run_generation_pipeline(db, run, draft)["status"] == "needs_review"
    assert not compute_quality_passed(run)
    assert json.loads(run.attempts_json)["stages"].get("facts", {}).get("status") != "completed"
    assert responses.calls == ["pitch", "writing", "review"]


def test_fix_unverified_number_then_review_without_rewriting(
    db: Session, draft: Draft, responses: _Responses,
) -> None:
    responses.body += "成本是999元。"
    incomplete = _run(db, draft)
    assert pipeline.run_generation_pipeline(db, incomplete, draft)["status"] == "needs_review"
    assert pipeline.generation_run_payload(incomplete, draft)["can_review"]
    assert json.loads(incomplete.attempts_json)["stages"].get("facts", {}).get("status") != "completed"
    draft.script = _SCRIPT
    db.commit()
    repaired = _run(db, draft, parent_run_id=incomplete.id, review_only=True)
    assert pipeline.run_generation_pipeline(db, repaired, draft)["status"] == "succeeded"
    assert responses.calls == ["pitch", "writing", "review", "review"]
    assert json.loads(repaired.attempts_json)["stages"]["facts"]["status"] == "completed"


def test_low_author_score_keeps_candidate_and_does_not_overwrite(
    db: Session, draft: Draft, responses: _Responses,
) -> None:
    draft.script = "作者自己的稿子。"
    db.commit()
    responses.review["author_score"] = 3
    weak = _run(db, draft)
    assert pipeline.run_generation_pipeline(db, weak, draft)["status"] == "needs_review"
    assert not compute_quality_passed(weak)
    assert draft.script == "作者自己的稿子。"
    assert pipeline.generation_run_payload(weak, draft)["candidate"]["script"] == responses.body


def test_concurrent_edit_keeps_the_candidate_separate(db: Session, draft: Draft, responses: _Responses) -> None:
    race = _run(db, draft)
    draft.script = "作者已经修改正文。"
    db.commit()
    assert pipeline.run_generation_pipeline(db, race, draft)["status"] == "needs_review"
    assert draft.script == "作者已经修改正文。"
    assert pipeline.generation_run_payload(race, draft)["candidate"]["script"] == responses.body


def test_rework_sends_old_wording_only_to_writer_and_shares_original_voice(
    db: Session, draft: Draft, responses: _Responses,
) -> None:
    original = "自我介绍刚讲完你就坐那儿等着被问？你都知道对方要招人，你干过什么活儿你得说呀。"
    video = _video(db, db.query(Creator).one(), original)
    video.status = "published"
    db.commit()
    rework = _run(db, draft, "面试怎么自我介绍", rework={"excerpts": [{"kind": "current", "quote": "旧稿待改。"}]})
    assert pipeline.run_generation_pipeline(db, rework, draft)["status"] == "succeeded"
    writing, review = responses.prompts["writing"], responses.prompts["review"]
    assert "旧稿待改。" in writing and "旧稿待改。" not in review
    assert "本题口播提醒" not in writing
    assert original in writing and original in review and original in responses.prompts["pitch"]


def test_verified_experience_can_be_quoted_only_once(
    db: Session, draft: Draft, responses: _Responses, monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = db.query(Creator).one()
    experience = "我之前在深圳找工作的时候被拒过。"
    source = _video(db, owner, experience, "找工作")
    source.status = "published"
    asset = _asset(db, owner, source, experience, experience, kind="experience")
    monkeypatch.setattr(pipeline, "retrieve_author_assets", lambda *a, **kw: [
        {"id": asset.id, "kind": "experience", "context": "", "evidence_refs": [{"quote": experience}]}
    ])
    monkeypatch.setattr(pipeline, "script_references", lambda *a, **kw: [
        {"focus": "finish_rate", "quote": experience, "video_id": source.id, "title": source.title}
    ])
    responses.review["claims"].append({"type": "author_experience", "text": experience, "evidence_ids": [asset.id]})
    for copies, status in [(1, "succeeded"), (2, "needs_review")]:
        responses.body = _SCRIPT + experience * copies
        checked = _run(db, draft, "找工作")
        assert pipeline.run_generation_pipeline(db, checked, draft)["status"] == status
    assert draft.script == _SCRIPT + experience


def _legacy_angle_run(db: Session, draft: Draft, monkeypatch: pytest.MonkeyPatch, **patch: Any) -> GenerationRun:
    from app.services import draft_flow

    draft.script = "作者已有的稿子。"
    angle = _angle("a1", "对照岗位的硬要求再修改简历", title="先确认目标", audience="投简历的人",
                   hook="为什么常见建议会失效", reasoning=["先确定目标", "再检查必要条件"], **patch)
    angle["total_score"] = sum(angle[k] for k in ("author_fit", "evidence_fit", "audience_value", "distinctiveness"))
    old = GenerationRun(
        creator_id=draft.creator_id, draft_id=draft.id, topic=_TOPIC, status="succeeded",
        angles_json=json.dumps([angle]), draft_json=json.dumps({"script": draft.script}),
        blueprint_json=json.dumps({
            "goal": "做出符合目标的选择", "audience": angle["audience"], "core_promise": angle["promise"],
            "hook": {"text": angle["hook"], "payoff": "第一步", "alternatives": ["他怎么又没理你？", "换份简历有用吗？"]},
            "reasoning_steps": [{"claim": "先确定目标", "claim_type": "opinion", "evidence_ids": [],
                                 "inference": "目标决定必要条件", "limitations": "目标变化时结论变化"}],
            "actions": [{"precondition": "明确目标", "action": "检查必要条件", "expected_result": "排除不可行建议"}],
            "ending": "回扣目标",
        }),
        model_trace_json=json.dumps({"writing": {"prompt_key": "creator_script", "used": "legacy-model"}}),
        attempts_json=json.dumps({
            "write_count": 1,
            "stages": {s: {"status": "completed"} for s in ("assets", "angles", "blueprint", "writing")},
        }),
    )
    db.add(old)
    db.commit()
    monkeypatch.setattr(draft_flow, "start_task", lambda *_args: 42)
    _, run_id = draft_flow.start_rework(db, draft.id, angle_id="a1")
    return db.query(GenerationRun).filter_by(id=run_id).one()


@pytest.mark.parametrize("questions", [False, True])
def test_legacy_angle_skips_pitch_and_respects_writer_questions(
    db: Session, draft: Draft, responses: _Responses, monkeypatch: pytest.MonkeyPatch, questions: bool,
) -> None:
    run = _legacy_angle_run(db, draft, monkeypatch)
    if questions:
        responses.body = json.dumps({"questions": _QUESTIONS})
    responses.review["angle_quote"] = "先确定目标"
    result = pipeline.run_generation_pipeline(db, run, draft, selected_angle_id="a1")
    assert "对照岗位的硬要求再修改简历" in responses.prompts["writing"]
    if questions:
        assert result["status"] == "needs_input" and result["questions"] == _QUESTIONS
        assert responses.calls == ["writing"] and draft.script == "作者已有的稿子。"
    else:
        assert result["status"] == "succeeded" and responses.calls == ["writing", "review"]
        assert "对照岗位的硬要求再修改简历" in responses.prompts["review"]
        assert draft.script == _SCRIPT


def test_legacy_angle_skips_pitch_and_still_requires_its_original_evidence(
    db: Session, draft: Draft, responses: _Responses, monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = _legacy_angle_run(db, draft, monkeypatch, required_asset_ids=[9999], claim_type="author_experience")
    result = pipeline.run_generation_pipeline(db, run, draft, selected_angle_id="a1")
    assert result["status"] in {"needs_input", "needs_review"} and not run.quality_passed
    assert not responses.calls and draft.script == "作者已有的稿子。"


def test_review_failure_never_passes(db: Session) -> None:
    owner = _owner(db)
    run = GenerationRun(creator_id=owner.id, topic="主题", status="succeeded", quality_passed=True)
    assert compute_quality_passed(run) is False

    class _Client:
        def chat_json(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
            raise LLMError("评审未执行")

    with pytest.raises(LLMError, match="评审未执行"):
        pipeline._call_model(db, run, client=_Client(), stage="review", prompt_key="creator_check", user="x")
    assert not compute_quality_passed(run)


def test_fabricated_experience_and_number_are_rejected():
    data = {
        "title": "我的经历",
        "cover_text": "三个月",
        "script": "我试过三个月，收入翻了一倍。",
        "claims": [{"text": "我试过三个月", "type": "author_experience", "evidence_ids": ["online:1"]}],
    }
    with pytest.raises(GenerationValidationError):
        validate_claims(data, asset_kinds={}, online_source_ids={"online:1"}, evidence_text="外部数字三个月")


def test_final_hash_change_invalidates_old_review():
    run = GenerationRun(creator_id=1, topic="主题", status="succeeded", quality_passed=True)
    run.attempts_json = json.dumps({
        "stages": {name: {"status": "completed"} for name in ("assets", "angles", "blueprint", "writing", "review")},
        "write_count": 1, "review_count": 1, "revision_count": 0,
    })
    run.final_script_hash = "new-hash"
    run.reviews_json = json.dumps([{
        "executed": True, "script_hash": "old-hash", "logic_passed": True,
        "hard_issues": [], "attraction_score": 5, "author_score": 5,
    }])
    assert compute_quality_passed(run) is False


def test_daily_generation_needs_input_does_not_stay_running(db, monkeypatch):
    from app.services import draft_status

    _owner(db)
    monkeypatch.setattr(
        pipeline,
        "run_generation_pipeline",
        lambda *_args, **_kwargs: {"status": "needs_input", "message": "缺少关键目标"},
    )
    with pytest.raises(GenerationValidationError):
        pipeline.generate_author_draft(db, "缺信息的主题")
    draft = db.query(Draft).one()
    state = draft_status.read(db, draft.id)
    assert state is not None and state["state"] == "failed"
    assert "缺少关键目标" in state["note"]


def test_vague_quantity_is_not_treated_as_fabricated_precision():
    data = {
        "title": "先确定关键任务",
        "cover_text": "别贪多",
        "script": "先确定一两个关键任务，再逐个推进。",
        "claims": [{"text": "先确定一两个关键任务", "type": "opinion", "evidence_ids": []}],
    }
    validate_claims(data, asset_kinds={}, online_source_ids=set(), evidence_text="")
    assert extract_numbers(data["script"]) == []


def _angle(angle_id: str, promise: str, **patch):
    data = {
        "angle_id": angle_id,
        "title": promise,
        "audience": "受众",
        "promise": promise,
        "hook": "问题",
        "reasoning": ["一步"],
        "required_asset_ids": [],
        "external_source_ids": [],
        "claim_type": "inference",
        "author_fit": 20,
        "evidence_fit": 20,
        "audience_value": 20,
        "distinctiveness": 20,
        "risk": "",
    }
    data.update(patch)
    return data


def test_angle_threshold_duplicates_and_personal_evidence():
    accepted, rejected, _questions = validate_angles(
        {"angles": [_angle("a1", "同一承诺"), _angle("a2", "同一承诺"), _angle("a3", "低分", author_fit=1)]},
        asset_ids=set(), asset_kinds={}, online_source_ids=set(),
    )
    assert len(accepted) == 1
    assert len(rejected) == 2
    _accepted, rejected, _questions = validate_angles(
        {"angles": [_angle("a4", "我的真实经历", claim_type="author_experience")]},
        asset_ids=set(), asset_kinds={}, online_source_ids=set(),
    )
    assert "个人经历角度没有作者经历资产" in rejected[0]["reject_reasons"]


def test_blueprint_requires_action_preconditions_and_known_evidence():
    angle = _angle("a1", "唯一承诺")
    with pytest.raises(GenerationValidationError):
        validate_blueprint(
            {
                "goal": "目标",
                "audience": "受众",
                "core_promise": "唯一承诺",
                "hook": {"text": "开头", "payoff": "第一步"},
                "reasoning_steps": [{"claim": "结论", "claim_type": "opinion", "evidence_ids": [], "inference": "关系", "limitations": "边界"}],
                "actions": [{"precondition": "", "action": "行动", "expected_result": "结果"}],
                "ending": "回扣",
            },
            angle=angle,
            asset_ids=set(),
            online_source_ids=set(),
        )


def test_numbers_need_evidence_but_simple_calculation_is_allowed():
    data = {
        "title": "预算是多少",
        "cover_text": "四百元",
        "script": "两项各二百元，合计四百元。",
        "claims": [{"text": "合计四百元", "type": "inference", "evidence_ids": ["input:topic"]}],
    }
    validate_claims(
        data,
        asset_kinds={},
        online_source_ids=set(),
        evidence_text="两项各二百元，200+200=400；四百元",
    )
    data["script"] = "花了三百元。"
    data["claims"] = [{"text": "花了三百元", "type": "inference", "evidence_ids": ["input:topic"]}]
    with pytest.raises(GenerationValidationError):
        validate_claims(data, asset_kinds={}, online_source_ids=set(), evidence_text="200+200=400")


def test_attraction_or_author_score_below_four_cannot_pass():
    run = GenerationRun(creator_id=1, topic="主题", status="succeeded")
    run.attempts_json = json.dumps({
        "stages": {name: {"status": "completed"} for name in ("assets", "angles", "blueprint", "writing", "review")},
        "write_count": 1,
        "review_count": 1,
        "revision_count": 0,
    })
    run.final_script_hash = "hash"
    run.reviews_json = json.dumps([{
        "executed": True,
        "script_hash": "hash",
        "logic_passed": True,
        "hard_issues": [],
        "attraction_score": 3.9,
        "author_score": 5,
    }])
    assert compute_quality_passed(run) is False


def test_missing_inference_evidence_defaults_to_author_input():
    raw = {
        "goal": "目标",
        "audience": "受众",
        "core_promise": "唯一承诺",
        "hook": {"text": "开头", "payoff": "第一步"},
        "reasoning_steps": [{
            "claim": "推理结论",
            "claim_type": "inference",
            "evidence_ids": None,
            "inference": "由本次输入约束推出",
            "limitations": "输入变化时结论变化",
        }],
        "actions": [{"precondition": "前提", "action": "行动", "expected_result": "结果"}],
        "ending": "回扣",
    }
    normalized = validate_blueprint(raw, angle=_angle("a1", "唯一承诺"), asset_ids=set(), online_source_ids=set())
    assert normalized["reasoning_steps"][0]["evidence_ids"] == ["input:topic"]
    draft = {
        "title": "标题",
        "cover_text": "封面",
        "script": "这是由当前约束得出的推理结论。",
        "claims": [{"text": "推理结论", "type": "inference", "evidence_ids": None}],
    }
    validate_claims(draft, asset_kinds={}, online_source_ids=set(), evidence_text="")
    assert draft["claims"][0]["evidence_ids"] == ["input:topic"]


def test_hard_review_issue_must_quote_real_script_text():
    raw = {
        "logic_passed": False,
        "hard_issues": [{"quote": "不存在的原句", "problem": "凭空挑错", "fix": "修改"}],
        "attraction_score": 4,
        "author_score": 4,
        "issues": [],
    }
    with pytest.raises(GenerationValidationError, match="原句不存在"):
        pipeline._review_shape(raw, "hash", "正文确实存在的前提")
    raw["hard_issues"][0]["quote"] = "正文确实存在的前提"
    review = pipeline._review_shape(raw, "hash", "正文确实存在的前提")
    assert review["hard_issues"][0]["quote"] == "正文确实存在的前提"


def test_contract_normalization_preserves_hard_rules():
    draft = {
        "title": "月薪一万块怎么存",
        "cover_text": "先算清楚",
        "script": "月薪一万块，先确定储蓄比例。",
        "claims": [{"text": "先确定储蓄比例。", "type": "personal_opinion", "evidence_ids": []}],
    }
    validate_claims(draft, asset_kinds={}, online_source_ids=set(), evidence_text="月薪一万")
    assert draft["claims"][0]["type"] == "opinion"
    draft["claims"] = [{"text": "不存在的句子", "type": "opinion", "evidence_ids": []}]
    with pytest.raises(GenerationValidationError):
        validate_claims(draft, asset_kinds={}, online_source_ids=set(), evidence_text="月薪一万")


def test_calculation_in_script_is_traceable():
    draft = {
        "title": "七天样本",
        "cover_text": "140张",
        "script": "每天20张，7×20=140，就是140张。",
        "claims": [{"text": "140张", "type": "inference", "evidence_ids": []}],
    }
    validate_claims(draft, asset_kinds={}, online_source_ids=set(), evidence_text="")


def test_programmatic_style_assets_have_real_multi_document_evidence(db):
    from app.services.author_assets import build_programmatic_style_assets, validate_asset_evidence

    owner = _owner(db)
    first = _video(db, owner, "为什么工作总是做不完？先只保一件。", "结构一")
    second = _video(db, owner, "别贪多，先把这件事做完。", "结构二")
    created = build_programmatic_style_assets(db, owner.id, [first, second])
    assert created == 2
    rows = db.query(AuthorAsset).all()
    assert {row.asset_kind for row in rows} == {"structure", "expression"}
    assert all(row.status == "active" for row in rows)
    assert all(validate_asset_evidence(db, row) for row in rows)
    assert all(len(json.loads(row.evidence_refs)) >= 2 for row in rows)


@pytest.mark.parametrize("has_answer", [True, False])
def test_pitch_question_must_be_answered_in_the_script(
    db: Session, draft: Draft, responses: _Responses, has_answer: bool,
) -> None:
    candidate = responses.pitch["candidates"][0]
    candidate.update(question="究竟先看什么？", answer="确认目标和必要条件。")
    responses.review["answer_quote"] = "先确定目标，再检查必要条件。" if has_answer else "究竟先看什么？"
    run = _run(db, draft)
    result = pipeline.run_generation_pipeline(db, run, draft)
    assert candidate["answer"] in responses.prompts["writing"]
    assert candidate["question"] in responses.prompts["review"]
    assert candidate["answer"] not in responses.prompts["review"]
    assert result["status"] == ("succeeded" if has_answer else "needs_review")
    if not has_answer:
        assert "追问" in result["message"]


def test_published_snapshot_preserves_related_author_edit(db: Session, draft: Draft) -> None:
    from app.models.draft_version import DraftVersion
    from app.services.creator_voice import matching_edit

    draft.status = "done"
    draft.script = "做完自我介绍，别急着停。"
    db.add_all([DraftVersion(draft_id=draft.id, script="自我介绍要全面。", source="ai_generate"),
                DraftVersion(draft_id=draft.id, script=draft.script, source="manual"),
                DraftVersion(draft_id=draft.id, script=draft.script, source="manual", note="发布时快照")])
    db.commit()
    assert draft.creator_id
    result = matching_edit(db, draft.creator_id, 0, "面试自我介绍")
    assert result and result["after"] == draft.script and result["before"] == "自我介绍要全面。"
    assert not matching_edit(db, draft.creator_id, 0, "旅行时如何收纳")
    db.add(DraftVersion(draft_id=draft.id, script=draft.script, source="ai_rewrite", note="采用审稿建议"))
    db.commit()
    assert not matching_edit(db, draft.creator_id, 0, "面试自我介绍")


def test_postgres_rebuild_keeps_evidence_on_error(db: Session) -> None:
    from app.services.author_assets import rebuild_author_assets

    owner = _owner(db)
    first = _video(db, owner, "工作中别急着辩解。", "前一篇")
    second = _video(db, owner, "我当时没说话。", "后一篇")
    first.status = second.status = "published"
    kept = _asset(db, owner, first, "别急着辩解", "别急着辩解。")
    db.commit()
    second_id = second.id

    class Client:
        def chat_json(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict:
            if "别急着辩解" in messages[-1]["content"]:
                raise TimeoutError("模拟超时")
            return {"assets": [{"asset_kind": "experience", "content": "没说话",
                                "evidence": [{"video_id": second_id, "quote": "我当时没说话。"}]}]}

    result = rebuild_author_assets(db, owner.id, llm=Client())
    db.refresh(kept)
    assert (result["succeeded"], result["failed"], result["retained"]) == (1, 1, 1)
    assert kept.status == "active"
