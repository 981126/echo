"""R-291 公开详情复用、账号内作品与本地封面。"""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import fresh_engine
from PIL import Image
from sqlalchemy.orm import Session

from app.api.videos import get_video
from app.config import get_settings
from app.models.platform import Creator, CreatorAccount, PlatformPost
from app.models.video import Video
from app.services import platform_sync as sync
from app.services.operations import operation_context
from app.services.platform.base import PostData
from app.services.platform.tikhub import TikHubClient


def _image() -> bytes:
    buf = BytesIO()
    Image.new("RGB", (500, 900), "blue").save(buf, format="PNG")
    return buf.getvalue()


def _account(db: Session, uid: str = "same") -> CreatorAccount:
    creator = Creator(name="测试", kind="owner")
    db.add(creator)
    db.flush()
    account = CreatorAccount(creator_id=creator.id, platform="douyin", platform_user_id=uid)
    db.add(account)
    db.commit()
    return account


def test_detail_after_statistics(monkeypatch: pytest.MonkeyPatch) -> None:
    fresh_engine()
    client = TikHubClient(mode="real")
    calls: list[str] = []

    def get(path: str, params: dict) -> dict:
        calls.append(path)
        return {"data": {"aweme_detail": {"aweme_id": "18", "statistics": {"digg_count": 8},
                                          "video": {"play_addr": {"url_list": ["https://example.test/video"]}}}}}

    monkeypatch.setattr(client, "_get_once", get)
    with operation_context(str(uuid4())):
        assert client.fetch_post_stats("douyin", "18")["likes"] == 8
        assert client.fetch_video_source("douyin", "18")
    assert len(calls) == 1


def test_same_public_post_distinct_local_accounts() -> None:
    with Session(fresh_engine()) as db:
        a, b, c = _account(db), _account(db), _account(db, "different")
        client = TikHubClient(mode="mock")
        post = PostData("18", title="公开视频", stats={"likes": 0}, raw={"author": {"sec_uid": "same"}})
        first = sync._ensure_post(db, a, post, client)
        second = sync._ensure_post(db, b, post, client)
        assert first.id != second.id and first.account_id == a.id and second.account_id == b.id
        with pytest.raises(ValueError, match="归属"):
            sync._ensure_post(db, c, post, client)


def test_drawer_uses_local_cover(tmp_path: Path) -> None:
    with Session(fresh_engine()) as db:
        account = _account(db)
        video = Video(creator_id=account.creator_id, filename="__cloud__18")
        db.add(video)
        db.flush()
        path = get_settings().covers_dir / "post.png"
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(_image())
        db.add(PlatformPost(account_id=account.id, platform="douyin", platform_post_id="18",
                            cover_path=path.name, local_video_id=video.id))
        db.commit()
        result = get_video(video.id, db)
        assert result.cover_url == "/covers/post.png"


def test_single_card_cover_repair_replay_and_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import threading
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from app.core.timeutil import now
    from app.main import app
    from app.models.task import BackgroundTask
    from app.models.video import Transcript
    from app.models.work import Work
    from app.services import platform_assets

    calls: list[str] = []
    thread_list: list[threading.Thread] = []
    start = threading.Thread.start

    def capture(thread: threading.Thread) -> None:
        start(thread)
        if thread.name.endswith("(worker)"):
            thread_list.append(thread)

    class CDN:
        def get(self, url: str, **kwargs: object) -> SimpleNamespace:
            calls.append(url)
            return SimpleNamespace(status_code=200, content=_image())

    monkeypatch.setattr(platform_assets, "get_client", lambda *a, **k: CDN())
    client = TestClient(app)
    with Session(fresh_engine()) as db:
        account = _account(db)
        owner = account.creator_id
        work = Work(creator_id=owner, title="三平台合并素材")
        db.add(work)
        db.flush()
        s = get_settings()
        s.videos_dir.mkdir(parents=True, exist_ok=True)
        (s.videos_dir / "three.mp4").write_bytes(b"existing")
        video = Video(creator_id=owner, work_id=work.id, filename="three.mp4",
                      transcript=Transcript(transcript_text="原始文字", corrected_text="手改", asr_status="done"))
        db.add(video)
        db.flush()
        for platform in ("douyin", "xiaohongshu", "bilibili"):
            if platform != "douyin":
                account = CreatorAccount(creator_id=owner, platform=platform, platform_user_id="uid")
                db.add(account)
                db.flush()
            db.add(PlatformPost(platform=platform, account_id=account.id, work_id=work.id,
                                platform_post_id="18", local_video_id=video.id,
                                cover_url=f"https://cdn.example.test/{platform}.png"))
        db.commit()
        wid, vid = work.id, video.id
        headers = {"Idempotency-Key": str(uuid4())}
        url = "/api/platform/media/retry"
        payload = {"work_id": wid, "part": "cover"}
        assert client.post(url, json={**payload, "video_id": vid}).status_code == 422
        assert client.post(url, json={"work_id": wid, "part": "unknown"}).status_code == 422
        monkeypatch.setattr(threading.Thread, "start", capture)
        res = client.post(url, json=payload, headers=headers)
        assert res.status_code == 200, res.text
        tid = res.json()["task_id"]
        for thread in thread_list:
            thread.join(10)
            assert not thread.is_alive()
        assert client.post(url, json=payload, headers=headers).json()["task_id"] == tid
        assert db.query(BackgroundTask).count() == 1
        status = client.get(f"/api/tasks/{tid}").json()
        assert status["status"] == "done", status
        result = json.loads(status["result"])
        assert "source_ids" not in status["payload"]
        assert result["download"]["state"] == result["transcript"]["state"] == "not_requested"
        assert len(calls) == 3 and len(set(calls)) == 3
        details = client.get(f"/api/videos/{vid}").json()
        assert len(details["cover_candidates"]) == 3 and details["cover_origin"] == "platform"
        assert details["hasVideo"] and details["cover_missing_count"] == 0
        assert all(client.get(u).content == _image() for u in details["cover_candidates"])
        card = client.get("/api/library", params={"creator_id": owner}).json()["items"][0]
        assert card["cover_candidates"] == details["cover_candidates"]
        assert client.post(url, json=payload).json()["status"] == "skip"
        assert len(calls) == 3
        db.query(PlatformPost).update({"library_hidden_at": now()})
        db.commit()
        assert client.get(f"/api/tasks/{tid}").status_code == 404
        assert client.post(url, json=payload).status_code == 404
        assert client.post(url, json=payload, headers=headers).status_code == 404


def test_merged_task_counts_and_job_visibility() -> None:
    import json

    from app.api.platform import list_jobs
    from app.models.platform import SyncJob
    from app.models.task import BackgroundTask
    from app.services.sync_results import job_items, summarize

    with Session(fresh_engine()) as db:
        account = _account(db)
        queue = []
        for i in range(2):
            p = PlatformPost(account_id=account.id, platform="douyin", platform_post_id=str(i))
            db.add(p)
            db.flush()
            task = BackgroundTask(kind="card_sync", status="done")
            db.add(task)
            db.flush()
            queue.append([p.id, task.id])
            task.result = json.dumps({"media_task_id": queue[0][1], "download": {"state": "reused"},
                                      "transcript": {"state": "existing"}, "posts": [
                                          {"post_id": p.id, "cover": {"state": "failed" if i else "downloaded"}}]})
        stats = {"accounts": [{"account_id": account.id, "queue": queue}]}
        job = SyncJob(job_type="daily", creator_id=account.creator_id, status="done", stats=json.dumps(stats))
        db.add(job)
        db.commit()
        report = summarize(job_items(db, account.creator_id, stats))
        assert report["outcome"] == "partial"
        assert report["summary"]["video"] == {"total": 1, "reused": 1}
        assert report["summary"]["cover"] == {"total": 2, "failed": 1, "downloaded": 1}
        assert "media_items" not in list_jobs(creator_id=account.creator_id, db=db)["items"][0]
        assert len(list_jobs(job_id=job.id, db=db)["items"][0]["media_items"]) == 2
        account.enabled = False
        db.commit()
        assert not list_jobs(job_id=job.id, db=db)["items"][0]["media_items"]


def test_local_batch_and_work_keep_media_when_metrics_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from app.api.platform import sync_video_data, sync_work
    from app.api.tasks import get_task
    from app.models.task import BackgroundTask
    from app.models.work import Work
    from app.services import media_ensure

    with Session(fresh_engine()) as db:
        a = _account(db)
        db.add_all(Video(creator_id=a.creator_id, filename=f"batch{i}.mp4") for i in (1, 2))
        work = Work(creator_id=a.creator_id, title="测试")
        db.add(work)
        db.flush()
        db.add(PlatformPost(platform="douyin", platform_post_id="12", account_id=a.id, work_id=work.id))
        db.commit()
        directory = get_settings().videos_dir
        directory.mkdir(parents=True, exist_ok=True)
        for i in (1, 2):
            (directory / f"batch{i}.mp4").write_bytes(b"file")
        sent: list[dict] = []

        def submit(db: Session, **target: int) -> dict:
            sent.append(target)
            return {"status": "started", "task_id": len(sent)}

        def metrics_error(*args: object, **kwargs: object) -> None:
            raise RuntimeError("平台指标失败")

        monkeypatch.setattr(media_ensure, "submit_media_task", submit)
        monkeypatch.setattr("app.api.platform.submit_media_task", submit)
        monkeypatch.setattr(sync, "_sync_one_post", metrics_error)
        items = sync.sync_items_batch(db, [{"key": f"v{i}", "kind": "local", "id": i} for i in (1, 2)])["items"]
        assert [i["media"]["task_id"] for i in items] == [1, 2]
        result = sync_work(work.id, db)
        assert result["media"]["task_id"] == 3
        assert result["media_items"][0]["data"]["state"] == "failed"
        video = db.query(Video).first()
        db.query(PlatformPost).one().local_video_id = video.id
        db.commit()
        pid = db.query(PlatformPost).one().id
        db.add(BackgroundTask(id=4, kind="platform_media", status="done", payload=json.dumps({"post_id": pid}),
                              result=json.dumps({"posts": [{"post_id": pid, "cover": {"state": "downloaded"}}]})))
        db.commit()
        monkeypatch.setattr(sync, "_sync_local_post_isolated", metrics_error)
        local = sync_video_data(video.id, db)
        assert local["media"]["task_id"] == 4
        assert local["media_items"][0]["data"]["state"] == "failed"
        task = get_task(4, db)
        assert "sync_stages" not in task.payload
        restored = json.loads(task.result)["posts"][0]
        assert restored["data"]["state"] == "failed" and restored["cover"]["state"] == "downloaded"


def test_cover_works_after_detail_failure_and_keeps_custom(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app.services import platform_assets
    from app.services.platform.tikhub import TikHubUnknownResult

    client = TikHubClient(mode="real")
    attempts = []

    def get(path: str, params: dict) -> dict:
        attempts.append(path)
        raise TikHubUnknownResult("查询结果不明")

    monkeypatch.setattr(client, "_get_once", get)
    monkeypatch.setattr(platform_assets, "make_client", lambda: client)
    monkeypatch.setattr(platform_assets, "get_client",
                        lambda *a, **kw: SimpleNamespace(get=lambda *a, **kw: SimpleNamespace(status_code=200, content=_image())))
    with Session(fresh_engine()) as db, operation_context(str(uuid4())):
        a = _account(db)
        video = Video(creator_id=a.creator_id, filename="__cloud__old", cover_path="custom.png")
        db.add(video)
        db.flush()
        path = get_settings().covers_dir / "custom.png"
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(_image())
        p = PlatformPost(account_id=a.id, platform="douyin", platform_post_id="81", local_video_id=video.id,
                         raw='{"images":[{"url_list":["https://example.test/cover.png"]}]}')
        db.add(p)
        db.commit()
        with pytest.raises(TikHubUnknownResult):
            client.fetch_post_stats(p.platform, p.platform_post_id)
        assert platform_assets.ensure_post_cover(db, p)["state"] == "downloaded"
        assert len(attempts) == 1 and p.cover_path
        assert get_video(video.id, db).cover_origin == "custom"
        assert platform_assets.ensure_post_cover(db, p)["state"] == "existing"
