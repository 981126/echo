"""R-285：隐藏素材不删除资产、引用或快照，缓存与绑定不能让已隐藏卡片回流。"""

from collections.abc import Iterator
import json
from pathlib import Path

from conftest import fresh_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy.orm import Session

from app.api import library, platform, videos, works
from app.config import get_settings
from app.db import get_db
from app.models.draft import Draft
from app.models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostComment, PlatformPostStat, SyncJob
from app.models.video import Transcript, Video
from app.models.work import Work
from app.services import library_service, works_service


@pytest.fixture()
def api() -> Iterator[tuple[TestClient, Session, CreatorAccount]]:
    library_service._CARD_CACHE.clear()
    works_service._WORKS_CACHE.clear()
    with Session(fresh_engine(), autoflush=False) as db:
        owner = Creator(name="我", is_current=True)
        db.add(owner)
        db.flush()
        acc = CreatorAccount(creator_id=owner.id, platform="douyin")
        db.add(acc)
        db.commit()
        app = FastAPI()
        app.include_router(library.router, prefix="/api/library")
        app.include_router(platform.router, prefix="/api/platform")
        app.include_router(videos.router, prefix="/api/videos")
        app.include_router(works.router, prefix="/api/works")
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as client:
            yield client, db, acc


Api = tuple[TestClient, Session, CreatorAccount]


@pytest.mark.parametrize("ref", ["job", "comment"])
def test_cloud_delete_keeps_references(api: Api, ref: str) -> None:
    client, db, acc = api
    video = Video(creator_id=acc.creator_id, filename="bound.mp4")
    db.add(video)
    db.flush()
    post = PlatformPost(account_id=acc.id, platform="douyin", platform_post_id="123",
                        title="被引用", tags='["旧标签"]', local_video_id=video.id)
    db.add(post)
    db.flush()
    link = SyncJob(post_id=post.id, job_type="single") if ref == "job" else PlatformPostComment(post_id=post.id, text="评论")
    stat = PlatformPostStat(post_id=post.id, stat_date="2026-12-22", likes=8)
    db.add_all([link, stat])
    db.commit()
    assert client.get("/api/library").json()["total"] == 1
    assert client.get("/api/works").json()["total"] == 1
    url = f"/api/works/{post.id}?kind=post"
    assert client.delete(url).json()["removed"] == 1
    assert client.delete(url).json()["removed"] == 0
    assert client.get(f"/api/works/by-post/{post.id}").status_code == 404
    assert client.post(f"/api/platform/posts/{post.id}/to-material").status_code == 404
    db.refresh(link)
    assert link.post_id == stat.post_id == post.id and post.local_video_id == video.id
    post.title = "同步后的标题"
    db.commit()
    page = client.get("/api/library?kw=标题").json()
    assert page["total"] == page["filtered_total"] == 0 and page["facets"]["tags"] == []
    assert client.get("/api/videos").json()["total"] == client.get("/api/works").json()["total"] == 0


def test_local_delete_preserves_files_script_and_draft(api: Api, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, db, acc = api
    for name in ("videos_dir", "covers_dir"):
        monkeypatch.setattr(get_settings(), name, tmp_path)
    video = Video(creator_id=acc.creator_id, filename="v.mp4", cover_path="cover.jpg")
    for file in (video.filename, video.cover_path):
        (tmp_path / file).write_bytes(b"original")
    db.add(video)
    db.flush()
    script = Transcript(video_id=video.id, corrected_text="手改稿")
    draft = Draft(creator_id=acc.creator_id, video_id=video.id)
    db.add_all([script, draft])
    db.commit()
    assert client.get("/api/library").json()["total"] == 1
    url = f"/api/videos/{video.id}"
    assert client.delete(url).status_code == 200
    for file in ("v.mp4", "cover.jpg"):
        assert (tmp_path / file).read_bytes() == b"original"
    assert client.delete(url).json()["changed"] is False
    assert draft.video_id == script.video_id == video.id and script.corrected_text == "手改稿"
    assert client.get("/api/library").json()["items"] == []


def test_work_delete_keeps_all_members_and_excludes_binding_fallbacks(api: Api) -> None:
    client, db, acc = api
    work = Work(creator_id=acc.creator_id, title="合并卡")
    other = CreatorAccount(creator_id=acc.creator_id, platform="bilibili")
    db.add_all([work, other])
    db.flush()
    a = PlatformPost(platform="douyin", account_id=acc.id, work_id=work.id, platform_post_id="p1")
    b = PlatformPost(platform="bilibili", account_id=other.id, work_id=work.id, platform_post_id="p2")
    db.add_all([a, b, Video(creator_id=acc.creator_id, filename="x", platform_post_id="douyin:p1"),
                Video(creator_id=acc.creator_id, filename="y", work_id=work.id)])
    db.commit()
    assert client.delete(f"/api/works/{a.id}?kind=bad").status_code == 422
    assert client.delete(f"/api/works/{a.id}?kind=post").status_code == 409
    assert client.get("/api/library").json()["total"] == 1
    assert client.delete(f"/api/works/{work.id}?kind=work").json()["removed"] == 2
    assert client.get("/api/library").json()["items"] == []
    assert a.work_id == b.work_id == work.id
    assert client.post(f"/api/works/{work.id}/split", json={}).status_code == 409
    assert client.post("/api/works/merge", json={"platform_post_ids": [a.id, b.id]}).status_code == 409


def test_account_and_parent_visibility_and_stat_flags(api: Api) -> None:
    client, db, acc = api
    owner = db.get(Creator, acc.creator_id)
    assert owner
    peer = Creator(name="对标", kind="benchmark", parent_id=owner.id)
    db.add(peer)
    db.flush()
    account = CreatorAccount(creator_id=peer.id, platform="douyin")
    work = Work(creator_id=peer.id, title="两条")
    second = CreatorAccount(creator_id=peer.id, platform="bilibili")
    db.add_all([account, second, work])
    db.flush()
    a = PlatformPost(account_id=account.id, platform="douyin", platform_post_id="p1", work_id=work.id)
    b = PlatformPost(account_id=second.id, platform="bilibili", platform_post_id="p2", work_id=work.id)
    db.add_all([a, b, Video(creator_id=peer.id, filename="local")])
    db.flush()
    flags = {"unknown_fields": ["plays"], "retained_fields": ["likes"]}
    db.add(PlatformPostStat(post_id=a.id, stat_date="2026-12-21", likes=42, extra=json.dumps(flags)))
    db.commit()
    path = f"/api/library?creator_id={peer.id}"
    cards = client.get(path).json()["items"]
    assert len(cards) == 2
    cloud = next(c for c in cards if c["kind"] == "cloud")
    stat = next(p for p in cloud["cloudPosts"] if p["id"] == a.id)["latest_stat"]
    assert stat["unknown_fields"] == ["plays"] and stat["retained_fields"] == ["likes"]
    from app.core.timeutil import now
    second.deleted_at = now()
    db.commit()
    remaining = client.get(path).json()["items"]
    assert next(c for c in remaining if c["kind"] == "cloud")["platforms"] == ["douyin"]
    owner.deleted_at = now()
    db.commit()
    assert client.get("/api/platform/posts").json()["total"] == 0
    assert client.get("/api/platform/creator-summary").json()["items"] == []
    assert client.get(f"/api/platform/accounts/{account.id}/snapshots").status_code == 404
    assert client.get(f"/api/platform/posts/{a.id}/comments").status_code == 404
    assert client.get(path).json()["total"] == 0
    assert client.get(f"/api/works?creator_id={peer.id}").json()["total"] == 0
    owner.deleted_at = None
    db.commit()
    assert client.get(path).json()["total"] == 2


def test_visible_member_keeps_merged_video_editable(api: Api) -> None:
    from app.core.timeutil import now

    client, db, acc = api
    second = CreatorAccount(creator_id=acc.creator_id, platform="bilibili", deleted_at=now())
    work = Work(creator_id=acc.creator_id, title="合并卡")
    db.add_all([second, work])
    db.flush()
    video = Video(creator_id=acc.creator_id, filename="两平台", work_id=work.id)
    visible = PlatformPost(account_id=acc.id, platform="douyin", platform_post_id="11", work_id=work.id)
    hidden = PlatformPost(account_id=second.id, platform="bilibili", platform_post_id="22", work_id=work.id, title="原题")
    db.add_all([video, visible, hidden])
    db.commit()
    url = f"/api/videos/{video.id}"
    detail = client.get(url).json()
    assert detail["platforms"] == ["douyin"]
    assert [link["post_id"] for link in detail["platform_links"]] == [visible.id]
    assert client.patch(url, json={"title": "新题"}).is_success
    assert visible.title == "新题" and hidden.title == "原题"
    acc.deleted_at = now()
    db.commit()
    assert client.get(url).status_code == 404


def test_restore_retry_rejects_duplicates_and_wrong_target(api: Api) -> None:
    from app.models.task import BackgroundTask

    client, db, acc = api
    payload = {"reason": "restore", "creator_id": acc.creator_id, "account_id": acc.id}
    task = BackgroundTask(kind="platform_sync", status="running", payload=json.dumps({**payload, "scope": "daily"}))
    db.add(task)
    db.commit()
    path = "/api/platform/sync"
    assert client.post(path, json={**payload, "creator_id": 999}).status_code == 404
    assert client.post(path, json={**payload, "account_id": 999}).status_code == 404
    assert client.post(path, json={**payload, "retry_task_id": task.id}).status_code == 409


def test_restored_name_invalidates_works_cache(api: Api) -> None:
    from app.core.timeutil import now

    client, db, acc = api
    db.add(PlatformPost(account_id=acc.id, platform="douyin", platform_post_id="22"))
    db.commit()
    assert client.get("/api/works").json()["items"][0]["posts"][0]["creator_name"] == "我"
    acc.deleted_at = now()
    db.commit()
    assert client.get("/api/works").json()["total"] == 0
    acc.deleted_at = None
    acc.nickname = "恢复账号"
    acc.creator.name = "新名字"
    db.commit()
    fresh = client.get("/api/works").json()["items"][0]["posts"][0]
    assert (fresh["creator_name"], fresh["account_nickname"]) == ("新名字", "恢复账号")


def test_links_and_conversions_follow_source_creator(api: Api) -> None:
    client, db, acc = api
    peer = Creator(name="对标", kind="benchmark", parent_id=acc.creator_id)
    db.add(peer)
    db.flush()
    account = CreatorAccount(creator_id=peer.id, platform="douyin")
    video = Video(creator_id=peer.id, filename="source.mp4")
    db.add_all([account, video])
    db.flush()
    a = PlatformPost(account_id=account.id, platform="douyin", platform_post_id="101")
    b = PlatformPost(account_id=account.id, platform="douyin", platform_post_id="102")
    db.add_all([a, b])
    db.commit()
    link = {"links": {"douyin": "https://www.douyin.com/video/103"}}
    assert client.post(f"/api/platform/videos/{video.id}/bind-links", json=link).is_success
    assert db.query(PlatformPost).filter_by(local_video_id=video.id).one().account_id == account.id
    results = [
        client.post(f"/api/platform/posts/{a.id}/to-material"),
        client.post("/api/works/to-local", data={"post_id": b.id}),
    ]
    for response in results:
        assert response.is_success
        converted = db.get(Video, response.json()["video_id"])
        assert converted and converted.creator_id == peer.id
