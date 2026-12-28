"""R-293 仅使用会话测试库、合成草稿、模拟模型与 SMTP。"""

from __future__ import annotations

import json
import smtplib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from email import policy
from email.parser import BytesParser
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import test_r263_generation_pipeline as fixtures
from conftest import fresh_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app import db as database
from app import scheduler, tasks
from app.api import pipeline as api
from app.models.author_generation import GenerationRun
from app.models.draft import Draft
from app.models.hot_topic import TopicCandidate
from app.models.kv import Kv
from app.models.notification import Notification
from app.models.pipeline import PipelineRun
from app.models.task import BackgroundTask
from app.services import draft_flow, generation_pipeline as gen, notify, pipeline as pl
from app.services.llm import LLMUnknownResult

draft, responses = fixtures.draft, fixtures.responses
SECRET = "private-model-material"
BAD = {"quote": "投简历还是被拒。", "problem": "前提没有交代", "fix": "说明前提"}
EXACT = "投简历一直被拒。"


@pytest.fixture(params=["postgresql", "sqlite"])
def db(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    sqlite = request.param == "sqlite"
    engine = create_engine(f"sqlite:///{tmp_path / 'morning.db'}") if sqlite else fresh_engine()
    if sqlite:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        schema = MetaData()
        for table in database.Base.metadata.sorted_tables:
            copy = table.to_metadata(schema)
            for column in copy.columns:
                if "AT TIME ZONE" in str(getattr(column.server_default, "arg", "")):
                    column.server_default = None
        schema.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    for module in (database, tasks, scheduler):
        monkeypatch.setattr(module, "SessionLocal", factory)
    with factory() as session:
        yield session
    if sqlite:
        engine.dispose()


@pytest.mark.parametrize("mode", ["fixed", "again", "removed", "changed", "missing", "claims", "source", "timeout"])
def test_quote_only_once(db: Session, draft: Draft, responses: fixtures._Responses,
                         monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    responses.review.update(logic_passed=False, hard_issues=[BAD.copy()])
    if mode == "source":
        responses.review["claims"] = [{"text": "先确定目标", "type": "external_fact", "evidence_ids": ["online:1"]}]
    original = gen._call_model

    def model(db: Session, run: GenerationRun, **kwargs: Any) -> dict:
        raw = original(db, run, **kwargs)
        if responses.calls.count("review") == 2:
            assert "hard_issues" in kwargs["user"] and "前提没有交代" in kwargs["user"]
            if mode == "timeout":
                raise LLMUnknownResult(SECRET)
            if mode != "again":
                raw["hard_issues"][0]["quote"] = EXACT
            if mode == "removed":
                raw.update(hard_issues=[], logic_passed=True)
            if mode == "changed":
                raw["hard_issues"][0]["problem"] = "无问题"
            if mode == "missing":
                raw.pop("hard_issues")
            if mode == "claims":
                raw.pop("claims")
        return raw

    monkeypatch.setattr(gen, "_call_model", model)
    run = fixtures._run(db, draft)
    if mode == "timeout":
        with pytest.raises(LLMUnknownResult):
            gen.run_generation_pipeline(db, run, draft)
        assert run.status == "failed"
    else:
        assert gen.run_generation_pipeline(db, run, draft)["status"] == "needs_review"
    assert responses.calls == ["pitch", "writing", "review", "review"]
    assert json.loads(run.attempts_json)["review_count"] == 2
    assert not run.quality_passed and draft.script == responses.body
    if mode in ("fixed", "source"):
        assert json.loads(run.reviews_json)[0]["hard_issues"] == [{**BAD, "quote": EXACT}]
        if mode == "source":
            assert "外部来源" in run.error
        else:
            assert json.loads(run.attempts_json)["stages"]["review"]["status"] == "completed"
    else:
        assert not json.loads(run.reviews_json)


@pytest.mark.parametrize("invalid", [{"hard_issues": [{"problem": "缺引文"}]}, {"hard_issues": [dict(BAD, quote="")]},
                                     {"hard_issues": [dict(BAD, quote=EXACT)]}, {"claims": None},
                                     {"hard_issues": [BAD], "claims": None}, {"author_score": 1}])
def test_no_extra_call_for_other_issues(db: Session, draft: Draft, responses: fixtures._Responses,
                                        invalid: dict) -> None:
    responses.review.update(deepcopy(invalid))
    result = gen.run_generation_pipeline(db, fixtures._run(db, draft), draft)
    assert result["status"] == "needs_review" and responses.calls.count("review") == 1


@pytest.fixture()
def mail(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    server = MagicMock()
    server.sendmail.return_value = {}
    smtp = MagicMock()
    smtp.return_value.__enter__.return_value = server
    monkeypatch.setattr(smtplib, "SMTP_SSL", smtp)
    settings = SimpleNamespace(smtp_user="sender@example.invalid", mail_to="reader@example.invalid",
                               smtp_auth_code=SECRET, smtp_host="smtp.invalid", smtp_port=465,
                               web_base_url="https://example.invalid", pipeline_generate_concurrency=1)
    monkeypatch.setattr(pl, "get_settings", lambda: settings)
    monkeypatch.setattr(pl, "fetch_and_store", lambda *a, **kw: [])
    monkeypatch.setattr(pl, "_compose_daily_candidates", lambda *a, **kw: [
        {"title": name, "slot": "hot", "score": 1} for name in ("甲", "乙", "丙")])
    monkeypatch.setattr(pl, "_pick_daily_best_index", lambda *a: 0)
    return SimpleNamespace(settings=settings, smtp=smtp, server=server)


def _messages(mail: SimpleNamespace) -> list[str]:
    messages = [BytesParser(policy=policy.default).parsebytes(c.args[2]) for c in mail.server.sendmail.call_args_list]
    return [str(msg["Subject"]) + msg.get_body().get_content() for msg in messages]


def _receipt(db: Session, kind: str) -> dict:
    row = db.get(Kv, f"daily_mail:{pl.today_key()}:{kind}", populate_existing=True)
    assert row and not any(x in row.value for x in (SECRET, "@", "合格正文", "不应出现"))
    value = json.loads(row.value)
    assert all(item["time"] and item["reason"] for item in value["history"])
    return value


@pytest.mark.parametrize("workers", [1, 3])
@pytest.mark.parametrize("statuses", [("needs_review",) * 3, ("needs_review", "needs_input", "timeout"),
                                      ("needs_input",) * 3, ("timeout",) * 3])
def test_zero_by_actual_status(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                               workers: int, statuses: tuple[str, ...], caplog: pytest.LogCaptureFixture) -> None:
    fixtures._owner(db)
    mail.settings.pipeline_generate_concurrency = workers

    def simulate(session: Session, run: GenerationRun, draft: Draft) -> dict:
        status = statuses["甲乙丙".index(run.topic)]
        if status == "timeout":
            raise LLMUnknownResult(SECRET)
        run.status = status
        session.commit()
        return {"status": status, "message": SECRET}

    monkeypatch.setattr(gen, "run_generation_pipeline", simulate)
    with pytest.raises(pl.PipelineError) as error:
        pl.run_daily_pipeline(db)
    run = db.query(PipelineRun).one()
    assert run.status == "failed" and run.generated_count == 0 and db.query(GenerationRun).count() == 3
    assert not db.query(TopicCandidate).count()
    body, = _messages(mail)
    assert "脚本工作台" in body and "晨间状态" in body
    for status, label in zip(("needs_review", "needs_input", "timeout"), ("待审", "需补充", "技术异常")):
        assert f"{label} {statuses.count(status)}" in body
    if "timeout" in statuses:
        assert "超时" in body
    assert SECRET not in body + run.error + str(error.value) + caplog.text
    assert all(SECRET not in row.error for row in db.query(GenerationRun))
    assert _receipt(db, "status")["state"] == "accepted"


def _good(session: Session, title: str) -> Draft:
    draft = Draft(title=title, script="合格正文" + title, source="ai")
    session.add(draft)
    session.commit()
    return draft


@pytest.mark.parametrize("workers", [1, 2])
def test_partial_and_rerun(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, workers: int) -> None:
    mail.settings.pipeline_generate_concurrency = workers
    old = _good(db, "不应出现")
    db.add(TopicCandidate(title=old.title, draft_id=old.id, run_date=pl.today_key(), score=100))
    db.commit()

    def partial(session: Session, title: str) -> Draft:
        if title == "甲":
            raise TimeoutError(SECRET)
        return _good(session, title)

    monkeypatch.setattr(pl, "generate_author_draft", partial)
    run = pl.run_daily_pipeline(db)
    assert run.status == "done" and run.generated_count == 2 and "技术异常 1" in run.error
    digest, best = _messages(mail)
    assert "合格正文乙" in digest and "合格正文丙" in digest and "今日最佳" in best
    assert "不应出现" not in digest + best and SECRET not in digest + best + run.error
    pl.run_daily_pipeline(db, force=True)
    assert len(_messages(mail)) == 2 and db.query(Notification).count() == 1
    assert all(_receipt(db, kind)["state"] == "accepted" for kind in ("digest", "best"))


def test_upstream_and_scheduler(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                caplog: pytest.LogCaptureFixture) -> None:
    alert = MagicMock()
    monkeypatch.setattr(notify, "send_alert", alert)
    monkeypatch.setattr(scheduler, "SessionLocal", pl.session_factory(db))
    upstream = MagicMock(side_effect=RuntimeError(SECRET))
    monkeypatch.setattr(pl, "fetch_and_store", upstream)
    scheduler._daily_pipeline_job()
    scheduler._daily_pipeline_job()
    assert upstream.call_count == 1
    body, = _messages(mail)
    assert "上游" in body and "未执行" in body and "技术异常 0" in body
    assert api.pipeline_status(db)["status"] == "failed" and alert.call_count == 0
    notification = db.query(Notification).one()
    assert notification.status == "failed" and SECRET not in body + notification.message + caplog.text
    scheduler._alert("daily_metrics", "无关任务", "失败")
    assert alert.call_count == 1 and db.query(Notification).count() == 2


def test_empty_candidates(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "_compose_daily_candidates", lambda *a, **kw: [])
    assert pl.run_daily_pipeline(db).status == "done"
    body, = _messages(mail)
    assert "无候选" in body and "未执行" in body and "技术异常 0" in body


def test_unstarted_candidates_are_not_timeouts(db: Session, mail: SimpleNamespace,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "session_factory", MagicMock(side_effect=RuntimeError(SECRET)))
    with pytest.raises(pl.PipelineError):
        pl.run_daily_pipeline(db)
    body, = _messages(mail)
    assert "未执行 3" in body and "技术异常 0" in body and SECRET not in body


def test_digest_failure_does_not_repeat_best(db: Session, mail: SimpleNamespace,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", _good)
    mail.smtp.side_effect = [OSError(SECRET), mail.smtp.return_value, mail.smtp.return_value]
    assert pl.run_daily_pipeline(db).status == "done"
    assert _receipt(db, "digest")["state"] == "failed"
    assert _receipt(db, "best")["state"] == "accepted"
    pl.run_daily_pipeline(db, force=True)
    best, digest = _messages(mail)
    assert "今日最佳" in best and "今日选题与脚本" in digest
    assert _receipt(db, "digest")["state"] == "accepted"
    assert db.query(Notification).count() == 1


@pytest.mark.parametrize("mode", ["refused", "login", "config", "unknown", "quit"])
def test_best_receipt_and_retry(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                mode: str, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", _good)
    if mode == "refused":
        mail.server.sendmail.side_effect = [{}, smtplib.SMTPDataError(554, SECRET.encode())]
    elif mode == "unknown":
        mail.server.sendmail.side_effect = [{}, TimeoutError(SECRET)]
    elif mode == "login":
        mail.server.login.side_effect = [None, smtplib.SMTPAuthenticationError(535, SECRET.encode())]
    elif mode == "config":
        mail.settings.mail_to = SECRET
    else:
        mail.smtp.return_value.__exit__.side_effect = OSError(SECRET)
    run = pl.run_daily_pipeline(db)
    assert run.status == "done" and run.generated_count == 3
    assert _receipt(db, "best")["state"] == {"config": "skipped", "unknown": "unknown",
                                            "quit": "accepted"}.get(mode, "failed")
    assert bool(db.get(Kv, f"daily_best_pushed:{run.run_date}")) == (mode == "quit")
    assert SECRET not in run.error + caplog.text
    if mode == "config":
        assert not mail.smtp.called
    mail.settings.mail_to = "reader@example.invalid"
    mail.server.sendmail.side_effect = mail.server.login.side_effect = mail.smtp.return_value.__exit__.side_effect = None
    pl.run_daily_pipeline(db, force=True)
    assert _receipt(db, "best")["state"] == ("unknown" if mode == "unknown" else "accepted")
    assert _receipt(db, "digest")["state"] == "accepted"
    assert len(_messages(mail)) == (3 if mode == "refused" else 2)
    assert db.query(Notification).filter_by(kind="daily_best").count() == 1


def test_best_concurrent(db: Session, mail: SimpleNamespace) -> None:
    candidate = _good(db, "本轮")
    db.add(TopicCandidate(title="本轮", draft_id=candidate.id, run_date=pl.today_key()))
    db.commit()
    entered, release = Event(), Event()
    factory = pl.session_factory(db)

    def wait(*args: Any) -> dict:
        entered.set()
        assert release.wait(5)
        return {}

    def push() -> None:
        with factory() as session:
            pl.push_daily_best(session, pl.today_key(), mail.settings)

    mail.server.sendmail.side_effect = wait
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(push)
        assert entered.wait(5)
        try:
            pool.submit(push).result(timeout=4)
        finally:
            release.set()
        first.result(timeout=5)
    assert mail.server.sendmail.call_count == 1 and db.query(Notification).count() == 1
    ledger = _receipt(db, "best")
    assert ledger["state"] == "accepted"
    assert any(x["status"] == "skipped" for x in ledger["history"])


def test_failed_status_retries_only_until_accepted(db: Session, mail: SimpleNamespace,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, report: list[dict]) -> list:
        report.append({"status": "failed", "note": SECRET})
        return []

    monkeypatch.setattr(pl, "fetch_and_store", blocked)
    mail.server.sendmail.side_effect = [{"reader@example.invalid": (550, SECRET)}, {}]
    for expected in ("failed", "accepted", "accepted"):
        with pytest.raises(pl.PipelineError):
            api._pipeline_task(db, {"force": True})
        assert _receipt(db, "status")["state"] == expected
        assert api.pipeline_status(db)["status"] == "failed"
    assert len(_messages(mail)) == 2 and all(SECRET not in body for body in _messages(mail))
    assert _receipt(db, "status")["history"][-1]["status"] == "skipped"
    monkeypatch.setattr(pl, "fetch_and_store", lambda *a, **kw: [])
    monkeypatch.setattr(pl, "generate_author_draft", _good)
    mail.server.sendmail.side_effect = None
    assert pl.run_daily_pipeline(db).generated_count == 3
    assert len(_messages(mail)) == 4


def test_post_acceptance_write_failure_stays_fenced(db: Session, mail: SimpleNamespace,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    original = Session.commit

    def commit(session: Session) -> None:
        if mail.server.sendmail.called:
            raise RuntimeError(SECRET)
        original(session)

    def attempt() -> notify.MailResult:
        return notify.daily_mail(db, pl.today_key(), "status",
                                 lambda: notify.send_daily_status("合成状态", pl.today_key(), mail.settings))

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", commit)
        assert attempt().status == "unknown"
    assert attempt().status == "unknown" and mail.server.sendmail.call_count == 1
    ledger = _receipt(db, "status")
    assert ledger["state"] == "sending" and ledger["history"][-1]["status"] == "skipped"


def test_old_best_marker_does_not_imply_acceptance(db: Session, mail: SimpleNamespace) -> None:
    draft = _good(db, "当日")
    db.add(TopicCandidate(title=draft.title, draft_id=draft.id, run_date=pl.today_key()))
    db.add(Kv(key=f"daily_best_pushed:{pl.today_key()}", value="1"))
    db.commit()
    assert pl.push_daily_best(db, pl.today_key()) is None
    assert not mail.smtp.called and db.query(Notification).count() == 0
    assert _receipt(db, "best")["state"] == "unknown"


@pytest.mark.parametrize("quote", [123, None, "", "。", "  "])
def test_quote_must_be_text(quote: Any) -> None:
    raw = {"logic_passed": False, "hard_issues": [dict(BAD, quote=quote)],
           "attraction_score": 4, "author_score": 4}
    with pytest.raises(gen.GenerationValidationError):
        gen._review_shape(raw, "hash", "原文123。")


def test_even_overlapping_quotes_must_be_unique() -> None:
    raw = {"logic_passed": False, "hard_issues": [dict(BAD, quote="想想")],
           "attraction_score": 4, "author_score": 4}
    with pytest.raises(gen.GenerationValidationError, match="不唯一"):
        gen._review_shape(raw, "hash", "想想想，究竟哪一步？")


@pytest.mark.parametrize("body", ["我之前换了工作。", "奖金有985元。"])
def test_retry_never_bypasses_author_or_number_checks(
    db: Session, draft: Draft, responses: fixtures._Responses, monkeypatch: pytest.MonkeyPatch, body: str,
) -> None:
    responses.body += body
    responses.review.update(logic_passed=False, hard_issues=[BAD.copy()])
    original = gen._call_model

    def call(db: Session, run: GenerationRun, **kwargs: Any) -> dict:
        raw = original(db, run, **kwargs)
        if responses.calls.count("review") == 2:
            raw["hard_issues"][0]["quote"] = EXACT
        return raw

    monkeypatch.setattr(gen, "_call_model", call)
    run = fixtures._run(db, draft)
    assert gen.run_generation_pipeline(db, run, draft)["status"] == "needs_review"
    assert "证据" in run.error and not run.quality_passed
    assert responses.calls.count("review") == 2


@pytest.mark.parametrize("mode", ["drop", "rewrite", "omit_fact", "replace_source"])
def test_same_morning_script_cannot_lose_findings(
    db: Session, responses: fixtures._Responses, monkeypatch: pytest.MonkeyPatch, mode: str,
) -> None:
    fixtures._owner(db)
    monkeypatch.setattr(draft_flow, "start_task", lambda *a: 1)
    fact = {"text": "先确定目标", "type": "external_fact", "evidence_ids": ["online:9"]}
    responses.review.update(logic_passed=False, hard_issues=[BAD.copy()])
    if mode in ("drop", "rewrite"):
        responses.review["hard_issues"].append(dict(BAD, quote=EXACT))
    else:
        responses.review.update(logic_passed=True, hard_issues=[])
        responses.review["claims"] = [fact]
    with pytest.raises(gen.DraftNotReady):
        gen.generate_author_draft(db, fixtures._TOPIC)
    draft = db.query(Draft).one()
    responses.review.update(logic_passed=True, hard_issues=[], claims=[])
    if mode == "rewrite":
        responses.review["hard_issues"] = [dict(BAD, quote=EXACT, problem="改写了矛盾")]
    if mode == "replace_source":
        responses.review["claims"] = [dict(fact, type="opinion", evidence_ids=[])]
    for _ in range(2):
        _, child_id = draft_flow.start_rework(db, draft.id, review_only=True)
        result = draft_flow.generation_task(db, {"run_id": child_id, "draft_id": draft.id})
        assert result["status"] == "needs_review" and not result["quality_passed"]
        assert draft.script == responses.body
    assert responses.calls.count("writing") == 1


def _worker(db: Session) -> BackgroundTask:
    task = BackgroundTask(kind="daily_pipeline", payload="{}")
    db.add(task)
    db.commit()
    tasks._run_worker(task.id, task.kind, {}, api._pipeline_task)
    db.refresh(task)
    return task


@pytest.mark.parametrize("case", ["A06", "A07", "A08", "A09", "A21"])
def test_retry_only_rejected_without_regeneration(
    db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture, case: str,
) -> None:
    generate = MagicMock(side_effect=_good)
    monkeypatch.setattr(pl, "generate_author_draft", generate)
    refused = smtplib.SMTPRecipientsRefused({"reader@example.invalid": (550, SECRET.encode())})
    if case == "A09":
        mail.settings.mail_to = ""
    else:
        mail.server.sendmail.side_effect = [
            {} if case == "A07" else refused, refused if case in ("A07", "A08") else {},
        ]
    if case == "A21":
        first = _worker(db)
        assert first.status == "done" and "未发送" in first.result
    else:
        scheduler._daily_pipeline_job()
    pending = [k for k in ("digest", "best") if _receipt(db, k)["state"] != "accepted"]
    assert pending == (["best"] if case == "A07" else ["digest", "best"] if case in ("A08", "A09") else ["digest"])
    assert "未发送" in api.pipeline_status(db)["error"]
    mail.settings.mail_to = "reader@example.invalid"
    mail.server.sendmail.side_effect = None
    before = len(_messages(mail))
    if case == "A21":
        again = _worker(db)
        assert again.status == "done" and "未发送" not in again.result
    else:
        scheduler._daily_pipeline_job()
    scheduler._daily_pipeline_job()
    assert generate.call_count == 3 and len(_messages(mail)) == before + len(pending)
    for kind in ("digest", "best"):
        history = _receipt(db, kind)["history"]
        assert len([event for event in history if event["status"] == "accepted"]) == 1
    assert not api.pipeline_status(db)["error"]
    assert db.query(Notification).filter_by(kind="daily_best").count() == 1
    assert SECRET not in caplog.text + str(_messages(mail))


@pytest.mark.parametrize("failed", [False, True], ids=["A14", "A32"])
def test_overlapping_scheduler(db: Session, mail: SimpleNamespace, failed: bool,
                               monkeypatch: pytest.MonkeyPatch) -> None:
    generate = MagicMock(side_effect=TimeoutError(SECRET) if failed else _good)
    monkeypatch.setattr(pl, "generate_author_draft", generate)
    entered, release = Event(), Event()

    def wait(*args: Any) -> dict:
        entered.set()
        assert release.wait(6)
        return {}

    mail.server.sendmail.side_effect = wait
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(scheduler._daily_pipeline_job)
        assert entered.wait(5)
        try:
            pool.submit(scheduler._daily_pipeline_job).result(timeout=4)
            assert api.pipeline_status(db)["status"] == "running"
        finally:
            release.set()
        first.result(timeout=6)
    assert generate.call_count == 3 and mail.server.sendmail.call_count == (1 if failed else 2)
    assert db.query(Notification).count() == 1
    assert db.query(PipelineRun).one().status == ("failed" if failed else "done")


def test_a30_final_commit_fails_after_smtp_acceptance(
    db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", _good)
    original = Session.commit

    def commit(session: Session) -> None:
        if any(isinstance(row, PipelineRun) and row.status == "done" for row in session.dirty):
            raise RuntimeError(SECRET)
        original(session)

    with monkeypatch.context() as patch:
        patch.setattr(Session, "commit", commit)
        with pytest.raises(pl.PipelineError):
            pl.run_daily_pipeline(db)
    assert api.pipeline_status(db)["status"] == "failed"
    assert pl.run_daily_pipeline(db).status == "done"
    assert len(_messages(mail)) == 2 and SECRET not in caplog.text
    assert _receipt(db, "digest")["state"] == _receipt(db, "best")["state"] == "accepted"


@pytest.mark.parametrize("stage", ["claim", "upstream", "writing"])
def test_worker_error_never_exposes_raw_detail(
    db: Session, mail: SimpleNamespace, responses: fixtures._Responses, stage: str,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    fixtures._owner(db)
    events: list[dict] = []
    monkeypatch.setattr(tasks, "publish", lambda kind, data: events.append(data))
    error = RuntimeError("reader@example.invalid Authorization: Bearer " + SECRET + " password=" + SECRET)
    if stage == "writing":
        monkeypatch.setattr(gen, "_call_model", MagicMock(side_effect=error))
    else:
        monkeypatch.setattr(pl, "_claim_daily" if stage == "claim" else "fetch_and_store", MagicMock(side_effect=error))
    task = _worker(db)
    assert task.status == "failed" and db.query(Notification).one().status == "failed"
    outputs = [caplog.text, task.error, task.result, str(events), str(_messages(mail)), str(api.pipeline_status(db))]
    outputs += [row.message for row in db.query(Notification)]
    outputs += [row.error for row in db.query(GenerationRun)]
    outputs += [row.quality for row in db.query(Draft)]
    outputs += [row.value for row in db.query(Kv)]
    assert not any(token in "".join(outputs) for token in (SECRET, "reader@example.invalid", "password="))


@pytest.mark.parametrize("workers,layout", [(1, "RSS"), (2, "RSS"), (1, "SRI"), (2, "RRI"), (2, "RRR"), (1, "SSS")])
def test_morning_from_review_to_mime(
    db: Session, mail: SimpleNamespace, responses: fixtures._Responses, workers: int, layout: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixtures._owner(db)
    mail.settings.pipeline_generate_concurrency = workers
    original = gen._call_model

    def call(session: Session, run: GenerationRun, **kwargs: Any) -> dict:
        raw = original(session, run, **kwargs)
        kind = layout["甲乙丙".index(run.topic)]
        if kwargs["stage"] == "pitch" and kind == "I":
            return {"questions": ["需要作者补充材料" + SECRET]}
        if kwargs["stage"] == "review" and kind == "R":
            raw.update(logic_passed=False, hard_issues=[BAD.copy()])
        return raw

    monkeypatch.setattr(gen, "_call_model", call)
    scheduler._daily_pipeline_job()
    run = db.query(PipelineRun).one()
    assert run.generated_count == layout.count("S") and run.candidates_count == 3
    assert run.status == ("done" if "S" in layout else "failed")
    assert db.query(GenerationRun).count() == 3 and db.query(Notification).count() == 1
    ids = {row.draft_id for row in db.query(TopicCandidate)}
    messages = _messages(mail)
    assert len(messages) == (2 if "S" in layout else 1)
    for row in db.query(GenerationRun):
        kind = layout["甲乙丙".index(row.topic)]
        assert row.status == {"S": "succeeded", "R": "needs_review", "I": "needs_input"}[kind]
        assert (row.draft_id in ids) == row.quality_passed == (kind == "S")
        assert (f"/drafts/{row.draft_id}" in messages[0]) == row.quality_passed
    if "S" not in layout:
        assert "硬问题引文" in messages[0] and f"需补充 {layout.count('I')}" in messages[0]
        assert responses.body not in messages[0]
    assert SECRET not in str(messages) + run.error + db.query(Notification).one().message


def test_changed_draft_blocks_retry(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", _good)
    mail.settings.mail_to = ""
    pl.run_daily_pipeline(db)
    db.query(Draft).filter_by(title="甲").one().script = "作者已经改稿"
    db.commit()
    mail.settings.mail_to = "reader@example.invalid"
    run = pl.run_daily_pipeline(db)
    assert run.status == "done" and "停止补发" in run.error
    assert mail.smtp.call_count == 0 and db.query(Draft).count() == 3


def test_mime_error_and_unknown_are_independent(db: Session, mail: SimpleNamespace,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", _good)
    original = notify.MIMEMultipart
    with monkeypatch.context() as patch:
        patch.setattr(notify, "MIMEMultipart", MagicMock(side_effect=[ValueError(SECRET), original("alternative")]))
        mail.server.sendmail.side_effect = TimeoutError(SECRET)
        first = pl.run_daily_pipeline(db)
        assert first.status == "done" and SECRET not in first.error
    mail.server.sendmail.side_effect = None
    second = pl.run_daily_pipeline(db)
    assert _receipt(db, "digest")["state"] == "accepted"
    assert _receipt(db, "best")["state"] == "unknown"
    assert "核对" in second.error and mail.server.sendmail.call_count == 2
    pl.run_daily_pipeline(db, force=True)
    assert not db.get(Kv, f"daily_mail_retry:{pl.today_key()}")
    assert mail.server.sendmail.call_count == 2


@pytest.mark.parametrize("failure", [False, True], ids=["A18", "A19"])
def test_pipeline_routes_and_worker(db: Session, mail: SimpleNamespace,
                                    monkeypatch: pytest.MonkeyPatch, failure: bool) -> None:
    app = FastAPI()
    app.include_router(api.router, prefix="/api/pipeline")

    def start(*args: Any) -> int:
        with tasks.SessionLocal() as session:
            return _worker(session).id

    monkeypatch.setattr(api, "start_task", start)
    monkeypatch.setattr(pl, "generate_author_draft", MagicMock(
        side_effect=gen.DraftNotReady("needs_review", 1, SECRET) if failure else _good,
    ))
    with TestClient(app) as client:
        response = client.post("/api/pipeline/run", json={"force": False})
        assert response.status_code == 200
        task = db.get_one(BackgroundTask, response.json()["task_id"])
        status = client.get("/api/pipeline/status").json()
    assert status["status"] == task.status == ("failed" if failure else "done")
    assert status["generated_count"] == (0 if failure else 3)
    assert db.query(Notification).filter_by(kind="daily_pipeline").one().status == task.status
    assert len(_messages(mail)) == (1 if failure else 2)
    assert SECRET not in task.error + task.result + str(status) + str(_messages(mail))


def test_correcting_one_quote_cannot_remove_another_real_issue(
    db: Session, draft: Draft, responses: fixtures._Responses, monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = dict(BAD, quote="先确定目标", problem="与之前的条件矛盾")
    responses.review.update(logic_passed=False, hard_issues=[BAD.copy(), real])
    original = gen._call_model

    def call(db: Session, run: GenerationRun, **kwargs: Any) -> dict:
        raw = original(db, run, **kwargs)
        if responses.calls.count("review") == 2:
            raw["hard_issues"] = [dict(BAD, quote=EXACT)]
        return raw

    monkeypatch.setattr(gen, "_call_model", call)
    run = fixtures._run(db, draft)
    assert gen.run_generation_pipeline(db, run, draft)["status"] == "needs_review"
    assert "原有问题" in run.error and not run.quality_passed and not json.loads(run.reviews_json)
