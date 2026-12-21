"""R-288：在供应方接收边界统计外呼，不访问外部服务。"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

import httpx
import pytest
from conftest import fresh_engine
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.api import douyin_dashboard, opening_samples
from app.api import pipeline as pipeline_api
from app.models.pipeline import PipelineRun
from app.models.video import Video
from app.services import deepseek_asr, deepseek_search, ingest, llm, llm_router, pipeline, web_search
from app.services.platform import budget, tikhub
from app.services.transcription import TranscriptResult


@pytest.fixture()
def db() -> Iterator[Session]:
    with Session(fresh_engine()) as s:
        yield s


def test_dashboard_reuse_is_authorized_and_scoped(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, dict | None]] = []
    plan = {"account_id": 9, "scope": "missing", "limit": 300, "post_ids": [71, 72]}

    def running(kind: str, payload: dict | None = None) -> int:
        seen.append((kind, payload))
        return 88

    monkeypatch.setattr(opening_samples, "_owner", lambda _: SimpleNamespace(id=22))
    monkeypatch.setattr(opening_samples, "find_running_task", running)
    monkeypatch.setattr(douyin_dashboard, "find_running_task", running)
    monkeypatch.setattr(douyin_dashboard.service, "prepare_overview_refresh", lambda _: {"account_id": 9})
    monkeypatch.setattr(douyin_dashboard.service, "prepare_retention_backfill", lambda *a, **kw: plan)
    monkeypatch.setattr(douyin_dashboard.service, "prepare_post_refresh",
                        lambda *a: {"account_id": 9, "post_id": 71, "skipped": False})
    opening_samples.rebuild(db=db)
    douyin_dashboard.refresh_overview(db)
    douyin_dashboard.retention_backfill(db=db)
    douyin_dashboard.refresh_work(71, db=db)
    assert seen == [
        ("opening_samples", {"owner_id": 22}),
        ("douyin_dashboard_overview", {"account_id": 9}),
        ("retention_backfill", plan),
        ("douyin_dashboard_post", {"account_id": 9, "post_id": 71, "skipped": False, "force": False}),
    ]

    def denied(_: Session) -> None:
        raise ValueError("未绑定")

    monkeypatch.setattr(douyin_dashboard.service, "prepare_overview_refresh", denied)
    with pytest.raises(HTTPException, match="未绑定"):
        douyin_dashboard.refresh_overview(db)


def test_tikhub_last_credit_held_before_parallel_http(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    budget.set_budget(db, 1)
    client = tikhub.TikHubClient(mode="real", api_key="fake", base_url="https://fake.invalid")
    sent: list[str] = []
    barrier = threading.Barrier(2)

    def receive(url: str, **kwargs: object) -> httpx.Response:
        sent.append(url)
        return httpx.Response(429)

    monkeypatch.setattr(client, "_http", lambda: SimpleNamespace(get=receive, post=receive))
    monkeypatch.setattr(tikhub, "_throttle_route", lambda path: None)
    monkeypatch.setattr(tikhub, "_penalize_route", lambda path: None)
    monkeypatch.setattr(tikhub, "_RETRY_DELAYS", (0,))

    def send(verb: str) -> None:
        barrier.wait(timeout=4)
        with pytest.raises(budget.BudgetExceeded):
            (client._get if verb == "get" else client._post)("/douyin/fetch", {})

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(send, ("get", "post")))
    assert len(sent) == 1
    assert budget.get_budget(db)["used"] == 1


def test_tikhub_unsent_releases_but_read_timeout_does_not(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    budget.set_budget(db, 1)
    client = tikhub.TikHubClient(mode="real", api_key="fake", base_url="https://fake.invalid")
    sends: list[str] = []

    def send(url: str, **kwargs: object) -> None:
        sends.append(url)
        if len(sends) == 1:
            raise httpx.ConnectTimeout("before sending")
        raise httpx.ReadTimeout("sent")

    monkeypatch.setattr(client, "_http", lambda: SimpleNamespace(get=send))
    monkeypatch.setattr(tikhub, "_throttle_route", lambda path: None)
    monkeypatch.setattr(tikhub, "_RETRY_DELAYS", (0,))
    with pytest.raises(RuntimeError, match="待核对"):
        client._get("/douyin/fetch", {})
    assert len(sends) == 2
    assert budget.get_budget(db)["remaining"] == 0


@pytest.mark.parametrize("channel", ["doubao", "deepseek", "fetch"])
def test_concurrent_cold_query_or_url_has_one_http_call(channel: str, monkeypatch: pytest.MonkeyPatch) -> None:
    barrier = threading.Barrier(6)
    sent: list[str] = []

    def post(url: str, **kwargs: object) -> httpx.Response:
        sent.append(url)
        time.sleep(0.08)
        return httpx.Response(200, json={"content": "抓取正文", "Result": {"WebResults": []}, "results": []})

    for provider in (deepseek_search, web_search):
        monkeypatch.setattr(provider, "enabled", lambda: True)
        monkeypatch.setattr(provider, "get_client", lambda *a, **kw: SimpleNamespace(post=post))
        monkeypatch.setattr(provider, "_CACHE", {})
    monkeypatch.setattr(deepseek_search, "_FETCH_CACHE", {})
    monkeypatch.setattr(deepseek_search, "_pace", lambda: None)

    def query(_: int) -> object:
        barrier.wait(timeout=5)
        if channel == "fetch":
            return deepseek_search.fetch("https://sample.invalid/path")
        return (deepseek_search if channel == "deepseek" else web_search).search("合成检索问题")

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(query, range(6)))
    assert len(sent) == 1
    assert all(item == results[0] for item in results)


def test_live_model_read_timeout_never_falls_back(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def stream(method: str, url: str, **kwargs: object) -> None:
        calls.append(url)
        raise httpx.ReadTimeout("already accepted")

    monkeypatch.setattr(llm, "_client_for", lambda base: SimpleNamespace(stream=stream))
    monkeypatch.setattr(llm_router, "build_client",
                        lambda slot, **kw: llm.OpenAIClient("https://fake.invalid", "fake", slot["slot"]))
    routed = llm_router.RoutedLLM("ideas", llm_router.snapshot(db), notifier=lambda *a: None)
    with pytest.raises(llm.LLMError, match="待核对"):
        routed.chat([{"role": "user", "content": "合成内容"}])
    assert len(calls) == 1


def test_read_timeout_on_segment_does_not_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    audio = tmp_path / "segment.wav"
    audio.write_bytes(b"synthetic audio")
    calls: list[str] = []

    def post(url: str, **kwargs: object) -> None:
        calls.append(url)
        raise httpx.ReadTimeout("already accepted")

    monkeypatch.setattr(deepseek_asr.httpx, "post", post)
    monkeypatch.setattr(deepseek_asr.DeepSeekAsr, "_sleep", lambda *_: None)
    client = deepseek_asr.DeepSeekAsr(settings=SimpleNamespace(deepseek_asr_retries=3))
    with pytest.raises(RuntimeError, match="待核对"):
        client._post_segment("https://fake.invalid", "fake", audio, 1, 2)
    assert len(calls) == 1


def test_manual_and_auto_transcribe_claim_before_sending(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    video = Video(filename="stub.mp4", title="转写测试")
    db.add(video)
    db.commit()
    video_id = video.id
    barrier = threading.Barrier(2)
    sent: list[Path] = []
    post: list[int] = []

    def receive(self: object, path: Path) -> TranscriptResult:
        sent.append(path)
        time.sleep(0.08)
        return TranscriptResult("同一段文本")

    monkeypatch.setattr(ingest.Transcriber, "transcribe_detailed", receive)
    monkeypatch.setattr(ingest, "_post_asr_llm", lambda s, vid, *a: post.append(vid))
    monkeypatch.setattr(ingest.model_settings, "asr_config", lambda s: {"mode": "mock", "model": ""})
    engine = db.get_bind()

    def submit(auto: bool) -> None:
        with Session(engine) as session:
            barrier.wait(timeout=4)
            ingest.import_video_task(session, {"video_id": video_id, "auto": auto})

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(submit, (True, False)))
    assert len(sent) == 1
    assert post == [video_id]


def test_daily_rerun_uses_new_start_and_never_claims_completed(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    earlier = datetime.now() - timedelta(hours=3)
    db.add(PipelineRun(run_date=pipeline.today_key(), status="failed", created_at=earlier))
    db.commit()
    sends: list[int] = []
    engine = db.get_bind()

    def fetch(*args: object) -> list:
        sends.append(1)
        if len(sends) == 1:
            with Session(engine) as other:
                assert pipeline.run_daily_pipeline(other, force=True).status == "running"
                with pytest.raises(HTTPException) as conflict:
                    pipeline_api.trigger_pipeline(pipeline_api.RunIn(force=True), db=other)
                assert conflict.value.status_code == 409
        return []

    monkeypatch.setattr(pipeline, "fetch_and_store", fetch)
    monkeypatch.setattr(pipeline, "send_daily_digest", lambda *_: True)
    monkeypatch.setattr(pipeline, "send_failure_alert", lambda *_: False)
    monkeypatch.setattr(pipeline, "push_daily_best", lambda *_: None)
    monkeypatch.setattr(pipeline, "_compose_daily_candidates", lambda *a, **kw: [])
    monkeypatch.setattr(pipeline_api, "start_task", lambda *a: pytest.fail("运行中不能再次入队"))
    result = pipeline.run_daily_pipeline(db)
    assert result.status == "done" and result.created_at == earlier
    assert sends == [1]


def test_accepted_speech_task_resumes_and_completed_parts_survive(db: Session) -> None:
    from uuid import uuid4

    from app.models.operation import OperationReceipt
    from app.services.asr_progress import accepted_task, checkpoint, completed_part
    from app.services.operations import operation_context
    from app.services.transcription import TranscriptionError

    calls: list[str] = []

    def submit() -> str:
        calls.append("submit")
        return "supplier-task-77"

    def segment() -> str:
        calls.append("part1")
        return "合成开头"

    def reject() -> str:
        calls.append("part2")
        raise TranscriptionError("限流")

    for expected_count in (3, 1):
        op = str(uuid4())
        with operation_context(op), checkpoint("synthetic-version"):
            assert accepted_task(submit) == "supplier-task-77"
            assert completed_part("01", segment) == "合成开头"
            with pytest.raises(TranscriptionError):
                completed_part("02", reject)
        rows = db.query(OperationReceipt).filter_by(operation_id=op).all()
        assert len(rows) == expected_count
        assert sum(row.state == "failed" for row in rows) == 1
    assert calls == ["submit", "part1", "part2", "part2"]


def test_duplicate_sync_consumer_never_restarts_finished_child(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.platform import Creator, CreatorAccount
    from app.services import benchmark, platform_sync

    owner = Creator(kind="owner", name="合成账号", is_current=True)
    db.add(owner)
    db.flush()
    db.add(CreatorAccount(creator_id=owner.id, platform="douyin", platform_user_id="fake-user"))
    db.commit()
    entries = platform_sync.enqueue_all_top15_sync(db, owner)["entries"]
    called: list[int] = []
    monkeypatch.setattr(platform_sync, "run_sync", lambda *a, **kw: called.append(kw["creator_id"]) or {})
    monkeypatch.setattr(benchmark, "maybe_start_benchmark_rerun", lambda *a, **kw: None)
    for _ in range(2):
        platform_sync.run_all_top15_sync(db, owner, entries)
    assert called == [owner.id]


def test_batch_reuses_media_preserving_each_input_position(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.models.platform import Creator, CreatorAccount, PlatformPost
    from app.services import media_ensure, platform_sync

    owner = Creator(kind="owner", name="合成账号", is_current=True)
    db.add(owner)
    db.flush()
    account = CreatorAccount(creator_id=owner.id, platform="douyin", platform_user_id="fake-user")
    db.add(account)
    db.flush()
    post = PlatformPost(account_id=account.id, platform="douyin", platform_post_id="p1", raw="{}")
    db.add(post)
    db.commit()
    sent: list[dict] = []
    monkeypatch.setattr(media_ensure, "submit_media_task", lambda db, **kw: sent.append(kw) or {"task_id": 121})
    items = [
        {"key": key, "kind": "cloud", "type": "post", "id": ident}
        for key, ident in [("first", post.id), ("bad", -42), ("last", post.id)]
    ]
    results = platform_sync.sync_items_batch(db, items)["items"]
    assert [item["key"] for item in results] == ["first", "bad", "last"]
    assert [item["ok"] for item in results] == [True, False, True]
    assert results[0]["media"] == results[2]["media"] == {"task_id": 121}
    assert sent == [{"post_id": post.id}]


def test_same_operation_cannot_send_the_same_page_twice(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from uuid import uuid4

    from app.services.operations import OperationPending, operation_context

    budget.set_budget(db, 10)
    client = tikhub.TikHubClient(mode="real", api_key="fake", base_url="https://fake.invalid")
    sent: list[int] = []

    def send(url: str, params: dict, **kwargs: object) -> httpx.Response:
        sent.append(params["page"])
        return httpx.Response(200, json={"code": 200, "data": []})

    monkeypatch.setattr(client, "_http", lambda: SimpleNamespace(get=send))
    monkeypatch.setattr(tikhub, "_throttle_route", lambda path: None)
    operation = str(uuid4())
    with operation_context(operation):
        client._get("/douyin/fetch", {"uid": "test", "page": 1})
        client._get("/douyin/fetch", {"uid": "test", "page": 2})
    with operation_context(operation), pytest.raises(OperationPending):
        client._get("/douyin/fetch", {"page": 1, "uid": "test"})
    with operation_context(str(uuid4())):
        client._get("/douyin/fetch", {"uid": "test", "page": 1})
    assert sent == [1, 2, 1]
    assert budget.get_budget(db)["used"] == 3


def test_model_unknown_and_search_timeout_do_not_resend_on_replay(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from uuid import uuid4

    from app.services.operations import OperationPending, operation_context

    calls: list[str] = []

    def send(method: str, *args: object, **kwargs: object) -> None:
        calls.append(method)
        raise httpx.ReadTimeout("already accepted")

    monkeypatch.setattr(llm, "_client_for", lambda base: SimpleNamespace(stream=send))
    monkeypatch.setattr(llm_router, "build_client",
                        lambda slot, **kw: llm.OpenAIClient("https://fake.invalid", "fake", slot["slot"]))
    monkeypatch.setattr(web_search, "get_client", lambda *a, **kw: SimpleNamespace(post=send))
    monkeypatch.setattr(web_search, "enabled", lambda: True)
    monkeypatch.setattr(web_search, "_CACHE", {})
    operation = str(uuid4())
    for _ in range(2):
        with operation_context(operation):
            routed = llm_router.RoutedLLM("ideas", llm_router.snapshot(db), notifier=lambda *a: None)
            with pytest.raises((llm.LLMError, OperationPending)):
                routed.chat([{"role": "user", "content": "模拟请求"}])
            assert web_search.search("模拟查询") == []
    assert len(calls) == 2


def test_replaced_queued_audio_is_not_transcribed(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import videos

    settings = SimpleNamespace(videos_dir=tmp_path)
    monkeypatch.setattr(videos, "get_settings", lambda: settings)
    monkeypatch.setattr(ingest, "get_settings", lambda: settings)
    monkeypatch.setattr(ingest.model_settings, "asr_config", lambda s: {"mode": "mock", "model": ""})
    queued: list[dict] = []
    monkeypatch.setattr(videos, "start_task", lambda kind, data, fn: queued.append(data) or 26)
    monkeypatch.setattr(ingest.Transcriber, "transcribe_detailed", lambda *a: pytest.fail("旧任务不能转写已替换的文件"))
    video = Video(filename="queued.mp4", title="转写测试")
    db.add(video)
    db.commit()
    path = tmp_path / video.filename
    path.write_bytes(b"synth")
    videos.transcribe_video(video.id, db=db)
    path.write_bytes(b"new synth")
    with pytest.raises(RuntimeError, match="更换"):
        ingest.import_video_task(db, queued[0])


def test_unsent_budget_failure_and_gateway_unknown_are_distinct(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from uuid import uuid4

    from app.models.operation import OperationReceipt
    from app.services.operations import operation_context

    budget.set_budget(db, 1)
    client = tikhub.TikHubClient(mode="real", api_key="fake", base_url="https://fake.invalid")
    sent: list[str] = []

    def send(url: str, **kwargs: object) -> httpx.Response:
        sent.append(url)
        return httpx.Response(504)

    monkeypatch.setattr(client, "_http", lambda: SimpleNamespace(get=send))
    monkeypatch.setattr(tikhub, "_throttle_route", lambda path: None)
    monkeypatch.setattr(tikhub, "_RETRY_DELAYS", (0,))
    operation = str(uuid4())
    with operation_context(operation):
        with pytest.raises(tikhub.TikHubError, match="待核对"):
            client._get("/douyin/fetch", {"page": 1})
        with pytest.raises(budget.BudgetExceeded):
            client._get("/douyin/fetch", {"page": 2})
    assert len(sent) == 1
    states = db.query(OperationReceipt.state).filter_by(operation_id=operation).all()
    assert sorted(row.state for row in states) == ["failed", "unknown"]


def test_unqualified_sync_binds_creator_before_queuing(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api import platform
    from app.models.platform import Creator
    from app.schemas.platform import SyncRequest

    owner = Creator(kind="owner", name="合成账号", is_current=True)
    db.add(owner)
    db.commit()
    seen: list[dict] = []
    monkeypatch.setattr(platform, "_start_sync", lambda data, **kw: seen.append(data) or 76)
    platform.trigger_sync(SyncRequest(scope="daily"), db)
    assert seen[0]["creator_id"] == owner.id


def test_restore_retries_only_unsuccessful_original_targets(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from app.models.platform import Creator, CreatorAccount
    from app.models.task import BackgroundTask
    from app.services.platform_sync import start_restore_sync

    owner = Creator(kind="owner", name="合成账号", is_current=True)
    db.add(owner)
    db.flush()
    accounts = [CreatorAccount(creator_id=owner.id, platform="douyin", platform_user_id=f"fake-{i}") for i in range(3)]
    db.add_all(accounts)
    db.flush()
    ids = [a.id for a in accounts]
    task = BackgroundTask(kind="platform_sync", status="done", payload=json.dumps({
        "reason": "restore", "creator_id": owner.id, "owner_id": owner.id, "account_ids": ids,
    }), result=json.dumps({"accounts": [
        {"account_id": aid, "failed": i == 1, "partial": i == 2} for i, aid in enumerate(ids)
    ]}))
    db.add(task)
    db.commit()
    seen: list[dict] = []
    monkeypatch.setattr("app.tasks.start_task", lambda kind, plan, fn: seen.append(plan) or 67)
    start_restore_sync(db, creator_id=owner.id, retry_task_id=task.id)
    assert seen[0]["account_ids"] == ids[1:]
    assert seen[0]["retry_task_id"] == task.id


def test_chat_and_prompt_optimize_do_not_retry_unknown_model(
    db: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import chat_service, prompt_service

    calls: list[str] = []

    def timeout(*args: object, **kwargs: object) -> None:
        calls.append("send")
        raise llm.LLMUnknownResult("模型结果待核对")

    client = SimpleNamespace(chat=timeout, chat_completion=timeout)
    monkeypatch.setattr(prompt_service, "_optimize_llm", lambda s: (client, "mock"))
    with pytest.raises(prompt_service.PromptOptimizeError, match="待核对"):
        prompt_service.optimize(db, "video_tags", material="模拟素材")
    assert len(calls) == 1
    with pytest.raises(llm.LLMUnknownResult, match="待核对"):
        chat_service.ChatService(llm=client).reply(db, "模拟问题", [])
    assert len(calls) == 2


def test_pipeline_pool_partial_dispatch_keeps_completed_result(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def accept(session: Session, title: str) -> SimpleNamespace:
        calls.append(title)
        return SimpleNamespace(id=len(calls))

    def partial(fn: object, items: list[tuple[int, dict]], **kwargs: object) -> None:
        assert callable(fn)
        fn(items[0])
        raise RuntimeError("调度池中断")

    monkeypatch.setattr(pipeline, "generate_author_draft", accept)
    monkeypatch.setattr(pipeline, "gather", partial)
    generated, failed = pipeline._generate_candidates(
        db, [{"title": "A"}, {"title": "B"}], SimpleNamespace(pipeline_generate_concurrency=2),
    )
    assert not failed
    assert calls == ["A", "B"]
    assert [idx for _, idx in generated] == [1, 2]


def test_tencent_accepted_task_is_only_polled_after_restart(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.asr_progress import checkpoint
    from app.services.tencent_asr import TencentAsr
    from app.services.transcription import TranscriptionError

    calls: list[str] = []

    def create(request: object) -> SimpleNamespace:
        calls.append("submit")
        return SimpleNamespace(to_json_string=lambda: '{"Data":{"TaskId":87}}')

    def poll(request: object) -> SimpleNamespace:
        calls.append("query")
        if calls.count("query") == 1:
            raise TranscriptionError("查询中断")
        return SimpleNamespace(to_json_string=lambda: '{"Data":{"StatusStr":"success","Result":"合成回复"}}')

    client = SimpleNamespace(CreateRecTask=create, DescribeTaskStatus=poll)
    monkeypatch.setattr(TencentAsr, "_client", lambda self: client)
    audio = tmp_path / "synth.wav"
    audio.write_bytes(b"synth")
    with checkpoint("r288-synth"), pytest.raises(TranscriptionError, match="查询中断"):
        TencentAsr(settings=SimpleNamespace())._transcribe_local(audio)
    with checkpoint("r288-synth"):
        result = TencentAsr(settings=SimpleNamespace())._transcribe_local(audio)
    assert result.text == "合成回复"
    assert calls == ["submit", "query", "query"]


def test_cross_creator_media_bindings_are_never_reused(db: Session) -> None:
    from app.models.platform import Creator, CreatorAccount, PlatformPost
    from app.models.work import Work
    from app.services import media_ensure, platform_sync

    first, second = Creator(kind="owner", name="甲"), Creator(kind="owner", name="乙")
    db.add_all([first, second])
    db.flush()
    account = CreatorAccount(creator_id=first.id, platform="douyin", platform_user_id="fake-media")
    group = Work(creator_id=first.id, title="甲的作品")
    db.add_all([group, account])
    db.flush()
    foreign = Video(filename="foreign.mp4", creator_id=second.id, work_id=group.id)
    post = PlatformPost(account_id=account.id, platform="douyin", platform_post_id="fake-post", work_id=group.id)
    db.add_all([foreign, post])
    db.commit()
    assert media_ensure._find_video(db, [post]) is None
    assert media_ensure._find_video(db, [post], video_id=foreign.id) is None
    post.local_video_id = foreign.id
    db.commit()
    assert not media_ensure._posts_of(db, post_id=post.id)
    post.local_video_id = None
    group.creator_id = second.id
    local = Video(filename="local.mp4", creator_id=first.id, work_id=group.id)
    db.add(local)
    db.commit()
    assert not media_ensure._posts_of(db, work_id=group.id)
    assert not platform_sync._bound_platform_posts(db, local)


def test_distinct_script_stages_and_explicit_review_have_independent_sends(
    db: Session, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager
    from uuid import uuid4

    from app.services.operations import OperationPending, operation_context

    sends: list[str] = []

    @contextmanager
    def stream(method: str, url: str, *, json: dict, **kwargs: object) -> Iterator[httpx.Response]:
        sends.append(json["messages"][0]["content"])
        yield httpx.Response(200, json={"choices": [{"message": {"content": "合成输出"}}]})

    monkeypatch.setattr(llm, "_client_for", lambda base: SimpleNamespace(stream=stream))
    monkeypatch.setattr(llm_router, "build_client",
                        lambda slot, **kw: llm.OpenAIClient("https://fake.invalid", "fake", slot["slot"]))
    snapshot = llm_router.snapshot(db)
    writer = llm_router.RoutedLLM("generation", snapshot, fallback=None, retry=False, purpose="writer")
    reviewer = llm_router.RoutedLLM("generation", snapshot, fallback=None, retry=False, purpose="reviewer")
    op = str(uuid4())
    with operation_context(op):
        for stage in ("构思", "写稿", "补写"):
            assert writer.chat([{"role": "user", "content": stage}]) == "合成输出"
        assert reviewer.chat([{"role": "user", "content": "审稿"}]) == "合成输出"
    with operation_context(op), pytest.raises(OperationPending):
        writer.chat([{"role": "user", "content": "写稿"}])
    with operation_context(str(uuid4())):
        reviewer.chat([{"role": "user", "content": "审稿"}])
    assert sends == ["构思", "写稿", "补写", "审稿", "审稿"]


def test_fetch_retries_rate_limit_within_one_step_then_uses_cache(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from uuid import uuid4

    from app.models.operation import OperationReceipt
    from app.services.operations import operation_context

    sent: list[str] = []

    def post(url: str, **kwargs: object) -> httpx.Response:
        sent.append(url)
        return httpx.Response(429) if len(sent) == 1 else httpx.Response(200, json={"content": "模拟正文"})

    monkeypatch.setattr(deepseek_search, "get_client", lambda *a, **kw: SimpleNamespace(post=post))
    monkeypatch.setattr(deepseek_search, "enabled", lambda: True)
    monkeypatch.setattr(deepseek_search, "_pace", lambda: None)
    monkeypatch.setattr(deepseek_search, "_FETCH_CACHE", {})
    op = str(uuid4())
    with operation_context(op):
        assert deepseek_search.fetch("https://fake.invalid/synth") == "模拟正文"
    with operation_context(str(uuid4())):
        assert deepseek_search.fetch("https://fake.invalid/synth") == "模拟正文"
    assert len(sent) == 2
    assert db.query(OperationReceipt).filter_by(operation_id=op).count() == 1


def test_aliyun_submit_disables_hidden_sdk_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    from inspect import signature

    from app.services import aliyun_filetrans

    seen: list[dict] = []
    constructor = signature(aliyun_filetrans.AcsClient)

    def make_client(*args: object, **kwargs: object) -> SimpleNamespace:
        constructor.bind(*args, **kwargs)
        seen.append(kwargs)
        return SimpleNamespace(do_action_with_exception=lambda req: '{"TaskId": "task-11"}')

    monkeypatch.setattr(aliyun_filetrans, "AcsClient", make_client)
    api = aliyun_filetrans.AliyunFileTrans(SimpleNamespace(
        aliyun_asr_access_key_id="mock", aliyun_asr_access_key_secret="mock", aliyun_asr_app_key="mock",
        aliyun_asr_region="mock",
    ))
    assert api.submit_task("https://fake.invalid/synth.wav") == "task-11"
    assert seen == [{"auto_retry": False}]
