"""R-285：博主和账号逻辑删除、身份隔离、恢复时保留原有数据。"""

from __future__ import annotations

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

import pytest
from conftest import fresh_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.api import benchmark, creators
from app.db import get_db
from app.models.platform import Creator, CreatorAccount, CreatorAccountSnapshot, PlatformPost
from app.services import creator_service

ROOT = "/api/creators"
Client = tuple[TestClient, Session, Mock]


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[Client]:
    engine = fresh_engine()
    sync = Mock(return_value=81)
    monkeypatch.setattr("app.tasks.start_task", sync)

    def override_db() -> Iterator[Session]:
        with Session(engine, autoflush=False) as session:
            yield session

    app = FastAPI()
    app.include_router(creators.router, prefix=ROOT)
    app.include_router(benchmark.router, prefix="/api/benchmark")
    app.dependency_overrides[get_db] = override_db
    with TestClient(app) as c, Session(engine, expire_on_commit=False) as db:
        yield c, db, sync


def creator(db: Session, parent: Creator | None = None, current: bool = False) -> Creator:
    row = Creator(kind="benchmark" if parent else "owner", parent_id=parent.id if parent else None,
                  name="原名", note="保留备注", is_current=current)
    db.add(row)
    db.flush()
    return row


def account(db: Session, who: Creator, uid: str = "MS4w-A") -> CreatorAccount:
    row = CreatorAccount(creator_id=who.id, platform="douyin", platform_user_id=uid,
                         home_link=f"https://www.douyin.com/user/{uid}?from=old", sync_frequency="weekly")
    db.add(row)
    db.flush()
    return row


def test_guard_and_parent_visibility(client: Client) -> None:
    c, db, sync = client
    first = creator(db, current=True)
    db.commit()
    denied = c.delete(f"{ROOT}/{first.id}")
    assert denied.status_code == 409 and "至少" in denied.text
    second = creator(db)
    child = creator(db, first)
    own = account(db, first)
    child_acc = account(db, child, "child")
    db.add(PlatformPost(account_id=child_acc.id, platform="douyin", platform_post_id="video"))
    db.commit()
    assert c.delete(f"{ROOT}/{first.id}").status_code == 409
    assert c.post(f"{ROOT}/{second.id}/activate").status_code == 200
    assert c.delete(f"{ROOT}/{first.id}").json()["changed"]
    assert not c.delete(f"{ROOT}/{first.id}").json()["changed"]
    assert [item["id"] for item in c.get(ROOT).json()] == [second.id]
    assert c.get(f"{ROOT}/{child.id}/accounts").status_code == 404
    assert c.post(f"{ROOT}/{first.id}/activate").status_code == 404
    assert c.post(f"{ROOT}/{child.id}/benchmark", json={"on": False}).status_code == 404
    assert c.get(f"{ROOT}/accounts/{child_acc.id}/douyin-credential").status_code == 404
    assert c.delete(f"{ROOT}/accounts/{child_acc.id}").status_code == 404
    db.refresh(child)
    db.refresh(child_acc)
    assert child.deleted_at is None and child_acc.deleted_at is None
    saved = c.post(ROOT, json={"name": "新名", "account": {
        "platform": "douyin", "home_link": "https://www.douyin.com/user/MS4w-A/?t=2#xx"}})
    assert saved.status_code == 200, saved.text
    result = saved.json()
    assert result["id"] == first.id and result["account_id"] == own.id and result["restored"]
    assert result["note"] == "保留备注" and result["sync_task_id"] == 81
    assert c.get(f"{ROOT}/current").json()["id"] == second.id
    assert len(c.get(ROOT).json()) == 3
    assert db.query(PlatformPost).one().account_id == child_acc.id
    assert sync.call_count == 1
    assert sync.call_args.args[1] == {
        "reason": "restore", "scope": "daily", "top_n": 7, "owner_id": first.id,
        "creator_id": first.id, "account_id": None, "account_ids": [own.id],
    }


def test_restore_benchmark_by_role_and_parent(client: Client) -> None:
    c, db, sync = client
    owner = creator(db, current=True)
    other = creator(db)
    peer = creator(db, owner)
    account(db, owner)
    peer_account = account(db, peer)
    db.commit()
    assert c.delete(f"{ROOT}/{peer.id}").status_code == 200
    assert c.get("/api/benchmark/top").json()["benchmarks"] == []
    assert c.post("/api/benchmark/prepare", json={"benchmark_id": peer.id}).status_code == 404
    data = {"kind": "benchmark", "name": "找回", "parent_id": other.id,
            "account": {"platform": "douyin", "platform_user_id": "MS4w-A"}}
    assert c.post(ROOT, json=data).status_code == 409
    assert db.query(Creator).count() == 3
    data["parent_id"] = owner.id
    found = c.post(ROOT, json=data).json()
    assert found["id"] == peer.id and found["account_id"] == peer_account.id
    assert c.post(ROOT, json=data).status_code == 409
    assert db.query(CreatorAccount).count() == 2 and sync.call_count == 1


def test_independent_account_stays_hidden_and_restores_only_in_place(
    client: Client, monkeypatch: pytest.MonkeyPatch,
) -> None:
    c, db, sync = client
    current = creator(db, current=True)
    who = creator(db)
    a = account(db, who)
    db.add(CreatorAccountSnapshot(account_id=a.id, snapshot_date="2026-12-22", followers=16,
                                  raw='{"_echo":{"unknown_fields":["posts_total"],"retained_fields":["followers"]}}'))
    db.commit()
    path = f"{ROOT}/accounts/{a.id}"
    assert c.delete(path).json()["changed"]
    assert not c.delete(path).json()["changed"]
    assert c.post(f"{path}/enabled", json={"enabled": True}).status_code == 404
    assert c.get(f"{ROOT}/{who.id}/accounts").json() == []
    assert c.delete(f"{ROOT}/{who.id}").status_code == 200
    body = {"platform": "douyin", "platform_user_id": a.platform_user_id}
    auth = Mock()
    monkeypatch.setattr(creator_service, "apply_credential", auth)
    first = {**body, "douyin_credential": {"enabled": False}, "nickname": "不应写入"}
    result = c.post(ROOT, json={"name": "找回", "account": first}).json()
    auth.assert_not_called()
    sync.assert_not_called()
    db.refresh(a)
    assert a.deleted_at is not None and not a.nickname
    assert result["id"] == who.id and result["account_id"] is None and result["sync_warning"]
    assert c.get(f"{ROOT}/{who.id}/accounts").json() == []
    assert c.post(f"{ROOT}/{current.id}/accounts", json=body).status_code == 409
    result = c.post(f"{ROOT}/{who.id}/accounts", json=body).json()
    assert result["restored"] and result["id"] == a.id and result["sync_frequency"] == "weekly"
    assert sync.call_count == 1
    assert sync.call_args.args[1]["account_id"] == a.id
    assert sync.call_args.args[1]["account_ids"] == [a.id]
    meta = c.get(f"{ROOT}/{who.id}/accounts").json()[0]
    assert meta["followers"] == 16 and meta["unknown_fields"] == ["posts_total"]
    assert meta["retained_fields"] == ["followers"]


def test_input_conflicts_no_shell_and_failed_queue(client: Client) -> None:
    c, db, sync = client
    owner = creator(db, current=True)
    db.commit()
    link = {"platform": "douyin", "home_link": "https://www.douyin.com/user/MS4w-x?from=new"}
    assert c.post(f"{ROOT}/parse-link", json=link).json()["platform_user_id"] == "MS4w-x"
    assert c.post(ROOT, json={"name": "空", "account": {"platform": "douyin"}}).status_code == 400
    bad = {**link, "platform_user_id": "MS4w-X"}
    assert c.post(ROOT, json={"name": "冲突", "account": bad}).status_code == 400
    saved = c.post(ROOT, json={"name": "博主", "account": link}).json()
    assert not saved["restored"] and saved["id"] != owner.id
    assert db.query(Creator).count() == 2 and db.query(CreatorAccount).count() == 1
    path = f"{ROOT}/accounts/{saved['account_id']}"
    assert c.patch(path, json={"platform": "douyin", "platform_user_id": "other"}).status_code == 409
    assert c.delete(path).status_code == 200
    sync.side_effect = RuntimeError("untrusted internal detail")
    r = c.post(f"{ROOT}/{saved['id']}/accounts", json=link)
    assert r.json()["restored"] and r.json()["sync_warning"] and "untrusted" not in r.text
    assert c.get(f"{ROOT}/{saved['id']}/accounts").json()[0]["id"] == saved["account_id"]


def test_restore_keeps_disabled_accounts_and_only_enqueues_visible_siblings(client: Client) -> None:
    c, db, sync = client
    creator(db, current=True)
    who = creator(db)
    deleted = account(db, who)
    disabled = CreatorAccount(creator_id=who.id, platform="bilibili", platform_user_id="123", enabled=False)
    active = CreatorAccount(creator_id=who.id, platform="xiaohongshu", platform_user_id="123456")
    db.add_all([disabled, active])
    db.commit()
    assert c.delete(f"{ROOT}/accounts/{deleted.id}").status_code == 200
    assert c.delete(f"{ROOT}/{who.id}").status_code == 200
    payload = {"name": "找回", "account": {"platform": "douyin", "platform_user_id": deleted.platform_user_id}}
    result = c.post(ROOT, json=payload).json()
    assert result["account_id"] is None and result["sync_task_id"] == 81
    assert sync.call_count == 1 and sync.call_args.args[1]["account_ids"] == [active.id]
    assert c.delete(f"{ROOT}/accounts/{disabled.id}").status_code == 200
    found = c.post(f"{ROOT}/{who.id}/accounts", json={
        "platform": "bilibili", "home_link": "https://space.bilibili.com/123/video", "enabled": True,
    }).json()
    assert found["restored"] and found["enabled"] is False and found["sync_task_id"] is None
    assert found["sync_warning"] and sync.call_count == 1


def test_short_link_fallback_and_duplicate_candidates(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    c, db, sync = client
    creator(db, current=True)
    who = creator(db)
    a = account(db, who)
    a.home_link = "https://v.douyin.com/AbCA/"
    db.commit()
    monkeypatch.setattr(creator_service, "parse_link", lambda _platform, _link: "")
    assert c.delete(f"{ROOT}/{who.id}").status_code == 200
    body = {"name": "找回", "account": {"platform": "douyin", "home_link": a.home_link}}
    assert c.post(ROOT, json=body).json()["account_id"] == a.id
    assert c.delete(f"{ROOT}/{who.id}").status_code == 200
    duplicate = creator(db)
    account(db, duplicate)
    db.commit()
    by_id = {"name": "找回", "account": {"platform": "douyin", "platform_user_id": a.platform_user_id}}
    assert c.post(ROOT, json=by_id).status_code == 409
    assert db.query(Creator).count() == 3 and sync.call_count == 1


def test_restore_race_reuses_single_account_and_task(client: Client) -> None:
    c, db, sync = client
    who = creator(db, current=True)
    a = account(db, who)
    db.commit()
    assert c.delete(f"{ROOT}/accounts/{a.id}").status_code == 200

    def restore() -> int:
        body = {"platform": "douyin", "platform_user_id": a.platform_user_id}
        return c.post(f"{ROOT}/{who.id}/accounts", json=body).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        codes = [pool.submit(restore) for _ in range(2)]
        assert sorted(task.result(timeout=30) for task in codes) == [200, 409]
    assert db.query(CreatorAccount).one().id == a.id and sync.call_count == 1


def test_legacy_profile_cannot_be_reassigned_by_edit(client: Client) -> None:
    c, db, _ = client
    row = account(db, creator(db, current=True), "original")
    row.platform_user_id = ""
    db.commit()
    path = f"{ROOT}/accounts/{row.id}"
    assert c.patch(path, json={"platform": "douyin", "platform_user_id": "another"}).status_code == 409
    assert c.patch(path, json={"platform": "douyin", "nickname": "新昵称"}).is_success
    db.refresh(row)
    assert "/user/original" in row.home_link
    assert c.delete(path).is_success
    result = c.post(f"{ROOT}/{row.creator_id}/accounts", json={"platform": "douyin", "platform_user_id": "original"})
    assert result.json()["id"] == row.id and result.json()["restored"]
