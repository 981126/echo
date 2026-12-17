"""R-284 本人开头和判断在构思之前就要可见。"""
from typing import Any

from app.models.video import Transcript, Video
from app.services.creator_voice import build_task, choose_pitch, select_voice


def video(i: int, text: str) -> tuple[Video, str]:
    row = Video(id=i, creator_id=1, title="求职", main_topics="[]")
    row.transcript = Transcript(id=i, corrected_text=text)
    return row, text


def test_decision_and_opening_are_both_in_pitch() -> None:
    start = "面试能不能过，开场就能听出来。你一直等他提问？"
    end = "很多人做完自我介绍之后就等着被问。那不就等死吗？你需要主动引导面试官问你擅长的东西。"
    corpus = [video(1, start + "接下来谈谈城市和岗位。" * 35 + end),
              video(2, "面试时怎么谈工资？你得问清楚发薪日。")]
    for topic in ["面试怎么自我介绍", "如何引导面试官"]:
        ctx = select_voice(topic, corpus, [])
        assert {s["video_id"] for s in ctx["samples"]} == {1}
        quotes = [s["quote"] for s in ctx["samples"]]
        assert start in quotes and any("主动引导" in q and "等着被问" in q for q in quotes)
        task = build_task({"选题": topic}, ctx, 20)
        assert all(q in str(task) for q in quotes)
        for r in ctx["samples"]:
            assert corpus[0][1][r["start_char"]:r["end_char"]] == r["quote"]


def test_no_broad_match_and_no_false_evidence() -> None:
    corpus = [video(1, "职场新人怎么提加薪？先了解公司的调薪周期。")]
    weak = select_voice("职场上如何交朋友", corpus, [])
    assert weak["limitations"] and not any(s["reason"] == "相近处境的判断" for s in weak["samples"])
    assert choose_pitch({"candidates": [{"stance": "多交朋友", "evidence_ids": ["video:1"]}]},
                        build_task({"选题": "交朋友"}, weak, 20))[0]["source"] == "fallback"
    ctx = select_voice("职场上如何交朋友", corpus, [], anchors=[1])
    assert ctx["limitations"] and ctx["samples"]
    assert not any(d["label"] == "判断过程" for d in ctx["voice"]["dimensions"])


def test_pick_verified_distinct_pitch_and_reject_false_experience() -> None:
    task: dict[str, Any] = {"选题": "求职", "作者资产": [{"id": 4, "kind": "viewpoint"}]}
    good = {"stance": "让他追问你做的那部分", "evidence_ids": [4], "audience": "面试时等对方问",
            "opening": "你等着他问什么？", "development": "比如你说订单老出错，先看哪张表。",
            "payoff": "你把怎么发现重复订单的过程留给他问", "contrast": "等他问什么"}
    for bad in [dict(good, evidence_ids=[42]), dict(good, stance="我之前面试拿了五个 offer"),
                dict(good, evidence_ids=[True]), dict(good, stance="我亲历的面试", kind="experience")]:
        pitch, log = choose_pitch({"candidates": [bad, good]}, task)
        assert log[0]["rejected"] and pitch["text"] == good["stance"]
    pitch, log = choose_pitch({"candidates": [good, good]}, task)
    assert log[1]["rejected"] and pitch["source"] == "model"
    assert choose_pitch({"candidates": [{}]}, task)[0]["source"] == "fallback"


def test_specific_action_beats_unrelated_salary_story() -> None:
    corpus = [video(2, "失去了方向怎么办？他放弃工资去做业绩，结果更累了。"),
              video(3, "面试被问到期望薪水怎么办？先问清楚薪资结构。")]
    rows = select_voice("面试时怎么谈工资", corpus, [])["samples"]
    assert rows and {s["video_id"] for s in rows} == {3}


def test_scattered_words_cannot_fake_a_match() -> None:
    assert not select_voice("面试怎么自我介绍", [video(7, "自我评价删了。你要介绍客观事实。")], [])["samples"]


def test_copied_hook_and_fill_in_the_blank_do_not_reach_writing() -> None:
    from app.services.creator_voice import writing_message

    intro = "你在门口等他来敲门，这叫什么事？"
    task = {"选题": "等人", "本人原话": [{"source_id": "video:1", "quote": intro, "用途": "本人开场"},
            {"source_id": "video:1", "quote": "先问他有没有地址。", "用途": "相近处境的判断"}]}
    pitch, log = choose_pitch({"candidates": [{"opening": intro, "stance": "先确认地址",
                                              "development": "我负责一个小项目，中间踩了一个坑。"}]}, task)
    assert log[0]["copied_opening"] and log[0]["parts"]["detail"] == 0
    message = writing_message(task, pitch)
    assert intro not in message and "一个小项目" not in message and "有没有地址" in message


def test_per_field_support_and_reversed_advice() -> None:
    task = {"选题": "聊工资", "作者资产": [{"id": 4, "kind": "experience", "quotes": ["我当年被拒过。"]},
            {"id": 7, "kind": "viewpoint", "quotes": ["千万别先报自己的底价。"]}]}
    for bad in [
        {"stance": "我当年被拒过。", "kind": "experience", "evidence_ids": [4], "development": "我之前带过三十人的团队。"},
        {"stance": "先报自己的底价。", "basis": "千万别先报自己的底价。", "evidence_ids": [7]},
        {"stance": "先问薪资范围", "basis": "伪造的作者原话", "evidence_ids": [7]},
    ]:
        assert choose_pitch({"candidates": [bad]}, task)[0]["source"] == "fallback"
    good = {"stance": "准备好能让人追问的细节", "development": "假设你做过，你就说：“我做过核对工作。”"}
    assert choose_pitch({"candidates": [good]}, task)[0]["source"] == "model"


def test_claims_reject_unsupported_training_count() -> None:
    from app.services.generation_validators import extract_numbers

    assert "十遍" in extract_numbers("答案提前练了十遍。")
    assert not extract_numbers("你自己先念一遍。")


def test_second_version_of_same_judgment_can_supply_a_better_example() -> None:
    first = {"stance": "别急着报底价"}
    second = {**first, "development": "你问他这个岗试用期的工资怎么算。"}
    pitch, log = choose_pitch({"candidates": [first, second]}, {"选题": "怎么谈薪"})
    assert pitch["development"] == second["development"] and log[0]["rejected"]


def test_generic_non_answer_is_not_sent_to_writer() -> None:
    from app.services.creator_voice import writing_message

    bad = {"stance": "让他接着问", "development": "你就讲一个真实场景，拿资源换结果。",
           "question": "你怎么解决的？", "answer": "您想听结果还是过程？"}
    task = build_task({"选题": "怎么介绍项目"}, select_voice("怎么介绍项目", [], []), 24)
    pitch, _ = choose_pitch({"candidates": [bad]}, task)
    message = writing_message(task, pitch)
    assert bad["answer"] not in message and bad["development"] not in message
    assert "物件" in message


def test_writer_avoids_repeating_quoted_dialogue_and_follow_up() -> None:
    from app.services.creator_voice import writing_message

    original = "你为什么要把别人的活全揽下来？他明天还来。"
    prompt = writing_message({"本人原话": [{"用途": "相近处境的判断", "quote": original}]},
                             {"source": "model", "question": "那我应该怎么回？", "answer": "问他先做哪份。"})
    assert prompt.count("那我应该怎么回？") == 1
    assert "你为什么要把别人的活全揽下来" not in prompt
