# R-271 开发设计：预算计费死锁修复

- **对应需求**：`requirements/R-271-budget-charge-deadlock.md`
- **日期**：2026-11-30
- **状态**：已完成（2026-11-30，verify 全绿）
- **排期**：M272
- **范围**：只改 `services/platform/budget.py` 的计费事务与加锁方式 + 新增回归测试；不改表、不改接口、不改前端

## 1. 开发背景

11-30 06:17 起每日同步卡死 3 小时 44 分，数据库现场：

```
76538 active             INSERT INTO app_kv …   ← 等行锁
76589 active             INSERT INTO app_kv …   ← 等行锁
76550 idle in transaction (13,398s)             ← 持有 app_kv 行锁
echo-sync_0  rlock_acquire                      ← 等 _BUDGET_LOCK
echo-sync_1  psycopg poll                       ← 等数据库
echo-media_0..5                                  ← 空闲（队列没提交）
```

根因是 `_charge` 把「一次计费」写在调用方的大事务里（`commit=False`），同时又在进程级 `_BUDGET_LOCK` 内做数据库 I/O：

```mermaid
sequenceDiagram
    participant A as 线程A（批量同步事务）
    participant P as _BUDGET_LOCK
    participant B as 线程B（评论/指标计费）
    participant DB as app_kv 行
    A->>DB: INSERT 计费（未提交，持行锁）
    A->>P: 释放锁，继续同步
    B->>P: 获取锁
    B->>DB: INSERT 计费（等 A 的行锁）—— 持锁等待
    A->>P: 下一次计费要获取锁 —— 等 B
    Note over A,B: 交叉等待 → 死锁，同步线程全停
```

## 2. 涉及的技术

| 技术 | 用途 | 理由 |
|---|---|---|
| SQLAlchemy 独立 Session（`SessionLocal`） | 计费独立短事务 | 行锁在计费结束时立即释放，不进入调用方事务 |
| PostgreSQL `INSERT … ON CONFLICT DO UPDATE … WHERE 上限` | 原子计数 + 不超发 | 已是 R-241 实现，本次只换执行事务 |
| pytest 多线程 + `ThreadPoolExecutor` | 复现死锁/并发计数 | 现有测试设施 |

## 3. 开发流程图

```mermaid
flowchart TD
    A[调用方 _charge] --> B[读取当日上限 limit]
    B --> C[新开独立 Session]
    C --> D[INSERT app_kv 计数并 RETURNING]
    D --> E{value + n <= limit?}
    E -->|否| F[rollback 抛 BudgetExceeded]
    E -->|是| G[commit 并关闭 Session]
    G --> H[返回，调用方事务不受影响]
    F --> I[调用方按原有逻辑回滚业务写]
```

## 4. 数据流转图

```mermaid
flowchart LR
    R[TikHub 请求成功] --> C[_charge]
    C --> S[(独立短事务)]
    S --> K[(app_kv tikhub_budget_used:日期)]
    K --> U[GET /api/platform/budget]
    U --> UI[博主管理 预算弹层]
    C -.不影响.-> T[(调用方业务事务)]
```

## 5. 实现细节（`services/platform/budget.py`）

### 5.1 `_charge` 改造

```python
def _charge(db: Session, count: int = 1, *, commit: bool = True) -> None:
    """R-271：计费走独立短事务，绝不把 app_kv 行锁带进调用方长事务。

    - 不再使用 _BUDGET_LOCK（SQL 的条件更新已保证不超发，锁只会制造交叉等待）；
    - `commit` 参数保留只为兼容调用方签名，语义固定为「独立提交」。
    """
    count = max(1, int(count))
    from ...db import SessionLocal

    own = SessionLocal()
    try:
        limit = max(0, int(get_budget(own)["limit"]))
        key = f"tikhub_budget_used:{today_key()}"
        row = own.execute(_CHARGE_SQL, {"k": key, "n": count, "limit": limit}).first()
        if row is None or int(row[0]) > limit:
            own.rollback()
            raise BudgetExceeded(
                f"今日 TikHub 请求预算已用完（{max(0, limit - count)}/{limit}），未发起新请求"
            )
        own.commit()
    except BudgetExceeded:
        raise
    except Exception:
        own.rollback()
        raise
    finally:
        own.close()
```

**关键点**

| 点 | 规则 |
|---|---|
| 事务归属 | 计数永远在 `own` 会话提交，调用方 `db` 完全不参与 |
| 上限读取 | 用 `own` 读，避免污染调用方事务 |
| 超发兜底 | SQL 的 `WHERE value + n <= limit` + `RETURNING` 判空，语义与 R-241 一致 |
| 异常 | 任何非预算异常先 `rollback` 再抛出，绝不留未提交事务 |
| `commit` 参数 | 保留形参以兼容调用方，不再决定是否提交 |

### 5.2 `ensure_budget` 去掉进程锁

```python
def ensure_budget(db: Session, count: int = 1) -> None:
    budget = get_budget(db)
    if budget["remaining"] < count:
        raise BudgetExceeded(...)
```

只读预检，不需要锁；`set_budget` 仍保留 `_BUDGET_LOCK`（人工改上限，低频）。

### 5.3 调用方影响

| 调用点 | 现在的行为 | 修复后 |
|---|---|---|
| `_ensure_post`（`commit=False`） | 计数进调用方事务，行锁挂到循环结束 | 计数独立提交，调用方事务不碰 `app_kv` |
| `_fetch_post_stats_parallel` / `_collect_comments`（独立会话 `commit=True`） | 计费后提交 | 不变（多一层独立会话，行为等价） |
| `_charge_requests`（创作者同步 | 批量计费一次） | 不变 |
| 预算超限 | 抛 `BudgetExceeded` | 不变 |

### 5.4 降级与边界

| 情况 | 行为 |
|---|---|
| 数据库瞬断 | `_charge` 抛异常 → 调用方按原有逻辑处理（请求已成功，记账失败不阻塞业务） |
| 并发打满上限 | 部分线程拿到 `row=None` → 抛 `BudgetExceeded`，计数不超 |
| 调用方随后 rollback | 已计费次数保留（真实请求已发生） |
| 测试环境 | `SessionLocal` 指向 conftest 设置的 `echo_test`，与测试会话同库 |

## 6. 表结构

**无新增表、无新增列、无 Alembic revision。**

`app_kv` 仅继续使用键 `tikhub_budget_used:{YYYY-MM-DD}`（当天累计请求数）与 `tikhub_budget_limit`（上限）。

## 7. 接口

**无新增、无修改接口。** `GET /api/platform/budget`、`PUT /api/platform/budget` 行为与返回不变。

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时机 | 空值处理 |
|---|---|---|---|---|---|---|
| 当日已用 | 程序计算（每次 TikHub 请求成功） | 请求次数 | `app_kv.value`（键 `tikhub_budget_used:日期`） | 预算展示/拦截 | 每次请求后立即提交 | 无键 → 从 0 开始 |
| 每日上限 | 配置 `ECHO_TIKHUB_DAILY_BUDGET` + `app_kv.tikhub_budget_limit` | 整数 | 同左 | 拦截阈值 | 人工修改 | 缺省 2000 |
| 剩余 | 程序计算 | 上限 − 已用 | 不落库 | 页面展示 | 读取时 | ≥0 |

## 9. 迁移与兼容

1. 无需数据迁移；已存在的 `app_kv` 计数继续有效。
2. `commit` 形参保留，旧调用点无需改动。
3. 修复上线后需重启后端；重启会把当前挂起任务标记失败（R-133 既有行为）。
4. 若未来要加 `idle_in_transaction_session_timeout` 作为兜底，单独需求评估（本次不做）。

## 10. 测试计划

新增 `backend/tests/test_r271_budget_deadlock.py`：

| 用例 | 断言 |
|---|---|
| `test_charge_not_blocked_by_uncommitted_batch` | 会话 A `_charge(commit=False)` 不提交；另一线程 `_charge` 在 5s 内完成（修复前会超时） |
| `test_charge_survives_caller_rollback` | A 计费后 `rollback`，计数仍 +1 |
| `test_concurrent_charges_exact` | 20 线程各 +1 → 计数恰好 20 |
| `test_limit_exceeded` | 上限 3，计费 4 次：第 4 次抛 `BudgetExceeded`，计数停在 3 |
| `test_ensure_budget_remaining` | 剩余不足抛错，不改计数 |

回归：跑 `test_r241_sync_http.py`、`test_r222_sync_stats_shadow.py`、`test_platform.py` 等计费相关用例。

## 11. 风险

- **多一次事务**：每次请求多一个短事务（原先批量路径共用调用方事务）。真实量级是每账号每轮几十次请求，开销可接受；换来的是行锁立即释放。
- **计费不可回滚**：调用方业务失败不会再退次数。语义更正确（请求已经发出去），但与旧行为不同，需在 CHANGELOG 说明。
- **上限读取竞态**：上限人工修改的瞬间可能读到旧值，最多多跑/少跑几次，不影响安全边界（SQL 仍按旧上限拦截）。
- 回滚：恢复旧 `_charge` 即可；计数数据不受影响。

## 12. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | `_charge` 独立事务 + 去锁 + `ensure_budget` 去锁 | 新增 5 条单测 |
| B | 相关回归（计费/同步用例） | pytest 相关文件全绿 |
| C | 全量 `scripts/verify.sh` + 重启后端 | 队列正常、预算页面数值正确 |
