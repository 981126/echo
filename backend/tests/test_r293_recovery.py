"""R-293 首版复验。仅临时库、合成稿件与模拟调用。"""

from __future__ import annotations

import json
import smtplib
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
import test_r263_generation_pipeline as fixtures
import test_r293_morning_mail as first
from sqlalchemy.orm import Session

from app import tasks
from app.models.author_generation import GenerationRun
from app.models.draft import Draft
from app.models.hot_topic import TopicCandidate
from app.models.kv import Kv
from app.models.notification import Notification
from app.models.pipeline import PipelineRun
from app.models.task import BackgroundTask
from app.services import draft_flow, generation_pipeline as gen, pipeline as pl
from app.services.llm import LLMError

db, mail, responses = first.db, first.mail, first.responses
MARK = "unit-only@invalid.test token=unit-only-value password=unit-only-pass"
BATCH = "daily_mail_batch:"


@contextmanager
def _fault(db: Session, case: str) -> Iterator[None]:
    accepted = """NEW.key LIKE 'daily_mail:%:{}' AND NEW.value LIKE '%"state": "accepted"%'"""
    table, action, condition = {
        "E03": ("app_kv", "UPDATE", accepted.format("digest")),
        "E04": ("app_kv", "UPDATE", accepted.format("best")),
        "E05": ("app_kv", "UPDATE", accepted.format("status")),
        "E11": ("pipeline_runs", "UPDATE", "NEW.status='done'"),
        "E12": ("pipeline_runs", "UPDATE", "NEW.status='done'"),
        "E26": ("app_kv", "INSERT", "NEW.key LIKE 'daily_mail_retry:%'"),
        "E16": ("app_kv", "UPDATE", """NEW.key LIKE 'daily_mail:%:digest' AND NEW.value LIKE '%"state": "failed"%'"""),
        "before": ("app_kv", "INSERT", "NEW.key LIKE 'daily_mail_batch:%'"),
    }[case]
    engine = db.get_bind()
    pg = engine.dialect.name == "postgresql"
    db.commit()
    with engine.begin() as conn:
        if pg:
            conn.exec_driver_sql("CREATE FUNCTION r293_block() RETURNS trigger LANGUAGE plpgsql AS "
                                 "$$ BEGIN RAISE EXCEPTION 'simulated'; END $$")
        suffix = "EXECUTE FUNCTION r293_block()" if pg else "BEGIN SELECT RAISE(ABORT, 'simulated'); END"
        sql = f"CREATE TRIGGER r293_fault BEFORE {action} ON {table} FOR EACH ROW WHEN ({condition}) {suffix}"
        conn.exec_driver_sql(sql.replace("%", "%%") if pg else sql)
    try:
        yield
    finally:
        db.rollback()
        with engine.begin() as conn:
            conn.exec_driver_sql("DROP TRIGGER r293_fault" + (f" ON {table}" if pg else ""))
            if pg:
                conn.exec_driver_sql("DROP FUNCTION r293_block()")


@pytest.mark.parametrize("case", ["E11", "E12", "E26", "E16", "before"])
def test_recover_original(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    key = pl.today_key()
    old = first._good(db, "旧稿")
    db.add(TopicCandidate(run_date=key, title="旧稿", draft_id=old.id, score=999))
    db.commit()
    generate = MagicMock(side_effect=first._good)
    choose = MagicMock(return_value=2)
    monkeypatch.setattr(pl, "generate_author_draft", generate)
    monkeypatch.setattr(pl, "_pick_daily_best_index", choose)
    reject = smtplib.SMTPDataError(554, MARK.encode())
    mail.server.sendmail.side_effect = [{}, reject] if case == "E12" else [reject, {}]
    with _fault(db, case):
        if case == "E16":
            assert "核对" in pl.run_daily_pipeline(db).error
        else:
            with pytest.raises(pl.PipelineError):
                pl.run_daily_pipeline(db)
    mail.server.sendmail.side_effect = None
    with pl.session_factory(db)() as other:
        if case == "before":
            with pytest.raises(pl.PipelineError, match="核对"):
                pl.run_daily_pipeline(other)
            assert not mail.smtp.called and not db.query(Notification).count()
        else:
            if case in ("E11", "E12", "E26"):
                assert first._worker(other).status == "done"
            for _ in range(2):
                assert pl.run_daily_pipeline(other).status == "done"
            messages = first._messages(mail)
            assert len(messages) == (2 if case == "E16" else 3)
            if case != "E16":
                assert messages[-1] == messages[1 if case == "E12" else 0]
            else:
                assert first._receipt(db, "digest")["state"] == "sending"
            best = db.query(Draft).filter_by(title="丙").one()
            assert db.query(Notification).filter_by(kind="daily_best").one().target == f"/drafts?id={best.id}"
            row = other.get_one(Kv, BATCH + key)
            plan = json.loads(row.value)
            assert plan["best"] == best.id and len(plan["refs"]) == 3 and plan["stamp"]
            assert not any(s in row.value + str(messages) for s in ("旧稿", MARK))
            assert "合格正文" not in row.value
    assert generate.call_count == 3 and choose.call_count == 1


@pytest.mark.parametrize("lost", ["batch", "receipt", "best", "candidate", "content", "corrupt", "history",
                                  "pushed", "E07", "E08", "E21", "E22"])
def test_missing_or_changed_evidence(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                     lost: str) -> None:
    key = pl.today_key()
    monkeypatch.setattr(pl, "generate_author_draft", first._good)
    mail.server.sendmail.side_effect = [{}, smtplib.SMTPDataError(554, b"unit")]
    with _fault(db, "E12"), pytest.raises(pl.PipelineError):
        pl.run_daily_pipeline(db)
    if lost == "batch":
        db.delete(db.get_one(Kv, BATCH + key))
    elif lost == "receipt":
        db.delete(db.get_one(Kv, f"daily_mail:{key}:best"))
    elif lost == "best":
        db.get_one(Kv, f"daily_best_notified:{key}").value = "987"
    elif lost == "candidate":
        db.query(TopicCandidate).first().reason = "已改"
    elif lost == "content":
        db.query(Draft).first().script = "已改"
    elif lost == "history":
        row = db.get_one(Kv, f"daily_mail:{key}:digest")
        row.value = json.dumps(dict(json.loads(row.value), state="failed"))
    elif lost == "pushed":
        db.add(Kv(key=f"daily_best_pushed:{key}", value="1"))
    elif lost == "E07":
        db.query(Draft).first().status = "deleted"
    elif lost == "E08":
        db.query(Draft).first().quality = '{"passed":false}'
    elif lost == "E21":
        db.delete(db.query(TopicCandidate).first())
    elif lost == "E22":
        db.query(Draft).first().cover_text = "新封面"
    else:
        db.get_one(Kv, BATCH + key).value = "{}"
    db.commit()
    mail.server.sendmail.side_effect = None
    for force in (False, True):
        try:
            result = pl.run_daily_pipeline(db, force=force)
            assert "核对" in result.error
        except pl.PipelineError as exc:
            assert "核对" in str(exc)
    assert db.query(Draft).count() == 3 and mail.server.sendmail.call_count == 2


@pytest.mark.parametrize("case", ["E03", "E04", "E05"])
def test_accepted_receipt_fault(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                                case: str) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", first._good)
    if case == "E05":
        monkeypatch.setattr(pl, "_compose_daily_candidates", lambda *a, **kw: [])
    with _fault(db, case):
        assert "核对" in pl.run_daily_pipeline(db).error
    for _ in range(2):
        assert "核对" in pl.run_daily_pipeline(db).error
    kind = {"E03": "digest", "E04": "best", "E05": "status"}[case]
    assert first._receipt(db, kind)["state"] == "sending"
    assert len(first._messages(mail)) == (1 if case == "E05" else 2)


@pytest.mark.parametrize("case", ["E10", "E18", "E19", "E24"])
def test_multiple_attempts(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
                           case: str) -> None:
    reject = smtplib.SMTPDataError(554, b"unit")
    mail.server.sendmail.side_effect = {
        "E10": [reject, reject, {}, reject, {}],
        "E18": [reject, {}, {}],
        "E19": [{}, reject, {}],
        "E24": [TimeoutError(MARK), reject, {}],
    }[case]

    def generate(session: Session, title: str) -> Draft:
        if title == "乙" and case == "E19":
            raise TimeoutError(MARK)
        return first._good(session, title)

    monkeypatch.setattr(pl, "generate_author_draft", generate)
    run = pl.run_daily_pipeline(db)
    if case == "E18":
        other = first._good(db, "其他批次")
        db.add(TopicCandidate(run_date=run.run_date, title="其他批次", draft_id=other.id, score=999))
        db.commit()
    for _ in range(3):
        run = pl.run_daily_pipeline(db)
    messages = first._messages(mail)
    assert len(messages) == (5 if case == "E10" else 3)
    assert messages[-1] == messages[0 if case == "E18" else 1]
    assert "其他批次" not in str(messages) and MARK not in run.error
    assert run.generated_count == (2 if case == "E19" else 3)
    assert ("核对服务端" in run.error) == (case == "E24")


def test_edit_between_channels(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", first._good)

    def change(*args: Any) -> dict:
        with pl.session_factory(db).begin() as other:
            other.query(Draft).first().script = "收到摘要后已改"
        return {}

    mail.server.sendmail.side_effect = change
    assert "停止补发" in pl.run_daily_pipeline(db).error
    assert len(first._messages(mail)) == 1 and not db.query(Notification).count()


@pytest.mark.parametrize("case", ["E01", "E02", "E15", "E20", "E25"])
def test_submission_boundary(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    status = case in ("E15", "E20", "E25")
    received: list[bytes] = []

    def submit(sender: str, recipients: list[str], message: bytes) -> dict | None:
        if case != "E01" or mail.server.sendmail.call_count > 1:
            received.append(message)
        if case == "E25":
            return None
        if mail.server.sendmail.call_count == 1 and case != "E20":
            raise TimeoutError(MARK)
        return {}

    mail.server.sendmail.side_effect = submit
    if case == "E20":
        mail.settings.smtp_auth_code = ""

    def generate(session: Session, title: str) -> Draft:
        if status:
            raise TimeoutError(MARK)
        return first._good(session, title)

    monkeypatch.setattr(pl, "generate_author_draft", generate)
    for _ in range(3):
        if status:
            with pytest.raises(pl.PipelineError):
                pl.run_daily_pipeline(db)
        else:
            pl.run_daily_pipeline(db)
        mail.settings.smtp_auth_code = first.SECRET
    state = first._receipt(db, "status" if status else "digest")["state"]
    assert state == ("accepted" if case == "E20" else "unknown")
    assert mail.server.sendmail.call_count == (1 if status else 2)
    assert len(received) == (1 if status or case == "E01" else 2)


def test_old_interrupted_parent(db: Session, responses: fixtures._Responses, monkeypatch: pytest.MonkeyPatch) -> None:
    fixtures._owner(db)
    monkeypatch.setattr(draft_flow, "start_task", lambda *a: 1)
    responses.review.update(logic_passed=False, hard_issues=[dict(first.BAD, quote=first.EXACT)])
    with pytest.raises(gen.DraftNotReady):
        gen.generate_author_draft(db, fixtures._TOPIC)
    draft = db.query(Draft).one()
    first_run = db.query(GenerationRun).one()
    # 模拟首版明文记忆和缺少晨报标记的空父运行。
    first_run.evidence_json = json.dumps({"morning_review": {"hard_issues": responses.review["hard_issues"]}})
    broken = fixtures._run(db, draft, parent_run_id=first_run.id)
    broken.stage, broken.status = "writing", "failed"
    db.commit()
    responses.review.update(logic_passed=True, hard_issues=[])
    assert json.loads(_task(db, draft, retry=True).result)["status"] == "needs_review"


def test_pending_review_revokes_eligibility(db: Session, mail: SimpleNamespace, responses: fixtures._Responses,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    fixtures._owner(db)
    monkeypatch.setattr(draft_flow, "start_task", lambda *a: 1)
    mail.settings.mail_to = ""
    run = pl.run_daily_pipeline(db)
    draft = db.query(Draft).first()
    draft_flow.start_rework(db, draft.id, review_only=True)
    assert len(pl._daily_items(db, run.run_date)) == 2
    mail.settings.mail_to = "reader@example.invalid"
    assert "停止补发" in pl.run_daily_pipeline(db).error and not mail.smtp.called


def test_lost_quality_proof(db: Session, mail: SimpleNamespace, responses: fixtures._Responses) -> None:
    fixtures._owner(db)
    mail.settings.mail_to = ""
    assert pl.run_daily_pipeline(db).generated_count == 3
    db.query(Draft).first().quality = "{}"
    db.commit()
    mail.settings.mail_to = "reader@example.invalid"
    assert "停止补发" in pl.run_daily_pipeline(db).error and not mail.smtp.called


def test_overlapping_recovery(db: Session, mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pl, "generate_author_draft", first._good)
    mail.server.sendmail.side_effect = [smtplib.SMTPDataError(554, b"unit"), {}]
    with _fault(db, "E11"), pytest.raises(pl.PipelineError):
        pl.run_daily_pipeline(db)
    entered, release = Event(), Event()

    def wait(*args: Any) -> dict:
        entered.set()
        assert release.wait(6)
        return {}

    def retry() -> None:
        with pl.session_factory(db)() as other:
            pl.run_daily_pipeline(other)

    mail.server.sendmail.side_effect = wait
    with ThreadPoolExecutor(2) as pool:
        job = pool.submit(retry)
        assert entered.wait(5)
        try:
            assert pl.run_daily_pipeline(db).status == "running"
        finally:
            release.set()
        job.result(timeout=5)
    assert mail.server.sendmail.call_count == db.query(Draft).count() == 3
    assert first._messages(mail)[0] == first._messages(mail)[2]


@pytest.mark.parametrize("case", ["quote_only", "auto_valid", "legacy", "logic", "wrong_anchor", "hard", "lost",
                                 "missing", "changed", "source", "low", "repeat", "other", "extra"])
def test_pure_location(db: Session, mail: SimpleNamespace, responses: fixtures._Responses,
                       monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    fixtures._owner(db)
    original = gen._call_model
    location = dict(quote="不存在的引文", problem="quote_location", fix="watch.hold.quote")
    if case == "quote_only":
        location["dimension"] = "引文定位"
    if case == "legacy":
        location.update(problem="缺少动作", fix="逐字核对动作")
    responses.review.update(hard_issues=[location], edits=[], issues=[], claims=[])
    if case == "source":
        responses.review["claims"] = [{"text": "先确定目标", "type": "external_fact", "evidence_ids": ["online:9"]}]
    if case == "other":
        responses.review["issues"] = [first.BAD]
    if case == "extra":
        location["detail"] = "还有实质问题"

    def call(session: Session, run: GenerationRun, **kwargs: Any) -> dict:
        raw = original(session, run, **kwargs)
        if kwargs["stage"] != "review":
            return raw
        if case == "logic" or (case == "auto_valid" and run.topic == "乙"):
            raw["logic_passed"] = False
        if case == "low":
            raw["watch"]["hold"]["score"] = 1
        if case == "hard" or (case == "auto_valid" and run.topic == "丙"):
            raw["hard_issues"].append(dict(first.BAD, quote=first.EXACT))
        if json.loads(run.attempts_json)["review_count"] == 2:
            raw["hard_issues"][0]["quote"] = raw["watch"]["hold"]["quote"]
            if case == "wrong_anchor":
                raw["hard_issues"][0]["quote"] = first.EXACT
            if case == "repeat":
                raw["hard_issues"][0]["quote"] = location["quote"]
            if case == "lost":
                raw["hard_issues"] = []
            if case == "missing":
                raw.pop("claims")
            if case == "changed":
                raw["hard_issues"][0]["problem"] = "已核实"
        return raw

    monkeypatch.setattr(gen, "_call_model", call)
    if case == "auto_valid":
        result = pl.run_daily_pipeline(db)
        assert result.generated_count == 1 and len(first._messages(mail)) == 2
        assert db.query(TopicCandidate).one().title == "甲"
        assert responses.calls.count("review") == 6
        return
    if case == "quote_only":
        draft = gen.generate_author_draft(db, fixtures._TOPIC)
        run = db.query(GenerationRun).one()
        assert gen.compute_quality_passed(run) and run.quality_passed and draft.script == responses.body
        assert json.loads(run.reviews_json)[0]["quote_resolution"]["original"] == location
        assert "quote_location" in responses.prompts["review"]
    else:
        with pytest.raises(gen.DraftNotReady):
            gen.generate_author_draft(db, fixtures._TOPIC)
        assert db.query(GenerationRun).one().status == "needs_review"
    assert responses.calls == ["pitch", "writing", "review", "review"]


def _task(db: Session, draft: Draft, **kwargs: bool) -> BackgroundTask:
    _, run_id = draft_flow.start_rework(db, draft.id, **kwargs)
    payload = {"run_id": run_id, "draft_id": draft.id}
    task = BackgroundTask(kind="generate_draft", payload=json.dumps(payload))
    db.add(task)
    db.commit()
    tasks._run_worker(task.id, task.kind, payload, draft_flow.generation_task)
    db.expire_all()
    return task


CASES = ["fix_timeout", "retry_fail", "throw_manual", "unsafe_note", "unsafe_claim", "failed_rewrite",
         "loss_during_review", "review_runtime", "review_llm", "broken_fact_rewrite", "post_note",
         "misquote_rewrite", "missing_source_rewrite", "post_runtime", "post_llm", "post_marked", "marked_review",
         "E29", "logic_flag"]


@pytest.mark.parametrize("case", CASES)
def test_review_boundaries(db: Session, mail: SimpleNamespace, responses: fixtures._Responses,
                           monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, case: str) -> None:
    fixtures._owner(db)
    monkeypatch.setattr(draft_flow, "start_task", lambda *a: 1)
    events = MagicMock()
    monkeypatch.setattr(tasks, "publish", events)
    original = gen._call_model
    rewrite = case.endswith("_rewrite")
    fact = case in ("missing_source_rewrite", "broken_fact_rewrite")
    batch = case.startswith("post_") or case in ("E29", "marked_review")
    manual = case not in ("unsafe_note", "unsafe_claim", "E29", "marked_review")
    phase = 0

    def call(session: Session, run: GenerationRun, **kwargs: Any) -> dict:
        stage = kwargs["stage"]
        if stage == "writing" and ((rewrite and phase == 1) or (case == "retry_fail" and phase < 2)):
            raise LLMError(MARK)
        if stage == "review" and phase == 1 and not rewrite and case != "logic_flag":
            if case in ("review_runtime", "post_runtime"):
                raise RuntimeError(MARK)
            if case not in ("post_note", "post_marked"):
                raise LLMError(MARK)
        raw = original(session, run, **kwargs)
        if stage != "review":
            if batch and stage == "pitch" and run.topic == "丙":
                return {"questions": ["补充作者经历"]}
            return raw
        if phase == 0:
            if case == "logic_flag":
                raw.update(logic_passed=False, issues=[dict(first.BAD, quote=first.EXACT)])
            if fact:
                raw["claims"] = [{"text": "先确定目标", "type": "external_fact", "evidence_ids": ["online:9"]}]
            if (rewrite and not fact) or case in ("loss_during_review", "throw_manual"):
                raw["hard_issues"] = [dict(first.BAD, quote=first.EXACT)]
            if case in ("misquote_rewrite", "missing_source_rewrite", "fix_timeout"):
                if json.loads(run.attempts_json)["review_count"] == 2:
                    return deepcopy(responses.review)
                raw["hard_issues"].insert(0, first.BAD.copy())
            if case == "unsafe_claim" or (case == "marked_review" and run.topic == "乙"):
                raw["hard_issues"] = [dict(first.BAD, quote=first.EXACT, problem=MARK)]
            elif case in ("unsafe_note", "E29", "marked_review") or (batch and run.topic == "乙"):
                raw["watch"]["hold"].update(score=2, reason=MARK)
        if phase == 1 and case in ("post_note", "post_marked"):
            raw["watch"]["hold"].update(score=2, reason=MARK)
        return raw

    monkeypatch.setattr(gen, "_call_model", call)
    if batch:
        if manual:
            mail.settings.mail_to = ""
            assert pl.run_daily_pipeline(db).generated_count == 1
            assert len(pl._daily_items(db, pl.today_key())) == 1
        else:
            with pytest.raises(pl.PipelineError):
                pl.run_daily_pipeline(db)
            assert "待审 2" in first._messages(mail)[0] and "需补充 1" in first._messages(mail)[0]
        draft = db.query(Draft).order_by(Draft.id).first()
    else:
        try:
            gen.generate_author_draft(db, fixtures._TOPIC)
        except (gen.DraftNotReady, LLMError):
            pass
        draft = db.query(Draft).one()
    prior_script = draft.script
    if manual:
        phase = 1
        task = _task(db, draft, retry=case == "retry_fail", review_only=not rewrite and case != "retry_fail")
        if case in ("post_note", "post_marked", "logic_flag"):
            assert json.loads(task.result)["status"] == "needs_review"
        else:
            assert task.status == "failed"
        assert draft.script == prior_script
        if batch:
            mail.settings.mail_to = "reader@example.invalid"
            assert pl._daily_items(db, pl.today_key()) == []
            assert pl.push_daily_best(db, pl.today_key(), mail.settings) is None
            assert "停止补发" in pl.run_daily_pipeline(db).error and not mail.smtp.called
        if rewrite or case in ("throw_manual", "loss_during_review"):
            phase = 2
            again = _task(db, draft, retry=True)
            assert json.loads(again.result)["status"] == "needs_review" and draft.script == prior_script
            assert not db.query(GenerationRun).order_by(GenerationRun.id.desc()).first().quality_passed
    outputs = [caplog.text, str(events.call_args_list), str(first._messages(mail))]
    for model in (Draft, GenerationRun, Kv, PipelineRun, Notification, BackgroundTask):
        for item in db.query(model):
            outputs.extend(str(getattr(item, col.name)) for col in model.__table__.columns)
    outputs.extend(str(gen.generation_run_payload(row, draft)) for row in db.query(GenerationRun))
    assert all(token not in "".join(outputs) for token in ("unit-only@", "unit-only-value", "unit-only-pass"))
