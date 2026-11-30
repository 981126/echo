"""R-275 作者改稿学习：空跑（skipped）不发通知，真正学到资产才通知。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from conftest import ensure_schema, fresh_engine
from sqlalchemy.orm import sessionmaker

from app.models.notification import Notification
from app.tasks import _notify


@pytest.fixture()
def db():
    eng = fresh_engine()
    ensure_schema(eng)
    session = sessionmaker(bind=eng, autoflush=False, autocommit=False)()
    yield session
    session.close()


def test_noop_feedback_no_notification(db):
    _notify(
        db,
        kind="generation_feedback",
        payload={"draft_id": 1},
        status="done",
        result={"created": 0, "rejected": 0, "skipped": 1},
    )
    assert db.query(Notification).count() == 0


def test_feedback_with_assets_notifies(db):
    _notify(
        db,
        kind="generation_feedback",
        payload={"draft_id": 1},
        status="done",
        result={"created": 2, "rejected": 0, "skipped": 0},
    )
    row = db.query(Notification).one()
    assert row.kind == "generation_feedback"
    assert row.title == "作者改稿学习完成"


def test_feedback_failed_notifies(db):
    _notify(db, kind="generation_feedback", payload={"draft_id": 1}, status="failed", error="boom")
    row = db.query(Notification).one()
    assert row.status == "failed"


def test_other_task_done_still_notifies(db):
    _notify(db, kind="benchmark_rerun", payload={}, status="done", result={"message": "ok"})
    row = db.query(Notification).one()
    assert row.title == "重新对标完成"
