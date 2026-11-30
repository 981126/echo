# R-275 开发设计：作者改稿学习空跑不发通知

- **对应需求**：`requirements/R-275-feedback-notify-noise.md`
- **日期**：2026-11-30
- **状态**：已完成（2026-11-30，verify 全绿）
- **排期**：M276
- **范围**：`backend/app/tasks.py::_notify` 增加一条过滤规则 + 4 条单测；不改学习服务、不改表/接口/前端

## 1. 开发背景

`PATCH /api/drafts/{id}` 在 `status ∈ {done, archived, deleted}` 且非纯手写时会 `start_task("generation_feedback", {draft_id})`（R-230：删除算负反馈）。任务体 `learn_from_draft`：

- 删除/归档：先 `mark_assets_feedback(rejected)`；
- 没有作者评价且 `original_script == script`（作者没改过）→ 返回 `{"created":0,"rejected":0,"skipped":1}`，不调用 LLM。

任务跑完由 `_run_worker` 统一调 `_notify(status="done")` → 标题 `f"{KIND_LABELS[kind]}完成"` = **「作者改稿学习完成」**。于是「什么都没学」也发通知。

实测：今天 6 条 `generation_feedback` 任务结果全部 `skipped=1`；通知 `1627` 就是删除草稿 299 时产生的。

## 2. 涉及的技术

| 技术 | 用途 | 理由 |
|---|---|---|
| 现有 `_notify` 统一通知出口 | 在唯一出口处过滤 | 所有任务通知都走这里，改一处即可 |
| 任务 `result` dict（`created/rejected/skipped`） | 判断是否有产出 | `learn_from_draft` 已返回该结构 |
| pytest | 断言不发电/发电两种情况 | 现有测试设施 |

## 3. 开发流程图

```mermaid
flowchart TD
    A[删除/归档/完成草稿] --> B[PATCH /api/drafts/:id]
    B --> C{status in done/archived/deleted 且非纯手写?}
    C -->|否| Z[结束]
    C -->|是| D[start_task generation_feedback]
    D --> E[learn_from_draft]
    E --> F{有改稿/有评价?}
    F -->|否| G[mark_assets_feedback rejected → 返回 skipped]
    F -->|是| H[LLM 提取资产 → created>0]
    G --> I[_notify created=0]
    H --> J[_notify created>0]
    I --> K[不发通知 不广播]
    J --> L[发「作者改稿学习完成」]
```

## 4. 数据流转图

```mermaid
flowchart LR
    T[(background_tasks.result)] --> N{created > 0?}
    N -->|否| X[跳过通知]
    N -->|是| M[(notifications)]
    M --> UI[通知中心 / 顶栏红点]
```

## 5. 实现细节（`tasks.py::_notify`）

在标题计算前加：

```python
if status == "done" and kind == "generation_feedback":
    created = int(result.get("created") or 0) if isinstance(result, dict) else 0
    if not created:
        return
```

| 输入 | 规则 |
|---|---|
| `kind` | 仅 `generation_feedback` |
| `status` | 仅 `done`（`failed` 不受影响） |
| `result.created` | `>0` 通知；`0`/缺失/非 dict → 不通知 |
| 副作用 | 不写 `notifications`、不 `publish("notification.new")` |

- 不改 `learn_from_draft`（标记负反馈与 LLM 学习保持原样）；
- 不改成功任务的 `task.status/result`（任务列表仍能看到 `skipped` 结果，便于排查）。

## 6. 表结构

**无新增表、无新增列、无 Alembic revision。**

## 7. 接口

**无新增/修改接口。** `GET /api/notifications`、`POST /api/notifications/clear` 行为不变，只是内容少一条空跑记录。

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时机 | 空值处理 |
|---|---|---|---|---|---|---|
| 学习产出 | `learn_from_draft` 返回值 | `created/rejected/skipped` | `background_tasks.result`（JSON） | 判断是否通知 | 任务完成 | 缺失按 0 |
| 通知标题 | `KIND_LABELS` | `generation_feedback` → 作者改稿学习 | `notifications.title` | 通知展示 | 有产出时 | — |
| 通知目标 | `task_target` | — | `notifications.target` | 点击跳转 | 同上 | 默认 /home |

## 9. 迁移与兼容

1. 纯逻辑过滤，无需迁移；历史通知保留（不回溯删除）。
2. 与 R-230 兼容：删除仍打负反馈标记，只是不再刷完成通知。
3. 回滚：删除这 4 行判断即可恢复原行为。

## 10. 测试计划

新增 `backend/tests/test_r275_feedback_notify.py`：

| 用例 | 断言 |
|---|---|
| `test_noop_feedback_no_notification` | `created=0, skipped=1` → 通知 0 条 |
| `test_feedback_with_assets_notifies` | `created=2` → 1 条「作者改稿学习完成」 |
| `test_feedback_failed_notifies` | `status=failed` → 仍发失败通知 |
| `test_other_task_done_still_notifies` | `benchmark_rerun` 完成 → 仍发通知 |

回归：`test_r162_sync_all_queue.py` 等依赖 `_notify` 的用例（任务完成通知仍正常）。

## 11. 风险

- 过滤过宽会吞掉有用通知：因此只针对 `generation_feedback` + `created==0` + `done`，失败和其它任务不受影响。
- 作者若依赖「每次完成都通知」判断任务是否执行：任务列表仍保留记录与 `result`，可查。
- 回滚简单。

## 12. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | `_notify` 过滤 + 4 条单测 | pytest |
| B | 全量 verify + 重启后端 | 删除草稿后通知台不再出现空跑记录 |
