"""邮件推送。晨报按日和类别记录 SMTP 受理结果，通用告警仍返回布尔值。"""

from __future__ import annotations

import json
import re
import smtplib
from collections.abc import Callable
from dataclasses import dataclass
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..config import get_settings
from ..core.digest import build_digest_html, build_failure_html
from ..core.log import get_logger
from ..core.timeutil import now
from ..models.kv import Kv
from .history_safety import public_cover

log = get_logger("notify")


def mail_config_problem(settings: Any = None) -> str:
    """只返回固定诊断，不回显配置值。"""
    s = settings or get_settings()
    user = str(getattr(s, "smtp_user", "") or "")
    code = str(getattr(s, "smtp_auth_code", "") or "")
    to = str(getattr(s, "mail_to", "") or "")
    if not (user.strip() and code.strip() and to.strip()):
        return "未配置 SMTP，请检查发件账号、授权码和收件人"
    for name, value in (("ECHO_SMTP_USER", user), ("ECHO_SMTP_AUTH_CODE", code), ("ECHO_MAIL_TO", to)):
        if not value.isascii():
            return f"{name} 含非 ASCII 字符"
        if not value.isprintable():
            return f"{name} 含非法控制字符"
    if not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+", to):
        return "ECHO_MAIL_TO 不是合法邮箱"
    return ""


@dataclass(frozen=True)
class MailResult:
    status: str
    reason: str

    def note(self, label: str) -> str:
        if self.status == "accepted":
            return ""
        return f"{label}邮件未确认：{self.reason}" if self.status == "unknown" else f"{label}邮件未发送：{self.reason}"


def _deliver(subject: str, html: str, settings: Any) -> MailResult:
    problem = mail_config_problem(settings)
    if problem:
        return MailResult("skipped", problem)
    phase = "构造邮件"
    result = None
    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = subject if subject.isascii() else Header(subject, "utf-8").encode()
        msg["From"] = settings.smtp_user
        msg["To"] = settings.mail_to
        msg.attach(MIMEText(html, "html", "utf-8"))
        body = msg.as_bytes()
        phase = "SMTP 连接"
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=30) as server:
            phase = "SMTP 认证"
            server.login(settings.smtp_user, settings.smtp_auth_code)
            phase = "SMTP 提交"
            refused = server.sendmail(settings.smtp_user, [settings.mail_to], body)
            if isinstance(refused, dict):
                result = (MailResult("failed", "SMTP 拒收") if refused
                          else MailResult("accepted", "SMTP 已接受，投递未确认"))
    except Exception as exc:
        if result is not None:  # QUIT 失败不改变 DATA 已取得的回执。
            return result
        if phase != "SMTP 提交":
            return MailResult("failed", f"{phase}失败")
        if isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError)):
            return MailResult("failed", "SMTP 明确拒收")
        return MailResult("unknown", "SMTP 提交中断，请核对服务端记录，勿重复发送")
    return result or MailResult("unknown", "未取得 SMTP 回执，请核对")


def _send(subject: str, html: str, settings: Any = None) -> bool:
    result = _deliver(subject, html, settings or get_settings())
    if result.status != "accepted":
        log.warning("邮件未确认：%s", result.reason)
    return result.status == "accepted"


def daily_mail(db: Session, run_date: str, kind: str, send: Callable[[], MailResult],
               *, batch: str = "", verify: Callable[[Session], bool] | None = None) -> MailResult:
    """先持久认领，再发信。仅明确失败或配置跳过允许下一轮重试。"""
    key = f"daily_mail:{run_date}:{kind}"
    flag = f"daily_best_pushed:{run_date}"

    def record(session: Session, result: MailResult, *, claim: bool = False) -> MailResult:
        if session.get_bind().dialect.name == "sqlite":
            # SQLite 忽略 FOR UPDATE。必须先获得写事务，再读回执和稿件。
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        if claim and not batch:
            session.execute(insert(Kv).values(key=key, value='{"state":"new","history":[]}')
                            .on_conflict_do_nothing())
        row = session.query(Kv).filter_by(key=key).with_for_update().populate_existing().one()
        ledger = json.loads(row.value)
        state = ledger["state"]
        if batch != ledger.get("batch", ""):
            return MailResult("unknown", "邮件批次不一致，请核对原批回执")
        if claim and state == "new" and kind == "best" and session.get(Kv, flag) is not None:
            state = ledger["state"] = "unknown"
        if claim and state not in ("new", "failed", "skipped"):
            result = MailResult("skipped", "本日该类邮件已获 SMTP 接受" if state == "accepted"
                                else "此前发送中或结果待核对，已阻止重发")
        elif claim and ((batch and verify is None) or (verify and not verify(session))):
            # 保留先前的真实回执。没有提交 sending，也不会进入 SMTP。
            return MailResult("skipped", "原批次稿件变更或不可用，已停止补发，请核对")
        else:
            ledger["state"] = result.status
        ledger["history"].append({"time": now().isoformat(), "status": result.status, "reason": result.reason})
        row.value = json.dumps(ledger, ensure_ascii=False)
        if kind == "best" and result.status == "accepted":
            session.execute(insert(Kv).values(key=flag, value="1").on_conflict_do_nothing())
        session.commit()
        if claim and result.status == "skipped":
            # 历史记本次跳过，调用方按实际状态决定是否还可重试。
            return MailResult("accepted" if state == "accepted" else "unknown", result.reason)
        return result

    try:
        with Session(db.get_bind()) as session:
            claim = record(session, MailResult("sending", "已认领，等待 SMTP 回执"), claim=True)
            if claim.status != "sending":
                return claim
            try:
                result = send()
            except Exception:
                result = MailResult("unknown", "发送过程异常，请核对服务端记录")
            return record(session, result)
    except Exception:
        log.error("晨报回执不可用（%s），暂停发送或重试", key)
        return MailResult("unknown", "回执不可用，请核对服务端记录")


def _daily_html(items: list[dict], settings: Any) -> str:
    public = [{**item, "cover_text": public_cover(item.get("cover_text"))} for item in items]
    return build_digest_html(public, settings.web_base_url)


def send_daily_digest(items: list[dict], run_date: str, settings: Any) -> MailResult:
    html = _daily_html(items, settings)
    return _deliver(f"【echo】今日选题与脚本（{run_date}）", html, settings)


def send_daily_best(item: dict, run_date: str, settings: Any = None) -> MailResult:
    settings = settings or get_settings()
    html = _daily_html([item], settings)
    subject = f"【echo】今日最佳（{run_date}）：{str(item.get('title', ''))[:30]}"
    return _deliver(subject, html, settings)


def send_daily_status(summary: str, run_date: str, settings: Any) -> MailResult:
    html = (
        "<html><body><h2>echo · 本次没有合格稿</h2>"
        f"<p>{summary}</p>"
        "<p>请在 ECHO「脚本工作台」打开当天草稿，核对原句和来源，补充真实材料后再复核。"
        "如未生成草稿或有技术异常，请先检查上游与模型运行记录再重跑。</p></body></html>"
    )
    return _deliver(f"【echo】晨间状态（{run_date}）", html, settings)


def send_alert(subject: str, detail: str, settings=None) -> bool:
    """通用失败告警（R-133）：定时任务/后台任务失败时用；未配置 SMTP 时返回 False。"""
    settings = settings or get_settings()
    html = build_failure_html(detail)
    return _send(f"【echo】{subject}", html, settings)
