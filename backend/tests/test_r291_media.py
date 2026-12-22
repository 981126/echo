"""R-291 视频同步、公开原文复用和部分失败回执。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import fresh_engine
from sqlalchemy.orm import Session

from app.config import get_settings
from app.core.timeutil import now
from app.models.platform import Creator, CreatorAccount, PlatformPost
from app.models.task import BackgroundTask
from app.models.video import Transcript, Video
from app.services import ingest, media_downloader, media_ensure, platform_sync


@pytest.fixture(autouse=True)
def _media_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "videos_dir", tmp_path / "videos")
    monkeypatch.setattr(get_settings(), "covers_dir", tmp_path / "covers")


def _post(db: Session, uid: str = "uid") -> PlatformPost:
    owner = Creator(kind="owner", name="测试")
    db.add(owner)
    db.flush()
    account = CreatorAccount(creator_id=owner.id, platform="douyin", platform_user_id=uid)
    db.add(account)
    db.flush()
    post = PlatformPost(
        account_id=account.id, platform="douyin", platform_post_id="100", title="同一作品",
        raw=json.dumps({"aweme_id": "100", "author": {"sec_uid": uid}, "video": {"vid": "v1"}}),
    )
    db.add(post)
    db.commit()
    return post


def _download(db: Session, posts: list[PlatformPost], on_try=None) -> tuple[str, PlatformPost]:
    path = get_settings().videos_dir / f"download-{posts[0].id}.mp4"
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_bytes(b"same content")
    return path.name, posts[0]


def _fail(*args: object, **kwargs: object) -> None:
    raise RuntimeError("平台失败 https://example.test/?secret=redacted")


def test_partial_success_survives_comment_and_transcription_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(fresh_engine()) as db:
        post = _post(db)
        bg = BackgroundTask(kind="card_sync", payload=json.dumps({"post_id": post.id}))
        db.add(bg)
        db.commit()
        monkeypatch.setattr(platform_sync, "sync_post_comments", _fail)
        monkeypatch.setattr(media_ensure, "_download_pick", _download)
        monkeypatch.setattr(ingest, "import_video_task", _fail)
        stats = media_ensure.run_card_sync_queue(db, [(post.id, bg.id)])
        db.expire_all()
        assert stats["downloaded"] == 1 and stats["transcribed"] == 0
        assert post.local_video_id
        assert "secret" not in bg.result + bg.note + bg.error
        result = json.loads(bg.result)
        assert result["outcome"] == "partial"
        assert result["download"]["state"] == "downloaded"
        assert result["transcript"]["state"] == result["posts"][0]["comments"]["state"] == "failed"


def test_empty_file_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(media_ensure, "_videos_dir", lambda: tmp_path)
    (tmp_path / "empty.mp4").touch()
    assert not media_ensure.has_real_file(Video(filename="empty.mp4"))


def test_http_success_with_html_is_not_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def html(url: str, headers: dict, dest: Path) -> None:
        dest.write_bytes(b"<html>login</html>")

    monkeypatch.setattr(media_downloader, "_stream_to", html)
    dest = tmp_path / "temp.mp4"
    with pytest.raises(media_downloader.MediaDownloadError):
        media_downloader.download_platform_video({"kind": "mp4", "urls": ["x"]}, "douyin", dest)
    assert not dest.exists()


def test_automatic_asr_keeps_corrected_text(monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(fresh_engine()) as db:
        path = get_settings().videos_dir / "video.mp4"
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"content")
        video = Video(filename=path.name, tags_confirmed=True, is_ad=True)
        video.transcript = Transcript(transcript_text="", corrected_text="我手改的")
        db.add(video)
        db.commit()
        monkeypatch.setattr(ingest, "correct_transcript", lambda text, db: "新校对")
        ingest.import_video_task(db, {"video_id": video.id, "auto": True})
        db.expire_all()
        assert video.transcript.corrected_text == "我手改的"
        assert video.transcript.transcript_text
        assert video.transcript.raw_file_sha256


def test_reuse_public_video_and_only_raw_text(monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(fresh_engine()) as db:
        post = _post(db)
        monkeypatch.setattr(media_ensure, "_download_pick", _download)
        first = media_ensure.platform_media_task(db, {"post_id": post.id, "part": "video"})
        original = db.get(Video, first["video_id"])
        assert original and original.public_source_key and original.public_file_sha256
        original.transcript.corrected_text = "不能复制"
        original.transcript.source_text = "私稿"
        original.tags = '["私有标签"]'
        db.get(Creator, original.creator_id).deleted_at = now()
        db.commit()
        target = _post(db)
        monkeypatch.setattr(media_ensure, "_download_pick", _fail)
        monkeypatch.setattr(ingest, "import_video_task", _fail)
        res = media_ensure.platform_media_task(db, {"post_id": target.id, "part": "video"})
        db.expire_all()
        assert res["download"]["state"] == res["transcript"]["state"] == "reused"
        copy = db.get(Video, target.local_video_id)
        assert copy and copy.id != original.id and copy.filename != original.filename
        assert copy.tags != original.tags
        assert copy.transcript.transcript_text == original.transcript.transcript_text
        assert not copy.transcript.corrected_text and not copy.transcript.source_text
        (get_settings().videos_dir / copy.filename).unlink()
        assert media_ensure.has_real_file(original)


def test_cover_only_never_downloads_or_transcribes(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import platform_assets
    from app.services.media_progress import stage

    with Session(fresh_engine()) as db:
        post = _post(db)
        monkeypatch.setattr(media_ensure, "_download_pick", _fail)
        monkeypatch.setattr(ingest, "import_video_task", _fail)
        monkeypatch.setattr(platform_assets, "ensure_post_cover", lambda db, p: stage("downloaded"))
        result = media_ensure.platform_media_task(db, {"post_id": post.id, "part": "cover"})
        assert result["outcome"] == "complete"
        assert result["posts"][0]["cover"]["state"] == "downloaded"
        assert result["download"]["state"] == result["transcript"]["state"] == "not_requested"
        assert not post.local_video_id


@pytest.mark.parametrize("expired", [True, False])
def test_refresh_only_expired_stream(monkeypatch: pytest.MonkeyPatch, expired: bool) -> None:
    from app.services.platform.tikhub import TikHubClient

    attempts: list[int] = []

    def source(*args: object, **kwargs: object) -> dict:
        attempts.append(1)
        return {"kind": "mp4", "urls": ["v"]}

    def stream(source: dict, platform: str, dest: Path) -> None:
        if len(attempts) == 1:
            if expired:
                raise media_downloader.ExpiredVideoURL()
            raise media_downloader.MediaDownloadError()
        dest.write_bytes(b"valid")

    with Session(fresh_engine()) as db:
        post = _post(db)
        monkeypatch.setattr(TikHubClient, "fetch_video_source", source)
        monkeypatch.setattr(media_ensure, "download_platform_video", stream)
        if expired:
            name, _ = media_ensure._download_pick(db, [post])
            assert (get_settings().videos_dir / name).read_bytes() == b"valid"
        else:
            with pytest.raises(media_downloader.MediaDownloadError):
                media_ensure._download_pick(db, [post])
        assert len(attempts) == (2 if expired else 1)


def test_hidden_during_download_cleans_own_file(monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(fresh_engine()) as db:
        post = _post(db)

        def hide(s: Session, posts: list[PlatformPost], on_try=None) -> tuple[str, PlatformPost]:
            created = _download(s, posts)
            posts[0].library_hidden_at = now()
            s.commit()
            return created

        monkeypatch.setattr(media_ensure, "_download_pick", hide)
        result = media_ensure.platform_media_task(db, {"post_id": post.id, "part": "video"})
        assert result["download"]["reason_code"] == "ownership_conflict"
        assert not post.local_video_id
        assert not (get_settings().videos_dir / f"download-{post.id}.mp4").exists()


@pytest.mark.parametrize("change", ["private", "uid", "manual", "content", "version"])
def test_unverified_source_forces_independent_download(monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    with Session(fresh_engine()) as db:
        post = _post(db)
        monkeypatch.setattr(media_ensure, "_download_pick", _download)
        original = media_ensure.platform_media_task(db, {"post_id": post.id, "part": "video"})
        source = db.get(Video, original["video_id"])
        assert source
        target = _post(db, "other" if change == "uid" else "uid")
        if change == "content":
            (get_settings().videos_dir / source.filename).write_bytes(b"changed")
        elif change == "manual":
            source.public_source_key = ""
        elif change == "private":
            target.raw = json.dumps({**json.loads(target.raw), "status": {"private_status": 1}})
        elif change == "version":
            target.raw = json.dumps({**json.loads(target.raw), "video": {"vid": "new"}})
        db.commit()
        result = media_ensure.platform_media_task(db, {"post_id": target.id, "part": "video"})
        assert result["download"]["state"] == "downloaded"
        assert result["transcript"]["state"] == "done"


def test_concurrent_public_source_has_one_transfer(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from app.services import media_progress

    engine = fresh_engine()
    with Session(engine) as db:
        jobs = []
        for _ in range(2):
            post = _post(db)
            task = BackgroundTask(kind="platform_media", status="running", payload=json.dumps({"post_id": post.id}))
            db.add(task)
            db.commit()
            jobs.append({"task_id": task.id, "post_id": post.id, "part": "video"})

    started, waiting = threading.Event(), threading.Event()
    sent: list[int] = []
    save = media_progress.save

    def signal(s: Session, result: dict) -> None:
        save(s, result)
        if result.get("_waiting"):
            waiting.set()

    def download(s: Session, posts: list[PlatformPost], on_try=None) -> tuple[str, PlatformPost]:
        sent.append(posts[0].id)
        started.set()
        assert waiting.wait(5)
        return _download(s, posts)

    def work(job: dict) -> dict:
        with Session(engine) as s:
            return media_ensure.platform_media_task(s, job)

    monkeypatch.setattr(media_progress, "save", signal)
    monkeypatch.setattr(media_ensure, "_download_pick", download)
    with ThreadPoolExecutor(2) as ex:
        first = ex.submit(work, jobs[0])
        assert started.wait(5)
        second = ex.submit(work, jobs[1])
        result1, result2 = first.result(timeout=10), second.result(timeout=10)
    assert len(sent) == 1
    assert result1["download"]["state"] == "downloaded"
    assert result2["download"]["state"] == result2["transcript"]["state"] == "reused"
    assert result1["video_id"] != result2["video_id"]
    assert not any(key.startswith("_") for key in result2)


def test_retry_pending_only_for_unconfirmed_step() -> None:
    from app.services.media_progress import stage

    with Session(fresh_engine()) as db:
        post = _post(db)
        other = _post(db)
        pending = stage("pending_check", "request_unknown", "待核对")
        task = BackgroundTask(kind="platform_media", status="done", payload=json.dumps({"post_id": post.id}),
                              result=json.dumps({"download": pending, "posts": []}))
        db.add(task)
        db.commit()
        assert media_ensure.retry_pending(db, [post], "video")
        assert not media_ensure.retry_pending(db, [other], "video")
        assert not media_ensure.retry_pending(db, [post], "cover")
        task.result = json.dumps({"download": stage("not_requested"), "posts": [{"post_id": post.id, "cover": pending}]})
        db.commit()
        assert media_ensure.retry_pending(db, [post], "cover")
        assert not media_ensure.retry_pending(db, [post], "video")


def test_complete_video_missing_cover_only_schedules_cover(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import platform_assets
    from app.services.media_progress import stage

    with Session(fresh_engine()) as db:
        post = _post(db)
        monkeypatch.setattr(media_ensure, "_download_pick", _download)
        media_ensure.platform_media_task(db, {"post_id": post.id, "part": "video"})
        assert media_ensure.inspect_media(db, post_id=post.id)["action"] == "cover"
        sent: list[dict] = []
        monkeypatch.setattr(media_ensure, "start_task", lambda kind, payload, fn, **kw: sent.append(payload) or 77)
        receipt = media_ensure.submit_media_task(db, post_id=post.id)
        assert receipt["status"] == "started" and receipt["action"] == "cover"
        monkeypatch.setattr(media_ensure, "_download_pick", _fail)
        monkeypatch.setattr(ingest, "import_video_task", _fail)
        monkeypatch.setattr(platform_assets, "ensure_post_cover", lambda db, p: stage("downloaded"))
        result = media_ensure.platform_media_task(db, {**sent[0], "task_id": 77})
        assert result["posts"][0]["cover"]["state"] == "downloaded"
        assert not result["downloaded"] and not result["transcribed"]
        assert result["outcome"] == "complete"


def test_missing_cover_and_video_share_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    from io import BytesIO

    from PIL import Image

    from app.services import platform_assets
    from app.services.platform import base
    from app.services.platform.tikhub import TikHubClient

    calls: list[str] = []

    def detail(path: str, params: dict) -> dict:
        calls.append(path)
        return {"data": {"aweme_detail": {"aweme_id": "100", "author": {"sec_uid": "uid"},
                         "video": {"cover": {"url_list": ["https://example.test/cover"]},
                                   "play_addr": {"url_list": ["https://example.test/video"]}}}}}

    def image(url: str, platform: str, stem: str, directory: Path) -> Path:
        buffer = BytesIO()
        Image.new("RGB", (320, 180), "blue").save(buffer, format="PNG")
        directory.mkdir(exist_ok=True, parents=True)
        dest = directory / "local-cover.png"
        dest.write_bytes(buffer.getvalue())
        return dest

    def download(source: dict, platform: str, dest: Path) -> None:
        dest.write_bytes(b"same content")

    with Session(fresh_engine()) as db:
        post = _post(db)
        task = BackgroundTask(kind="platform_media", status="running")
        db.add(task)
        db.commit()
        client = TikHubClient(mode="real")
        monkeypatch.setattr(client, "_get_once", detail)
        monkeypatch.setattr(base, "make_source", lambda platform: client)
        monkeypatch.setattr(platform_assets, "make_client", lambda: client)
        monkeypatch.setattr(platform_assets, "_fetch_cover", image)
        monkeypatch.setattr(media_ensure, "download_platform_video", download)
        res = media_ensure.platform_media_task(db, {"post_id": post.id, "task_id": task.id})
        assert res["download"]["state"] == res["posts"][0]["cover"]["state"] == "downloaded"
        assert len(calls) == 1


@pytest.mark.parametrize("error,code", [(13, "video_dir_denied"), (28, "disk_full"), (5, "video_io_error")])
def test_io_error_prevents_requests_and_hides_paths(
    monkeypatch: pytest.MonkeyPatch, error: int, code: str,
) -> None:
    from app.services.platform import base

    def broken() -> None:
        raise OSError(error, "secret_path")

    with Session(fresh_engine()) as db:
        post = _post(db)
        monkeypatch.setattr(media_ensure, "_probe_directory", broken)
        monkeypatch.setattr(base, "make_source", lambda *args: pytest.fail("不能请求平台"))
        result = media_ensure.platform_media_task(db, {"post_id": post.id, "part": "video"})
        assert result["download"]["reason_code"] == code
        assert "secret" not in str(result)
        assert db.query(Video).count() == 0


def test_real_video_stream_survives_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    def mp4(url: str, headers: dict, dest: Path) -> None:
        subprocess.run([media_downloader._ffmpeg_exe(), "-v", "error", "-f", "lavfi",
                        "-i", "color=blue:s=32x32:d=0.1", "-c:v", "mpeg4", str(dest)],
                       check=True, timeout=10)

    monkeypatch.setattr(media_downloader, "_stream_to", mp4)
    dest = tmp_path / "temp.mp4"
    media_downloader.download_platform_video({"kind": "mp4", "urls": ["x"]}, "douyin", dest)
    assert dest.stat().st_size > 0


def test_public_copy_keeps_target_correction_and_links_unique_file(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import media_naming

    with Session(fresh_engine()) as db:
        post, target = _post(db), _post(db)
        monkeypatch.setattr(media_ensure, "_download_pick", _download)
        first = media_ensure.platform_media_task(db, {"post_id": post.id, "part": "video"})
        source = db.get(Video, first["video_id"])
        assert source
        old = Video(filename="__cloud__target", creator_id=db.get(CreatorAccount, target.account_id).creator_id)
        old.transcript = Transcript(source_text="我的文案", corrected_text="我的校对稿")
        db.add(old)
        db.flush()
        target.local_video_id = old.id
        db.commit()
        dest = get_settings().videos_dir / f"{media_naming.media_stem('douyin', target.title, '视频')}.mp4"
        dest.write_bytes(b"occupied")
        result = media_ensure.platform_media_task(db, {"post_id": target.id, "part": "video"})
        db.expire_all()
        assert result["video_id"] == old.id and result["download"]["state"] == "reused"
        assert result["transcript"]["state"] == "reused"
        assert old.transcript.corrected_text == "我的校对稿" and old.transcript.source_text == "我的文案"
        assert old.transcript.transcript_text == source.transcript.transcript_text
        assert (get_settings().videos_dir / old.filename).samefile(get_settings().videos_dir / source.filename)
        assert dest.read_bytes() == b"occupied"


def test_legacy_structured_evidence_without_transcription_proof_only_shares_video() -> None:
    from datetime import timedelta

    from app.services.media_reuse import file_digest, find_copy, public_key

    with Session(fresh_engine()) as db:
        post, target = _post(db), _post(db)
        path = get_settings().videos_dir / "legacy.mp4"
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"legacy content")
        video = Video(filename=path.name, creator_id=db.get(CreatorAccount, post.account_id).creator_id,
                      platform_post_id="douyin:100")
        video.transcript = Transcript(asr_status="done", transcript_text="不能随意复用")
        db.add(video)
        db.flush()
        post.local_video_id = video.id
        db.commit()
        key = public_key(db, target)
        assert find_copy(db, path.parent, target, key) is None
        result = {"downloaded": True, "video_id": video.id, "file": video.filename, "sha256": file_digest(path)}
        task = BackgroundTask(kind="platform_media", status="done", payload=json.dumps({"post_id": post.id}),
                              result=json.dumps(result), created_at=now() - timedelta(minutes=1),
                              updated_at=now() + timedelta(minutes=1))
        db.add(task)
        db.commit()
        copy = find_copy(db, path.parent, target, key)
        assert copy and copy.path == path and not copy.text
        assert video.public_source_key is None and video.transcript.raw_file_sha256 is None


def test_legacy_one_way_binding_requires_same_owner_and_unique_source() -> None:
    with Session(fresh_engine()) as db:
        post, other = _post(db), _post(db)
        path = get_settings().videos_dir / "legacy.mp4"
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"valid")
        owner = db.get(CreatorAccount, post.account_id).creator_id
        video = Video(filename=path.name, creator_id=owner, platform_post_id="douyin:100")
        db.add(video)
        db.commit()
        assert media_ensure._find_video(db, [post]) == video
        assert media_ensure._find_video(db, [other]) is None
        db.add(Video(filename="other.mp4", creator_id=owner, platform_post_id="douyin:100"))
        db.commit()
        assert media_ensure._find_video(db, [post]) is None
