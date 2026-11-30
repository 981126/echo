"""R-271 预算计费死锁：独立短事务、并发计数、超限拦截。"""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from conftest import ensure_schema, fresh_engine
from sqlalchemy.orm import sessionmaker

from app.core.pipeline import today_key
from app.models.kv import Kv
from app.services.platform.budget import BUDGET_KEY, BudgetExceeded, _charge, ensure_budget, get_budget


@pytest.fixture()
def db():
    eng = fresh_engine()
    ensure_schema(eng)
    session = sessionmaker(bind=eng, autoflush=False, autocommit=False)()
    yield session
    session.close()


def _used(db) -> int:
    return get_budget(db)["used"]


def _charge_in_new_session(count: int = 1) -> None:
    from app.db import SessionLocal

    session = SessionLocal()
    try:
        _charge(session, count)
    finally:
        session.close()


def test_charge_not_blocked_by_uncommitted_batch(db):
    """复现 11-30 死锁：批量事务计费未提交时，另一个线程的计费不能被卡住。"""
    _charge(db, commit=False)  # 旧实现会把 app_kv 行锁留在本事务里

    done = threading.Event()

    def _other() -> None:
        _charge_in_new_session()
        done.set()

    thread = threading.Thread(target=_other, daemon=True)
    thread.start()
    assert done.wait(5), "第二个计费请求被未提交事务阻塞（死锁回归）"


def test_charge_survives_caller_rollback(db):
    _charge(db, commit=False)
    db.rollback()
    assert _used(db) == 1


def test_charge_visible_without_caller_commit(db):
    _charge(db, commit=False)
    # 调用方还没提交，计数也必须已经落库（独立短事务）
    assert _used(db) == 1


def test_concurrent_charges_exact(db):
    calls = 20

    with ThreadPoolExecutor(max_workers=calls) as pool:
        list(pool.map(lambda _i: _charge_in_new_session(), range(calls)))

    assert _used(db) == calls


def test_limit_exceeded(db):
    db.add(Kv(key=BUDGET_KEY, value="3"))
    db.commit()
    for _ in range(3):
        _charge(db)
    with pytest.raises(BudgetExceeded):
        _charge(db)
    assert _used(db) == 3


def test_ensure_budget_remaining(db):
    db.add(Kv(key=BUDGET_KEY, value="2"))
    db.commit()
    _charge(db)
    _charge(db)
    with pytest.raises(BudgetExceeded):
        ensure_budget(db)
    assert db.query(Kv).filter_by(key=f"tikhub_budget_used:{today_key()}").one().value == "2"


def test_get_budget_reads_fresh(db):
    assert get_budget(db)["used"] == 0
    _charge_in_new_session()
    assert get_budget(db)["used"] == 1
