# R-277 开发设计：选题路由/组件改名 + 默认落地数据看板

- **对应需求**：`requirements/R-277-topics-route-rename.md`
- **日期**：2026-11-30
- **状态**：已完成（2026-11-30，verify 全绿）
- **排期**：M278
- **范围**：前端路由/文件/组件/导航/落地页 + 后端通知 target 字符串；不改页面内容、不改接口路径、不改表结构

## 1. 开发背景

R-276 只改了 `lib/nav.ts` 的展示名，路由仍是 `/home`、组件仍是 `pages/home.tsx::HomePage`，打开系统也仍落在选题页。作者要求「代码名字、组件、跳转地址都改成选题」，并让系统默认打开第一个菜单（数据看板）。

## 2. 涉及的技术

| 技术 | 用途 | 理由 |
|---|---|---|
| `git mv` + React Router 路由表（`App.tsx`） | 文件/组件改名、路径改 `/topics` | 保持 git 历史 |
| `Navigate` 重定向 | 根路径/未知路径 → `/dashboard` | 默认落地第一个菜单 |
| 后端 `task_target` / `Notification.target` 默认值 | 通知点击目标改 `/topics` | 与前端路由一致 |

## 3. 开发流程图

```mermaid
flowchart TD
    A[打开 /#/] --> B[index → /dashboard]
    C[未知路径] --> D[* → /dashboard]
    E[登录成功] --> F[navigate /dashboard]
    G[侧栏/底部 Tab 选题] --> H[/#/topics]
    H --> I[TopicsPage]
    J[后端通知] -->|target /topics| H
```

## 4. 数据流转图

```mermaid
flowchart LR
    NAV[lib/nav.ts /topics] --> R[Router]
    R --> P[pages/topics.tsx]
    P --> API[/api/home/* 不变/]
    NT[notifications.target] --> R2[前端路由跳转]
```

## 5. 实现细节

### 5.1 文件与组件

```bash
git mv frontend_v2/src/pages/home.tsx frontend_v2/src/pages/topics.tsx
```

- `export default function HomePage()` → `TopicsPage()`；
- `App.tsx`：`const TopicsPage = lazy(() => import('@/pages/topics'))`。

### 5.2 路由表（`App.tsx`）

| 项 | 旧 | 新 |
|---|---|---|
| index | `<Navigate to="/home" />` | `<Navigate to="/dashboard" />` |
| 选题 | `path: 'home'` | `path: 'topics'` |
| 兜底 | `* → /home` | `* → /dashboard` |
| 登录后 | `navigate('/home')` | `navigate('/dashboard')` |

### 5.3 导航与标题

- `lib/nav.ts` 两处 `/home` → `/topics`；
- `app-shell.tsx` `TITLES` 键 `/home` → `/topics`；
- 测试夹具 `use-active-work.test.ts` 的示例 target 同步改 `/topics`。

### 5.4 后端通知目标

| 文件 | 旧 | 新 |
|---|---|---|
| `core/task_meta.py`（3 处兜底） | `/home` | `/topics` |
| `models/notification.py` 默认值 | `/home` | `/topics` |
| `schemas/notification.py` 默认值 | `/home` | `/topics` |
| `scheduler.py` 两处告警 target | `/home` | `/topics` |

- `models/notification.py` 的默认值是 Python 侧 `default=`（无 server_default），**不需要 Alembic 迁移**；
- 历史行的 `target` 保持 `/home`，前端未知路径兜底到 `/dashboard`，点击不报错。

### 5.5 `schema.d.ts`

OpenAPI 生成文件里的 `@default /home` 同步改 `/topics`（本轮不重新生成，仅契约默认值一行）。

### 5.6 边界

| 情况 | 行为 |
|---|---|
| 旧书签 `/#/home` | 走 `*` 兜底 → 数据看板 |
| 旧通知 target=/home | 同上 |
| 直接访问 `/#/topics` | 正常显示选题页 |
| 刷新子路由 | hash 路由，无服务端 404 |

## 6. 表结构

**无新增表、无新增列、无 Alembic revision。** `notifications.target` 列类型/可空性不变，仅应用层默认值变化。

## 7. 接口

**无新增/修改路由。** 仅 `NotificationOut.target` 的 OpenAPI 默认值从 `/home` 改为 `/topics`；`/api/home/*` 等业务接口路径不变。

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时机 | 空值处理 |
|---|---|---|---|---|---|---|
| 菜单链接 | `lib/nav.ts` | `to` | — | 侧栏/Tab 跳转 | 代码发布 | — |
| 页面路由 | `App.tsx` | `path` | — | 路由匹配 | 代码发布 | 未知 → /dashboard |
| 通知目标 | `task_meta.task_target` | 字符串 | `notifications.target` | 点击跳转 | 通知创建 | 缺省 `/topics` |
| 选题内容 | `/api/home/*` | 各接口字段 | — | 页面展示 | 页面加载 | 原逻辑 |

## 9. 迁移与兼容

1. 前端改名即时生效（HMR/刷新）；后端 target 默认值需重启后端。
2. 历史通知/书签中的 `/home` 自动落到数据看板（兜底），无需数据迁移。
3. 回滚：`git mv` 反向 + 路由改回即可。

## 10. 测试计划

| 方式 | 内容 |
|---|---|
| Playwright `.tmp/r277-route-check.cjs` | `/#/` → `#/dashboard` 且标题「数据看板」；`/#/topics` → 标题「选题」+ 内容机会可见；侧栏链接含 `#/topics`；旧 `#/home` 落数据看板；0 console error |
| 后端 | `task_meta.task_target` 返回 `/topics`；通知默认值 `/topics` |
| `scripts/verify.sh` | 前端 lint/vitest/build + 后端 pytest + 文档一致性 |

## 11. 风险

- 旧链接 `/home` 不再直达选题页（落到数据看板）：已在需求确认，属预期。
- 后端通知 target 需重启生效；旧记录点击仍可用（兜底）。
- 无数据风险。

## 12. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | `git mv` + 组件/路由/导航/标题改名 | tsc + Playwright 路由点检 |
| B | 登录跳转 + 兜底 + 后端 target | Playwright + 后端断言 |
| C | 全量 verify + 重启后端 | 门禁 + 新通知 target 检查 |
