# R-272 开发设计：手动同步收敛到前 7 条

- **对应需求**：`requirements/R-272-manual-sync-top7.md`
- **日期**：2026-11-30
- **状态**：已完成（2026-11-30，verify 全绿）
- **排期**：M273
- **范围**：三个手动入口（账号行/博主卡/同步所有博主）传 `top_n=7` + 文案更新；定时同步与全量同步不动；无表结构变更

## 1. 开发背景

`run_sync` 的每日口径写死 15（`per_owner = top_n if top_n is not None else (… 15)`），手动入口没有传 `top_n`，所以三个按钮都按 15 条跑。`enqueue_all_top15_sync` 给每个博主的 payload 也不带条数，worker 调 `run_sync` 时同样落到 15。

## 2. 涉及的技术

| 技术 | 用途 | 理由 |
|---|---|---|
| 现有 `top_n` 参数（`run_sync` / `SyncRequest`） | 控制同步条数 | 已支持，只需传值 |
| `background_tasks.payload`（JSON） | 把 7 传给队列 worker | 不新增字段/表 |
| React（creators 页面） | 按钮文案与请求体 | 纯前端改文本 + payload |

## 3. 开发流程图

```mermaid
flowchart TD
    A[账号行/博主卡 同步] --> B[POST /api/platform/sync top_n=7]
    C[同步所有博主前7条] --> D[POST /api/platform/sync-all]
    D --> E[enqueue_all_top15_sync top_n=7]
    E --> F[每个博主任务 payload 带 top_n=7]
    F --> G[all_top15_worker → run_all_top15_sync]
    B --> H[run_sync top_n=7]
    G --> H
    H --> I[sync_account 只取最新 7 条]
    J[定时 06:00/17:00] --> K[run_daily_sync_all → run_sync 默认 15]
```

## 4. 数据流转图

```mermaid
flowchart LR
    UI[博主管理按钮] -->|top_n=7| API[platform API]
    API --> Q[(background_tasks.payload top_n)]
    Q --> W[all_top15_worker]
    W --> R[run_sync top_n=7]
    R --> P[(platform_posts 最新 7 条)]
    P --> S[(platform_post_stats / comments)]
    S --> UI
```

## 5. 实现细节

### 5.1 常量

`services/platform_sync.py` 新增：

```python
MANUAL_SYNC_TOP_N = 7  # R-272：手动同步（账号/博主/全部博主）只取最新 7 条
```

定时路径不引用该常量，继续用 `run_sync` 的默认 15。

### 5.2 同步所有博主队列

`enqueue_all_top15_sync(db, owner, *, top_n: int = MANUAL_SYNC_TOP_N)`：

- `BackgroundTask.payload` 增加 `"top_n": top_n`；
- `entries` 元素增加 `"top_n": top_n`；
- 函数名保留（历史命名），docstring 注明「手动入口按 7 条，定时另走 run_daily_sync_all」。

`sync_account`：列表接口可能无视 `count` 返回更多（抖音实测请求 7 条返回 10 条），因此在拉取后按 `top_n` **严格截断**（`top_n <= 0` 表示全量，不截断）。

`run_all_top15_sync._one`：

```python
top_n = int(entry.get("top_n") or MANUAL_SYNC_TOP_N)
sync_res = run_sync(s, scope="daily", creator_id=creator_id, with_media=True, job=job, top_n=top_n)
```

- 旧任务（payload 无 top_n）→ 用默认 7，符合新口径；
- 单博主失败不阻断其余（不变）。

### 5.3 API

`POST /api/platform/sync-all` 不接收参数，内部用默认 7；响应结构不变。
`POST /api/platform/sync` 已支持 `top_n`，前端传 7 即可（`_start_sync` 已透传）。

### 5.4 前端

`pages/creators/index.tsx`：

| 位置 | 改动 |
|---|---|
| 顶部按钮 | 文案 `同步所有博主前15条` → `同步所有博主前7条` |
| 博主卡「同步」 | `h.onSync({ scope: 'daily', creator_id: c.id, top_n: 7 })` |
| 账号行「同步」 | `h.onSync({ scope: 'daily', account_id: acc.id, creator_id: c.id, top_n: 7 })` |

`pages/creators/account-row.tsx`：Tooltip 文案 → `同步前7条（含评论/下载/转写）`。

### 5.5 边界与降级

| 情况 | 行为 |
|---|---|
| 账号作品不足 7 条 | 有多少拉多少 |
| 旧队列任务（payload 无 top_n） | 按 7 执行 |
| `top_n` 传 0/负数 | `run_sync` 现有 `max(1, …)` / `per_owner` 逻辑兜底为至少 1 |
| 定时同步 | 完全不经过本轮改动，仍 15 |

## 6. 表结构

**无新增表、无新增列、无 Alembic revision。** 仅复用 `background_tasks.payload` 的 JSON 字段。

## 7. 接口

**无新增/修改路由。** 请求体变化：

| 接口 | 变化 |
|---|---|
| `POST /api/platform/sync` | 请求体可选 `top_n=7`（字段本就存在，前端开始传值） |
| `POST /api/platform/sync-all` | 无变化（内部固定 7） |

`GET /api/platform/jobs`、任务响应结构不变。

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时机 | 空值处理 |
|---|---|---|---|---|---|---|
| 同步条数 | 前端/常量 | `top_n` | `background_tasks.payload.top_n` | 控制拉取量 | 点击时 | 缺失 → 7 |
| 作品列表 | TikHub 列表接口 | 前 N 条 | `platform_posts` | 同步范围 | 同步时 | 不足 N 条按实际 |
| 进度总数 | 程序计算 | 作品数 | `sync_jobs.progress_total` | 进度条 | 同步时 | 0 → 空态 |

## 9. 迁移与兼容

1. 无数据迁移；已排队的旧任务按 7 执行。
2. 定时同步不受影响，无需 config。
3. 前端文案改动即时生效（vite HMR），后端需重启加载 `MANUAL_SYNC_TOP_N` 与 payload 变化。

## 10. 测试计划

新增 `backend/tests/test_r272_manual_top7.py`：

| 用例 | 断言 |
|---|---|
| `test_enqueue_payload_has_top7` | 每个任务 payload 与 entries 均含 `top_n=7` |
| `test_worker_passes_top_n` | monkeypatch `run_sync` 捕获参数 → `top_n=7` |
| `test_old_payload_defaults_to_7` | 手工构造无 `top_n` 的 entry → 仍按 7 |
| `test_custom_top_n` | 显式传 `top_n=3` → 3（保留可配置能力） |

前端：`npm run lint` + `npm run build`（verify 覆盖）。

## 11. 风险

- 作者如果依赖手动同步拉 15 条历史，本期会变成 7 条；需要历史时用「全量同步」。
- 与定时 15 条口径不一致：已在需求与文案中说明（手动轻量、定时完整）。
- 回滚：删掉 `top_n` 传参与常量即可回到 15。

## 12. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | 后端常量 + enqueue/worker 透传 | 4 条单测 |
| B | 前端文案 + payload | lint/build |
| C | 真实点一次「同步所有博主前7条」 | 进度总数 ≤7、任务 payload 正确 |
