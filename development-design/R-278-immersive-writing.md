# R-278 开发设计：脚本工作台「沉浸写作」模式

- **对应需求**：`requirements/R-278-immersive-writing.md`
- **日期**：2026-11-30
- **状态**：✅ 已完成（2026-12-01，verify 全绿；实现与设计一致，差异见 §5.1 实现补充）
- **排期**：M279
- **范围**：前端专注写作壳（全屏布局、字号行距、气泡菜单、斜杠命令、AI 面板、作品信息面板）+ 后端 1 个同步改写接口与 1 条提示词；不改表、不改 `drafts.script` 契约、不换编辑器

## 1. 开发背景

R-150 把正文换成 Tiptap 3 + `@tiptap/markdown`，Markdown 存 `drafts.script`；R-212/R-213 已有 900ms 防抖自动保存、断网本地副本与退避重试。现在新建/编辑都在 860px 抽屉里，正文被 300px/56vh 的内层滚动框住，作者反馈「没有沉浸式写脚本的感觉」。

作者确认（2026-11-30）：

1. 形态 = **抽屉内一键全屏**（新建空白稿直接进专注，已有草稿保留抽屉 + 按钮）。
2. 能力 = 全屏纸张 + 字号行距、悬浮工具栏 + 斜杠命令、字数 + 预计口播时长、选中文字 AI 改写/扩写。
3. 底座 = **保留 Tiptap 自建**，不引入 Vditor / Novel / Milkdown / BlockNote。
4. AI 结果 = **先预览再替换**。

## 2. 涉及的技术

| 技术 | 用途 | 说明 |
|---|---|---|
| React 19 + framer-motion | 专注布局、面板进出动效 | 沿用现有 `softIn`/`EASE_OUT_EXPO` |
| Tiptap 3（现有 `@tiptap/react`、`@tiptap/markdown`、`StarterKit`、`TableKit`） | 正文编辑 | 实例与 Markdown 往返不变 |
| `BubbleMenu`（`@tiptap/react/menus`，随 `@tiptap/react` 已安装） | 选中文字的格式气泡 | 不新增依赖；`appendTo=document.body` 避免被滚动容器裁切 |
| `@tiptap/suggestion`（**新增**，官方 MIT，版本与现有 Tiptap 3.31.x 对齐） | 斜杠命令触发器 | 只做命令匹配/键盘导航，菜单 UI 自己写 |
| CSS 变量 + `localStorage` | 字号/行距 | `--writer-font-size` / `--writer-line-height` |
| 现有 `prompter-text.ts` | 字数/时长口径 | `promptText`（剥 Markdown）+ `spokenCharCount` + `CHARS_PER_SECOND=4` + `fmtClock` |
| FastAPI + Pydantic + `llm_router` | 同步改写接口 | 复用 `draft_meta` 功能路由、主/备模型降级与 90s 预算（本次单次调用压到 30s） |
| 提示词注册表（R-255） | 新提示词可编辑 | `PROMPT_SPECS` 加 1 条 + 启动幂等补种 |
| vitest / pytest / Playwright | 门禁 | 纯逻辑单测 + 接口单测 + 浏览器点检 |

## 3. 开发流程图

```mermaid
flowchart TD
    A["点「新建草稿」"] --> B{"draft 是否为 null"}
    B -- 是 --> F["进入专注写作"]
    B -- 否 --> C["打开抽屉"]
    C --> D["编辑 tab 点「专注写作」/ ⌘⇧F"]
    D --> F
    F --> E["写正文 / 改标题 / 作品信息"]
    E --> G["900ms 防抖自动保存"]
    F --> H["选中文字 → 气泡 → AI 改写/扩写"]
    H --> I["后端改写接口"]
    I --> J{"成功?"}
    J -- 是 --> K["预览候选"]
    K -->|替换| L["写回正文 → 自动保存"]
    K -->|重试| I
    K -->|取消| M["正文不变"]
    J -- 否 --> N["面板报错 + 重试 / 正文不变"]
    F --> O["Esc / 退出专注"]
    O --> C
```

## 4. 数据流转图

```mermaid
flowchart LR
    ED["Tiptap Editor"] -->|"onUpdate Markdown"| ST["DraftEditState.script"]
    ST --> AS["autosave 900ms"]
    AS -->|"POST/PATCH"| API1["/api/drafts/"]
    ST --> CNT["字数/时长计算"]
    CNT --> BAR["底部状态条"]
    SEL["选区快照 from/to/text + 前后各 200 字"] --> P["POST /api/drafts/rewrite-selection"]
    P --> LLM["llm_router · draft_meta"]
    LLM --> P
    P -->|"text"| PRE["预览面板"]
    PRE -->|"替换"| ED
    PRE -->|"取消/失败"| ST2["state 不变"]
    PREFS[("localStorage echo_v2_writer_prefs")] --> ED
```

## 5. 实现细节

### 5.1 文件与组件拆分

**新增**

| 文件 | 职责 | 约行数 |
|---|---|---|
| `frontend_v2/src/pages/drafts/focus-writer.tsx` | 专注布局：顶栏（退出/标题/保存状态/Aa/作品信息）、纸张、底部状态条、AI 面板、作品信息面板、Esc 优先级 | ~300 |
| `frontend_v2/src/pages/drafts/writer-prefs.ts` | 字号/行距的读写、夹紧、默认值与坏数据兜底（纯函数） | ~50 |
| `frontend_v2/src/pages/drafts/ai-selection.ts` | 选区快照、请求体构造与上限、返回内容校验、替换内容的 Tiptap 结构生成（纯函数） | ~110 |
| `frontend_v2/src/pages/drafts/slash-menu.ts` + `slash-menu-view.tsx` | 斜杠扩展（`@tiptap/suggestion`、定位/键盘）与菜单视图拆成两文件（Fast Refresh 要求组件文件只导出组件） | ~160 + ~80 |
| `frontend_v2/src/pages/drafts/draft-meta-form.tsx` | 从 `edit-drawer.tsx` 抽出的作品信息表单（抽屉与专注面板共用） | ~130 |
| `frontend_v2/src/pages/drafts/writer-prefs.test.ts`、`ai-selection.test.ts` | 纯逻辑单测 | ~120 |
| `backend/app/services/draft_selection_rewrite.py` | 提示词常量 + 上下文拼装 + 输出清洗 + 长度护栏 | ~110 |
| `backend/tests/test_r278_selection_rewrite.py` | 接口与纯逻辑单测 | ~140 |

**修改**

| 文件 | 改动 |
|---|---|
| `frontend_v2/src/pages/drafts/script-editor.tsx` | 新增 `floating`、`readOnly`、`editorRef`、`onAiAction`、`autoFocus` 属性；`floating` 时隐藏常驻工具栏、挂 `BubbleMenu` 与斜杠扩展；CSS 类名区分 |
| `frontend_v2/src/pages/drafts/edit-drawer.tsx` | 新增 `focus` 状态与进入/退出；`Drawer` 宽度切 `100vw`、隐藏关闭按钮与 Esc；渲染 `FocusWriter`；保存状态抽成 `SaveStatus`；作品信息表单改用 `DraftMetaForm` |
| `frontend_v2/src/components/ui/drawer.tsx` | 新增 `showClose?: boolean`（默认 true）、`escToClose?: boolean`（默认 true）；正文布局不变 |
| `frontend_v2/src/index.css` | 专注模式正文样式（无内层滚动、字号行距变量、底部留白）、气泡/斜杠菜单层级 |
| `frontend_v2/package.json` | devDependencies 加 `@tiptap/suggestion`（版本与 Tiptap 3.31.x 对齐） |
| `backend/app/api/drafts.py` | 新增 `POST /rewrite-selection`（放在 `/generate-async` 之后、`/{draft_id}/...` 之前）+ 请求模型 |
| `backend/app/services/prompt_catalog.py` | 新增 `draft_selection_rewrite` 规格（模块 `draft_meta`） |
| `backend/app/services/draft_meta_suggest.py` | `_persona_lines` → 公共 `persona_lines`（改 2 处调用），供改写服务复用 |

**不修改**：`drafts` 表与 `Draft` 模型、`autosave.ts`、`local-copy.ts`、`diff.ts`、提词器、发布绑定、讨论/版本链路。

**实现补充（2026-12-01）**：新建稿自动保存建出 id 后，抽屉原逻辑会预取 `/generation-runs/latest`（新稿没有生成记录，必然 404 并在浏览器控制台留一条错误）——专注模式让新建稿直接全屏后更容易被看到，因此预取加 `draft` 判断（已有草稿照旧预取；新稿等重新打开再取）。

### 5.2 进入 / 退出专注

- `DraftEditDrawer` 内新增 `const [focus, setFocus] = useState(false)`。
- 打开时决定初始模式：

```ts
useEffect(() => {
  if (!open) { setFocus(false); return }
  setFocus(draft === null)   // 新建（draft=null）直接专注；已有草稿仍开抽屉
}, [open, draft])
```

- 已有草稿在编辑 tab 工具栏加「专注写作」按钮（`Maximize2` 图标，`title="全屏专注写作（⌘⇧F）"`），点击 `setFocus(true)`。
- 快捷键：监听挂在 `DraftEditDrawer` 组件层（不随 Drawer DOM 卸载），`(e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === 'f'` 时切换；`e.isComposing` 为真（输入法组合中）时不处理，输入框/编辑器内也生效但会 `preventDefault`。
- 退出：`setFocus(false)`，抽屉原样还在（`open` 不变）。
- **Drawer 交互**：
  - `width={focus ? '100vw' : 'min(860px, 96vw)'}`；
  - Drawer 根节点加 `data-echo-drawer="true"` 标记（FocusWriter 判断「Esc 是关专注还是关抽屉里再开的 Radix 弹层」）；
  - `showClose={!focus}`（专注模式用顶栏「退出专注」）；
  - `escToClose={!focus}`，专注模式由 `FocusWriter` 接管 Esc（面板优先，其次退出专注）；
  - 浏览器返回 / 遮罩 / 关闭仍走 Drawer 的 `onOpenChange(false)`，在 `DraftEditDrawer` 里改成：
    ```ts
    onOpenChange={(v) => { if (v) return; if (focus) setFocus(false); else handleClose() }}
    ```
    这样返回键在专注模式里等价「退出专注」，第二次返回才关抽屉，不需要第二层 history 哨兵。
- **专注模式里的 Esc**（实现补充）：用**捕获阶段**的 window 监听（编辑器/ProseMirror 可能给 Esc 调 `stopPropagation`）；处理完立刻 `preventDefault + stopPropagation`，否则 `focus=false` 触发重渲染后抽屉在同一事件里接回 Esc 监听，会把抽屉一起关掉。优先级：AI 面板 → 作品信息 → 字号设置 → 退出专注；事件目标在「抽屉里再开的 Radix 弹层」内（`[role=dialog]` 且不是 `data-echo-drawer`、或 `[data-radix-popper-content-wrapper]`）时不动，交给弹层自己处理。
- 动效：进入专注时纸面 `opacity 0.85→1 + y 6→0`（160ms，`softIn`）；抽屉宽度当帧切到 100vw。**退出不做退场动画**（宽度与内容同帧切回，避免「宽度先缩、内容后换」的空白闪帧）。
- 已知取舍：切换模式会重建 Tiptap 实例，撤销历史清空，正文不丢（见 §10）。

### 5.3 专注布局

```
<Drawer width="100vw" showClose={false} escToClose={false}>
  <FocusWriter … />                    // 占满 Drawer 的 flex 列
    <header> ←退出 · 标题输入 · 保存状态 · Aa · 作品信息 </header>
    {discussing && <只读提示条>}
    {localCopy && <本地副本恢复条>}
    <main ref={scrollRef} className="flex-1 overflow-y-auto">
      <div className="focus-writer mx-auto w-full max-w-[60rem] px-4 pt-10 pb-[40vh]
                      [--writer-font-size:18px] [--writer-line-height:1.8]">
        <ScriptEditor floating … />
      </div>
    </main>
    <footer> {chars} 字 · 预计 {mm:ss} <span/> Esc 退出专注 </footer>
    <AiPanel /> <MetaPanel />
</Drawer>
```

- 顶栏标题输入：`<input value={state.title} placeholder="无标题脚本">`，无边框透明底、居中；输入即 `setState`（自动保存照旧）。
- 保存状态复用抽屉底部文案与图标（`CloudCheck`/`LoaderCircle`/`CloudOff`/`CircleAlert`），抽成 `SaveStatus` 组件，两处共用。
- 「作品信息」「Aa」都是 `type="button"`，`aria-label` 明确；焦点不离开正文时不抢焦点。
- 正文为空时占位「先写第一句…」由现有 `Placeholder` 提供；新建空白稿进入后 `editor.commands.focus('end')`。

### 5.4 正文样式（去掉内层滚动）

`index.css` 新增：

```css
.focus-writer .script-editor-content .ProseMirror {
  min-height: 55vh;
  max-height: none;
  overflow: visible;
  padding: 0;
  font-size: var(--writer-font-size, 18px);
  line-height: var(--writer-line-height, 1.8);
}
.focus-writer .script-editor-content .ProseMirror p { margin: 0.75em 0; }
```

- 外层 `main` 是唯一滚动容器，正文随内容变高，底部固定 40vh 空白。
- 选中气泡挂 `document.body`（`appendTo`），避免被 `overflow-y-auto` 裁切。

### 5.5 字号 / 行距

`writer-prefs.ts`：

```ts
export const FONT_SIZES = [16, 18, 20, 22] as const
export const LINE_HEIGHTS = [1.6, 1.8, 2.0, 2.2] as const
export const WRITER_PREFS_KEY = 'echo_v2_writer_prefs'
export const DEFAULT_PREFS = { fontSize: 18, lineHeight: 1.8 }
```

- 读取：`localStorage` 坏 JSON / 非数字 / 不在档位 → 回默认值（不抛异常、不白屏）。
- 写入：只写合法值；`localStorage` 不可用（隐私模式）时静默降级为内存值，本次会话仍生效。
- 需求明细里写的默认行距 1.9 不在档位内，定稿取 **1.8**，避免出现「默认值不在选项里」。
- 应用：wrapper 上写 CSS 变量，不重设编辑器内容，光标位置不变。

### 5.6 字数 / 口播时长

```ts
const plain = promptText(state.script)          // 剥离 Markdown 标记
const chars = spokenCharCount(plain)            // 非空白字符
const seconds = Math.ceil(chars / CHARS_PER_SECOND)   // 4 字/秒
const label = `${chars} 字 · 预计 ${fmtClock(seconds)}`
```

- `useMemo` 依赖 `state.script`；空正文显示 `0 字 · 预计 00:00`。
- 与提词器同一口径，不另立规则；不落库。

### 5.7 格式气泡（BubbleMenu）

- 仅 `floating` 模式挂载；`shouldShow`：选区非空、`from !== to`、不在 `codeBlock` 内、编辑器可编辑。
- 按钮顺序：加粗、斜体、删除线 ｜ 标题2、引用 ｜ 链接 ｜ **AI 改写、AI 扩写**。
- 所有气泡按钮 `onMouseDown={(e) => e.preventDefault()}`，避免点击时编辑器失焦、选区被折叠。
- 加粗/斜体/删除线/标题2/引用沿用现有 `chain().focus().toggle*()`；链接复用现有 `setLink`（`window.prompt`，留空取消）。
- 标题2 在已是 h2 时再点为切回正文（`toggleHeading`）。
- AI 按钮点击：只把 `mode` 交给 `FocusWriter` 的 `onAiAction(mode)`；`FocusWriter` 通过 `editorRef` 读当前选区（`captureSelection`），避免编辑器组件承担请求逻辑。请求中按钮不出现（正文只读、`shouldShow` 要求可编辑）。
- 移动端：气泡按钮允许换行，`max-width: calc(100vw - 24px)`。

### 5.8 斜杠命令

- 扩展：`@tiptap/suggestion`，`char: '/'`、`startOfLine: true`、`allowSpaces: false`、`items` 按 query 过滤（命令名 + 关键词，忽略大小写）。
- 触发条件：光标在**空段落行首**输入 `/`；非空段落里的 `/` 保持普通字符。`allow` 同时校验 `$from.parentOffset === 0` 与「`/` 之后到段尾没有文字」，避免「段落开头插入 `/`」被当成命令。
- 命令表（`run(editor)`）：

| 命令 | 关键词 | 行为 |
|---|---|---|
| 标题2 | h2/标题 | `toggleHeading({level:2})` |
| 标题3 | h3/标题 | `toggleHeading({level:3})` |
| 引用 | quote/引用 | `toggleBlockquote()` |
| 无序列表 | ul/list/列表 | `toggleBulletList()` |
| 有序列表 | ol/列表 | `toggleOrderedList()` |
| 分割线 | hr/分割线 | `setHorizontalRule()` |
| 表格 | table/表格 | `insertTable({rows:3, cols:3, withHeaderRow:true})` |
| 图片 | img/图片 | 触发隐藏 `<input type=file>`，复用 `uploadAndInsert` |

- 菜单：`ReactRenderer` 挂到 `document.body`，`position: fixed`，用 `clientRect()` 定位在行下方；窗口滚动时按最新光标位置重排（**不关闭**——焦点/输入法会自动滚一下，`once` 关闭会让菜单刚出现就消失）。下方空间不足时翻到光标上方。
- 键盘：`↑/↓` 循环、`Enter` 执行、`Esc` 关闭；无匹配项显示「没有匹配的命令」，`Enter` 不执行。
- 图片上传失败：`toast.error(原因)`，关闭菜单；正文与选区不变。

### 5.9 AI 改写 / 扩写（前端）

**选区快照**

```ts
interface SelectionSnapshot {
  from: number
  to: number
  text: string      // doc.textBetween(from, to, '\n')
  before: string    // 往前最多 400 字，取后 200 字
  after: string     // 往后最多 400 字，取前 200 字
  mode: 'rewrite' | 'expand'
}
```

- `text.trim()` 为空 → 不发请求；长度 > 2000 → `toast.warning('一次最多改写 2000 字，请分段选择')`。
- 请求体只带 `text/before/after/title/mode`，不依赖草稿 id（新稿未落库可用）。

**请求**

```ts
const ctrl = new AbortController()
const timer = setTimeout(() => ctrl.abort('timeout'), 45_000)
await apiJson<{ text: string }>('/api/drafts/rewrite-selection', {
  method: 'POST',
  body: JSON.stringify(payload),
  signal: ctrl.signal
})
```

- 请求期间：`ScriptEditor readOnly`（`editor.setEditable(false)`），AI 面板显示「AI 正在改写选中 N 字… / 正在扩写…」+ 取消 + 已用秒数（每秒刷新，最大 45s）。
- 同一时间只允许 1 个请求；点取消 / 退出专注 / 关闭面板 → `abort()`，结果丢弃。
- 失败文案：`AI 改写失败，请重试`；超时单独文案 `AI 改写超时，请重试`；不静默退回原文。

**预览与替换**

- 面板内容：模式标签、原文（最多 6 行，超出可滚动）、候选（最多 12 行，超出滚动）、`42 字 → 51 字`。
- 「重试」用同一快照再请求；「取消」关闭面板并恢复可编辑。
- 「替换」执行：
  1. `doc.textBetween(from, to, '\n') === snapshot.text`，不等 → `toast.warning('正文已变化，请重新选择')`，关闭面板，不改正文；
  2. 生成替换内容：
     - 选区在同一文本块内且结果无空行 → 插入单个文本节点（结果里的单个换行压成空格）；
     - 否则按空行拆段，段内单换行转 `hardBreak`，插入 `paragraph` 节点数组；
  3. 一个事务 `insertContentAt({from,to}, content)`，`focus()`，`⌘Z` 可撤销；
  4. 关闭面板，`toast.success('已替换 · ⌘Z 可撤销')`。
- 面板固定底部居中（桌面 `560px`，移动端 `calc(100vw-24px)`），不遮住当前选区（纸张底部留白 40vh）。
- 退出专注时若面板还开着：`abort()` + 关闭面板，正文不变。

### 5.10 AI 改写（后端）

**提示词**（新 key `draft_selection_rewrite`，可在 AI 设置编辑）

```
你是短视频口播稿编辑。作者给你「选中的一段」以及它的前后文和标题，请完成其中一个任务：
- 改写：保持原意与信息量，换成更口语、更像作者本人说的话，去掉书面语与 AI 腔；长度约原文 0.8~1.2 倍。
- 扩写：保留原有信息，把已有意思说得更具体（动作、细节、情绪），长度不超过原文 1.8 倍。
硬规则：
1. 只输出改写后的这一段纯文本；不要解释、不要引号、不要 Markdown 代码块、不要标题。
2. 不新增原文没有的事实、数字、人名、机构与结论。
3. 保持人称与语气，符合作者人设；保留原有段落结构。
```

**上下文拼装（顺序固定）**

1. `【标题】{title}`（空则跳过，最多 120 字）
2. `【作者人设】`（`persona_lines(db)` 已确认标签，最多 20 行；空则跳过）
3. `【前文】{before[-200:]}`
4. `【选中原文】\n{text}`
5. `【后文】{after[:200]}`
6. `【任务】改写 / 扩写`

**调用**

```py
llm = llm_router.primary_llm(db, "draft_meta")
raw = llm.chat(messages, temperature=0.6, max_tokens=1200, timeout_seconds=30)
```

- 复用 `draft_meta` 功能路由（模型 1/2 与降级、降级通知、`feature_timeout_seconds` 90s 被 `timeout_seconds=30` 压到 30s）。
- 不使用 JSON 模式：输出是自然语言段落。

**输出清洗与护栏**

| 规则 | 阈值/处理 | 失败表现 |
|---|---|---|
| 去首尾空白/BOM | — | 空 → `LLMError` |
| 去整段代码围栏 | 首行 ``` 且末行 ``` | 去壳后为空 → 失败 |
| 去开头标签 | 匹配 `^(改写|扩写|结果|输出|修改后)[:：]\s*` | 只去一次 |
| 去包裹引号 | 首尾同为 `“”` / `""` / `''` 且长度 > 2 | 只去一层 |
| 长度硬上限 | `max(600, int(len(text) * 2.2) + 50)` 字符 | 超限 → 「返回内容异常」→ 502 |
| 超时 | 单次 30s（含主备降级） | `LLMError` → 502 |

- 清洗后**不截断**、不改写、不做多候选排序（一次只返回 1 段，交给作者预览决定）。
- 日志只记 `mode / 入参字数 / 出参字数 / 耗时 / 模型名 / 成败`，**不记正文**。

### 5.11 作品信息面板

- 从 `edit-drawer.tsx` 抽出 `DraftMetaForm`（标题、封面字、关联素材、素材标签、发布平台/链接/时间 + `PublishPanel`），抽屉与专注面板共用；props：`state`、`setState`、`videos`、`titleOptions`、`coverTextOptions`、`tagOptions`、`draft`、`onSaved`、`compact`。
- 专注面板传 `compact`：400px 宽里改成单列（抽屉仍两列/三列），避免发布时间等输入框被挤到截断。
- 专注模式点「作品信息」→ 右侧 `motion.aside`（桌面 400px、移动端 100vw），`z-30`，带遮罩（移动端）；`Esc` 优先关面板（不回抽屉）。面板打开时桌面根容器加 `lg:pr-[400px]`（200ms 过渡），正文与顶栏一起左移，避免 960px 正文被 400px 面板盖住。
- 面板打开时正文保持挂载（不销毁编辑器），关闭后光标位置不丢。
- 面板内不新增保存按钮：改动走同一份 `state` 与自动保存。
- `source_ref` 有值时在面板顶部显示只读一行「来源素材：xxx」。

### 5.12 保存、AI 讨论与只读

- 自动保存：不改 `autosave.ts`；专注模式只展示 `autoStatus`。退出专注、关抽屉仍触发原有 `closeOut()`。
- `discussing`（AI 讨论/生成/洗稿进行中）：进入专注时正文只读（`readOnly={discussing}`），顶部提示条「AI 正在生成/讨论这篇，完成后自动回填」；轮询回填后 `state.script` 更新，编辑器通过现有 `value` 同步生效。
- 本地副本（`localCopy`）：专注模式顶部显示同类提示条，提供「恢复 / 丢弃」；恢复逻辑复用现有 `restoreLocalCopy`。
- 空白稿退出：不写库（沿用 `isBlankDraft` 与关闭时 `onDiscard` 口径）。

### 5.13 关键判断汇总（输入 → 规则 → 阈值 → 降级）

| 判断 | 输入 | 规则 | 阈值 | 结果/降级 |
|---|---|---|---|---|
| 是否直接进专注 | `draft`、`open` | `open && draft === null` | — | 是→专注；否→抽屉 |
| 是否可触发 AI | 选区 | 非空、长度 ≤ 2000、无进行中请求 | 2000 字 | 不满足→不请求/禁用 |
| 请求超时 | 请求耗时 | 到点 abort | 45s | 面板超时文案，正文不变 |
| 选区是否仍有效 | 快照 vs 当前文档 | 文本逐字相等 | — | 不等→提示重选，不替换 |
| 返回内容是否可用 | 清洗后文本 | 非空且不超硬上限 | `max(600, 2.2×原文+50)` | 不可用→`LLMError`→502 |
| 输出结构 | 选区是否同一文本块 | 同块且无空行→行内文本；否则→段落数组 | — | 保证替换后结构合法 |
| 字号/行距 | localStorage | 必须在档位内 | 16/18/20/22；1.6/1.8/2.0/2.2 | 越界→默认 18/1.8 |
| 字数口径 | Markdown 正文 | 剥标记后数非空白字符 | 4 字/秒 | 空→0 字/00:00 |

### 5.14 动效

- 进入专注：纸面 `opacity 0.85→1`、`y 6→0`，160ms；Drawer 宽度当帧到 100vw。
- 退出专注：即时切回抽屉（不做退场动画，避免空白闪帧）。
- 气泡/斜杠菜单：`opacity 0→1`、`y -4→0`，120ms；关闭 80ms。
- AI 面板：从底部 `y 12→0` + 淡入 160ms；加载态用 `ThinkingDots` 或旋转图标，请求中每秒更新「已用 Xs」，满足「非实时结果可见」。
- 作品信息面板：从右侧 `x 24→0` + 淡入 180ms；关闭 120ms。
- 不在输入过程中加任何逐字动画（避免打字卡顿）。

### 5.15 移动端

- `<md` 抽屉本来就是全屏；专注布局同桌面，顶栏按钮允许换行（标题独占一行）。
- 气泡 `max-width: calc(100vw - 24px)`；斜杠菜单 `max-height: 40vh` 可滚动。
- AI 面板占满宽度、`max-height: 55vh`；作品信息 100vw。
- 390px 下无横向滚动（Playwright 断言）。

## 6. 表结构

**无新增表、无新增/修改列、无 Alembic revision。** `DATABASE.md` 表数量不变。

新增的是**注册数据**（启动时由 R-255 的幂等补种写入，不需要迁移）：

`ai_prompt_defs` 新增 1 行：

| 字段 | 值 | 含义 |
|---|---|---|
| `key` | `draft_selection_rewrite` | 提示词唯一键 |
| `title` | 选中段落改写/扩写 | 中文名 |
| `module` / `module_label` | `draft_meta` / 草稿元信息 | AI 设置里的分组 |
| `purpose` | 把作者选中的一段口播文字按本人语气改写或扩写，只输出这一段，不新增原文没有的事实 | 中文用途说明 |
| `entry` | 脚本工作台专注写作（`POST /api/drafts/rewrite-selection`） | 使用入口 |
| `category` | `system` | 系统提示词 |
| `editable` | `true` | 可在 AI 设置编辑 |
| `optimizable` | `false` | 本期不开放 AI 优化 |
| `llm_feature` | `draft_meta` | 模型路由分组 |
| `default_content` | `SELECTION_REWRITE_SYSTEM` 正文 | 代码默认值 |
| `sort_order` | `draft_meta` 模块内序号 | 页面排序 |

`ai_prompts` 新增该 key 的 v1（enabled，正文 = 代码默认），旧版本机制不变。

## 7. 接口

### 7.1 `POST /api/drafts/rewrite-selection`

- **鉴权**：沿用 `/api/drafts` 路由级 `require_token` 依赖（`X-Access-Token`，见 `main.py`）；路由不读草稿、不校验草稿归属（新稿未落库也能用），人设取当前主博主。
- **请求体**（`application/json`）：

| 字段 | 类型 | 必填 | 限制 | 含义 |
|---|---|---|---|---|
| `text` | string | 是 | 去空白后 1–2000 字（Pydantic `max_length=4000`，超长给 422） | 选中的原文 |
| `before` | string | 否 | Pydantic `max_length=4000`；服务端取后 200 字 | 选区前文 |
| `after` | string | 否 | Pydantic `max_length=4000`；服务端取前 200 字 | 选区后文 |
| `title` | string | 否 | Pydantic `max_length=200`；服务端截 120 字 | 当前草稿标题 |
| `mode` | `"rewrite"` \| `"expand"` | 否 | 默认 `rewrite` | 改写 / 扩写 |

- **响应** `200`：`{"text": "改写后的这一段"}`
- **错误**：

| 状态码 | 触发 | detail |
|---|---|---|
| 400 | `text` 去空白后为空 | `选中内容不能为空` |
| 422 | `text` 超过 2000 字 | `选中内容过长（最多 2000 字），请分段选择` |
| 422 | `mode` 非法（Pydantic） | 标准校验错误 |
| 502 | 模型失败/空返回/内容异常/超时 | `AI 改写失败，请重试` |
| 401 | 未登录 | 路由级 `require_token` 依赖统一处理 |

- **超时**：单次 LLM 调用 30s（主备各一次，最坏约 60s）；前端 45s 先取消。
- **示例**：

```bash
curl -s -X POST http://127.0.0.1:8000/api/drafts/rewrite-selection \
  -H 'Content-Type: application/json' \
  -H "X-Access-Token: $TOKEN" \
  -d '{"text":"很多人以为考研是唯一出路","before":"我大学毕业那年","after":"后来我才发现","title":"考研不是唯一出路","mode":"rewrite"}'
```

```json
{ "text": "我毕业那会儿也以为，考研是唯一的路。" }
```

### 7.2 不改的接口

`/api/drafts` 的 POST/PATCH/GET、讨论、版本、体检、提词器、发布绑定全部不变；专注模式的保存仍走现有自动保存的 `POST`/`PATCH`。

## 8. 数据来源与原始字段明细

| 数据项 | 来源 | 原始字段 | 落库字段 | 用途 | 更新时间 | 空值处理 |
|---|---|---|---|---|---|---|
| 正文 | 编辑器（Tiptap） | `editor.getMarkdown()` | `drafts.script` | 写作/提词器/生成 | 每次改动 900ms 后 | 空 → 不创建草稿 |
| 标题 | 顶栏输入 / 作品信息 | `state.title` | `drafts.title` | 卡片、发布 | 改动 900ms 后 | 空 → 占位「无标题脚本」 |
| 封面字/标签/发布信息 | 作品信息表单 | `state.cover_text` 等 | `drafts.*` | 卡片、发布 | 改动 900ms 后 | 空 → 不展示 |
| 选中原文 | ProseMirror 文档 | `doc.textBetween(from,to,'\n')` | 不落库 | AI 改写入参 | 点击 AI 时 | 空 → 不请求 |
| 前文/后文 | 同上 | `textBetween` 前后 400 字 | 不落库 | 语气上下文 | 点击 AI 时 | 越界 → 取已有部分 |
| 作者人设 | `persona_tags` | `label`+`description`（已确认） | 不落库 | 保持作者口吻 | 每次请求实时读 | 无人设 → 跳过 |
| 改写提示词 | `ai_prompt_defs` / `ai_prompts` | `content`（enabled 版本） | — | 模型系统提示 | 启动补种/作者编辑 | 缺失 → 代码默认 |
| 改写结果 | LLM 返回 | 清洗后文本 | 不落库 | 预览候选 | 请求返回 | 空/超限 → 502 |
| 字数/时长 | 前端计算 | `promptText` + `spokenCharCount` | 不落库 | 状态条 | 每次正文变化 | 空 → 0/00:00 |
| 字号/行距 | localStorage | `fontSize` / `lineHeight` | 浏览器 | 排版 | 用户选择时 | 坏值 → 默认 18/1.8 |
| 保存状态 | 自动保存器 | `AutoSaveStatus` + `autoSavedAt` | 不落库 | 顶栏状态 | 保存流程中 | — |

## 9. 测试计划

| 层级 | 内容 |
|---|---|
| 前端单测（vitest） | `writer-prefs.test.ts`：默认值、越界夹紧、坏 JSON、写入/读取往返；`ai-selection.test.ts`：上下文 200 字裁剪、2000 字上限、模式、选区文本比对、行内/段落两种替换结构、单换行转 hardBreak |
| 后端单测（pytest） | `test_r278_selection_rewrite.py`：空文本 400；>2000 字 422；非法 mode 422；成功（monkeypatch `llm_router.primary_llm` 返回固定文本）→ 200 且只返回 `{text}`；`LLMError` → 502；上下文裁剪（before 取后 200、after 取前 200）；人设拼装；清洗（代码围栏/标签/引号）；长度硬上限 → 502；提示词 key 已登记在 `PROMPT_SPECS` |
| 浏览器点检（Playwright，`.tmp/r278-focus-check.cjs`） | ① 新建草稿直接专注、无表单、占位可见；② 已有草稿 `⌘⇧F` 进入、`Esc` 回抽屉；③ 正文无内层滚动（`max-height:none`、`overflow:visible`）；④ Aa 改字号/行距生效且刷新保持；⑤ 选中出气泡；⑥ 空段落 `/` 出菜单并插入 h2；⑦ 字数/时长与预期一致；⑧ AI 接口用 `page.route` 拦截返回候选 → 预览 → 替换 → `⌘Z` 撤销；⑨ 失败时正文不变；⑩ 390px 无横向滚动、0 console error |
| 真实冒烟 | 后端起服务后用 curl 调 1 次改写（短句，确认 200 与耗时）；再调 1 次空文本/超长确认 400/422 |
| 门禁 | `scripts/verify.sh`（ruff + mypy + pytest + 前端 lint/vitest/build + 文档一致性） |

## 10. 风险与取舍

| 风险/取舍 | 说明 | 处理 |
|---|---|---|
| 切换模式重建 Tiptap 实例 | 撤销历史在「抽屉 ↔ 专注」切换时清空 | 正文不丢；需求已标注为已知取舍；不为此引入双实例 |
| 新增依赖 `@tiptap/suggestion` | 只用于斜杠命令 | 官方 MIT、体积小；若安装失败可退回手写 `/` 匹配（不阻塞主线） |
| 同步 LLM 请求占用 1 次等待 | 作者要停在原地等 | 45s 自动取消 + 取消按钮 + 单次 30s 服务端上限 + 主备降级 |
| AI 可能新增事实 | 提示词约束，程序不逐句核验 | 先预览再替换；作者是最后一道关 |
| 气泡菜单被裁切 | 专注正文在滚动容器内 | `appendTo=document.body` + fixed 定位 |
| 移动端键盘遮挡 AI 面板 | 面板贴底 | `max-height: 55vh` + 键盘弹出时仍可滚动；暂不做键盘高度监听 |
| 专注模式与 AI 讨论并发 | 讨论会回填正文 | 只读 + 顶部提示；焦点模式不提供「重新讨论」 |

## 11. 实施顺序

| 批次 | 内容 | 验证 |
|---|---|---|
| A | `writer-prefs.ts`、`ai-selection.ts` + 两组单测 | `npx vitest run` 通过 |
| B | `Drawer` 两个 props、`DraftMetaForm` 抽取、`SaveStatus` 抽取、专注布局与进入/退出 | `tsc` + Playwright 1/2/3/10 |
| C | `ScriptEditor` 气泡 + 斜杠命令 + 字数/时长 + 字号行距 | Playwright 4/5/6/7 |
| D | 后端服务 + 接口 + 提示词注册 + 单测；前端 AI 面板与替换 | pytest + Playwright 8/9 + curl 冒烟 |
| E | 文档登记（README/milestones/CHANGELOG）与全量 `verify.sh` | 门禁全绿 |
