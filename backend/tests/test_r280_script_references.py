"""R-280 写稿只参考有可比表现、能核对到本人口播的作品。"""

from __future__ import annotations

import json
from datetime import datetime

from conftest import fresh_engine
from sqlalchemy.orm import Session

from app.models.author_generation import AuthorAsset, GenerationRun
from app.models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostStat
from app.models.video import Transcript, Video
from app.models.video_review import DouyinPostMetric
from app.models.work import Work
from app.services.author_assets import retrieve_author_assets
from app.services.script_references import script_references

DAY = "2026-12-10"
QUERY = "面试怎么自我介绍"
Row = tuple[Video, PlatformPost, PlatformPostStat, DouyinPostMetric]


def _account(db: Session, creator_id: int | None = None) -> CreatorAccount:
    if creator_id is None:
        owner = Creator(kind="owner", name="本人")
        db.add(owner)
        db.flush()
        creator_id = owner.id
    account = CreatorAccount(creator_id=creator_id, platform="douyin", enabled=True)
    db.add(account)
    db.flush()
    return account


def _add(db: Session, account: CreatorAccount, n: int) -> Row:
    line = f"第{n}次面试，自我介绍又从名字说起？先别急着报学校。自我介绍先说你能解决的那个问题。"
    video = Video(creator_id=account.creator_id, title=f"场景{n}", filename=f"{n}.mp4", status="published",
                  transcript=Transcript(corrected_text=line, asr_provider="tencent", asr_status="done"))
    db.add(video)
    db.flush()
    post = PlatformPost(account_id=account.id, platform="douyin", platform_post_id=str(n),
                        local_video_id=video.id, publish_time=datetime(2026, 11, n + 1), duration_seconds=40)
    db.add(post)
    db.flush()
    stat = PlatformPostStat(post_id=post.id, stat_date=DAY, plays=2000, comments=24 if n == 3 else 1)
    metric = DouyinPostMetric(post_id=post.id, snapshot_date=DAY, finish_5s_rate=.81 if n == 0 else .42,
                              finish_rate=.64 if n == 1 else .3, follower_gain=6 if n == 2 else 1)
    db.add_all([stat, metric])
    db.flush()
    return video, post, stat, metric


def _corpus(rows: list[Row]) -> list[tuple[Video, str]]:
    return [(v, v.transcript.corrected_text) for v, *_ in rows if v.transcript]


def test_verified_quotes_match_before_the_six_asset_limit_and_keep_only_relevant_refs() -> None:
    with Session(fresh_engine()) as db:
        account = _account(db)
        video = _add(db, account, 0)[0]
        old = "面试时我碰到同乡，聊了几句。"
        direct = "我做自我介绍时，先把那个客户的问题讲了。"
        assert video.transcript
        video.transcript.corrected_text = old + direct
        unrelated = {"video_id": video.id, "quote": old}
        for i in range(8):
            db.add(AuthorAsset(creator_id=account.creator_id, asset_kind="experience", source_kind="asr",
                               status="active", content=QUERY, content_hash=f"past{i}",
                               evidence_refs=json.dumps([unrelated], ensure_ascii=False)))
        right = AuthorAsset(creator_id=account.creator_id, asset_kind="experience", source_kind="asr",
                            status="active", content="现场做法", content_hash="direct",
                            evidence_refs=json.dumps([unrelated, {"video_id": video.id, "quote": direct}],
                                                     ensure_ascii=False))
        supplement = "我在自我介绍里说了自己做过的项目。"
        run = GenerationRun(creator_id=account.creator_id, topic="作者补充", status="succeeded",
                            input_context=json.dumps({"supplement": supplement}, ensure_ascii=False))
        db.add_all([right, run])
        db.flush()
        extra = AuthorAsset(creator_id=account.creator_id, asset_kind="experience", source_kind="supplement",
                            status="active", content="项目背景", content_hash="extra",
                            evidence_refs=json.dumps([{"run_id": run.id, "quote": supplement}], ensure_ascii=False))
        db.add(extra)
        db.flush()
        assert len(retrieve_author_assets(db, account.creator_id, QUERY)) == 6
        selected = retrieve_author_assets(db, account.creator_id, QUERY + " 不要提同乡", focus=QUERY)
        assert {a["id"] for a in selected} == {right.id, extra.id}
        assert {r["quote"] for a in selected for r in a["evidence_refs"]} == {direct, supplement}
        assert len(json.loads(right.evidence_refs)) == 2
        assert not retrieve_author_assets(db, account.creator_id, QUERY, focus="为什么自己会这样")
        assert retrieve_author_assets(db, account.creator_id, QUERY, focus="面试")


def test_required_assets_bypass_relevance_but_never_provenance_or_status() -> None:
    with Session(fresh_engine()) as db:
        owner, other = _account(db), _account(db)
        video = _add(db, owner, 0)[0]
        foreign = _add(db, other, 1)[0]
        assert video.transcript and foreign.transcript
        rows: list[AuthorAsset] = []
        for i, (creator_id, source, status, quote) in enumerate([
            (owner.creator_id, video, "active", video.transcript.corrected_text),
            (owner.creator_id, video, "archived", video.transcript.corrected_text),
            (owner.creator_id, video, "active", "已经不在成片里的旧句"),
            (owner.creator_id, foreign, "active", foreign.transcript.corrected_text),
            (other.creator_id, foreign, "active", foreign.transcript.corrected_text),
        ]):
            rows.append(AuthorAsset(creator_id=creator_id, asset_kind="experience", source_kind="asr",
                                    status=status, content="前一篇原文", content_hash=f"explicit{i}",
                                    evidence_refs=json.dumps([{"video_id": source.id, "quote": quote}])))
        db.add_all(rows)
        db.flush()
        result = retrieve_author_assets(db, owner.creator_id, "滑雪", focus="滑雪",
                                        required_ids={row.id for row in rows})
        assert [row["id"] for row in result] == [rows[0].id]


def test_local_references_are_contiguous_account_percentiles_and_keep_units() -> None:
    with Session(fresh_engine()) as db:
        account = _account(db)
        rows = [_add(db, account, n) for n in range(5)]
        rows[0][3].raw = json.dumps({"item": {"metrics": {"completion_rate_5s": "81%"}}})
        rows[0][3].finish_5s_rate = None
        # 最新公开统计晚一天，不能拿它去除昨天的涨粉数，也不能因此漏掉同日快照。
        db.add(PlatformPostStat(post_id=rows[2][1].id, stat_date="2026-12-11", plays=50000, comments=50000))
        db.flush()
        corpus = _corpus(rows)
        result = script_references(db, account.creator_id, QUERY, corpus)
        assert [(r["focus"], r["value"]) for r in result] == [
            ("finish_5s_rate", .81), ("finish_rate", .64), ("follower_per_1k", 3), ("comments_per_1k", 12)
        ]
        for i, ref in enumerate(result):
            video, text = corpus[i]
            assert (ref["video_id"], ref["post_id"], ref["title"]) == (video.id, rows[i][1].id, video.title)
            assert (ref["percentile"], ref["comparison_count"], ref["snapshot_date"]) == (90, 5, DAY)
            quote = ref["quote"]
            assert quote in text and "自我介绍" in quote and len(quote) <= 110
            assert text.startswith(quote) == (i == 0)
            assert quote.endswith(("。", "？"))
        assert not script_references(db, account.creator_id, "为什么自己应该怎么做", corpus)
        assert not script_references(db, account.creator_id, "滑雪怎么刹车", corpus)


def test_exclude_cross_account_ads_low_plays_missing_snapshots_and_stale_data() -> None:
    with Session(fresh_engine()) as db:
        owner = _account(db)
        rows = [_add(db, owner, n) for n in range(4)]
        other = _account(db)
        disabled = _account(db, owner.creator_id)
        disabled.enabled = False
        rows += [_add(db, _account(db, owner.creator_id), 4), _add(db, disabled, 5)]
        rows += [_add(db, owner, n) for n in range(6, 15)]
        rows[6][1].account_id = other.id
        rows[7][0].creator_id = other.creator_id
        rows[8][1].is_ad = True
        rows[9][0].is_ad = True
        rows[10][1].platform = "bilibili"
        rows[11][2].plays = 999
        rows[12][2].stat_date = "2026-12-09"
        rows[13][3].raw = '{"item":{"visibility":{"status":3}}}'
        db.add(DouyinPostMetric(post_id=rows[14][1].id, snapshot_date="2026-12-11", finish_rate=.85))
        db.flush()
        assert script_references(db, owner.creator_id, QUERY, _corpus(rows)) == []


def test_each_metric_requires_its_own_comparable_rows_and_a_readable_quote() -> None:
    with Session(fresh_engine()) as db:
        owner = _account(db)
        rows = [_add(db, owner, n) for n in range(5)]
        rows[4][1].duration_seconds = 70
        rows[4][3].follower_gain = None
        transcript = rows[3][0].transcript
        assert transcript
        transcript.corrected_text = "这一条不一样。" + "自我介绍不要背履历" * 20 + "。"
        rows[0][2].plays = 1000
        db.flush()
        result = script_references(db, owner.creator_id, QUERY, _corpus(rows))
        assert [r["focus"] for r in result] == ["finish_5s_rate"]
        rows[4][1].duration_seconds = 4
        db.flush()
        assert script_references(db, owner.creator_id, QUERY, _corpus(rows)) == []


def test_opening_may_set_up_a_question_answered_later_in_the_same_work() -> None:
    with Session(fresh_engine()) as db:
        owner = _account(db)
        rows = [_add(db, owner, n) for n in range(5)]
        transcript = rows[0][0].transcript
        assert transcript
        transcript.corrected_text = "刚坐下就让你说两句？你说的对方全看过。面试自我介绍就别再念简历了。"
        db.flush()
        ref = script_references(db, owner.creator_id, QUERY, _corpus(rows))[0]
        assert ref["focus"] == "finish_5s_rate"
        assert ref["quote"].startswith("刚坐下") and "面试" not in ref["quote"]


def test_shared_adverbs_repetition_and_broad_subjects_do_not_establish_relevance() -> None:
    with Session(fresh_engine()) as db:
        owner = _account(db)
        rows = [_add(db, owner, n) for n in range(5)]
        for (video, *_), text in zip(rows, (
            "游戏玩得越来越好。为什么现在反而打得越来越少了？",
            "上班以后就想辞职？你越想越焦虑，为什么现在反而越来越焦虑了？",
            "理财之前先算本金。为什么收益越来越高，反而越来越不敢买？",
            "面试官不说工资。你问问他，为什么现在反而越来越多人不敢谈薪？",
            "我先说个场景。回头再谈谈这里面的问题。",
        )):
            assert video.transcript
            video.transcript.corrected_text = text
        query = "上班干得快，为什么反而活越来越多？"
        assert not script_references(db, owner.creator_id, query, _corpus(rows))
        assert not script_references(db, owner.creator_id, "健身为什么越想越累？", _corpus(rows))
        assert not script_references(db, owner.creator_id, QUERY, _corpus(rows))
        transcript = rows[1][0].transcript
        assert transcript
        transcript.corrected_text = "客户还没提意见呢。上班干得快，活就全给你了，你先问清楚优先级。"
        refs = script_references(db, owner.creator_id, query, _corpus(rows))
        assert [r["video_id"] for r in refs] == [rows[1][0].id]


def test_reposts_do_not_inflate_baselines_or_reuse_the_best_historical_score() -> None:
    with Session(fresh_engine()) as db:
        owner = _account(db)
        rows = [_add(db, owner, n) for n in range(7)]
        merged = Work(creator_id=owner.creator_id, title="同一作品")
        other = Work(creator_id=owner.creator_id, title="另一条重复发布的作品")
        db.add_all([merged, other])
        db.flush()
        rows[0][1].work_id = rows[5][1].work_id = merged.id
        rows[1][1].work_id = rows[6][1].work_id = other.id
        rows[2][3].finish_5s_rate = .8
        rows[4][3].finish_5s_rate = .8
        db.flush()
        result = script_references(db, owner.creator_id, QUERY, _corpus(rows))
        assert result and all(r["comparison_count"] == 5 for r in result)
        assert result[0]["percentile"] == 80
        assert result[0]["post_id"] == rows[4][1].id
        assert all(r["focus"] != "finish_rate" for r in result)
        assert len({r["video_id"] for r in result}) == len(result)
