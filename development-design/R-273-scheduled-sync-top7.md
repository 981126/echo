# R-273 开发设计：定时同步收敛到前 7 条

- **对应需求**：`requirements/R-273-scheduled-sync-top7.md`
- **日期**：2026-11-30
- **状态**：已完成（2026-11-30，verify 全绿）
- **排期**：M274
- **范围**：`SYNC_TOP_N=7` 统一常量、`run_daily_sync_all` 显式传 7、`run_sync` daily 兜底 15→7；不改表/接口/前端

## 1. 开发背景

R-272 之后手动入口都带 `top_n=7`，但 `run_daily_sync_all` 的 `_sync_one` 调 `run_sync(scope=daily, with_media=True)` 没有传 `top_n`，于是落到 `per_owner` 的兜底 15。同时 `POST /api/platform/sync` 不带 `top_n` 也是 15。

需要把 daily 的默认口径整体改为 7，避免三处（手动、定时、API 兜底）不一致。

## 2. 涉及的技术

| 技术 | 用途 | 理由 |
|---|---|---|
| 模块常量 `SYNC_TOP_N` | 手动/定时统一口径 | 单一来源，避免再出现 15 |
| 现有 `run_sync(top_n=…)` | 传参控制条数 | 已支持 |
| pytest + monkeypatch | 捕获调用参数 | 现有测试设施 |

## 3. 开发流程图

```mermaid
flowchart TD
    A[06:00/17:00 调度] --> B[run_daily_sync_all]
    B --> C[run_sync top_n=SYNC_TOP_N]
    C --> D[per_owner=7]
    D --> E[sync_account 取最新 7 条并截断]
    F[手动按钮 top_n=7] --> C2[run_sync top_n=7]
    C2 --> D
    G[API 不带 top_n] --> C3[run_sync daily 兜底 7]
    C3 --> D
```

## 4. 数据流转图

```mermaid
flowchart LR
    S[调度器] -->|top_n=7| R[run_sync]
    U[手动按钮] -->|top_n=7| R
    R --> L[TikHub 列表 7 条]
    L --> P[(platform_posts / stats)]
    P --> UI[博主管理/素材库/看板]
```

## 5. 实现细节

### 5.1 常量

```python
SYNC_TOP_N = 7  # R-272/R-273：手动与定时 daily 同步统一只取最新 7 条（weekly 仍 3、initial 仍全量）
```

- 原 `MANUAL_SYNC_TOP_N` 重命名并更新两处引用（`enqueue_all_top15_sync` 默认值、`run_all_top15_sync` 兜底）。

### 5.2 定时同步

```python
return run_sync(
    s,
    scope="daily",
    creator_id=(None if creator_id is None else int(creator_id)),
    with_media=True,
    top_n=SYNC_TOP_N,
)
```

- 主博主与全部对标博主同规格；
- 完成后仍自动「重新对标」（refetch=False）与播放量回补，行为不变。

### 5.3 daily 兜底

```python
per_owner = int(
    top_n if top_n is not None else (0 if scope == "initial" else (3 if scope == "weekly" else SYNC_TOP_N))
)
```

- `scope=weekly` 仍 3；`initial` 仍 0（全量）；
- 旧队列任务 payload 无 `top_n` 时，worker 兜底也是 `SYNC_TOP_N`。

### 5.4 文案与注释

- `scheduler.py::_platform_sync_job` docstring「最新 15 条」→「最新 7 条（R-273）」；
- `run_daily_sync_all` / `run_sync` / `trigger_sync` docstring 同步；
- 前端无改动（按钮已是 7 条）。

### 5.5 边界与降级

| 情况 | 行为 |
|---|---|
| 账号作品不足 7 条 | 有多少拉多少 |
| 旧队列任务无 `top_n` | 按 7 |
| `top_n` 显式传入 | 以传入值为准（保留可配置能力） |
| 全量同步 | `scope=initial` 不截断 |

## 6. 表结构

**无新增表、无新增列、无 Alembic revision。**

## 7. 接口

**无新增/修改路由、无协议变更。** 仅 `run_sync` 内部默认值与 docstring 变化；`POST /api/platform/sync` 不带 `top_n` 时行为由 15 变 7。

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时机 | 空值处理 |
|---|---|---|---|---|---|---|
| 同步条数 | 常量 / 调用方 | `SYNC_TOP_N` / `top_n` | `sync_jobs.progress_total` | 控制范围 | 每次同步 | 兜底 7 |
| 作品列表 | TikHub 列表接口 | 最新 N 条 | `platform_posts` | 同步范围 | 同步时 | 不足按实际 |
| 每日轮次 | 配置 `ECHO_PLATFORM_SYNC_TIMES` | `06:00,17:00` | `background_tasks`/`sync_jobs` | 定时触发 | 每日 | 默认两轮 |

## 9. 迁移与兼容

1. 无需数据迁移；重启后下一次定时（或手动）生效。
2. 与 R-272 兼容：手动仍 7；只是定时与 API 兜底从 15 改为 7。
3. 回滚：把常量与兜底改回 15 即可。

## 10. 测试计划

新增 `backend/tests/test_r273_scheduled_top7.py`：

| 用例 | 断言 |
|---|---|
| `test_constant_is_seven` | `SYNC_TOP_N == 7` |
| `test_daily_sync_all_uses_top7` | 主博主 + 对标两次 `run_sync` 都带 `top_n=7`、`with_media=True` |
| `test_run_sync_default_daily_top_n_is_7` | 不传 `top_n` 时 `sync_account` 收到的 `top_n=7` |

回归：`test_r109_daily_sync.py`、`test_r272_manual_top7.py`。

## 11. 风险

- 定时同步覆盖的作品从 15 降到 7：老作品不在每日更新范围内，但 R-269 的增量逻辑本就只更新新帖/48h 内作品，影响有限；需要历史时用「全量同步」。
- 与 R-085/R-086 的历史口径不同：文档注明已被 R-272/R-273 收敛。
- 回滚简单，无数据副作用。

## 12. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | 常量重命名 + `run_sync` 兜底 7 + 定时传参 | 3 条单测 |
| B | 回归（R-109/R-272/R-109 scheduler） | pytest 相关文件 |
| C | 全量 verify + 重启后端 | 17:00/手动同步进度 ≤7 |
