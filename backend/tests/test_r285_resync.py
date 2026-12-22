"""R-285：只重刷本次恢复目标的主页和七条指标，不触发媒体、历史补齐或跨账号写入。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import pytest
from conftest import fresh_engine
from sqlalchemy.orm import Session

from app.core.pipeline import today_key
from app.core.timeutil import now
from app.models.platform import (
    Creator, CreatorAccount, CreatorAccountSnapshot, PlatformPost, PlatformPostStat, SyncJob,
)
from app.models.task import BackgroundTask
from app.models.video import Transcript, Video
from app.services import platform_sync as sync
from app.services.platform.tikhub import TikHubClient


@pytest.fixture
def db() -> Iterator[Session]:
    with Session(fresh_engine(), autoflush=False) as session:
        yield session


def _account(db: Session, platform: str = "douyin", parent: int | None = None) -> CreatorAccount:
    c = Creator(kind="benchmark" if parent else "owner", parent_id=parent, name="原博主")
    db.add(c)
    db.flush()
    a = CreatorAccount(creator_id=c.id, platform=platform, platform_user_id="same", enabled=True)
    db.add(a)
    db.commit()
    return a


def _capture(db: Session, monkeypatch: pytest.MonkeyPatch, account: CreatorAccount) -> dict:
    task: dict[str, Any] = {}

    def capture(kind: str, payload: dict, fn: Any, **kwargs: Any) -> int:
        assert kind == "platform_sync"
        task.update(payload=payload, fn=fn)
        return 831

    monkeypatch.setattr("app.tasks.start_task", capture)
    assert sync.start_restore_sync(db, creator_id=account.creator_id, account_id=account.id) == 831
    assert task["payload"]["account_ids"] == [account.id]
    assert task["payload"]["reason"] == "restore"
    assert task["payload"]["top_n"] == 7
    return task


def _run(db: Session, task: dict) -> dict:
    return task["fn"](db, task["payload"], lambda *args: None)


def test_restore_same_day_sorted_dedup_hidden_and_isolated(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    parent = _account(db)
    account = _account(db, parent=parent.creator_id)
    video = Video(creator_id=account.creator_id, filename="kept.mp4", transcript=Transcript(corrected_text="手改稿"))
    db.add(video)
    db.flush()
    posts = [PlatformPost(account_id=account.id, platform="douyin", platform_post_id=str(i)) for i in range(10)]
    posts[8].library_hidden_at = now()
    posts[8].local_video_id = video.id
    posts[9].account_id = parent.id
    db.add_all(posts)
    db.flush()
    for post in posts:
        db.add(PlatformPostStat(post_id=post.id, stat_date=today_key(), likes=999, plays=450))
    db.commit()
    client = TikHubClient(mode="real")
    batches: list[list[str]] = []

    def get(path: str, params: dict) -> dict:
        if path.endswith("handler_user_profile"):
            return {"data": {"user": {"nickname": "新昵称", "follower_count": 0}}}
        if path.endswith("fetch_user_post_videos"):
            return {"data": {"aweme_list": [
                {"aweme_id": str(i), "create_time": 1700000000 + i, "statistics": {
                    "digg_count": 0, "share_count": 8, "comment_count": 2, "collect_count": 3,
                }} for i in [1, 0, 2, 8, 8, 4, 3, 9, 7, 6, 5]
            ]}}
        assert path.endswith("fetch_video_statistics")
        ids = params["aweme_ids"].split(",")
        batches.append(ids)
        return {"data": {"statistics_list": [
            {"aweme_id": pid, "play_count": 100 + int(pid)} for pid in reversed(ids)
        ]}}

    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(sync, "make_source", lambda platform: client)
    task = _capture(db, monkeypatch, account)
    assert task["payload"]["owner_id"] == parent.creator_id
    task["payload"]["task_id"] = 831
    result = _run(db, task)
    assert result["job_id"] == db.query(SyncJob).one().id
    assert json.loads(db.query(SyncJob).one().stats)["task_id"] == 831
    assert [len(batch) for batch in batches] == [2, 2, 2, 1]
    assert sorted(pid for batch in batches for pid in batch) == list("3456789")
    assert db.query(BackgroundTask).count() == 0
    assert db.query(PlatformPost).count() == 11
    copy = db.query(PlatformPost).filter_by(account_id=account.id, platform_post_id="9").one()
    assert copy.id != posts[9].id and copy.local_video_id is None
    assert db.query(PlatformPostStat).filter_by(post_id=copy.id).one().plays == 109
    assert video.transcript is not None and video.transcript.corrected_text == "手改稿"
    assert posts[8].library_hidden_at is not None and posts[8].local_video_id == video.id
    for i, post in enumerate(posts):
        stat = db.query(PlatformPostStat).filter_by(post_id=post.id).one()
        assert (stat.likes, stat.plays) == ((0, 100 + i) if 3 <= i <= 8 else (999, 450))
    assert account.nickname == "新昵称"
    assert "归属" not in db.query(SyncJob).one().message


@pytest.mark.parametrize("second_page_fails", [False, True])
def test_restore_partial_values_keep_history_and_two_page_limit(
    db: Session, monkeypatch: pytest.MonkeyPatch, second_page_fails: bool,
) -> None:
    account = _account(db, "bilibili")
    post = PlatformPost(account_id=account.id, platform="bilibili", platform_post_id="aid:5")
    db.add(post)
    db.flush()
    yesterday = PlatformPostStat(post_id=post.id, stat_date="2025-01-01", likes=99, favorites=4, plays=33,
                                  extra='{"unknown_fields":["comments"]}')
    db.add_all([yesterday, CreatorAccountSnapshot(account_id=account.id, snapshot_date="2025-01-01", followers=76)])
    db.commit()
    pages: list[int] = []
    client = TikHubClient(mode="real")

    def get(path: str, params: dict) -> dict:
        if path.endswith("fetch_user_info"):
            return {"data": {"data": {"card": {"name": "新昵称", "likes": 0}}}}
        if path.endswith("fetch_user_post_videos_v2"):
            pages.append(params["page_num"])
            if second_page_fails and len(pages) == 2:
                raise TimeoutError("第二页超时")
            return {"data": {"data": {"archives": [{"aid": 5, "stat": {"view": 44, "like": 0}}],
                                     "page": {"total": 90}}}}
        assert path.endswith("fetch_video_detail") and str(params["aid"]) == "5"
        return {"data": {"data": {"View": {"stat": {"share": 12, "favorite": -1, "reply": "bad"}}}}}

    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(sync, "make_source", lambda platform: client)
    task = _capture(db, monkeypatch, account)
    task["payload"]["task_id"] = 831
    result = _run(db, task)
    assert json.loads(db.query(SyncJob).one().stats)["task_id"] == 831
    if second_page_fails:
        assert result["partial"] == 1 and "第二页" in result["message"]
    assert pages == [1, 2]
    assert (yesterday.likes, yesterday.plays) == (99, 33)
    stat = db.query(PlatformPostStat).filter_by(stat_date=today_key()).one()
    assert (stat.likes, stat.plays, stat.shares, stat.favorites) == (0, 44, 12, 4)
    assert json.loads(stat.extra)["unknown_fields"] == ["comments"]
    assert json.loads(stat.extra)["retained_fields"] == ["favorites"]
    profile = db.query(CreatorAccountSnapshot).filter_by(snapshot_date=today_key()).one()
    assert profile.followers == 76 and profile.likes_total == 0
    assert "followers" in json.loads(profile.raw)["_echo"]["retained_fields"]


def test_hidden_parent_blocks_queued_job_and_new_jobs(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    parent = _account(db)
    account = _account(db, parent=parent.creator_id)
    task = _capture(db, monkeypatch, account)
    parent.creator.deleted_at = now()
    db.commit()
    monkeypatch.setattr(sync, "make_source", lambda *args: pytest.fail("隐藏对象不得调用平台"))
    with pytest.raises(RuntimeError):
        _run(db, task)
    assert db.query(SyncJob).one().status == "failed"
    with pytest.raises(ValueError):
        sync.start_restore_sync(db, creator_id=account.creator_id)
    assert sync.sync_account(db, account)["skipped"]
    assert sync._enabled_account_count(db, account.creator_id) == 0


def test_restore_filters_targets_and_fails_closed(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    account = _account(db)
    other = _account(db)
    account.enabled = False
    db.add(CreatorAccount(creator_id=account.creator_id, platform="bilibili", deleted_at=now()))
    db.commit()
    assert sync.start_restore_sync(db, creator_id=account.creator_id) is None
    with pytest.raises(ValueError):
        sync.start_restore_sync(db, creator_id=account.creator_id, account_id=other.id)
    account.enabled = True
    db.commit()
    client = TikHubClient(mode="real")

    def timeout(*args: Any, **kwargs: Any) -> dict:
        raise TimeoutError("第三方超时")

    monkeypatch.setattr(client, "_get", timeout)
    monkeypatch.setattr(sync, "make_source", lambda platform: client)
    with pytest.raises(RuntimeError):
        _run(db, _capture(db, monkeypatch, account))
    assert db.query(SyncJob).one().status == "failed" and account.sync_status == "failed"
    assert db.query(CreatorAccountSnapshot).count() == db.query(PlatformPostStat).count() == 0


def test_restore_no_posts_updates_only_profile(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    account = _account(db, "xiaohongshu")
    client = TikHubClient(mode="real")

    def get(path: str, params: dict) -> dict:
        if path.endswith("get_user_info"):
            return {"data": {"data": {"nickname": "小红书", "fans": 0, "liked": 8, "note_num_stat": {"posted": 0}}}}
        assert path.endswith("get_user_posted_notes")
        return {"data": {"data": {"notes": []}}}

    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(sync, "make_source", lambda platform: client)
    result = _run(db, _capture(db, monkeypatch, account))
    assert result["posts"] == result["failed"] == result["partial"] == 0
    assert "暂无作品" in result["message"]
    snapshot = db.query(CreatorAccountSnapshot).one()
    assert snapshot.followers == 0 and snapshot.likes_total == 8
    assert json.loads(snapshot.raw)["_echo"]["unknown_fields"] == ["following"]
    assert db.query(PlatformPost).count() == 0


def test_restore_account_deleted_during_request(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    account = _account(db)
    account_id = account.id
    client = TikHubClient(mode="real")
    calls: list[str] = []

    def get(path: str, params: dict) -> dict:
        calls.append(path)
        with Session(db.get_bind()) as other:
            other.query(CreatorAccount).filter_by(id=account_id).update({"deleted_at": now()})
            other.commit()
        return {"data": {"user": {"nickname": "删除后到达的旧值", "follower_count": 50}}}

    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(sync, "make_source", lambda platform: client)
    with pytest.raises(RuntimeError, match="隐藏"):
        _run(db, _capture(db, monkeypatch, account))
    assert len(calls) == 1
    assert db.query(CreatorAccountSnapshot).count() == 0
    db.refresh(account)
    assert account.deleted_at and not account.nickname


def test_restore_xhs_missing_detail_never_fabricates_snapshot(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    account = _account(db, "xiaohongshu")
    client = TikHubClient(mode="real")

    def get(path: str, params: dict) -> dict:
        if path.endswith("get_user_info"):
            return {"data": {"data": {"nickname": "新昵称"}}}
        if path.endswith("get_user_posted_notes"):
            return {"data": {"data": {"notes": [{"id": "a"}, {"id": "b"}, {"id": "c"}]}}}
        assert path.endswith("get_video_note_detail")
        if params["note_id"] == "a":
            return {"data": {"data": {"note": {"liked_count": 0, "likes": 9, "share_count": 3}}}}
        raise TimeoutError()

    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(sync, "make_source", lambda platform: client)
    result = _run(db, _capture(db, monkeypatch, account))
    assert result["partial"] == 1 and result["posts"] == 1
    assert db.query(PlatformPost).count() == 3
    stat = db.query(PlatformPostStat).one()
    assert stat.likes == 0 and stat.shares == 3
    assert set(json.loads(stat.extra)["unknown_fields"]) == {"plays", "favorites", "comments"}


def test_retry_respects_original_targets_and_ignores_later_additions(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _account(db)
    owner_id = first.creator_id
    other = _account(db, "douyin", owner_id)
    old = CreatorAccount(creator_id=owner_id, platform="bilibili", platform_user_id="old", deleted_at=now())
    new = CreatorAccount(creator_id=owner_id, platform="xiaohongshu", platform_user_id="new")
    db.add_all([old, new])
    db.flush()
    original = {"reason": "restore", "owner_id": owner_id, "creator_id": owner_id, "account_id": None,
                "account_ids": [first.id, old.id], "scope": "daily", "top_n": 7}
    failed = BackgroundTask(kind="platform_sync", payload=json.dumps(original), status="failed")
    db.add(failed)
    db.commit()
    captured: list[dict] = []

    def capture(kind: str, payload: dict, fn: Any, **kwargs: Any) -> int:
        captured.append(payload)
        return 77

    monkeypatch.setattr("app.tasks.start_task", capture)
    assert sync.start_restore_sync(db, creator_id=owner_id, retry_task_id=failed.id) == 77
    assert captured[0]["account_ids"] == [first.id]
    with pytest.raises(ValueError):
        sync.start_restore_sync(db, creator_id=owner_id, account_id=first.id, retry_task_id=failed.id)
    with pytest.raises(ValueError):
        sync.start_restore_sync(db, creator_id=other.creator_id, retry_task_id=failed.id)
    for bad in ({"owner_id": other.creator_id}, {"reason": "manual"}, {"account_ids": []}, {"account_ids": [other.id]}):
        failed.payload = json.dumps({**original, **bad})
        db.commit()
        with pytest.raises(ValueError):
            sync.start_restore_sync(db, creator_id=owner_id, retry_task_id=failed.id)
    failed.kind = "card_sync"
    failed.payload = json.dumps(original)
    db.commit()
    with pytest.raises(ValueError):
        sync.start_restore_sync(db, creator_id=owner_id, retry_task_id=failed.id)
    assert len(captured) == 1


def test_restore_creator_uses_own_credential_and_trusted_zero(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.video_review import DouyinCreatorCredential
    from app.services import douyin_creator_sync

    parent = _account(db)
    a = _account(db, parent=parent.creator_id)
    db.add(DouyinCreatorCredential(account_id=a.id, cookie_value="mock", enabled=True, status="valid"))
    db.commit()
    client = TikHubClient(mode="real")
    calls: list[int] = []

    def cookie(session: Session, account_id: int, source: TikHubClient) -> str:
        calls.append(account_id)
        return "mock"

    def get(path: str, params: dict) -> dict:
        assert path.endswith("handler_user_profile")
        return {"data": {"user": {"nickname": "本人", "follower_count": 1,
                                  "total_favorited": 0, "aweme_count": 7, "following_count": 0}}}

    def post(path: str, payload: dict) -> dict:
        assert path.endswith("fetch_item_list")
        return {"data": {"items": [
            {"id": str(i), "metrics": {"view_count": "0", "like_count": 1, "favorite_count": 2,
                                        "share_count": 3, "comment_count": 4}}
            for i in range(7)
        ]}}

    monkeypatch.setattr(douyin_creator_sync, "_cookie", cookie)
    monkeypatch.setattr(client, "_get", get)
    monkeypatch.setattr(client, "_post", post)
    monkeypatch.setattr(sync, "make_source", lambda platform: client)
    result = _run(db, _capture(db, monkeypatch, a))
    assert calls == [a.id]
    assert result["posts"] == 7 and result["partial"] == 1 and result["failed"] == 0
    assert "封面未保存" in result["message"]
    rows = db.query(PlatformPostStat).all()
    assert len(rows) == 7
    assert all(row.source == "tikhub_creator" and row.plays == 0 for row in rows)
    assert all(json.loads(row.extra)["unknown_fields"] == [] for row in rows)
