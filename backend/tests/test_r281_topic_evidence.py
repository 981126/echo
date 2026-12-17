"""R-281 真实来源、去重、扩边、任务快照。全部本地，不请求模型或平台。"""

import json
from datetime import timedelta
from typing import Iterator

import pytest
from conftest import ensure_schema, fresh_engine
from fastapi import HTTPException
from sqlalchemy.orm import Session
from topic_cases import topic_post

from app.api import opportunities, topics
from app.core.timeutil import today
from app.models.author_generation import AuthorAsset
from app.models.hot_topic import HotTopic, TopicIdea
from app.models.persona import PersonaTag
from app.models.platform import Creator, PlatformPost
from app.models.task import BackgroundTask
from app.models.video import Transcript, Video
from app.services import ideas_service, opportunity, topic_evidence, topic_mining


@pytest.fixture
def db() -> Iterator[Session]:
    opportunity._CACHE.clear()
    eng = fresh_engine()
    ensure_schema(eng)
    with Session(eng, autoflush=False) as session:
        yield session
    opportunity._CACHE.clear()


def _day(days: int = 0) -> str:
    return (today() - timedelta(days=days)).isoformat()


def _owner(db: Session) -> Creator:
    owner = Creator(kind="owner", is_current=True, name="作者")
    db.add(owner)
    db.flush()
    db.add(PersonaTag(creator_id=owner.id, label="任务分配", status="confirmed", category="topic"))
    db.flush()
    return owner


def _asset(db: Session, owner: Creator) -> AuthorAsset:
    video = Video(creator_id=owner.id, filename="ref.mp4", title="交付的截止日谁决定", status="published")
    db.add(video)
    db.flush()
    quote = "看任务分配时，先看谁有权改交付时间。"
    db.add(Transcript(video_id=video.id, transcript_text=quote))
    asset = AuthorAsset(
        creator_id=owner.id, asset_kind="viewpoint", source_kind="published", content=quote,
        content_hash="ref", status="active",
        evidence_refs=json.dumps([{"video_id": video.id, "quote": quote}]),
    )
    db.add(asset)
    db.flush()
    return asset


def _comment(owner: Creator, post: PlatformPost, text: str, likes: int = 1, age: int = 0) -> TopicIdea:
    return TopicIdea(source="comment", platform="douyin", title=text, post_title=post.title,
                     creator_id=owner.id, post_id=post.id, likes=likes, snapshot_date=_day(age))


def test_weekly_hot_source_and_origin(db: Session) -> None:
    owner = _owner(db)
    asset = _asset(db, owner)
    title = "AI 办公改变任务分配"
    db.add_all([HotTopic(platform="douyin", topic_date=_day(7), title=f"任务分配旧题{i}") for i in range(2838)])
    fresh = HotTopic(platform="douyin", title=title, topic_date=_day(), heat="189")
    db.add_all([fresh, HotTopic(platform="bilibili", title=title, topic_date=_day(1))])
    db.commit()
    assert db.query(TopicIdea).count() == 0
    result = opportunity.weekly_pack(db)
    assert len(result["items"]) == 1
    item = result["items"][0]
    assert len(item["sources"]) == 2 and not item["quotes"]
    assert item["track"] == "explore" and item["new_context"] and item["angle"]
    assert item["author_refs"][0]["text"] == asset.content
    assert asset.usage_stats == "{}"
    task = BackgroundTask(kind="opportunity_weekly", payload=json.dumps({"owner_id": owner.id}),
                          status="done", result=json.dumps(result))
    db.add(task)
    db.commit()
    ref = f"task:{task.id}:0"
    snapshot = opportunity.resolve_topic_source(db, owner.id, ref)
    assert snapshot["sources"] == item["sources"]
    assert opportunity.resolve_topic_source(db, owner.id, f"hot:{fresh.id}")["title"] == title
    for source_id, cid, code in [(ref, owner.id + 1, 404), (ref + ":x", owner.id, 422), (f"task:{task.id}:7", owner.id, 404)]:
        with pytest.raises(HTTPException) as error:
            opportunity.resolve_topic_source(db, cid, source_id)
        assert error.value.status_code == code
    asset.status = "archived"
    db.commit()
    with pytest.raises(HTTPException) as error:
        opportunity.resolve_topic_source(db, owner.id, ref)
    assert error.value.status_code == 409
    assert opportunity.weekly_pack(db)["items"] == []


def test_sampling_precedes_cutoff_and_separates_owners(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    owner = _owner(db)
    peer = Creator(kind="benchmark", parent_id=owner.id, name="同行")
    other = Creator(kind="owner", name="其他人")
    db.add_all([peer, other])
    db.flush()
    post = topic_post(db, owner)
    peer_post = topic_post(db, peer, key="peer")
    wrong_post = topic_post(db, other, key="other")
    db.add_all([_comment(peer, peer_post, f"问题{i % 8}怎么办？", likes=500, age=i % 20) for i in range(60)])
    own = _comment(owner, post, "任务分配不公平怎么办？")
    db.add_all([own, _comment(other, wrong_post, "其他人怎么提问？"), _comment(peer, wrong_post, "归属错了怎么办？"),
                _comment(owner, post, "旧评论怎么办？", age=30)])
    db.commit()
    calls = []

    def fake_groups(listing: str, *args: object) -> list[dict]:
        calls.append(listing)
        return [{"members": [1, 1, 2, 1000], "title": "任务分配怎么办？"}]

    monkeypatch.setattr(opportunity, "_ask_groups", fake_groups)
    res = opportunity.comment_clusters(db, use_llm=True)
    assert len(calls) == 1 and "其他人" not in calls[0] and "归属错" not in calls[0]
    assert len(res["clusters"]) == 9
    assert res["counts"]["peer"]["unique"] == 8
    assert res["clusters"][0]["quotes"][0]["text"] == own.title
    for item in res["clusters"]:
        assert len({q["side"] for q in item["quotes"]}) == 1
        assert item["likes"] in (1, 500)
    assert opportunity.resolve_topic_source(db, owner.id, f"comment:{own.id}")["quotes"][0]["text"] == own.title
    opportunity.comment_clusters(db, limit=3, use_llm=True)
    assert len(calls) == 1
    db.add(_comment(owner, post, "任务分配看资历吗？"))
    db.commit()
    assert opportunity.comment_clusters(db, use_llm=True)["counts"]["mine"]["unique"] == 2
    assert len(calls) == 2


def test_generic_words_and_redlines(db: Session) -> None:
    with pytest.raises(HTTPException) as error:
        opportunities.weekly_pack(db=db)
    assert error.value.status_code == 409
    owner = _owner(db)
    db.add(Video(creator_id=owner.id, filename="knowledge", status="published", main_topics='["知识"]'))
    db.add(PersonaTag(creator_id=owner.id, category="redline", label="博彩", status="confirmed"))
    db.add(HotTopic(platform="douyin", title="博彩任务分配", topic_date=_day()))
    db.commit()
    annotated = ideas_service.annotate_items(db, [{"title": "猫为什么喜欢纸箱"}])[0]
    assert not annotated["matched"] and annotated["score"] == 0
    assert topics.list_hot(db=db)["items"] == []


def test_refresh_reports_and_keeps_real_ids(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    class Source:
        name = "douyin"

        def fetch(self) -> list[topic_mining.HotItem]:
            return [topic_mining.HotItem("douyin", "招聘", "200")]

    class Broken:
        name = "bilibili"

        def fetch(self) -> list:
            raise RuntimeError("offline")

    db.add(HotTopic(platform="douyin", title="招聘", heat="150", url="https://example.org/a", topic_date=_day()))
    db.commit()
    monkeypatch.setattr(topic_mining, "get_sources", lambda _: [Source(), Broken()])
    res = topics._hot_refresh_task(db, {})
    assert res["platforms"][0]["updated"] == 1 and res["platforms"][1]["status"] == "failed"
    item = topics.list_hot(db=db)["items"][0]
    assert item["heat"] == "200" and item["id"] > 0 and item["url"].endswith("/a")
    assert item["match_state"] == "unknown"


def test_resume_search_and_question_share_an_action(db: Session) -> None:
    owner = _owner(db)
    video = Video(creator_id=owner.id, filename="job.mp4", title="求职第一步", status="published",
                  main_topics='["求职"]')
    db.add(video)
    db.flush()
    post = topic_post(db, owner)
    quote = "没面试机会，那不就是简历写得差吗？"
    db.add_all([
        Transcript(video_id=video.id, transcript_text=quote),
        AuthorAsset(creator_id=owner.id, asset_kind="viewpoint", source_kind="published", content=quote,
                    content_hash="resume", status="active",
                    evidence_refs=json.dumps([{"video_id": video.id, "quote": quote}])),
        _comment(owner, post, "没有工作经历，怎么写好自己的简历？"),
        HotTopic(platform="douyin", topic_date=_day(), title="简历怎么写", raw='{"source_kind":"trend"}'),
        HotTopic(platform="bilibili", topic_date=_day(), title="简历优化指导"),
        HotTopic(platform="douyin", topic_date=_day(), title="简历模板下载"),
    ])
    db.commit()
    profile = ideas_service.persona_profile(db, owner.id, with_quotes=True)
    for title in ("简历怎么写", "简历个人简介怎么写", "简历优化指导"):
        assert opportunity._author_refs(title, profile)[1][0]["text"] == quote
    for title in ("简历模板下载", "应届生怎么找兼职", "HR把简历转发给了我", "面试车费报销吗"):
        assert not any(ref["kind"] == "asset" for ref in opportunity._author_refs(title.lower(), profile)[1])
    item, = opportunity.weekly_pack(db)["items"]
    assert item["quotes"][0]["side"] == "mine"
    assert item["author_refs"][0]["text"] == quote
    assert {s["source_kind"] for s in item["sources"] if s["kind"] == "hot"} == {"trend", "unknown"}
    assert "模板" not in str(item)


def test_contact_and_chatter_are_not_questions() -> None:
    for text in ("给主播过眼简历要收米吗", "怎么找你改简历", "请帮我总结一份自我介绍",
                 "主播我能去你公司面试吗", "为什么其他视频评论区一堆说房间的"):
        assert topic_evidence.low_value(text)
    assert not topic_evidence.low_value("实习结束后，简历上的项目经历应该怎么写？")
