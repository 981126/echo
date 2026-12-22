"""R-291 素材库范围、绑定、恢复和操作回执。"""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import fresh_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.api import library, operation_route
from app.config import get_settings
from app.models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostStat
from app.models.video import Transcript, Video
from app.models.work import Work
from app.services import library_service, video_query

DAY = datetime(2026, 12, 21, 10)
Api = tuple[TestClient, Session]


@pytest.fixture()
def api(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Api]:
    library_service._CARD_CACHE.clear()
    for key in ("videos_dir", "covers_dir"):
        monkeypatch.setattr(get_settings(), key, tmp_path)
    with Session(fresh_engine(), expire_on_commit=False) as db:
        db.add(Creator(id=1, is_current=True))
        db.flush()
        db.add(Creator(id=2, kind="benchmark", parent_id=1))
        db.flush()
        db.add_all([
            CreatorAccount(id=1, creator_id=1, platform="douyin"),
            CreatorAccount(id=2, creator_id=1, platform="bilibili"),
            CreatorAccount(id=3, creator_id=2, platform="douyin"),
            CreatorAccount(id=4, creator_id=1, platform="xiaohongshu", enabled=False),
        ])
        db.commit()
        app = FastAPI()
        app.include_router(library.router, prefix="/api/library")
        app.include_router(operation_route.router, prefix="/api/operations")
        with TestClient(app) as client:
            yield client, db


def _post(db: Session, n: int, account: int = 1, **kwargs: object) -> PlatformPost:
    post = PlatformPost(id=n, account_id=account, platform=db.get_one(CreatorAccount, account).platform,
                        platform_post_id=str(n), publish_time=DAY, **kwargs)
    db.add(post)
    return post


def _cards(client: TestClient, scope: str = "deleted", creator: int = 1) -> dict[str, dict]:
    data = client.get(f"/api/library?creator_id={creator}&deletion={scope}").json()
    return {item["key"]: item for item in data["items"]}


def _payload(card: dict) -> dict:
    return {"creator_id": card["creator_id"], (card["type"] or "video") + "_id": card["id"],
            "restore_version": card["restore_version"]}


def test_library_scope_filters_mixed_work_before_grouping_and_paging(api: Api) -> None:
    client, db = api
    db.add(Work(id=1, creator_id=1, title="合并"))
    db.flush()
    _post(db, 1, library_hidden_at=DAY, tags='["已删除"]')
    _post(db, 2, work_id=1, tags='["正常"]')
    _post(db, 3, 2, work_id=1, library_hidden_at=DAY, tags='["合并删除"]')
    _post(db, 4, 4, work_id=1, library_hidden_at=DAY, tags='["停用"]')
    db.flush()
    db.add(PlatformPostStat(post_id=3, stat_date="2026-12-21", likes=0))
    db.commit()
    assert client.get("/api/library?deletion=bad").status_code == 422
    page = client.get("/api/library").json()
    assert page["total"] == 1 and page["facets"]["tags"] == ["正常"]
    normal = page["items"][0]
    assert normal["deletion_state"] == "normal" and normal["restore_version"] is None
    assert normal["platforms"] == ["douyin"] and not normal["deleted_platforms"]
    result = client.get("/api/library?deletion=deleted&likes_min=0&likes_max=0&status=published").json()
    assert result["total"] == 2 and result["filtered_total"] == 1
    assert set(result["facets"]["tags"]) == {"已删除", "合并删除"}
    hidden = result["items"][0]
    assert hidden["platforms"] == ["bilibili"] and hidden["deletion_state"] == "deleted"
    first = client.get("/api/library?deletion=all&limit=1").json()
    second = client.get("/api/library?deletion=all&limit=1&cursor=" + first["next_cursor"]).json()
    assert first["total"] == 2 and not second["has_more"]
    assert [row["items"][0]["key"] for row in (first, second)] == ["w1", "p1"]
    mixed = first["items"][0]
    assert mixed["deletion_state"] == "partial" and mixed["deleted_platforms"] == ["bilibili"]
    assert mixed["restore_version"] and mixed["restore_version"] == hidden["restore_version"]
    assert client.post("/api/library/restore", json=_payload(mixed)).json()["changed"]
    assert list(_cards(client)) == ["p1"]
    assert _cards(client, "normal")["w1"]["merged"] == 2
    db.expire_all()
    assert [db.get_one(PlatformPost, i).library_hidden_at for i in (1, 2, 3, 4)] == [DAY, None, None, DAY]


def test_local_restore_preserves_file_and_edit_replays_without_reviving_new_delete(api: Api, tmp_path: Path) -> None:
    client, db = api
    db.add(Video(id=1, creator_id=1, filename="local.mp4", library_hidden_at=DAY))
    db.flush()
    db.add(Transcript(video_id=1, corrected_text="手工编辑"))
    db.commit()
    path = tmp_path / "local.mp4"
    path.write_bytes(b"original")
    assert not client.get("/api/library").json()["items"]
    assert video_query.get_visible_video(db, 1) is None
    payload = _payload(_cards(client)["v1"])
    headers = {"Idempotency-Key": str(uuid4()), "X-Expected-Creator-Id": "1"}
    url = "/api/library/restore"
    result = client.post(url, json=payload, headers=headers)
    assert result.json() == {"ok": True, "creator_id": 1, "video_id": 1, "changed": True}
    assert client.get("/api/library").json()["total"] == 1
    assert client.post(url, json=payload).json()["changed"] is False
    assert client.post(url, json={**payload, "restore_version": "a"*64}, headers=headers).status_code == 409
    db.expire_all()
    item = db.get_one(Video, 1)
    assert item.transcript and item.transcript.corrected_text == "手工编辑"
    assert path.read_bytes() == b"original"
    item.library_hidden_at = DAY + timedelta(microseconds=1)
    db.commit()
    assert client.post(url, json=payload).status_code == 409
    assert client.post(url, json=payload, headers=headers).json() == result.json()
    receipt = client.get("/api/operations/" + headers["Idempotency-Key"]).json()
    assert receipt["result_ref"] == result.json() and receipt["state"] == "completed"
    assert not client.get("/api/library").json()["total"]
    _post(db, 1, local_video_id=1)
    db.commit()
    assert not _cards(client)
    assert client.post(url, json=payload).status_code == 409
    assert client.get("/api/operations/" + headers["Idempotency-Key"]).status_code == 404


def test_restore_benchmark_checks_scope_bindings_and_replay(api: Api) -> None:
    client, db = api
    _post(db, 3, 3, library_hidden_at=DAY)
    db.commit()
    payload = _payload(_cards(client, creator=2)["p3"])
    url = "/api/library/restore"
    assert client.post(url, json={**payload, "creator_id": 1}).status_code == 409
    for change in ({"post_id": -1}, {"video_id": 1}, {"restore_version": "invalid"}, {"creator_id": None}):
        assert client.post(url, json={**payload, **change}).status_code == 422
    headers = {"Idempotency-Key": str(uuid4()), "X-Expected-Creator-Id": "1"}
    assert client.post(url, json=payload, headers=headers).json()["changed"]
    db.get_one(CreatorAccount, 3).enabled = False
    db.commit()
    assert client.post(url, json=payload).status_code == 404
    assert client.post(url, json=payload, headers=headers).status_code == 404
    assert client.get("/api/operations/" + headers["Idempotency-Key"]).status_code == 404
    db.get_one(CreatorAccount, 3).enabled = True
    db.get_one(Creator, 1).deleted_at = DAY
    db.commit()
    assert not _cards(client, "all", 2)
    assert client.post(url, json=payload).status_code == 404


def test_restore_rejects_stale_selection_and_masks_foreign_binding(api: Api) -> None:
    client, db = api
    db.add_all([Work(id=1, creator_id=1), Video(id=1, creator_id=2, filename="private.mp4")])
    db.flush()
    original = _post(db, 1, library_hidden_at=DAY)
    _post(db, 2, local_video_id=1, library_hidden_at=DAY)
    db.commit()
    cards = _cards(client)
    assert cards["p2"]["restore_version"] is None and cards["p2"]["filename"] is None
    payload = _payload(cards["p1"])
    original.work_id = 1
    db.commit()
    assert client.post("/api/library/restore", json=payload).status_code == 409
    payload = _payload(_cards(client)["w1"])
    _post(db, 3, 2, work_id=1)
    db.commit()
    assert client.post("/api/library/restore", json=payload).status_code == 409
    payload = _payload(_cards(client)["w1"])
    db.get_one(CreatorAccount, 1).enabled = False
    db.commit()
    assert client.post("/api/library/restore", json=payload).status_code in (404, 409)
    db.refresh(original)
    assert original.library_hidden_at == DAY


def test_bound_assets_prefer_real_files_and_exclude_hidden_cover_mirror(api: Api, tmp_path: Path) -> None:
    client, db = api
    db.add(Work(id=1, creator_id=1))
    db.flush()
    db.add_all([
        Video(id=1, filename="empty.mp4", creator_id=1),
        Video(id=2, filename="real.mp4", creator_id=1, cover_path="hidden.jpg"),
        Video(id=3, filename="absent.mp4", creator_id=1),
    ])
    db.flush()
    _post(db, 1, 2, work_id=1, local_video_id=1, cover_path="b.jpg")
    _post(db, 2, work_id=1, local_video_id=2, cover_path="d.jpg")
    _post(db, 3, 2, local_video_id=2, cover_path="hidden.jpg", library_hidden_at=DAY)
    db.commit()
    for name in ("hidden.jpg", "b.jpg", "d.jpg"):
        Image.new("RGB", (20, 20)).save(tmp_path / name)
    (tmp_path / "real.mp4").write_bytes(b"test")
    (tmp_path / "empty.mp4").touch()
    cards = _cards(client, "normal")
    assert not cards["v3"]["hasVideo"]
    work = cards["w1"]
    assert work["hasVideo"] and work["local_video_id"] == 2 and work["filename"] == "real.mp4"
    assert work["cover_candidates"] == ["/covers/d.jpg", "/covers/b.jpg"]
    assert work["cover_origin"] == "platform" and work["cover_url"] == "/covers/d.jpg"
    assert not work["can_retry_video"]
    (tmp_path / "d.jpg").unlink()
    (tmp_path / "real.mp4").unlink()
    changed = _cards(client, "normal")["w1"]
    assert not changed["hasVideo"] and changed["can_retry_video"]
    assert changed["cover_candidates"] == ["/covers/b.jpg"]


def test_same_external_id_does_not_unhide_other_creators_legacy_video(api: Api) -> None:
    client, db = api
    db.get_one(Creator, 1).is_current = False
    db.add_all([
        Video(id=1, filename="owner.mp4", creator_id=1, platform_post_id="douyin:1"),
        Video(id=2, filename="peer.mp4", creator_id=2, platform_post_id="douyin:1"),
    ])
    _post(db, 1, library_hidden_at=DAY)
    _post(db, 2, 3).platform_post_id = "1"
    db.commit()
    assert [v.id for v in video_query.visible_videos_query(db).all()] == [2]
    assert not _cards(client, "normal", 1)
    assert _cards(client, "normal", 2)["p2"]["filename"] == "peer.mp4"


def test_work_restore_rolls_back_together_and_two_clients_only_restore_once(api: Api) -> None:
    client, db = api
    db.add(Work(id=1, creator_id=1))
    db.flush()
    for n in (1, 2):
        _post(db, n, n, work_id=1, library_hidden_at=DAY)
    db.commit()
    payload = _payload(_cards(client)["w1"])

    def fail_write(session: Session, context: object) -> None:
        if any(isinstance(row, PlatformPost) for row in session.dirty):
            raise RuntimeError("模拟回滚")

    def restore() -> bool:
        headers = {"Idempotency-Key": str(uuid4()), "X-Expected-Creator-Id": "1"}
        return client.post("/api/library/restore", json=payload, headers=headers).json()["changed"]

    event.listen(Session, "after_flush", fail_write)
    try:
        with pytest.raises(RuntimeError, match="模拟回滚"):
            restore()
    finally:
        event.remove(Session, "after_flush", fail_write)
    assert _cards(client)["w1"]["merged"] == 2
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(restore) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in futures) == [False, True]
    assert not _cards(client)
    assert _cards(client, "normal")["w1"]["merged"] == 2


def test_retry_excludes_only_confirmed_image_posts(api: Api) -> None:
    client, db = api
    db.get_one(CreatorAccount, 4).enabled = True
    _post(db, 1, raw='{"images":[{"url":"image"}]}')
    _post(db, 2, raw='{"images":[]}')
    _post(db, 3, raw='{"images":[{}],"video":{"duration":1000}}')
    _post(db, 4, 4, raw='{"type":"normal"}')
    _post(db, 5, 4, raw='{"type":"normal","video_info_v2":{"duration":1000}}')
    _post(db, 6, 4, raw='{"type":"normal"')
    _post(db, 7, 4, raw='{"nested":{"type":"normal"}}')
    _post(db, 8, 4, raw='{"type":"image"}')
    db.commit()
    cards = _cards(client, "normal")
    assert {k for k, v in cards.items() if not v["can_retry_video"]} == {"p1", "p4", "p8"}


def test_attribution_does_not_join_by_external_id_across_creators(api: Api) -> None:
    from app.models.metrics import MetricsSnapshot
    from app.services import metrics, opportunity

    _, db = api
    videos = [Video(id=n, filename=f"{n}.mp4", creator_id=n, platform_post_id="douyin:shared") for n in (1, 2)]
    db.add_all(videos)
    for n, account in [(1, 1), (2, 3)]:
        _post(db, n, account).platform_post_id = "shared"
        db.flush()
        db.add(PlatformPostStat(post_id=n, stat_date="2026-12-21", likes=10 * n))
        db.add(MetricsSnapshot(video_id=n, snapshot_date="2026-12-21", likes=n))
    db.commit()
    batch = opportunity.platform_breakdown_map(db, videos)
    for video in videos:
        assert batch[video.id] == metrics._platform_breakdown(db, video)
        assert batch[video.id][0]["likes"] == video.id * 10
    assert [r["video_id"] for r in metrics.summary(db)["per_video"]] == [1]
    db.get_one(PlatformPost, 1).library_hidden_at = DAY
    db.commit()
    assert opportunity.platform_breakdown_map(db, videos)[1][0]["likes"] is None
    assert metrics._platform_breakdown(db, videos[0])[0]["likes"] is None


def test_ambiguous_legacy_binding_does_not_choose_a_video_by_external_id(api: Api) -> None:
    client, db = api
    db.add(CreatorAccount(id=5, creator_id=1, platform="douyin"))
    db.add(Video(id=1, filename="shared.mp4", creator_id=1, platform_post_id="douyin:1"))
    _post(db, 1)
    _post(db, 2, 5).platform_post_id = "1"
    db.commit()
    assert video_query.get_visible_video(db, 1) is None
    assert all(not item["local_video_id"] for item in _cards(client, "normal").values())


def test_unscoped_legacy_work_does_not_expose_foreign_video(api: Api) -> None:
    client, db = api
    db.get_one(Creator, 1).is_current = False
    db.add(Work(id=1, creator_id=2))
    db.flush()
    db.add(Video(id=1, creator_id=1, filename="foreign.mp4", work_id=1))
    _post(db, 1, 3, work_id=1)
    db.commit()
    assert not video_query.visible_videos_query(db).all()
    assert not _cards(client, "normal", 2)["w1"]["local_video_id"]
