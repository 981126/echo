"""R-273 定时同步收敛到前 7 条：每日两轮与 run_sync 默认口径。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from conftest import ensure_schema, fresh_engine
from sqlalchemy.orm import sessionmaker

from app.models.platform import Creator, CreatorAccount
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
            creator_id=owner.id,
            platform="douyin",
            nickname="我",
            platform_user_id="owner_uid",
            enabled=True,
            sync_frequency="daily",
        )
    )
    bench = Creator(kind="benchmark", parent_id=owner.id, name="对标A")
    db.add(bench)
    db.commit()
    db.add(
        CreatorAccount(
            creator_id=bench.id,
            platform="douyin",
            nickname="对标A",
            platform_user_id="bm_uid",
            enabled=True,
            sync_frequency="daily",
        )
    )
    db.commit()
    return owner, bench


def test_constant_is_seven():
    assert ps.SYNC_TOP_N == 7


def test_daily_sync_all_uses_top7(db, monkeypatch):
    _owner, bench = _seed(db)
    calls: list[dict] = []

    def fake_run_sync(_db, **kwargs):
        calls.append(kwargs)
        return {"accounts": [{"account_id": 1}], "posts": 1, "comments": 0, "message": "ok"}

    monkeypatch.setattr(ps, "run_sync", fake_run_sync)
    monkeypatch.setattr(
        "app.services.benchmark.maybe_start_benchmark_rerun",
        lambda _db, refetch=True: "no_sync",
    )

    ps.run_daily_sync_all(db)

    assert len(calls) == 2
    assert {c["creator_id"] for c in calls} == {None, bench.id}
    assert all(c["top_n"] == 7 for c in calls)
    assert all(c["with_media"] is True for c in calls)


def test_run_sync_default_daily_top_n_is_7(db, monkeypatch):
    _seed(db)
    captured: dict = {}

    def fake_sync_account(_s, acc, *, scope, top_n, with_comments, job_id, queue_rows):  # noqa: ANN001
        captured.update(scope=scope, top_n=top_n)
        return {"account_id": acc.id, "posts": 0, "comments": 0}

    monkeypatch.setattr(ps, "sync_account", fake_sync_account)

    ps.run_sync(db, scope="daily")

    assert captured["scope"] == "daily"
    assert captured["top_n"] == 7
