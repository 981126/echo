"""APScheduler 定时任务：每日流水线 / 每日指标与留存。"""

from __future__ import annotations

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from sqlalchemy import text

from .config import get_settings
from .core.log import get_logger, setup_logging
from .db import SessionLocal
from .services.metrics import apply_retention
from .services.pipeline import PipelineError, run_daily_pipeline

_scheduler: BackgroundScheduler | None = None
log = get_logger("scheduler")


def _alert(kind: str, title: str, detail: str) -> None:
    """定时任务失败统一处理（R-133）：日志 + 站内通知 + 邮件告警（邮件未配置时自动跳过）。"""
    log.error("%s：%s", title, detail)
    db = SessionLocal()
    try:
        from .tasks import push_notification

        push_notification(db, kind=kind, status="failed", title=title, message=detail[:200], target="/topics")
    except Exception:  # noqa: BLE001 通知失败不能影响主流程
        db.rollback()
        if kind == "daily_pipeline":
            log.error("每日流水线失败通知写入失败")
        else:
            log.exception("定时任务失败通知写入失败")
    finally:
        db.close()
    if kind == "daily_pipeline":  # R-293：晨间状态由流水线按日认领，调度层只保留站内失败通知。
        return
    try:
        from .services.notify import send_alert

        send_alert(title, detail)
    except Exception:  # noqa: BLE001
        log.exception("定时任务失败邮件告警发送失败")


def _daily_pipeline_job() -> None:
    db = SessionLocal()
    try:
        run_daily_pipeline(db, scheduled=True)
    except PipelineError as exc:
        _alert("daily_pipeline", "每日流水线失败", str(exc))
    except Exception:
        db.rollback()
        _alert("daily_pipeline", "每日流水线失败", "流水线运行状态异常，请核对本次执行记录")
    finally:
        db.close()


def _daily_metrics_job() -> None:
    db = SessionLocal()
    try:
        # cookie 指标抓取为占位通道（需 NAS 联调），未启用前不执行，避免误导；只做留存清理
        apply_retention(db, hot_days=30)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        _alert("daily_metrics", "每日留存清理失败", str(exc))
    finally:
        db.close()


def _platform_sync_job(slot: str = "") -> None:
    """每日两轮平台数据同步（06:00/17:00，配置 ECHO_PLATFORM_SYNC_TIMES；R-109）。

    主博主 + 全部对标博主统一同步（每账号最新 7 条 + 下载视频 + 自动转写，R-273），
    同步完成后自动触发一次「重新对标」（refetch=False，不重复拉取 TikHub）。
    R-268：入队前用 `app_kv` 唯一键抢占「当天 + 时段」，多实例同时触发也只跑一次。
    """
    from .core.timeutil import now as _now
    from .services.platform_sync import claim_daily_sync_slot, release_daily_sync_slot, run_daily_sync_all
    from .tasks import start_task

    slot = slot or _now().strftime("%H:%M")

    def fn(db, payload):
        return run_daily_sync_all(db)

    db = SessionLocal()
    try:
        claimed = claim_daily_sync_slot(db, slot)
    except Exception as exc:  # noqa: BLE001 抢不到执行权不执行，避免与其它实例撞车
        _alert("platform_sync", "定时平台同步抢占失败", str(exc))
        return
    finally:
        db.close()
    if not claimed:
        log.info("本时段定时同步已执行过，跳过（slot=%s）", slot)
        return
    try:
        start_task("platform_sync", {"scope": "daily", "source": "scheduler", "slot": slot}, fn)
    except Exception as exc:  # noqa: BLE001 入队失败要告警（R-133）
        db = SessionLocal()
        try:
            release_daily_sync_slot(db, slot)
        except Exception:  # noqa: BLE001 释放失败只记日志，占位留到明天自然失效
            db.rollback()
            log.exception("释放定时同步占位失败（slot=%s）", slot)
        finally:
            db.close()
        _alert("platform_sync", "定时平台同步入队失败", str(exc))


def _housekeep_job() -> None:
    """每日清理（R-061）：通知/任务/同步记录/平台统计按保留期删除，防库无限膨胀。

    R-235：截止时间在 Python 侧算好（naive 北京时间，与库内时间语义一致），再参数化传入。
    """
    from datetime import timedelta

    from .core.timeutil import now

    db = SessionLocal()
    try:
        rules = [
            ("DELETE FROM notifications WHERE created_at < :cutoff", now() - timedelta(days=90)),
            ("DELETE FROM background_tasks WHERE created_at < :cutoff", now() - timedelta(days=30)),
            ("DELETE FROM sync_jobs WHERE started_at IS NOT NULL AND started_at < :cutoff", now() - timedelta(days=60)),
            ("DELETE FROM platform_post_stats WHERE stat_date < :cutoff", (now() - timedelta(days=400)).date().isoformat()),
        ]
        for sql, cutoff in rules:
            db.execute(text(sql), {"cutoff": cutoff})
        db.commit()
    except Exception as exc:  # noqa: BLE001 清理失败要留痕（R-133）
        db.rollback()
        _alert("daily_housekeep", "每日清理失败", str(exc))
    finally:
        db.close()


def _publish_backfill_job() -> None:
    """每日 05:00：刷新已发布草稿的表现回填（R-189）与绑定作品的效果（R-267）。"""
    db = SessionLocal()
    try:
        from .services.draft_performance import refresh_published_performance

        n = refresh_published_performance(db)
        if n:
            log.info("发布表现回填：更新 %d 篇", n)
        from .services.draft_publish import refresh_all

        bound = refresh_all(db)
        if bound:
            log.info("绑定作品效果回填：更新 %d 篇", bound)
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        _alert("publish_backfill", "发布表现回填失败", str(exc))
    finally:
        db.close()


def _retention_backfill_job() -> None:
    """R-265 每日 09:10：补发布 7 天内且缺留存曲线的作品（无主博主/无账号时静默跳过）。"""
    from .tasks import start_task
    from .services.douyin_dashboard import prepare_retention_backfill
    from .services.retention_backfill import run_backfill

    db = SessionLocal()
    try:
        plan = prepare_retention_backfill(db, scope="recent", limit=100)
        if not plan["post_ids"]:
            return
        start_task("retention_backfill", plan, run_backfill)
    except Exception as exc:  # noqa: BLE001 定时触发没有 BackgroundTask，必须自己告警
        db.rollback()
        log.info("留存曲线增量补齐跳过：%s", str(exc)[:200])
    finally:
        db.close()


def _opening_samples_job() -> None:
    """R-266 每日 09:20：重建开头样本（纯 DB + 文本计算，不调 LLM）。"""
    from .tasks import start_task
    from .services.creator_service import get_current_creator
    from .services.opening_sample import opening_samples_task

    db = SessionLocal()
    try:
        owner = get_current_creator(db)
        if owner is None:
            return
        start_task("opening_samples", {"owner_id": owner.id}, opening_samples_task)
    except Exception as exc:  # noqa: BLE001 定时触发没有 BackgroundTask，必须自己告警
        db.rollback()
        log.info("开头样本重建跳过：%s", str(exc)[:200])
    finally:
        db.close()


def _weekly_ideas_job() -> None:
    """每周一 08:30：生成「本周灵感补给」并推送（R-188）。

    缺口选题（AI，失败降级）+ 每周灵感包（本地统计）→ 站内通知（深链主页）+ best-effort 邮件。
    """
    db = SessionLocal()
    try:
        from .services import opportunity

        # R-192：预热「模型1 语义聚类」缓存（每周一次，之后界面点开即得，不必现场等）
        try:
            opportunity.comment_clusters(db, limit=15, use_llm=True)
        except Exception:  # noqa: BLE001 预热失败不影响推送
            pass
        pack = opportunity.weekly_pack(db, limit=8)
        gap = opportunity.gap_suggestions(db, limit=5)
        message, total = opportunity.digest_message(pack.get("items") or [], gap.get("items") or [])
        if total == 0:
            return
        from .tasks import push_notification

        push_notification(
            db,
            kind="weekly_ideas",
            status="done",
            title=f"本周灵感补给：{total} 个选题",
            message=message,
            target="/topics",
        )
        try:
            from .services import notify

            notify.send_alert("echo 本周灵感补给", message + "\n\n去「主页 → 内容机会」一键生成。")
        except Exception:  # noqa: BLE001 邮件是次要通道
            pass
    except Exception as exc:  # noqa: BLE001 周任务失败留痕（R-133）
        db.rollback()
        _alert("weekly_ideas", "每周灵感补给失败", str(exc))
    finally:
        db.close()


def _warm_opportunity_caches() -> None:
    """R-240 M4：低频预热首页机会缓存（ledger TTL 120s / attribution TTL 300s）。

    过期前重算好，避免 TTL 过期后的首个请求同步等全量重算（冷启动实测 593/225ms）。
    best-effort：失败只记日志，不写站内通知/邮件告警（请求路径仍可现算）。
    """
    db = SessionLocal()
    try:
        from .services import opportunity

        opportunity.prewarm(db)
    except Exception:  # noqa: BLE001 预热失败不影响请求
        db.rollback()
        log.warning("机会缓存预热失败（best-effort，忽略）", exc_info=True)
    finally:
        db.close()


def setup_scheduler() -> None:
    setup_logging()
    global _scheduler
    if _scheduler is not None:
        return
    settings = get_settings()
    hour, minute = (int(x) for x in settings.daily_push_time.split(":"))
    _scheduler = BackgroundScheduler(timezone=settings.tz)
    # M13（R-027）/R-109：每日平台数据同步两轮（默认 06:00/17:00，含对标）
    for time_str in (settings.platform_sync_times or "06:00,17:00").split(","):
        time_str = time_str.strip()
        if ":" not in time_str:
            continue
        try:
            sh, sm = (int(x) for x in time_str.split(":"))
        except ValueError:
            continue
        _scheduler.add_job(
            _platform_sync_job,
            CronTrigger(hour=sh, minute=sm, timezone=settings.tz),
            args=[time_str],
            id=f"platform_sync_{time_str}",
            misfire_grace_time=3600,
            coalesce=True,
        )
    _scheduler.add_job(
        _daily_pipeline_job,
        CronTrigger(hour=hour, minute=minute, timezone=settings.tz),
        id="daily_pipeline",
        misfire_grace_time=3600,
        coalesce=True,
    )
    _scheduler.add_job(
        _daily_metrics_job,
        CronTrigger(hour=hour + 1, minute=0, timezone=settings.tz),
        id="daily_metrics",
        misfire_grace_time=3600,
        coalesce=True,
    )
    # R-061：每日清理 04:00
    _scheduler.add_job(
        _housekeep_job,
        CronTrigger(hour=4, minute=0, timezone=settings.tz),
        id="daily_housekeep",
        misfire_grace_time=3600,
        coalesce=True,
    )
    # R-057/R-131/R-208：原「每周提示重跑提示词候选」定时任务已删除——
    # 提示词优化改为素材到量自动触发（prompt_service.maybe_auto_optimize_prompt）。
    # R-188：每周一 08:30 主动推送本周灵感补给（缺口 + 热/评论）
    _scheduler.add_job(
        _weekly_ideas_job,
        CronTrigger(day_of_week="mon", hour=8, minute=30, timezone=settings.tz),
        id="weekly_ideas",
        misfire_grace_time=3600,
        coalesce=True,
    )
    # R-266：每日 09:20 重建开头样本（在曲线补齐之后）
    _scheduler.add_job(
        _opening_samples_job,
        CronTrigger(hour=9, minute=20, timezone=settings.tz),
        id="opening_samples",
        misfire_grace_time=3600,
        coalesce=True,
    )
    # R-265：每日 09:10 补发布 7 天内的留存曲线
    _scheduler.add_job(
        _retention_backfill_job,
        CronTrigger(hour=9, minute=10, timezone=settings.tz),
        id="retention_backfill",
        misfire_grace_time=3600,
        coalesce=True,
    )
    # R-189：每日 05:00 回填已发布稿件的表现
    _scheduler.add_job(
        _publish_backfill_job,
        CronTrigger(hour=5, minute=0, timezone=settings.tz),
        id="publish_backfill",
        misfire_grace_time=3600,
        coalesce=True,
    )
    # R-240 M4：按 TTL/2（60s）预热首页机会缓存（ledger 120s / attribution 300s，未过期时命中即返回）；
    # best-effort，失败只记日志，避免过期后首个请求同步重算。
    _scheduler.add_job(
        _warm_opportunity_caches,
        IntervalTrigger(seconds=60),
        id="warm_opportunity_caches",
        misfire_grace_time=30,
        coalesce=True,
        max_instances=1,
    )
    _scheduler.start()
