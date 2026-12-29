"""R-293 发信前的同稿资格、并发认领与公开封面。仅用隔离测试库和内存邮件。"""

from __future__ import annotations

import json
import secrets
import smtplib
import string
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest
import test_r263_generation_pipeline as fixtures
import test_r293_morning_mail as first
from sqlalchemy import event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from test_r293_recovery import _task

from app.api import drafts
from app.models.author_generation import GenerationRun
from app.models.draft import Draft
from app.models.draft_version import DraftVersion
from app.models.hot_topic import TopicCandidate
from app.models.kv import Kv
from app.services import draft_flow, generation_pipeline as gen, notify, pipeline as pl
from app.services.llm import LLMError

db, mail, responses = first.db, first.mail, first.responses


def _single(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    fixtures._owner(db)
    monkeypatch.setattr(draft_flow, "start_task", lambda *a: 1)
    monkeypatch.setattr(pl, "_compose_daily_candidates", lambda *a, **kw: [
        {"title": "如何准备面试", "score": 80, "slot": "hot"},
    ])


def _location(monkeypatch: pytest.MonkeyPatch, answers: fixtures._Responses,
              replacement: str = "") -> list[str]:
    answers.review.update(issues=[], edits=[], claims=[])
    original = gen._call_model
    prompts: list[str] = []

    def call(session: Session, run: GenerationRun, **kwargs: Any) -> dict:
        raw = original(session, run, **kwargs)
        if kwargs["stage"] == "review" and len(prompts) < 2:
            prompts.append(answers.prompts["review"])
            quote = "请把岗位表放在身边" if len(prompts) == 1 else replacement or raw["watch"]["hold"]["quote"]
            raw["hard_issues"] = [dict(quote=quote, problem="quote_location", fix="watch.hold.quote",
                                       dimension="引文定位")]
        return raw

    monkeypatch.setattr(gen, "_call_model", call)
    return prompts


@pytest.mark.parametrize("case", [
    "hold_rewrite", "hold_fact_rewrite", "hold_logic_break", "hold_loc_break", "hold_fact_break",
    "hold_exp_break", "hold_error", "hold_input", "different", "different_error",
])
def test_rewrite_eligibility(db: Session, mail: SimpleNamespace, responses: fixtures._Responses,
                             monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    _single(db, monkeypatch)
    fact = "该岗位接受公开申请。"
    contradiction = "这份简历必须提交，也绝不能提交。"
    experience = "那次面试是我主持的。"
    finding = fact if "fact" in case else experience if "exp" in case else contradiction
    responses.body += finding
    if case == "hold_loc_break":
        _location(monkeypatch, responses)
    mail.server.login.side_effect = smtplib.SMTPAuthenticationError(535, b"unavailable")
    assert pl.run_daily_pipeline(db).generated_count == 1
    mail.server.login.side_effect = None
    draft = db.query(Draft).one()
    before = draft.script, draft.cover_text, draft.title
    assert len(pl._daily_items(db, pl.today_key())) == 1
    if case.startswith("different"):
        responses.body = fixtures._SCRIPT + "换个场景再试试。"
    if "fact" in case or "exp" in case:
        kind = "external_fact" if "fact" in case else "author_experience"
        responses.review["claims"] = [dict(text=finding, type=kind, evidence_ids=[])]
    elif case.endswith("error"):
        responses.fail_review = True
    elif case == "hold_input":
        prior = db.query(GenerationRun).one()
        prior.input_context = json.dumps({**json.loads(prior.input_context), "duration_rule": True})
        db.commit()
    else:
        responses.review.update(logic_passed=False, hard_issues=[
            dict(quote=finding if not case.startswith("different") else first.EXACT, problem="相互矛盾", fix="核实条件")])
    task = _task(db, draft)
    if case.endswith("error"):
        assert task.status == "failed"
    else:
        assert json.loads(task.result)["status"] == ("needs_input" if case == "hold_input" else "needs_review")
    if case.endswith("_break"):
        with monkeypatch.context() as patch:
            patch.setattr(gen, "_call_model", _broken_writer)
            assert _task(db, draft).status == "failed"
        responses.review.update(logic_passed=True, hard_issues=[], claims=[])
        assert json.loads(_task(db, draft, retry=True).result)["status"] == "needs_review"
    assert (draft.script, draft.cover_text, draft.title) == before
    items = pl._daily_items(db, pl.today_key())
    result = pl.run_daily_pipeline(db)
    if case.startswith("different"):
        assert len(items) == 1 and len(first._messages(mail)) == 2
    else:
        assert not items and not json.loads(draft.quality)["passed"]
        assert "停止补发" in result.error and not first._messages(mail)
        assert not pl.push_daily_best(db, pl.today_key())


def _broken_writer(*args: Any, **kwargs: Any) -> dict:
    assert kwargs["stage"] in ("pitch", "writing")
    if kwargs["stage"] == "pitch":
        return {"candidates": [{"stance": fixtures._PITCH}]}
    raise LLMError("模拟写稿中断")


def _change(db: Session, draft_id: int, mode: str, responses: fixtures._Responses) -> None:
    draft = db.get_one(Draft, draft_id)
    if mode == "delete":
        draft.status = "deleted"
    elif mode == "revoke":
        draft.quality = json.dumps(dict(json.loads(draft.quality), passed=False, quality_passed=False))
    elif mode in ("low", "failed"):
        responses.fail_review = mode == "failed"
        responses.review["watch"]["hold"]["score"] = 1
        job = _task(db, draft, review_only=True)
        if mode == "failed":
            assert job.status == "failed"
        else:
            assert json.loads(job.result)["status"] == "needs_review"
    elif mode == "edit":
        drafts.update_draft(draft_id, drafts.DraftUpdate(script="作者保存了另一个版本。"), db)
    db.commit()


@pytest.mark.parametrize("number", range(22, 32), ids=lambda value: f"N{value}")
def test_changed_before_claim(db: Session, mail: SimpleNamespace, responses: fixtures._Responses,
                              monkeypatch: pytest.MonkeyPatch, number: int) -> None:
    """旧稿已读。在回执行等待或即将加锁时，让另一事务先提交变更。"""
    _single(db, monkeypatch)
    mode = ("delete", "revoke", "low", "failed", "edit")[(number - 22) // 2]
    kind = "best" if number % 2 else "digest"
    rejected = smtplib.SMTPDataError(554, b"unavailable")
    mail.server.sendmail.side_effect = [{}, rejected] if kind == "best" else [rejected, {}]
    key = pl.run_daily_pipeline(db).run_date
    assert first._receipt(db, kind)["state"] == "failed"
    mail.server.sendmail.side_effect = None
    draft_id = db.query(Draft).one().id
    engine = db.get_bind()
    pg = engine.dialect.name == "postgresql"
    factory = pl.session_factory(db)
    db.commit()
    entered, resume = threading.Event(), threading.Event()
    waiting: list[int] = []
    original = pl.daily_mail

    def pause(conn: Any, cursor: Any, statement: str, params: Any, context: Any, many: bool) -> None:
        if waiting or threading.current_thread() is threading.main_thread():
            return
        if pg and "FOR UPDATE" not in statement:
            return
        waiting.append(conn.connection.driver_connection.info.backend_pid if pg else 0)
        entered.set()
        assert resume.wait(10)

    def intercept(*args: Any, **kwargs: Any) -> notify.MailResult:
        assert args[2] == kind
        event.listen(engine, "before_cursor_execute", pause)
        try:
            return original(*args, **kwargs)
        finally:
            event.remove(engine, "before_cursor_execute", pause)

    def retry() -> str:
        with factory() as other:
            return pl.run_daily_pipeline(other).error

    monkeypatch.setattr(pl, "daily_mail", intercept)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(retry)
        try:
            assert entered.wait(8)
            if pg and number <= 25:
                db.query(Kv).filter_by(key=f"daily_mail:{key}:{kind}").with_for_update().one()
                resume.set()
                deadline = time.monotonic() + 5
                while not db.scalar(text("select pg_backend_pid() = ANY(pg_blocking_pids(:pid))"),
                                    {"pid": waiting[0]}):
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
            _change(db, draft_id, mode, responses)
        finally:
            db.rollback()
            resume.set()
        note = future.result(timeout=8)
    assert not pl._daily_items(db, key)
    assert len(first._messages(mail)) == 2 and "停止补发" in note
    assert first._receipt(db, kind)["state"] != "accepted"
    assert first._receipt(db, "digest" if kind == "best" else "best")["state"] == "accepted"


@pytest.mark.parametrize("kind", ["digest", "best"])
def test_hold_until_claim_commit(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                 kind: str) -> None:
    """最终核稿结束、即将写 sending 时，其他会话必须仍无法修改该稿。"""
    monkeypatch.setattr(pl, "generate_author_draft", first._good)
    refused = smtplib.SMTPDataError(554, b"unavailable")
    mail.server.sendmail.side_effect = [{}, refused] if kind == "best" else [refused, {}]
    key = pl.run_daily_pipeline(db).run_date
    draft_id = db.query(Draft).filter_by(title="甲").one().id
    db.commit()
    engine, factory = db.get_bind(), pl.session_factory(db)
    paused, release = threading.Event(), threading.Event()
    pg = engine.dialect.name == "postgresql"

    def before_update(conn: Any, cursor: Any, sql: str, params: Any, context: Any, many: bool) -> None:
        if (sql.startswith("UPDATE app_kv") and f"daily_mail:{key}:{kind}" in str(params)
                and not paused.is_set() and threading.current_thread() is not threading.main_thread()):
            paused.set()
            assert release.wait(8)

    def write_and_rollback() -> None:
        with factory() as editor:
            editor.execute(text("SET LOCAL lock_timeout = '250ms'" if pg else "PRAGMA busy_timeout=250"))
            editor.query(Draft).filter_by(id=draft_id).update({"status": "deleted"})
            editor.rollback()

    def submit(*args: Any) -> dict:
        write_and_rollback()  # SMTP 开始前锁已释放。
        return {}

    def retry() -> None:
        with factory() as session:
            pl.run_daily_pipeline(session)

    mail.server.sendmail.side_effect = submit
    event.listen(engine, "before_cursor_execute", before_update)
    try:
        with ThreadPoolExecutor(1) as pool:
            job = pool.submit(retry)
            try:
                assert paused.wait(6)
                with pytest.raises(OperationalError) as blocked:
                    write_and_rollback()
                assert (getattr(blocked.value.orig, "sqlstate", None) == "55P03" if pg
                        else "locked" in str(blocked.value.orig))
            finally:
                release.set()
            job.result(timeout=8)
    finally:
        event.remove(engine, "before_cursor_execute", before_update)
    assert first._receipt(db, kind)["state"] == "accepted" and len(first._messages(mail)) == 3


def test_previous_stale_approval(db: Session, mail: SimpleNamespace, responses: fixtures._Responses,
                                 monkeypatch: pytest.MonkeyPatch) -> None:
    _single(db, monkeypatch)
    mail.settings.mail_to = ""
    key = pl.run_daily_pipeline(db).run_date
    draft = db.query(Draft).one()
    old = draft.quality
    responses.review.update(logic_passed=False)
    assert json.loads(_task(db, draft).result)["status"] == "needs_review"
    draft.quality = old  # 还原旧版已经写入的失配状态。
    db.commit()
    mail.settings.mail_to = "reader@example.invalid"
    assert not pl._daily_items(db, key)
    assert "停止补发" in pl.run_daily_pipeline(db).error and not mail.smtp.called

def _tag() -> str:
    return "".join(secrets.choice(string.ascii_lowercase) for _ in range(20))


@pytest.mark.parametrize("case", ["business", "original", "protocol_cover", "loc_cover", "internal", "copied",
                                  "opaque", "address", "token", "password", "markup", "protocol_archive"])
def test_outbound_cover(db: Session, mail: SimpleNamespace, responses: fixtures._Responses,
                        monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    _single(db, monkeypatch)
    review = responses.review
    cover, reason, note, address, token, password = (_tag() for _ in range(6))
    reason = reason[:8]  # 短评语本身不含凭据特征，需由来源识别。
    private = (cover, reason, note, address, token, password)
    public = "面试前先看岗位要求"
    sensitive = f"{address}@example.invalid token={token} password={password}"
    if case in ("protocol_cover", "protocol_archive"):
        _location(monkeypatch, responses)
    review["watch"]["hold"]["reason"] = reason
    review["cover_text"] = {
        "business": public, "original": sensitive, "protocol_cover": sensitive, "loc_cover": sensitive,
        "internal": "审稿意见：" + cover, "copied": reason, "opaque": cover, "address": address + "@example.invalid",
        "token": "token=" + token, "password": "口令：" + password, "markup": "<b>" + cover + "</b>",
        "protocol_archive": public,
    }[case]
    if case == "original":
        original = gen.create_generation_run

        def create(session: Session, **kwargs: Any) -> GenerationRun:
            session.get_one(Draft, kwargs["draft_id"]).cover_text = public
            session.commit()
            return original(session, **kwargs)

        monkeypatch.setattr(gen, "create_generation_run", create)
    if case == "protocol_archive":
        fact = "该岗位接受公开申请。"
        responses.body += fact
        monkeypatch.setattr(gen, "requires_external_facts", lambda *a: True)
        monkeypatch.setattr(gen, "gather_online_cached", lambda *a, **kw: {
            "selected": [{"title": "公开说明", "summary": fact, "url": "https://example.invalid/notice"}],
        })
        review["claims"] = [dict(field="script", text=fact, type="external_fact", evidence_ids=["online:1"], note=note)]
    rendered: list[str] = []
    build = notify.build_digest_html

    def capture(*args: Any, **kwargs: Any) -> str:
        rendered.append(build(*args, **kwargs))
        return rendered[-1]

    monkeypatch.setattr(notify, "build_digest_html", capture)
    rejected = smtplib.SMTPDataError(554, b"unavailable")
    mail.server.sendmail.side_effect = [rejected, rejected, {}, {}]
    assert pl.run_daily_pipeline(db).generated_count == 1
    assert pl.run_daily_pipeline(db).generated_count == 1
    pl.run_daily_pipeline(db)
    db.expire_all()
    messages = first._messages(mail)
    assert len(rendered) == len(messages) == 4 and messages[:2] == messages[2:]
    draft = db.query(Draft).one()
    run = db.query(GenerationRun).one()
    assert draft.script == responses.body and run.quality_passed
    assert db.query(TopicCandidate).one().draft_id == draft.id
    if case in ("business", "original", "protocol_archive"):
        assert draft.cover_text == public and all(public in m for m in messages)
    if case == "protocol_archive":
        assert json.loads(run.draft_json)["claims"] == [
            dict(field="script", text=fact, type="external_fact", evidence_ids=["online:1"]),
        ]
    if case == "protocol_cover":
        assert json.loads(run.attempts_json)["review_count"] == 2
    if case not in ("business", "protocol_archive"):
        assert json.loads(run.reviews_json)[0]["cover_text"] == "〔已隐藏〕"
    outputs = [draft.cover_text, run.draft_json, str(pl._daily_items(db, pl.today_key())), *messages, *rendered,
               *(v.cover_text for v in db.query(DraftVersion)), *(row.value for row in db.query(Kv))]
    assert not any(tag in value for tag in private for value in outputs)


@pytest.mark.parametrize("kind", ["digest", "best"])
def test_preexisting_cover_retry(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    private = _tag()
    unsafe = "内部备注：" + private

    def historical(session: Session, title: str) -> Draft:
        draft = first._good(session, title)
        draft.cover_text = unsafe if title == "甲" else "原有业务封面"
        session.commit()
        return draft

    monkeypatch.setattr(pl, "generate_author_draft", historical)
    rejected = smtplib.SMTPDataError(554, b"unavailable")
    mail.server.sendmail.side_effect = [{}, rejected, {}] if kind == "best" else [rejected, {}, {}]
    assert pl.run_daily_pipeline(db).generated_count == 3
    assert pl.run_daily_pipeline(db).generated_count == 3
    messages = first._messages(mail)
    assert len(messages) == 3 and messages[-1] == messages[1 if kind == "best" else 0]
    assert all(private not in message for message in messages)
    assert "原有业务封面" in messages[0]
    assert db.query(Draft).filter_by(title="甲").one().cover_text == unsafe


@pytest.mark.parametrize("case", ["exact", "substring", "other", "substantive"])
def test_prompt_and_anchor(db: Session, responses: fixtures._Responses, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    _single(db, monkeypatch)
    systems: list[str] = []
    client = gen.llm_router.RoutedLLM
    original = client.chat_json

    def inspect_request(self: Any, messages: list[dict], **kwargs: Any) -> dict:
        if self.purpose == "reviewer":
            systems.append(messages[0]["content"])
        return original(self, messages, **kwargs)

    monkeypatch.setattr(client, "chat_json", inspect_request)
    replacement = {"exact": "", "substring": "对一遍", "other": first.EXACT, "substantive": ""}[case]
    prompts = _location(monkeypatch, responses, replacement)
    if case == "substantive":
        responses.review["issues"] = [dict(first.BAD, quote=first.EXACT)]
    if case == "exact":
        assert gen.generate_author_draft(db, fixtures._TOPIC).script == responses.body
    else:
        with pytest.raises(gen.DraftNotReady):
            gen.generate_author_draft(db, fixtures._TOPIC)
        assert not db.query(GenerationRun).one().quality_passed
    assert len(prompts) == 2 and prompts[1].startswith(prompts[0])
    assert len(systems) == 2 and systems[0] == systems[1] and "首审的唯一错误摘引" in systems[0]
    for prompt in prompts:
        for rule in ("专项优先", "hard_issues", "quote_location", "watch.hold.quote", "logic_passed=true",
                     "issues=[]", "edits=[]", "逐字相等", "子串", "正例", "反例", "quote_resolution"):
            assert rule in prompt
