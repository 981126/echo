"""R-272 手动同步收敛到前 7 条：队列 payload、worker 透传、兼容旧任务。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from conftest import ensure_schema, fresh_engine
from sqlalchemy.orm import sessionmaker

from app.models.platform import Creator, CreatorAccount
from app.models.task import BackgroundTask
from app.services import platform_sync as ps


@pytest.fixture()
def db():
    eng = fresh_engine()
    ensure_schema(eng)
    session = sessionmaker(bind=eng, autoflush=False, autocommit=False)()
    yield session
    session.close()


def _seed(db):
    owner = Creator(kind="owner", name="我", is_current=True)
    db.add(owner)
    db.commit()
    db.add(
        CreatorAccount(
            creator_id=owner.id, platform="douyin", nickname="我", platform_user_id="owner_uid", enabled=True
        )
    )
    bench = Creator(kind="benchmark", parent_id=owner.id, name="对标A")
    db.add(bench)
    db.commit()
    db.add(
        CreatorAccount(
            creator_id=bench.id, platform="douyin", nickname="对标A", platform_user_id="uid1", enabled=True
        )
    )
    db.commit()
    return owner


def test_enqueue_payload_has_top7(db):
    owner = _seed(db)
    res = ps.enqueue_all_top15_sync(db, owner)
    assert res["entries"]
    for entry in res["entries"]:
        assert entry["top_n"] == 7
        task = db.get(BackgroundTask, entry["task_id"])
        payload = json.loads(task.payload)
        assert payload["top_n"] == 7


def test_custom_top_n(db):
    owner = _seed(db)
    res = ps.enqueue_all_top15_sync(db, owner, top_n=3)
    assert all(entry["top_n"] == 3 for entry in res["entries"])


def _capture(monkeypatch) -> list[dict]:
    captured: list[dict] = []

    def _fake_run_sync(db, **kwargs):  # noqa: ANN001, ANN003
        captured.append(kwargs)
        return {"accounts": [], "posts": 0, "comments": 0}

    monkeypatch.setattr(ps, "run_sync", _fake_run_sync)
    monkeypatch.setattr("app.services.benchmark.maybe_start_benchmark_rerun", lambda *a, **kw: "no_sync")
    return captured


def test_worker_passes_top_n(db, monkeypatch):
    owner = _seed(db)
    res = ps.enqueue_all_top15_sync(db, owner)
    captured = _capture(monkeypatch)
    ps.run_all_top15_sync(db, owner, res["entries"])
    assert captured
    assert all(item["top_n"] == 7 for item in captured)


def test_old_payload_defaults_to_7(db, monkeypatch):
    owner = _seed(db)
    res = ps.enqueue_all_top15_sync(db, owner)
    for entry in res["entries"]:  # 模拟 R-272 之前的旧队列任务（无 top_n）
        entry.pop("top_n", None)
    captured = _capture(monkeypatch)
    ps.run_all_top15_sync(db, owner, res["entries"])
    assert captured
    assert all(item["top_n"] == 7 for item in captured)


def test_entry_top_n_respected(db, monkeypatch):
    owner = _seed(db)
    res = ps.enqueue_all_top15_sync(db, owner)
    captured = _capture(monkeypatch)
    entries = [dict(entry, top_n=3) for entry in res["entries"]]
    ps.run_all_top15_sync(db, owner, entries)
    assert captured
    assert all(item["top_n"] == 3 for item in captured)


def test_sync_account_slices_to_top_n(db, monkeypatch):
    """列表接口可能返回超过 count 的作品（抖音实测 10 条），手动 7 条口径必须严格截断。"""
    from app.models.platform import PlatformPost
    from app.services.platform.base import PostData
    from app.services.platform.tikhub import TikHubClient
    from app.services.platform_sync import sync_account

    account = CreatorAccount(
        creator_id=_seed(db).id, platform="douyin", nickname="我", platform_user_id="uid", enabled=True
    )
    db.add(account)
    db.commit()

    client = TikHubClient(mode="mock")
    posts = [PostData(platform_post_id=f"p{i}", title=f"t{i}") for i in range(10)]
    monkeypatch.setattr(client, "fetch_user_posts", lambda *args, **kwargs: posts)

    stats = sync_account(db, account, scope="daily", top_n=7, with_comments=False)

    assert stats["posts"] == 7
    assert db.query(PlatformPost).filter_by(account_id=account.id).count() == 7
