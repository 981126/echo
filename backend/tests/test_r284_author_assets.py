"""R-284 素材核验与发布指标，用独立 SQLite 库及模拟抽取结果。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app import db as database
from app.api import persona
from app.core.timeutil import now
from app.models import (
    AuthorAsset, BackgroundTask, Creator, CreatorAccount, DouyinPostMetric, Draft,
    PersonaTag, PlatformPost, PlatformPostStat, Transcript, Video,
)
from app.services import author_assets as assets, draft_publish

URL = "/api/persona/author-assets/recovery"


@pytest.fixture()
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    engine = create_engine(f"sqlite:///{tmp_path / 'r284.db'}")
    metadata = MetaData()
    for table in database.Base.metadata.sorted_tables:
        copy = table.to_metadata(metadata)
        for col in copy.columns:
            col.server_default = None  # PostgreSQL 的时区默认值不适用于 SQLite
    metadata.create_all(engine)
    factory = sessionmaker(engine, autoflush=False, expire_on_commit=False)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(assets, "get_prompt", lambda *_: "模拟提取")
    monkeypatch.setattr(assets.llm_router, "primary_llm", lambda *_: pytest.fail("禁止真实调用"))
    with factory() as session:
        session.add_all([Creator(name="本人", kind="owner", is_current=True), Creator(name="其他作者", kind="benchmark")])
        session.commit()
        yield session
    engine.dispose()


def _client(db: Session) -> TestClient:
    app = FastAPI()
    app.include_router(persona.router, prefix="/api/persona")
    app.dependency_overrides[database.get_db] = lambda: db
    return TestClient(app)


def _video(db: Session, text: str, owner: int = 1, **options: Any) -> Video:
    video = Video(creator_id=owner, filename=f"{owner}-{text}.mp4", title=text,
                  status=options.pop("status", "published"), **options)
    video.transcript = Transcript(corrected_text=text, asr_provider="aliyun")
    db.add(video)
    db.flush()
    return video


def _ref(video: Video, quote: str) -> dict[str, Any]:
    assert video.transcript
    return {"video_id": video.id, "transcript_id": video.transcript.id, "quote": quote,
            "start_char": 0, "end_char": len(quote)}


def _asset(db: Session, content: str, *refs: dict[str, Any], status: str = "archived",
           kind: str = "viewpoint", owner: int = 1) -> AuthorAsset:
    row = AuthorAsset(creator_id=owner, asset_kind=kind, source_kind="asr", status=status,
                      content=content, content_hash=assets.content_hash(owner, kind, content),
                      evidence_refs=json.dumps(refs, ensure_ascii=False))
    db.add(row)
    db.flush()
    return row


def _pick(item: dict[str, Any]) -> dict[str, Any]:
    return {key: item[key] for key in ("id", "digest")}


def test_recovery_preview_checks_every_source_and_never_restores_implicitly(db: Session) -> None:
    first, second = _video(db, "前言。要先问原因。"), _video(db, "原话原话")
    foreign = _video(db, "其他作者的秘密", owner=2)
    _video(db, "未发", status="planned")
    _video(db, "广告", is_ad=True)
    mock = _video(db, "模拟")
    assert mock.transcript
    mock.transcript.asr_provider = "mock"
    ref = _ref(first, "要先问原因。")
    good = _asset(db, "问清缘由", ref)
    _asset(db, "已有素材", ref, status="active")
    _asset(db, "同一篇", ref, status="active")
    _asset(db, "统计不计入覆盖", _ref(second, second.title), status="active", kind="structure")
    _asset(db, "歧义", {**_ref(second, "原话"), "start_char": 8, "end_char": 10})
    _asset(db, "失效", {**ref, "transcript_id": -1})
    _asset(db, "多处引用有误", ref, _ref(foreign, foreign.title))
    _asset(db, "禁区词", ref)
    _asset(db, "另一位", _ref(foreign, foreign.title), owner=2)
    db.add(PersonaTag(creator_id=1, category="redline", status="confirmed", label="禁区词"))
    task = BackgroundTask(kind="author_assets", payload='{"creator_id":1}')
    db.add_all([task, BackgroundTask(kind="author_assets", payload='{"creator_id":2}'),
                BackgroundTask(kind="author_assets", payload='{"creator_id":1,"video_id":2}')])
    db.commit()
    client = _client(db)
    response = client.get(URL)
    assert response.status_code == 200
    result = response.json()
    assert (result["covered_videos"], result["total_videos"], result["recoverable_count"], result["total"]) == (1, 2, 1, 5)
    assert result["rebuild_task_id"] == task.id
    assert "其他作者的秘密" not in response.text and "另一位" not in response.text
    assert all(r["reason"] for r in result["items"] if not r["eligible"])
    selected = next(r for r in result["items"] if r["eligible"])
    assert selected["id"] == good.id and selected["quote"] == ref["quote"]
    assert good.status == "archived" and json.loads(good.evidence_refs)[0]["start_char"] == 0
    assert len(client.get(URL + "?offset=1&limit=1").json()["items"]) == 1
    for params in ("offset=-1", "limit=51", "limit=0"):
        assert client.get(URL + "?" + params).status_code == 422
    picked = _pick(selected)
    for items in ([], [picked, picked], [{**picked, "quote": "替换正文"}], [picked] * 51):
        assert client.post(URL, json={"items": items}).status_code == 422
    restored = client.post(URL, json={"items": [picked]})
    assert restored.status_code == 200 and restored.json()["restored_ids"] == [good.id]
    db.refresh(good)
    assert good.status == "active" and json.loads(good.evidence_refs)[0]["start_char"] == 3
    assert json.loads(good.context_json)["recovery"]["from_status"] == "archived"
    assert client.post(URL, json={"items": [picked]}).status_code == 409


def test_batch_is_atomic_for_stale_edited_or_foreign_evidence(db: Session) -> None:
    v, w = _video(db, "起点"), _video(db, "终点")
    left = _asset(db, "左", _ref(v, v.title))
    right = _asset(db, "右", _ref(w, w.title))
    other = _asset(db, "别人", _ref(w, w.title), owner=2)
    db.commit()
    client = _client(db)
    listing = client.get(URL).json()
    assert listing["covered_videos"] == 0
    original = [_pick(row) for row in listing["items"]]
    assert client.post(URL, json={"items": [original[0], {**original[1], "id": other.id}]}).status_code == 404
    assert w.transcript
    w.transcript.corrected_text += "这句话是后来新增的。"
    db.commit()
    assert client.post(URL, json={"items": original}).status_code == 409
    db.expire_all()
    assert left.status == right.status == "archived"
    renewed = [_pick(row) for row in client.get(URL).json()["items"]]
    result = client.post(URL, json={"items": renewed}).json()
    assert result["covered_videos"] == result["total_videos"] == 2
    db.query(Creator).update({"is_current": False})
    db.commit()
    assert client.get(URL).status_code == 400
    assert client.post(URL, json={"items": renewed}).status_code == 400


def test_rebuild_keeps_verified_old_rows_and_updates_only_its_own_invalid_refs(db: Session) -> None:
    first, second, third = _video(db, "先问再答"), _video(db, "不等于拒绝"), _video(db, "只提条件")
    _video(db, "未发表", status="planned")
    retained = _asset(db, "旧判断", _ref(second, second.title), status="active")
    surviving = _asset(db, "仍有效", _ref(first, first.title), status="active")
    outdated = _asset(db, "已失效", _ref(first, "曾经说过"), status="active")
    shared = _asset(db, "共享", _ref(first, "失效"), _ref(second, second.title), status="active")
    joined = _asset(db, "新增", _ref(second, second.title), status="active")
    archived = _asset(db, "不会复活", _ref(first, first.title))
    db.commit()

    class Extraction:
        def chat_json(self, messages: list[dict], **kwargs: Any) -> dict:
            prompt = messages[-1]["content"]
            if "请聚合" in prompt:
                raise RuntimeError("聚合失败")
            if second.title in prompt:
                raise TimeoutError("单篇超时")
            if third.title in prompt:
                return {"assets": []}
            return {"assets": [{"asset_kind": "viewpoint", "content": label,
                                "evidence": [{"video_id": first.id, "quote": first.title}]}
                               for label in ("新增", "不会复活")]}

    result = assets.rebuild_author_assets(db, 1, llm=Extraction())
    assert (result["total"], result["succeeded"], result["failed"], result["retained"]) == (3, 1, 2, 1)
    db.expire_all()
    assert retained.status == surviving.status == "active"
    assert archived.status == "archived" and outdated.status == "superseded"
    assert json.loads(shared.evidence_refs) == [_ref(second, second.title)]
    assert {r["video_id"] for r in json.loads(joined.evidence_refs)} == {first.id, second.id}
    assert db.query(AuthorAsset).filter_by(content="新增").count() == 1


def test_extract_does_not_commit_a_changed_transcript(db: Session) -> None:
    video = _video(db, "仍在的原话")
    db.commit()

    class Edited:
        def chat_json(self, *args: Any, **kwargs: Any) -> dict:
            assert not db.in_transaction()
            with Session(db.get_bind()) as other:
                other.query(Transcript).filter_by(video_id=video.id).update({"corrected_text": video.title + "新内容"})
                other.commit()
            return {"assets": [{"asset_kind": "fact", "content": "变化前",
                                "evidence": [{"video_id": video.id, "quote": video.title}]}]}

    with pytest.raises(ValueError, match="变化"):
        assets.extract_assets_from_videos(db, [video], llm=Edited())
    assert db.query(AuthorAsset).count() == 0


def test_zero_valid_result_preserves_previous_refs_and_reports_rejections(db: Session) -> None:
    video = _video(db, "原句")
    old = _asset(db, "留存素材", _ref(video, "原句"), status="active")
    untouched = _asset(db, "不应清理", _ref(video, "曾经说过"), status="active")
    db.commit()

    class Invalid:
        def chat_json(self, *args: Any, **kwargs: Any) -> dict:
            assert kwargs.get("require") == ()
            return {"assets": [
                {"asset_kind": "fact", "content": "混入失效引用", "evidence": [
                    {"video_id": video.id, "quote": "原句"}, {"video_id": video.id, "quote": "没有说过"},
                ]}, {"asset_kind": "viewpoint", "content": "引用不全"},
            ]}

    result = assets.rebuild_author_assets(db, 1, llm=Invalid())
    assert result["rejected"] == 2 and result["retained"] == result["failed"] == 1
    db.expire_all()
    assert old.status == untouched.status == "active"
    assert db.query(AuthorAsset).count() == 2


def test_aggregate_failure_is_separate_and_same_hash_keeps_each_source(db: Session) -> None:
    first, second = _video(db, "先问清缘由。"), _video(db, "等对方说完。")
    db.commit()

    class Good:
        def chat_json(self, messages: list[dict], **kwargs: Any) -> dict:
            prompt = messages[-1]["content"]
            if "请聚合" in prompt:
                raise TimeoutError("聚合超时")
            source = first if first.title in prompt else second
            return {"assets": [{"asset_kind": "viewpoint", "content": "先听对方说",
                                "evidence": [{"video_id": source.id, "quote": source.title}]}]}

    result = assets.rebuild_author_assets(db, 1, llm=Good())
    assert (result["succeeded"], result["failed"], result["retained"]) == (2, 0, 0)
    assert result["errors"] == [{"aggregate": True, "error": "聚合超时"}]
    row = db.query(AuthorAsset).filter_by(content="先听对方说").one()
    assert {r["video_id"] for r in json.loads(row.evidence_refs)} == {first.id, second.id}


def test_recovery_rechecks_redlines_and_each_quote_before_commit(db: Session) -> None:
    first, second = _video(db, "第一处"), _video(db, "第二处")
    row = _asset(db, "双方都要核实", _ref(first, first.title), _ref(second, second.title))
    db.commit()
    client = _client(db)
    preview = client.get(URL).json()["items"][0]
    assert preview["eligible"]
    db.add(PersonaTag(creator_id=1, layer="forbidden", status="confirmed", label=second.title))
    db.commit()
    assert client.post(URL, json={"items": [_pick(preview)]}).status_code == 409
    assert client.get(URL).json()["recoverable_count"] == 0
    db.refresh(row)
    assert row.status == "archived"


def test_coverage_excludes_partly_invalid_or_foreign_sources(db: Session) -> None:
    one = _video(db, "这一句确实说过")
    two = _video(db, "那一句没有说过")
    bad = _asset(db, "两处引用", _ref(one, one.title), _ref(two, "原话已失效"), status="active")
    other = _video(db, "其他作者", owner=2)
    _asset(db, "跨作者", _ref(one, one.title), _ref(other, other.title), status="active")
    db.commit()
    assert not assets.validate_asset_evidence(db, bad)
    assert _client(db).get(URL).json()["covered_videos"] == 0
    with pytest.raises(ValueError, match="主博主"):
        assets.extract_assets_from_videos(db, [other])


def test_publish_baseline_compares_rates_not_cross_post_totals(db: Session) -> None:
    account = CreatorAccount(creator_id=1, platform="douyin")
    db.add(account)
    db.flush()
    for i in range(6):
        post = PlatformPost(account_id=account.id, platform="douyin", platform_post_id=str(i),
                            title="同事的消息", publish_time=now(), duration_seconds=40)
        db.add(post)
        db.flush()
        plays = 2000 if i == 5 else 1000
        db.add(PlatformPostStat(post_id=post.id, stat_date=now().date().isoformat(), plays=plays,
                                comments=0 if i == 5 else i + 1))
        db.add(DouyinPostMetric(post_id=post.id, snapshot_date=now().date().isoformat(),
                                 follower_gain=10 if i == 5 else i))
    draft = Draft(creator_id=1, title="评论", post_id=post.id)
    db.add(draft)
    db.commit()
    values = (draft_publish.refresh(db, draft) or {})["metrics"]
    assert values["comments_per_1k"]["value"] == 0 and values["comments_per_1k"]["baseline"] == 3
    assert values["follower_per_1k"]["value"] == 5 and values["follower_per_1k"]["baseline"] == 2
    assert values["follower_per_1k"]["sample_count"] == 5


def test_publish_rates_ignore_stale_cache_and_never_mix_days(db: Session) -> None:
    account = CreatorAccount(creator_id=1, platform="douyin")
    db.add(account)
    db.flush()
    post = PlatformPost(account_id=account.id, platform="douyin", platform_post_id="different-days", publish_time=now())
    db.add(post)
    db.flush()
    db.add(PlatformPostStat(post_id=post.id, stat_date="2026-01-03", plays=500, comments=3))
    metric = DouyinPostMetric(post_id=post.id, snapshot_date="2026-01-02", follower_gain=10)
    draft = Draft(creator_id=1, title="旧缓存", post_id=post.id,
                  performance=json.dumps({"refreshed_at": now().isoformat(), "metrics": {}}))
    db.add_all([metric, draft])
    db.commit()
    values = (draft_publish.refresh(db, draft) or {})["metrics"]
    assert values["follower_per_1k"]["value"] is None
    assert values["comments_per_1k"]["value"] == 6
    metric.raw = json.dumps({"item": {"metrics": {"view_count": 2000, "comment_count": 4, "subscribe_count": 8}}})
    db.commit()
    values = (draft_publish.refresh(db, draft, force=True) or {})["metrics"]
    assert values["follower_per_1k"]["value"] == 4
    assert values["comments_per_1k"]["value"] == 2
    assert values["comments_per_1k"]["sample_count"] == 0


def test_recovery_filters_before_pagination_and_preserves_totals(db: Session) -> None:
    first = _video(db, "要先问原因。")
    first.title = "面试现场"
    other = _video(db, "别的作品")
    match = _asset(db, "听听 HR 的原意", _ref(first, "要先问原因。"))
    _asset(db, "无关", _ref(other, "别的作品"))
    db.commit()
    client = _client(db)
    for word in ("面试", " hr ", "问原因"):
        page = client.get(URL, params={"q": word, "limit": 1}).json()
        assert (page["total"], page["recoverable_count"]) == (1, 2)
        assert page["items"][0]["id"] == match.id
    assert client.get(URL, params={"q": "找不到"}).json()["items"] == []
