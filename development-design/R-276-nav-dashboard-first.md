# R-276 开发设计：数据看板置顶 + 主页改名选题

- **对应需求**：`requirements/R-276-nav-dashboard-first.md`
- **日期**：2026-11-30
- **状态**：已完成（2026-11-30，verify 全绿）
- **排期**：M277
- **范围**：`lib/nav.ts` 两项配置数组、`app-shell.tsx` 标题映射、两处指代文案；不改路由/后端/样式

## 1. 开发背景

导航是单一数据源（R-218）：`lib/nav.ts` 的 `SIDEBAR_NAV`（桌面）、`PRIMARY_NAV`（移动 Tab）、`MORE_NAV`（更多）被侧栏/底部 Tab/MoreSheet 共用；顶栏标题在 `app-shell.tsx` 的 `TITLES`。

因此「数据看板置顶」只需调整 `SIDEBAR_NAV` 数组顺序；「主页改名选题」改 `SIDEBAR_NAV` / `PRIMARY_NAV` 的 `label` 与 `TITLES['/home']`。

## 2. 涉及的技术

| 技术 | 用途 | 理由 |
|---|---|---|
| `lib/nav.ts` 配置数组 | 菜单顺序与名称 | 单一数据源，改一处三端同步 |
| `app-shell.tsx::TITLES` | 顶栏页面标题 | 与菜单文案保持一致 |
| Playwright | 桌面/移动点检 | 现有脚本模式 |

## 3. 开发流程图

```mermaid
flowchart LR
    N[lib/nav.ts] --> S[桌面侧栏]
    N --> M[移动底部 Tab]
    N --> O[更多 Sheet]
    T[app-shell TITLES] --> H[顶栏标题]
```

## 4. 数据流转图

```mermaid
flowchart TD
    A[SIDEBAR_NAV 数组] --> B[渲染顺序]
    B --> C[数据看板 第1]
    B --> D[选题 第2]
    E[路由 /home] --> F[TITLES 选题]
```

## 5. 实现细节

### 5.1 `lib/nav.ts`

`SIDEBAR_NAV` 调整后：

```ts
export const SIDEBAR_NAV: NavItem[] = [
  { to: '/dashboard', label: '数据看板', icon: ChartNoAxesCombined },
  { to: '/home', label: '选题', icon: LayoutDashboard },
  { to: '/videos', label: '素材库', icon: Clapperboard },
  { to: '/video-review', label: '视频复盘', icon: BarChart3 },
  { to: '/drafts', label: '脚本工作台', icon: PenLine },
  { to: '/inspiration', label: '灵感随手记', icon: NotebookPen },
  { to: '/benchmark', label: '博主对标', icon: Target },
  { to: '/creators', label: '博主管理', icon: Users },
  { to: '/persona', label: '人设档案', icon: Fingerprint },
  { to: '/prompts', label: 'AI 设置', icon: Settings2 },
  { to: '/chat', label: 'AI 对话', icon: MessageSquare }
]
```

`PRIMARY_NAV[0].label`：`主页` → `选题`（`shortLabel` 缺省，移动 Tab 直接显示「选题」）。

### 5.2 `app-shell.tsx`

```ts
const TITLES: Record<string, string> = {
  '/home': '选题',
  ...
}
```

### 5.3 指代文案

| 文件 | 原文 | 改为 |
|---|---|---|
| `pages/drafts/index.tsx` 空态 | 暂无草稿，新建或从主页灵感生成 | …从选题灵感生成 |
| `pages/creators/index.tsx` 切换弹窗 | 主页/素材库/脚本/人设等整套数据… | 选题/素材库/脚本/人设等整套数据… |

### 5.4 边界

| 情况 | 行为 |
|---|---|
| 移动端 | 底部 Tab 仍 5 个，第一个「选题」；数据看板不进底部 Tab |
| 直接访问 `/dashboard` | 选中态落在第一位数据看板，正常 |
| 搜索/深链 | 不涉及 |
| `/home` 重定向 | 不变（`index → /home`） |

## 6. 表结构

**无新增表、无新增列、无 Alembic revision。**

## 7. 接口

**无新增/修改接口。**

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时机 | 空值处理 |
|---|---|---|---|---|---|---|
| 菜单顺序 | `SIDEBAR_NAV` 数组顺序 | `to/label/icon` | — | 侧栏渲染 | 代码发布 | — |
| 菜单名称 | `PRIMARY_NAV/SIDEBAR_NAV.label` | `label` | — | 文案 | 代码发布 | — |
| 顶栏标题 | `TITLES[pathname]` | 路径 → 标题 | — | 标题展示 | 路由变化 | 缺失不显示 |

## 9. 迁移与兼容

1. 纯前端配置调整，刷新即生效（vite HMR）。
2. 不涉及书签/深链变化：`/home`、`/dashboard` 路径不变。
3. 回滚：把两项顺序与 label 改回即可。

## 10. 测试计划

| 方式 | 内容 |
|---|---|
| Playwright `.tmp/r276-nav-check.cjs` | 1440：侧栏首项「数据看板」、次项「选题」、标题「选题」；390：底部 Tab 首项「选题」；0 console error |
| 截图点检 | `.tmp/r276-nav-desktop.png` / `.tmp/r276-nav-mobile.png` |
| `scripts/verify.sh` | 前端 lint/vitest/build + 文档一致性 |

## 11. 风险

- 侧栏首项变化可能影响肌肉记忆：属作者主动要求，且路由不变。
- 移动端不新增数据看板入口：需要时可以后续加到「更多」。
- 无数据/后端风险。

## 12. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | `nav.ts` 顺序 + 改名 + `TITLES` | Playwright 桌面/移动 |
| B | 两处指代文案 | 文本检查 |
| C | 全量 verify | 门禁 |
