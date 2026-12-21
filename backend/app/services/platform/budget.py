"""平台额度/预算助手（R-061-C 剩余）：自 platform_sync 拆出，行为不变。"""

from __future__ import annotations

import threading

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from ...config import get_settings
from ...core.pipeline import today_key
from ...models.kv import Kv

BUDGET_KEY = "tikhub_budget_limit"

# R-163：并行消费者会并发读改写同一 Kv 计数，进程内加锁串行化，避免「读旧值→写旧值+1」导致超发。
# R-241：计数改为单条原子 SQL（INSERT ... ON CONFLICT DO UPDATE）后，锁仍保留用于「预检 + 计费」的
# 组合原子性（同一进程内不会出现两个线程都通过预检再各加一次的情况），事务数从 3~4 降到 1。
# R-271：`_charge`/`ensure_budget` 不再使用该锁（计费改为独立短事务，SQL 条件更新已保证不超发）；
# 只保留给 `set_budget` 人工改上限，避免与并发计费读改写交错。
_BUDGET_LOCK = threading.RLock()

# R-271：计费 SQL 抽成常量，由独立短事务执行（不再进调用方事务）。
_CHARGE_SQL = text(
    "INSERT INTO app_kv (key, value) VALUES (:k, CAST(:n AS TEXT)) "
    "ON CONFLICT (key) DO UPDATE "
    "SET value = CAST(CAST(app_kv.value AS BIGINT) + :n AS TEXT) "
    "WHERE CAST(app_kv.value AS BIGINT) + :n <= :limit "
    "RETURNING value"
)


class BudgetExceeded(RuntimeError):
    pass


def get_budget(db: Session) -> dict:
    """读取当日预算（R-271：用标量查询绕开会话身份映射，避免读到计费前的旧值）。"""
    limit = get_settings().tikhub_daily_budget
    limit_value = db.execute(select(Kv.value).where(Kv.key == BUDGET_KEY)).scalar()
    if limit_value and str(limit_value).isdigit():
        limit = int(limit_value)
    key = today_key()
    used_value = db.execute(select(Kv.value).where(Kv.key == f"tikhub_budget_used:{key}")).scalar()
    used = int(used_value) if used_value and str(used_value).isdigit() else 0
    return {"limit": limit, "used": used, "remaining": max(0, limit - used), "date": key}


def set_budget(db: Session, limit: int) -> dict:
    limit = max(1, min(limit, 10_000_000))
    with _BUDGET_LOCK:  # R-271：仅人工改上限时串行化，计费不再抢这把锁
        row = db.get(Kv, BUDGET_KEY)
        if row is None:
            row = Kv(key=BUDGET_KEY, value=str(limit))
            db.add(row)
        else:
            row.value = str(limit)
        db.commit()
    return get_budget(db)


def _charge(db: Session | None, count: int = 1, *, commit: bool = True) -> str:
    """计 count 次请求；超预算抛 BudgetExceeded（文案/语义与 R-163 一致）。

    R-241：由「多次 SELECT + ORM UPDATE + commit」改为**单条原子 SQL**：
        INSERT INTO app_kv(key, value) VALUES (:k, CAST(:n AS TEXT))
        ON CONFLICT (key) DO UPDATE
        SET value = CAST(CAST(app_kv.value AS BIGINT) + :n AS TEXT)
        RETURNING value
    行不存在时直接写入 n（等价 0+n），行存在时在数据库内完成加法 → 并发不丢计数；
    `RETURNING` 拿回加后值做**超卖兜底**（预检可能读到同 Session 旧值），超过上限则抛
    BudgetExceeded → 硬保证「预算不超发」。

    R-271：计费改为**独立短事务**——不加入调用方事务、不抢进程级锁。
    旧实现用 `commit=False` 把计数 INSERT 挂在批量同步的大事务里，行锁要等循环结束才释放，
    同时另一线程持 `_BUDGET_LOCK` 等这行 → Python 锁与行锁交叉等待，整个同步队列卡死
    （11-30 现场：一个 idle-in-transaction 连接占锁 3 小时 44 分）。
    现在计数立即提交、立即释放行锁；SQL 的条件更新本身已保证不超发，无需再加锁。
    `commit` 参数保留只为兼容调用方签名，不再决定是否提交。
    """
    count = max(1, int(count))
    from ...db import SessionLocal

    own = SessionLocal()
    try:
        limit = max(0, int(get_budget(own)["limit"]))
        key = f"tikhub_budget_used:{today_key()}"
        row = own.execute(_CHARGE_SQL, {"k": key, "n": count, "limit": limit}).first()
        if row is None or int(row[0]) > limit:  # 条件未命中（并发把额度用满）
            own.rollback()
            raise BudgetExceeded(
                f"今日 TikHub 请求预算已用完（{max(0, limit - count)}/{limit}），未发起新请求"
            )
        own.commit()
        return key
    except BudgetExceeded:
        raise
    except Exception:
        own.rollback()
        raise
    finally:
        own.close()


def ensure_budget(db: Session, count: int = 1) -> None:
    """预算预检（R-135）：不足直接抛，避免"先发请求、后计费"让超预算那次请求已经花出去。

    R-271：只读检查，不再抢 `_BUDGET_LOCK`（计费已改为独立事务 + SQL 条件更新兜底）。
    """
    budget = get_budget(db)
    if budget["remaining"] < count:
        raise BudgetExceeded(
            f"今日 TikHub 请求预算已用完（{budget['used']}/{budget['limit']}），未发起新请求"
        )


def charge_legacy(db: Session, client: object) -> None:
    """保留 mock 与自定义数据源原有口径，真实 TikHub 已在发送前扣除。"""
    if not getattr(client, "reserves_budget", False):
        _charge(db)


def release_unsent(key: str) -> None:
    """仅本次确定未发送时返还原日期的一次额度，跨午夜仍按原日期结算。"""
    from ...db import SessionLocal

    with SessionLocal.begin() as db:
        db.execute(text(
            "UPDATE app_kv SET value = CAST(CAST(value AS BIGINT) - 1 AS TEXT) "
            "WHERE key = :key AND CAST(value AS BIGINT) > 0"
        ), {"key": key})
