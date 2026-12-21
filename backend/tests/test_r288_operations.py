"""R-288：同一意图只运行一次，版本冲突及通知故障不破坏已保存的内容。"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import BoundedSemaphore, Event
from uuid import uuid4

import httpx
import pytest
from conftest import fresh_engine
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app import tasks
from app.core.task_meta import target
from app.db import SessionLocal
from app.main import app
from app.models import BackgroundTask, Creator, Draft, DraftVersion, Feedback, GenerationRun
from app.services.draft_versions import snapshot_version

client = TestClient(app)
path = "/api/drafts/1"


@pytest.fixture(autouse=True)
def setup(monkeypatch: pytest.MonkeyPatch) -> None:
    with Session(fresh_engine()) as db:
        db.add_all([Creator(name="甲", is_current=True), Creator(name="乙")])
        db.flush()
        db.add_all([Draft(creator_id=1, script="原文"), Draft(creator_id=2, script="乙稿"),
                    Draft(creator_id=1, status="deleted", script="已删")])
        db.commit()
        snapshot_version(db, db.get_one(Draft, 1))
    monkeypatch.setattr("app.api.drafts.start_task", lambda *args, **kwargs: 90)


def intent(**extra: str) -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4()), **extra}


def test_two_windows_and_replay() -> None:
    a = client.get(path).json()
    assert a["creator_id"] == 1
    headers = intent(**{"X-Expected-Draft-Revision": a["edit_revision"]})
    b = client.patch(path, json={"tags": ["新标签"]}, headers=headers)
    assert b.status_code == 200 and b.json()["edit_revision"] != a["edit_revision"]
    repeated = client.patch(path, headers=headers, json={"tags": ["新标签"]})
    assert repeated.headers["Idempotency-Replayed"] == "true"
    assert repeated.json()["edit_revision"] == b.json()["edit_revision"]
    for url in (path, path + "/finalize", path + "/versions/1/rollback"):
        method = "PATCH" if url == path else "POST"
        stale = client.request(method, url, headers=intent(**{"X-Expected-Draft-Revision": a["edit_revision"]}),
                               json={"script": "旧窗口"})
        assert stale.status_code == 409
    assert client.get(path).json()["script"] == "原文"
    assert len(client.get(path + "/versions").json()) == 1


@pytest.mark.parametrize(("draft_id", "status"), [(2, 403), (3, 404)])
def test_wrong_owner_or_removed(draft_id: int, status: int) -> None:
    for action, payload in (("feedback", {"comment": "x"}), ("finalize", {"script": "x"}), ("versions/1/rollback", {})):
        res = client.post(f"/api/drafts/{draft_id}/{action}", json=payload)
        assert res.status_code == status
    with SessionLocal() as db:
        assert db.query(Feedback).count() == 0
        assert db.query(DraftVersion).count() == 1


def test_concurrent_create_and_replay_after_finish() -> None:
    headers = intent()

    def send() -> httpx.Response:
        return client.post("/api/drafts", headers=headers, json={"script": "一次"})
    with ThreadPoolExecutor(8) as executor:
        responses = list(executor.map(lambda _: send(), range(8)))
    assert all(r.status_code in (200, 202) for r in responses)
    first = send()
    assert first.status_code == 200 and first.headers["Idempotency-Replayed"] == "true"
    assert client.post("/api/drafts", headers=headers, json={"script": "改参数"}).status_code == 409
    assert client.post("/api/drafts", headers=intent(), json={"script": "一次"}).status_code == 200
    op = client.get("/api/operations/" + headers["Idempotency-Key"])
    assert op.json()["result_ref"]["id"] == first.json()["id"]
    with SessionLocal() as db:
        assert db.query(Draft).filter_by(script="一次").count() == 2
        db.get_one(Creator, 1).is_current = False
        db.get_one(Creator, 2).is_current = True
        db.commit()
    assert send().status_code in (403, 409)
    assert client.get("/api/operations/" + headers["Idempotency-Key"]).status_code == 404


def test_generation_dispatched_once_after_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    started = Event()
    def worker(db: Session, payload: dict) -> dict:
        assert db.get(GenerationRun, payload["run_id"])
        started.set()
        return {"draft_id": payload["draft_id"]}
    monkeypatch.setattr("app.services.draft_flow.generation_task", worker)
    key = intent()
    for _ in range(2):
        out = client.post("/api/drafts/generate-async", json={"topic": "提问"}, headers=key)
        assert out.status_code == 200
    assert started.wait(4)
    with SessionLocal() as db:
        assert db.query(GenerationRun).count() == db.query(BackgroundTask).count() == 1
        assert db.query(Draft).count() == 4


@pytest.mark.parametrize("stage", ["open", "close"])
def test_worker_releases_slot_on_session_error(stage: str, monkeypatch: pytest.MonkeyPatch) -> None:
    slots = BoundedSemaphore(1)
    monkeypatch.setattr(tasks, "_TASK_SLOTS", slots)

    def factory() -> Session:
        if stage == "open":
            raise RuntimeError("模拟数据库断线")
        session = SessionLocal()
        close = session.close

        def interrupted_close() -> None:
            close()
            raise RuntimeError("模拟数据库断线")

        monkeypatch.setattr(session, "close", interrupted_close)
        return session

    monkeypatch.setattr(tasks, "SessionLocal", factory)
    with pytest.raises(RuntimeError, match="模拟数据库断线"):
        tasks._run_worker(1, "sample", {}, lambda db, payload: None)
    assert slots.acquire(blocking=False)


def test_notification_error_and_older_active_task(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise RuntimeError("模拟通知组件异常")
    monkeypatch.setattr(tasks, "_notify", fail)
    with SessionLocal() as db:
        db.add_all(BackgroundTask(kind="sample", payload='{"n":%d}' % i) for i in range(52))
        db.commit()
    assert tasks.find_running_task("sample", {"n": 0}) == tasks.find_running_payload("sample", {"n": 0}) == 1
    tasks._run_worker(1, "sample", {}, lambda db, payload: {"ok": True})
    with SessionLocal() as db:
        assert db.get_one(BackgroundTask, 1).status == "done"
    for kind in ("generate_draft", "draft_discuss"):
        assert target(kind, {"draft_id": 1}) == "/drafts?id=1"


def test_stream_receipt_waits_for_worker(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.chat import ChatMessage
    from app.services.operations import current_operation

    key = intent()
    op = key["Idempotency-Key"]
    entered, release = Event(), Event()
    calls: list[str | None] = []

    def answer(*args: object, **kwargs: object) -> str:
        calls.append(current_operation())
        entered.set()
        assert release.wait(5)
        return "示例回答"

    monkeypatch.setattr("app.api.chat.ChatService.reply", answer)

    def send() -> httpx.Response:
        return client.post("/api/chat/stream", json={"message": "提问"}, headers=key)

    with ThreadPoolExecutor(1) as executor:
        response = executor.submit(send)
        try:
            assert entered.wait(3)
            assert send().json()["state"] == "pending"
        finally:
            release.set()
        assert "event: done" in response.result().text
    assert calls == [op]
    assert send().json()["message_id"] == 2
    with SessionLocal() as db:
        assert db.query(ChatMessage).count() == 2


def test_upload_replay_ignores_boundary_and_checks_bytes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "uploads_dir", tmp_path)
    headers = intent()

    def upload(data: bytes) -> httpx.Response:
        return client.post("/api/uploads/image", files={"file": ("test.png", data, "image/png")}, headers=headers)

    first = upload(b"same")
    assert first.status_code == 200
    assert first.json() == upload(b"same").json()
    assert upload(b"changed").status_code == 409
    assert len(list(tmp_path.iterdir())) == 1


def test_queued_discussion_does_not_overwrite_newer_edit(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import draft_flow

    def unexpected(*args: object, **kwargs: object) -> None:
        pytest.fail("旧基线不应发起模型请求")

    monkeypatch.setattr(draft_flow, "run_source_discussion", unexpected)
    with SessionLocal() as db:
        revision = db.get_one(Draft, 1).edit_revision
        client.patch(path, json={"script": "另一窗口已保存"})
        with pytest.raises(ValueError, match="稿件已更新"):
            draft_flow.discussion_task(db, {"draft_id": 1, "base_edit_revision": revision, "source_text": "原文"})
    assert client.get(path).json()["script"] == "另一窗口已保存"


def test_restart_does_not_repeat_unconfirmed_step() -> None:
    from app.services import operations
    from app.models.operation import OperationReceipt

    op = str(uuid4())
    assert operations.claim(op, "POST /api/chat", "digest", "1") is None
    tasks.mark_interrupted_tasks_on_startup()
    with SessionLocal() as db:
        row = db.get_one(OperationReceipt, (op, ""))
        assert operations.replay(row)[1]["state"] == "unknown"
    assert operations.claim(op, "POST /api/chat", "digest", "1") is not None


def test_wrong_owner_video_work_and_chat_preview() -> None:
    from app.models.video import Video
    from app.models.work import Work
    from app.services.agent_actions import AgentActionError, build_preview

    with SessionLocal() as db:
        db.add_all([Video(creator_id=2, filename="other.mp4"), Work(creator_id=2, title="另一作品")])
        db.commit()
        for data in ({"video_id": 1}, {"work_id": 1}):
            assert client.patch(path, json=data).status_code == 403
        assert client.post("/api/drafts", json={"video_id": 1}).status_code == 403
        with pytest.raises(AgentActionError):
            build_preview(db, "rework_draft", {"draft_id": 2})
        draft = db.get_one(Draft, 1)
        draft.video_id = 1
        db.commit()
    assert "video_title" not in client.get(path + "/performance").json()


def test_late_discussion_result_keeps_other_window(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import rewrite_debate
    from app.services.draft_flow import discussion_task
    from test_r287_history_writes import _fake_debate

    _fake_debate(monkeypatch)
    saved = Event()

    def edit(*args: object, **kwargs: object) -> str:
        if not saved.is_set():
            assert client.patch(path, json={"script": "作者手改"}).status_code == 200
            saved.set()
        return "迟到的修订"

    monkeypatch.setattr(rewrite_debate, "_chat_once", edit)
    with SessionLocal() as db:
        with pytest.raises(ValueError, match="稿件已更新"):
            discussion_task(db, {"draft_id": 1, "creator_id": 1, "source_text": "原文"})
    assert saved.is_set() and client.get(path).json()["script"] == "作者手改"


def test_failed_replacement_retains_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.config import get_settings
    from app.models.video import Video

    monkeypatch.setattr(get_settings(), "videos_dir", tmp_path)
    old = tmp_path / "old.mp4"
    old.write_bytes(b"original")
    with SessionLocal() as db:
        db.add(Video(creator_id=1, filename=old.name))
        db.commit()

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("模拟写满")

    monkeypatch.setattr("shutil.copyfileobj", fail)
    out = TestClient(app, raise_server_exceptions=False).post(
        "/api/videos/1/video", headers=intent(), files={"file": ("new.mp4", b"new", "video/mp4")})
    assert out.status_code >= 400 and list(tmp_path.iterdir()) == [old]
    assert old.read_bytes() == b"original"


def test_unknown_cost_is_not_replayed_as_rejected() -> None:
    from app.services import operations

    op = str(uuid4())
    action = "POST /api/settings/models/test"
    assert operations.claim(op, action, "digest", "1") is None
    with operations.operation_context(op), pytest.raises(TimeoutError):
        operations.run_step("example", lambda: (_ for _ in ()).throw(TimeoutError()))
    operations.finish(op, action, 400, {}, failed=True)
    receipt = client.get("/api/operations/" + op).json()
    assert receipt["state"] == "unknown" and receipt["has_unknown_steps"]


def test_platform_posts_creator_queries_do_not_grow_per_item() -> None:
    from app.api.platform import list_posts
    from app.models import CreatorAccount, PlatformPost
    from test_r288_read_paths import capture

    with SessionLocal() as db:
        db.add(CreatorAccount(creator_id=1, platform="douyin"))
        db.flush()
        db.add_all(PlatformPost(account_id=1, platform="douyin", platform_post_id=str(i)) for i in range(60))
        db.commit()
        with capture(db) as sql:
            page = list_posts(account_id=1, db=db, limit=60)
        assert len(page["items"]) == 60 and {p["creator_name"] for p in page["items"]} == {"甲"}
        assert all(p["latest_stat"] is None for p in page["items"])
        assert len(sql) <= 5


def test_after_commit_dispatch_failure_does_not_report_a_phantom_pending_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services.operations import WriteSession

    def fail(*args: object) -> None:
        raise RuntimeError("模拟线程启动失败")

    monkeypatch.setattr("app.tasks.threading.Thread.start", fail)
    with WriteSession() as db:
        task_id = tasks.start_task("sample", {}, lambda *_: None, session=db)
        db.finish()
    with SessionLocal() as check:
        row = check.get_one(BackgroundTask, task_id)
        assert row.status == "failed" and "启动" in row.error


def test_first_creator_and_activation_replay_do_not_switch_back() -> None:
    fresh_engine()
    args = {"name": "首位"}
    create = intent()
    assert client.post("/api/creators", json=args, headers=create).status_code == 200
    replay = client.post("/api/creators", json=args, headers=create)
    assert replay.status_code == 200 and replay.json()["id"] == 1
    client.post("/api/creators", json={"name": "次位"}, headers=intent())
    switch = intent()
    assert client.post("/api/creators/2/activate", headers=switch).status_code == 200
    client.post("/api/creators/1/activate", headers=intent())
    assert client.post("/api/creators/2/activate", headers=switch).headers["Idempotency-Replayed"] == "true"
    assert client.get("/api/creators/current").json()["id"] == 1


def test_rollback_before_receipt_keeps_no_placeholder(monkeypatch: pytest.MonkeyPatch) -> None:
    def abort(*args: object, **kwargs: object) -> None:
        raise RuntimeError("模拟提交前故障")

    key = intent()
    monkeypatch.setattr("app.services.draft_flow.start_task", abort)
    request = TestClient(app, raise_server_exceptions=False)
    assert request.post("/api/drafts/generate-async", json={"topic":"示例"}, headers=key).status_code == 500
    assert request.post("/api/drafts/generate-async", json={"topic":"示例"}, headers=key).status_code == 202
    with SessionLocal() as db:
        assert db.query(Draft).count() == 3 and db.query(GenerationRun).count() == 0


def test_model_tool_cannot_act_for_owner_selected_during_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.agent_action import AgentAction
    from app.services import agent_actions

    def answer(self: object, db: Session, *args: object, **kwargs: object) -> str:
        assert client.post("/api/creators/2/activate").status_code == 200
        agent_actions.propose(db, action="set_draft_status", payload={"draft_id": 2, "status": "archived"})
        return "ok"

    monkeypatch.setattr("app.api.chat.ChatService.reply", answer)
    response = client.post("/api/chat", json={"message": "合成工具调用"}, headers=intent())
    assert response.status_code == 409
    with SessionLocal() as db:
        assert db.get_one(Draft, 2).status == "draft"
        assert db.query(AgentAction).count() == 0


def test_original_note_payload_rebuilt_only_while_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.api.inspiration.refine_topic", lambda *_: "原题")
    monkeypatch.setattr("app.services.draft_flow.start_task", lambda *_: 122)
    note, develop = intent(), intent()
    url = "/api/inspiration"
    first = client.post(url, json={"text": "第一条灵感"}, headers=note)
    assert first.json() == client.post(url, json={"text": "第一条灵感"}, headers=note).json()
    generate = url + "/1/develop"
    result = client.post(generate, headers=develop).json()
    assert result["topic"] == "原题" and result == client.post(generate, headers=develop).json()
    assert client.delete(url + "/1", headers=intent()).status_code == 200
    assert client.post(url, json={"text": "第一条灵感"}, headers=note).status_code == 404
    assert client.get(url).json() == []


def test_cannot_dismiss_another_creators_topic() -> None:
    from app.models.hot_topic import TopicIdea

    with SessionLocal() as db:
        db.add(TopicIdea(creator_id=2, title="乙的灵感", snapshot_date="2026-12-22"))
        db.commit()
        assert client.delete("/api/platform/topic-pool/1", headers=intent()).status_code == 404
        assert not db.get_one(TopicIdea, 1).used
