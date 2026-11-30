# R-274 开发设计：脚本工作台多选批量操作

- **对应需求**：`requirements/R-274-draft-multiselect.md`
- **日期**：2026-11-30
- **状态**：已完成（2026-11-30，verify 全绿 + Playwright 点检）
- **排期**：M275
- **范围**：纯前端（`pages/drafts/index.tsx`）：多选模式、复选框、批量动作条、批量 PATCH、二次确认；后端与表结构零改动

## 1. 开发背景

脚本工作台每张草稿卡只有一个 `Actions` 组件，动作直接改单条 status（`PATCH /api/drafts/{id}`）。素材库已有成熟的「多选 + 批量」交互（`pages/videos/index.tsx`：`selectMode` / `selected` / 批量条 / 卡片右上 Checkbox），本期按同一套交互搬到草稿列表，并按 tab 映射不同动作。

## 2. 涉及的技术

| 技术 | 用途 | 理由 |
|---|---|---|
| React `useState<Set<number>>` | 选中集合 | 与素材库一致，O(1) 判重 |
| Radix `Checkbox`（`components/ui/checkbox`） | 复选框 | 已有组件，样式统一 |
| 现有 `apiJson` | 批量 PATCH | 无需新接口 |
| framer-motion 现有 variants | 操作条入场 | 与页面其它区块一致 |
| Playwright | 交互点检 | 现有 `.tmp/r2xx-*.cjs` 模式 |

## 3. 开发流程图

```mermaid
flowchart TD
    A[点「多选」] --> B[selectMode=true 清空已选]
    B --> C[卡片右上复选框 / 点卡片切换勾选]
    C --> D[操作条: 已选 N 篇 + 全选本页 + 清空 + tab 动作 + 删除]
    D --> E{动作类型}
    E -->|状态类| F[6 个一组 PATCH status]
    E -->|删除| G[二次确认] --> F2[6 个一组 PATCH deleted]
    F --> H[toast + 清空已选 + 刷新列表]
    F2 --> H
    H --> I[退出多选 / 继续选]
```

## 4. 数据流转图

```mermaid
flowchart LR
    Q[GET /api/drafts] --> L[前端列表]
    L --> S[selectedIds 前端状态]
    S --> P[批量 PATCH /api/drafts/id]
    P --> D[(drafts.status)]
    D --> Q
```

## 5. 实现细节

### 5.1 状态

```ts
const [selectMode, setSelectMode] = useState(false)
const [selectedIds, setSelectedIds] = useState<Set<number>>(new Set())
const [bulkBusy, setBulkBusy] = useState(false)
const [bulkDeleteOpen, setBulkDeleteOpen] = useState(false)
```

- `toggleSelect(d)`：点卡片切换；
- `selectAllInTab()`：`listOf(tab)` 全选；
- 切换 tab：`setSelectedIds(new Set())`；
- 退出多选：清空并关闭。

### 5.2 卡片

`DraftTile` 增加 `selected` 属性与 `h.selectMode`：

| 行为 | 规则 |
|---|---|
| 卡片点击 | `selectMode ? toggleSelect : open` |
| 复选框 | 仅 `selectMode` 渲染，右上角，`stopPropagation` |
| 选中样式 | `border-accent ring-2 ring-accent/50` |
| 单张动作 | `selectMode` 时整块隐藏（避免误触） |
| 标题避让 | 多选时标题区加 `pr-8`，不压住复选框 |

### 5.3 批量提交

```ts
async function patchDrafts(ids: number[], body: Record<string, unknown>) {
  for (let i = 0; i < ids.length; i += 6) {
    await Promise.all(ids.slice(i, i + 6).map((id) => apiJson(`/api/drafts/${id}`, { method: 'PATCH', body: JSON.stringify(body) })))
  }
}
```

- **6 个一组串行**：避免 100+ 并发打满后端连接池；
- 成功：toast「已采用（N 篇）」等，清空已选，`invalidateQueries(['drafts'])`；
- 失败：toast 错误信息，保留已选（作者可重试）；已成功的记录已生效，刷新后可见。

### 5.4 tab → 动作映射

| tab | 动作（status） |
|---|---|
| `draft` | 采用 `used`、不采用 `archived` |
| `used` | 完成 `done`、退回草稿 `draft`、移入废稿 `archived` |
| `done` | 退回待制作 `used` |
| `archived` | 恢复为草稿 `draft` |
| 通用 | 删除 `deleted`（二次确认） |

### 5.5 批量删除

- 复用 `ConfirmDialog`：标题「删除选中的 N 篇草稿？」，描述「逻辑删除后任何 tab 都不可见」，`destructive`；
- 确认后 `patchDrafts(ids, {status:'deleted'})`。

### 5.6 动效与移动端

- 操作条沿用 `itemVariants` 入场（与工具栏同组动画，无新增复杂动画）；
- 选中态用 CSS ring 过渡（`transition-colors`），不触发重排；
- 移动端按钮 `h-11`（≥44px），操作条 `flex-wrap`；
- 卡片复选复选框容器 `bg-background/90` + `shadow-sm`，白卡上不刺眼。

### 5.7 边界

| 情况 | 行为 |
|---|---|
| 未选中点动作 | 按钮禁用 |
| 选中 0 篇点删除 | 按钮禁用，不弹确认 |
| 批量中重复点击 | `bulkBusy` 禁用所有动作 |
| 部分请求失败 | toast 报错；已成功的生效，列表刷新 |
| 切换 tab | 清空已选（防跨 tab 误点） |

## 6. 表结构

**无新增表、无新增列、无 Alembic revision。**

## 7. 接口

**无新增/修改接口。** 批量操作复用 `PATCH /api/drafts/{id}`（body `{"status": "..."}`），单条语义不变。

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时机 | 空值处理 |
|---|---|---|---|---|---|---|
| 草稿列表 | `GET /api/drafts` | `id/status/title/...` | — | 渲染卡片 | 页面加载/操作后 | 空列表空态 |
| 选中集合 | 前端状态 | `draft.id` | — | 勾选/批量 | 点击 | 初始空 |
| 状态变更 | `PATCH /api/drafts/{id}` | `status` | `drafts.status` | 采用/归档/删除 | 批量动作 | 后端校验合法状态 |

## 9. 迁移与兼容

1. 纯前端，无需迁移；旧数据/旧 tab 行为不变。
2. 多选只在当前会话内有效，刷新后回到普通模式。
3. 不影响 R-250/R-258 的瀑布流重排（选中只改样式，不改列表顺序）。

## 10. 测试计划

| 方式 | 内容 |
|---|---|
| Playwright `.tmp/r274-drafts-multiselect.cjs` | 进入多选 → 勾选 3 张 → 已选 3 篇 → 全选本页（=当前 tab 数）→ 清空 → 退出；0 console error |
| 截图点检 | 1440 下选中描边、复选框位置、操作条不换行溢出 |
| `scripts/verify.sh` | 前端 lint + vitest + build + 后端 pytest 全绿 |

## 11. 风险

- 115 篇全选批量删除：已有二次确认 + 逻辑删除（可在废稿 tab 恢复），风险可控。
- 批量 PATCH 期间列表刷新会短暂显示旧状态：操作后统一 invalidate，可接受。
- 移动端操作条按钮多：`flex-wrap` 换行，不横向滚动。

## 12. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | 多选状态 + 卡片复选框 + 选中样式 | Playwright 勾选/取消 |
| B | 操作条 + tab 动作映射 + 批量 PATCH | 真实批量改状态并核对列表 |
| C | 批量删除确认 + 移动端/样式收尾 | Playwright + verify |
