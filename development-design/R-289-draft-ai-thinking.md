# R-289 脚本工作台抽屉整合「AI思考」开发设计

2026-12-22 · M290 · 已实现 · [对应需求](../requirements/R-289-draft-ai-thinking.md)

## 一、开发背景

R-287 已提供按次选择的讨论和来源详情。编辑页的新版创作依据来自最近一次生成，旧版依据来自稿件的质量信息。直接把这两个面板搬到讨论区，会让作者在回看旧记录时看到最新稿的材料。

本次沿用历史列表和详情路由，为详情增加只读的 `view=thinking`。后端确定一次记录归属后，返回这次的创作依据、联网搜索和 AI 创作过程。前端用同一个选择器、一次详情请求和一个滚动区域展示三块内容。补写前后正文仍在作者展开时读取。保留现有生成、检索、审稿、版本、去重和保存流程。

## 二、涉及的技术

| 层次 | 位置及本次职责 |
|---|---|
| FastAPI 路由 | `backend/app/api/drafts.py` 扩展 `view` 的字面量范围，复用 `visible_draft` 校验 |
| Python 服务与 SQLAlchemy | `backend/app/services/draft_history.py` 解析同一条记录，按白名单整理创作依据，复用现有步骤与来源处理。`history_sources.py` 和 `history_safety.py` 保留引用核验、文本清理和安全链接规则 |
| React、TypeScript 与 TanStack Query | `frontend_v2/src/pages/drafts/` 下的 `edit-drawer.tsx`、`draft-history.tsx` 和 `history.ts` 管理标签、记录选择、读取和错误状态。沿用现有任务事件订阅 |
| 内容展示 | 从 `generation-run-panels.tsx` 复用只读依据展示，保留改稿控件。复用 `history-sources.tsx`、`history-discussion.tsx` 和选题依据展示。旧稿只取论点和站内参考，避免嵌套第二套来源标签 |
| 交互 | 复用现有 Tabs、折叠控件、Framer Motion、`useReducedMotion`、`discuss-follow.ts` 及 Tiptap 选区映射 |

## 三、开发流程图

```mermaid
flowchart TD
    A[打开文案抽屉] --> B[保持编辑器挂载]
    B --> C[点击 AI思考 或 查看AI思考]
    C --> D[核对当前博主并读取本稿创作列表]
    D --> E{记录是否可见}
    E -->|没有记录| F[手写稿空态并保留可用的讨论入口]
    E -->|无权或已删除| G[清除原详情并提示不可用]
    E -->|有记录| H[选定明确指定的记录或进行中或最近一条]
    H --> I[读取所选记录的 thinking 详情]
    I -->|读取失败| J[显示只读重试]
    J --> I
    I -->|校验通过| K[按顺序显示创作依据、联网搜索、AI 创作过程]
    K --> L[独立折叠或回到编辑页]
    K -->|切换创作记录| H
    K -->|查看补写前后正文| M[按相同记录读取 revision]
    K -->|定位原句| N{最新详情、已保存稿和编辑器均核对通过}
    N -->|是| O[进入编辑页并选中原句]
    N -->|否| P[原地说明原因并保留改动]
```

## 四、数据流转图

```mermaid
flowchart LR
    A[当前博主和草稿 ID] --> B[校验归属和可见性]
    B --> C[历史列表与选中的 record_key]
    C --> D[按同一篇稿解析一条记录]
    E[生成记录中的资料和阶段快照] --> D
    F[旧版讨论头、消息与迁移记录] --> D
    G[稿件质量信息和未归属资料] --> D
    D --> H[白名单提取依据]
    D --> I[来源核验和计数]
    D --> J[整理可公开的步骤和审稿结果]
    H --> K[同一份 thinking 响应]
    I --> K
    J --> K
    K --> L[按博主、草稿、记录键和视图核对响应]
    L --> M[AI思考三个独立折叠区]
    N[任务事件或运行中轮询] --> C
```

## 五、实现细节

### 5.1 标签及编辑边界

1. 顶部固定为「编辑」「AI思考」「正文对比」「版本」。用 `thinking` 替代原先两个历史标签值。收拢编辑页两个查看入口，保留「查看AI思考」。只更新指向抽屉标签的界面文案，包括 `public_quality`、`public_latest` 生成的失败提示。不批量替换历史文本或其他页面的讨论名称。
2. 编辑器继续使用 `forceMount` 和隐藏非活动页，沿用 `selectTab` 保存选区和滚动。单独移出旧稿 `EvidencePanel` 的论点与站内资料，以及新稿「创作依据 / 素材依据」内的只读部分。外部检索链接统一由联网搜索区域展示，选题本身附带的热榜或评论链接留在选题依据内。
3. 编辑页保留「创作思路」里可操作的备选角度、蓝图和开场，保留补充、重试生成、候选稿预览及放入、复核、质量检查、定位、采用、撤销和版本保护。备选角度仍需有 ID、未被选中、无驳回原因且得分至少 65。历史选择只影响阅读，不改变操作所用的最新运行、基准版本或内容摘要。
4. 原先旧稿「讨论」「重新讨论」保留在「AI 创作过程」及对应空态，沿用原显示、保存、并发和禁用条件。明确发起才提交原任务。阅读、切换、重试加载和恢复进度均不调用写接口。

**第一版「重点速览」的排版约定**

- 复用现有 Drawer、Tabs、创作记录选择器、Button、Badge、ThinkingDots 和 Lucide 图标。选择器与稿件标记、任务状态在三个区域上方，窄屏自动换行。整个内容区始终单栏，沿用抽屉内边距和滚动容器，不新增外层卡片或第二套导航。
- 沿用 `frontend_v2/src/index.css` 的明暗主题变量。分区用 `border-border` 细线和系统间距，标题用 `text-sm font-medium`，正文用 `text-sm leading-relaxed`，时间和渠道用 `text-xs text-muted-foreground`，数字用 `tnum`。仅选定讲法使用 `bg-accent-soft rounded-lg` 强调，正文保持 `text-foreground`。状态用现有徽标样式并配文字。预览中的颜色、固定宽度、示例数据和画布边框不写入产品。
- 三个一级区默认展开，区内长明细默认收起。区标题展示本次可核实的摘要，待补充、失败和核验不完整提示留在可见处。折叠、筛选、展开详情均复用抽屉的焦点样式、触控尺寸和 `softIn` 过渡。屏幕变窄时保持标题、数字和状态可读，长链接在行内断开。

### 5.2 记录选择与归属判定

- 先校验 `drafts.id`、未删除、`creator_id` 等于当前博主。索引复用 `list_history`，按创作时间倒序，缺时间的放后面。同时间沿用已有的非快照优先、类型和记录键数字部分倒序，未归属资料排在无时间记录末尾。
- 编辑页带入确定的 `generation:<run_id>` 或 `discussion:<header_id>` 时只找这一条。普通首次进入选择 `active_key`，否则取列表首项。手动选择后不跟随新任务改选。明确指定的记录消失时提示重选，禁止静默切到另一条。`current` 仅反映三项文本一致性，多条记录可同时相同。
- 记录键沿用 `_KEY` 格式和数值上限 `2^63−1`。新稿按 `creator_id + draft_id + id` 查询非 `legacy` 记录。仅在父记录同博主、同稿、早于本次且确实存在时标注沿用。复用检索还要求 `search.parent_run_id` 与已验证的父键相同，否则不显示该复用来源。
- 旧稿复用 `_groups`。有 `message_ids` 按明确归属取消息，缺失时按 `kind=run` 的讨论头切段。排除明确归属其他博主的头及关联消息。迁移副本按消息 ID 和内容去重。无头片段保留 `orphan`，不拼接到邻近轮次。
- `drafts.quality` 只有在 `discussion_header_id` 精确匹配本稿可见讨论头时才给该讨论展示旧版论点和站内依据。无归属且有可用旧论点或站内依据时，即使没有搜索记录也提供一条 `snapshot`。与已有未归属搜索共用这个入口，明确标注无法确认是否同轮。只有来源时保留原来源提示。明确归属他人或归属冲突的资料不得借空态展示。无可用字段时不创建空记录。
- `legacy:<run>:<头编号或 index-n 或 empty>` 和 `orphan:<id>` 保留其实际可读消息。缺失依据、模型、搜索或时间分别处理。不得以时间相近、文本一致、标题相同或最新一轮作为关联证据。

### 5.3 只读内容与核验规则

**创作依据**按讲法与角度、本人作品和口播样例、作者素材与表达习惯、改稿示例、选题或复盘、限制和问题展示。各组保留记录内原顺序，跳过无效项。讲法无文本时只可退到本轮选定角度标题。旧稿优先有效的多条论点，缺失再用单条论点。没有依据时仍显示区名及对应提示。

**联网搜索**沿用 `source_view`。候选的数字 ID 与入选记录的 ID 对应，再用唯一的 `evidence_id` 关联本轮 `online_sources` 和正文声明。仅在事实核验完成、审稿内容摘要若存在则匹配、声明列表有效且原句实际存在时确认对应引用。保留 `pending / confirmed / initial / unknown` 区别。已引用优先，其次入选，再按原选用顺序和候选顺序稳定展示。缺失、不完整或存在歧义的数量沿用 `null`。旧版同一快照内只按唯一有效链接合并，不跨记录匹配。部分渠道失败时保留有效条目及提示。

**AI 创作过程**复用 `_generation_steps` 和 `_discussion`。先后展示实际留下的材料、构思、写稿、补写、历次审稿、问题和说明。构思保留当时过程和备选讲法，依据区侧重最终采用的讲法。仅复核或沿用写稿时展示本次已存资料及沿用标记，禁止回填父轮的原句、补写或模型执行信息。旧版按消息原顺序呈现，配置模型和实际执行模型分别标明。

- 口播时长沿用原规则，灵感、选题按每秒 4 字、至少 240 字、最多补写一次。展示已保存时长和补写结果，补写后仍不足保留原稿与待补充状态。仅当 `has_revision` 为真且作者主动展开时按同一键取前后正文。长段落沿用超过 260 字或超过 8 行的展开控件。
- 新增依据字段逐项校验类型并复用 `safe_text`、`safe_query`、`safe_url` 和 `public_note`。查询词最多 100 字，候选摘要、入选理由各最多 200 字。拒绝携带凭据、异常主机或非 HTTP(S) 链接。旧网页正文不作摘要回传。拒绝返回整段原始 JSON、模型内部推理、提示词、原始异常和凭据。
- 「定位原句」点击时并行重读当前 `thinking` 详情和已保存草稿。要求博主、草稿、记录键仍一致，`current=true`，`citation_state=confirmed`，来源 ID 对应已引用项，字段与原句完全相同且 `location=unique`。同时要求本地无未保存修改和冲突，标题、封面文案和正文与服务器一致，原句在对应字段和编辑器映射中唯一。否则原地提示，不保存、不改写、不跳转。换记录、换稿或关闭时取消未完成的定位。

**首次展开时的信息层级**

| 区域 | 摘要和展开规则 |
|---|---|
| 创作依据 | 展示本次讲法和角度。本人作品按 `references` 与 `samples` 中有效 `video_id` 去重，同一作品的不同片段仍逐条展示。改稿前后均有效才计为一对。没有可靠数量时只显示材料类型。有明细才显示「查看依据」。不额外调用模型做摘要 |
| 联网搜索 | 数量取 `counts` 中的 `cited`、`selected`、`candidate`。引用范围要求 `citation_state` 为 `confirmed` 或 `initial` 且 `item.cited === true`，其中 `initial` 标为初稿引用。入选范围取 `item.selected === true`，全部范围保留 `items` 原排序。首次按引用、入选、候选的顺序选择首个有内容的范围，候选不完整时标明「已记录资料」。当前范围使用选中样式和 `aria-pressed`，切换范围不请求接口 |
| AI 创作过程 | 按 `steps` 顺序绘制纵向时间线。每行展示实际模型、步骤状态、保存的字数 `duration.chars` 和时长 `duration.seconds` 或审稿结论。补写前后有差异时明确时长对应哪一稿，无法确认就省略。任务完成和审稿通过分别判断，未审稿不能显示通过。点开步骤后保留现有正文、审稿问题、原句和补写对比入口 |

### 5.4 刷新、加载和过渡

- 沿用查询键 `['draft-history', owner, draftId, recordKey, view]`。校验响应的 `draft_id`、`record.record_key` 和 `view`。切换时取消旧请求，迟到结果不能渲染到新选择。使用 `gcTime: 0` 和 `retry: false`，不将详情或编辑内容写入浏览器持久存储。
- 打开「AI思考」时读取当前博主、索引和所选详情。初次显示骨架，同一键后台刷新保留原内容。换键不沿用上一条数据。复用 `task.update` 按本稿刷新。运行中用 3 秒轮询兜底，列表跟踪活跃任务，详情只轮询正在看的活跃记录，结束时刷新一次并停止轮询。切页、重开或刷新从服务端进度恢复，不补发任务。
- 抽屉会话内按博主、草稿、记录键保存折叠状态和阅读位置。每条记录初次三块展开，滚动起点为 0，取消首次挂载时因任务进行中自动滚到底部的行为。只在作者已进入创作过程末尾、距底部不超过 24 像素且该区展开时跟随新增步骤。其他情况保留位置并提示「有新消息」。折叠、普通轮询和无关字段变化不触发跟随。
- 区标题支持键盘激活和 `aria-expanded`，折叠时焦点留在标题。沿用抽屉过渡，减少动态效果时取消位移和滚动动画。切换不反复卸载编辑器。关闭、换稿、换博主或失权时清除对应阅读状态和过期内容。
- 同一条记录的来源筛选、材料明细和步骤展开状态随阅读位置保留。轮询更新时保留手动选择，切换记录后按各自状态恢复。原句定位和打开原文使用独立控件，避免点击时同时切换折叠状态。

### 5.5 开发时的验证顺序

| 检查范围 | 先准备的用例与通过条件 |
|---|---|
| 历史归属 | 在隔离库构造同稿两次生成、相同正文不同依据、另一博主同类记录，以及伪造父键。检查三块数据均属于选中记录，越权或失效时不回显 |
| 旧稿兼容 | 覆盖有头、无头、迁移重复、仅论点、仅来源、仅站内资料、未归属资料、手写稿和损坏字段。检查不丢失可读材料、不跨轮拼接、不重复计数 |
| 读接口 | 扩展 `backend/tests/test_r287_draft_history.py` 相关场景，对照旧视图逐字段验证来源和步骤。覆盖非法键、非法视图、部分渠道失败、未核实数量、危险链接和敏感文本。重复 GET 不新增任务、不写库、不外呼 |
| 前端 | 补充 `draft-history.test.tsx`、`generation-run-panels.test.tsx` 与抽屉交互用例。断言四个标签、三个默认展开区的顺序、独立折叠、快捷入口、切换竞态、失权清理、阅读位置与未保存内容保留 |
| 重点速览 | 比对编辑与 AI思考在浅色、深色及窄屏下的标签、字号、按钮、间距和动效。用 5 条候选、2 条入选、1 条引用验证默认只列 1 条，切换分别显示 2 条和 5 条且无额外请求。覆盖仅初稿引用、无引用、待核实、无搜索、材料重复和审稿未执行 |
| 原句与进度 | 覆盖唯一、重复、已修改、未保存、版本冲突、定位中切换记录。模拟任务事件和 3 秒轮询、刷新恢复、贴底与离底、展开补写。核对一次详情更新只请求一份组合数据 |
| 交付前 | 在隔离环境运行 `scripts/verify.sh` 和读接口冒烟。用合成数据点检桌面与窄屏、键盘操作、减少动态效果、快速切页与折叠无闪帧。使用网络记录确认回看无写请求、无额外计费调用 |

## 六、新增或修改表结构及逐字段描述

不新增或修改表、列、索引、约束和默认值。无需 Alembic 迁移、历史回填或启动时修表。三块展示内容临时从现有字段读取，`thinking`、`basis` 和 `record_key` 均为响应字段。折叠与阅读位置只存于抽屉会话，未归属资料入口也不写入数据库。

| 现有表 | 复用的字段及用途 |
|---|---|
| `drafts` | `id` 定位稿件，`creator_id` 校验博主，`status` 排除已删除稿，`title`、`cover_text`、`script` 核对当前稿，`quality` 提供旧稿资料 |
| `generation_runs` | `id`、`draft_id`、`creator_id` 确定一次生成。`created_at` 为时间，`status`、`stage` 为进度，`quality_passed` 为通过标记，`error` 仅辅助判断失败或中断。各 JSON 字段见第八节 |
| `draft_discussions` | `id`、`draft_id` 确定消息及稿件，`kind` 辨别讨论头和发言，`round` 为轮次，`actor` 为角色，`content` 为头信息或正文，`used_slot`、`vendor`、`model_id` 标识实际模型，`created_at` 为时间 |
| `background_tasks` | `id` 关联已记录的任务，`kind`、`payload` 用于校验任务类型和稿件，`status` 辅助识别已中断的讨论。不返回原始任务参数 |

## 七、新增或修改接口

只扩展既有读取接口。以下是开发后的约定，旧调用不传 `view` 时仍取 `discussion`。所有 GET 均无请求体。

| 方法及路径 | 请求及响应 | 异常与兼容性 |
|---|---|---|
| `GET /api/drafts/{draft_id}/history` | 路径为稿件正整数 ID。返回 `draft_id`、运行中的 `active_key` 或空值、按时间排序的 `items[]`。补足仅有未归属依据的 `snapshot` 项 | 空列表返回 200。无效 ID 返回 422，已删除或不存在返回 404，非当前博主返回 403 |
| `GET /api/drafts/{draft_id}/history/{record_key}?view=thinking` | 路径为稿件 ID 及编码后的记录键。新增视图返回 `{draft_id, record, view, data: {basis, sources, discussion}}`。三块均存在，缺失内容由各区状态或说明表达 | 非法键或视图返回 422，记录不属于本稿或不存在返回 404。稿件权限同列表。仍接受 `discussion`、`sources`、`revision`，不改原响应 |
| `GET /api/drafts/{draft_id}/history/{record_key}?view=revision` | 复用同一记录键。按需返回 `state`、`original_script`、`expanded_script`、`original_duration`、`expanded_duration` 和 `notice` | 无补写时隐藏按钮。读失败只重试补写详情，权限失效则清空整个历史区 |
| `GET /api/creators/current`、`GET /api/drafts/{draft_id}` | 前者取当前博主 `id`。后者在定位原句时重读当前稿件的 ID、标题、封面文案和正文 | 无当前博主、归属改变或无权访问时终止展示和定位。稿件不存在时提示不可用 |
| `GET /api/drafts/{draft_id}/generation-runs/latest` | 仍仅为编辑页提供最新运行及可执行操作。失败提示中的标签改为「AI思考」 | 无生成记录时返回 404，仍可查看旧讨论。禁止将最新响应合并进历史依据 |

`record` 与索引项共享 `record_key, kind, action, created_at, status, stage, current, quality_passed, reverted, has_revision, notice`。状态沿用 `queued, running, succeeded, needs_input, needs_review, failed, interrupted, unknown`，分别对应排队、进行中、完成、待补充、待修改、失败、中断和状态未记录。

| `data` 子对象 | 返回约定 |
|---|---|
| `basis` | `pitch, selected_angle, voice, edit_pair, origin, legacy` 为可空对象。`references, samples, author_assets, limitations, questions` 为数组。`notice` 为可空说明。`legacy` 只含旧稿论点、站内参考及偏离提示。字段映射见第八节 |
| `sources` | 沿用 `SourcesData` 的 `state, mode, complete, partial, reused_from, providers, counts, citation_state, items, notice`。临时缺少统计时数量为 `null` |
| `discussion` | 沿用 `DiscussionData` 的 `steps, rounds, rounds_done, configured, degraded, duration, notice`，每步沿用 `kind, status, round, created_at, actor, model_label, text, reused_from, review` |

既有来源和步骤分支与组合视图共用同一段服务层逻辑。空资料、单项字段格式损坏和生成任务失败均可返回 200，并在对应区域说明。认证失效按现有 401 流程处理。网络或服务错误提供只读重试，403、404 清除失效内容。写接口、事件协议及现有任务幂等键保持不变。

## 八、数据来源与原始字段明细

下表左列为现有落库字段和写入时机，右列为只读转换。`run` 指已校验归属的 `generation_runs` 行，`ev` 指其 `evidence_json`，`origin` 指 `run.input_context.origin`，`q` 指 `drafts.quality`。本次没有新增第三方调用，平台、模型、检索渠道和作者提供的内容均来自当时保存的记录。

### 8.1 创作依据

| 原始来源、落库字段和更新时间 | 展示字段、计算与缺失处理 |
|---|---|
| 作者指定讲法或构思模型选定后保存的 `ev.pitch.{source,text,question,answer,audience,stance,opening,development,payoff}`，`run.selected_angle_json.{title,promise}` | `basis.pitch` 和 `selected_angle` 展示讲法来源、文本、问答、观众、立场、开场、展开、收尾、角度和承诺。模型推测明确标识。缺失项不填造 |
| 选取本人表达样例时保存的 `ev.voice.mode`、`dimensions[].{label,source_id,quote,purpose}` | `voice` 展示模式、表达维度、作品或素材编号、例句及用途。忽略无效维度，不新查个人资料 |
| 选取本人作品时保存的 `ev.references[].{video_id,post_id,title,quote,focus,value,percentile,comparison_count,snapshot_date}` | `references` 展示作品标识、标题、参考原句、指标值、百分位、可比样本数和统计日。`finish_5s_rate`、`finish_rate` 乘 100 展示百分比，每千次播放新增关注或评论保持原值。缺失值不补 0 |
| 口播样本选取时保存的 `ev.samples[].{video_id,title,quote,scene,reason,start_char}` | `samples` 展示视频、标题、片段、场景和参考原因。有效起点加 1 显示为第几字。标题为空时用作品编号，没有合法编号不提供跳转 |
| 选择作者素材时保存的 `ev.author_assets[].{id,kind,content,evidence_refs[]}`，证据取 `video_id,quote` | `author_assets` 展示素材编号、类型、内容及对应作品原话。无引文时只显示素材内容 |
| 选取改稿示例及生成各阶段写入的 `ev.edit_pair.{before,after}`、`ev.limitations[]`、`ev.questions[]` | `edit_pair` 两侧齐全时并列显示。`limitations` 和 `questions` 分别显示材料限制和待作者补充的问题，空项跳过 |
| 作者由选题或复盘进入时保存的 `origin.{kind,angle,experiment}` 与 `origin.evidence.{title,reason,observation,quote,start_ms,end_ms,target_metric,limitations}` | `origin` 展示类型、讲法、待验证改动、标题、选题理由、观察、原话、指标和限制。起止毫秒均有效时除以 1000 展示秒数，否则省略时间段 |
| 选题建立时积累并随生成保存的 `origin.evidence.sources[].{kind,id,title,platform,date,url,heat,source_kind,creator_name}`、`quotes[].{idea_id,text,side}`、`author_refs[].{kind,id,text,video_id}` | 复用选题展示。按评论 ID 对应本人或同行观众原话。显示平台、日期、热度、出处和作者依据，链接须安全。缺失提示沿用选题组件，不计为本次联网引用 |
| 旧稿写初稿或讨论时保存的 `q.discussion_header_id`、`q.outlines[].{claim,support}`、`q.outline`、`q.station.author[].{kind,title,platform}`、`q.station.benchmark[].{title,blogger}`、`q.outline_drift` | `legacy` 展示论点、支撑、本人事例和对标参考。偏离时说明是初稿口径。按 5.2 节判定归属，缺少有效资料显示区内空态 |

### 8.2 联网搜索

| 原始来源、落库字段和更新时间 | 展示字段、计算与缺失处理 |
|---|---|
| 搜索启动、渠道返回或复用时保存的 `ev.search.{state,mode,complete,parent_run_id}`、`providers[].{provider,query,state,cached,raw_count,kept_count}`。旧讨论取头内 `search` | `state` 区分无需、禁用、检索中、失败、无结果、已过滤、有资料、未知。`mode` 区分实时、缓存、沿用、未知。展示渠道、关键词及原始和保留数量。部分失败标 `partial`，未存数量为空 |
| 检索与筛选时保存的 `search.candidates[].{id,title,url,site,date,provider,providers,summary}`、`selected[].{id,evidence_id,reason}` 和 `ev.online_sources[]` | `items` 返回安全标题、链接、站点、日期、渠道、摘要、选用理由及选用状态。只有入选清单时保留可确认条目，完整候选数未知 |
| 初稿或事实核验时保存的 `search.initial_cited_ids`、`run.draft_json.claims[].{field,text,evidence_ids}`、`run.attempts_json.stages.facts.status` 和末次 `run.reviews_json[].content_hash` | 程序计算 `citation_state`、`counts.{candidate,selected,cited}`、`items[].cited`、`quotes[].{field,text,location}`。字段限标题、封面文案和正文，未指定时沿用正文。初稿引用不能用于当前稿定位 |
| 旧稿生成或保留快照时写入的 `q.unassigned_search`，或无讨论头时的 `q.search_queries, online_sources, references, sources` | 分别用于搜索词、候选、入选、初稿引用。旧稿 `q.references` 与新版 `ev.references` 含义不同。未归属来源只进入独立快照，未知项不推断 |

### 8.3 过程、状态和阅读位置

| 原始来源、落库字段和更新时间 | 展示字段、计算与缺失处理 |
|---|---|
| 发起创作时保存的 `run.input_context.{review_only,retry,rework,parent_run_id}`，执行时更新的 `run.status, stage, quality_passed` | 程序按仅复核、重试、重新生成、首次生成的优先级判断动作。运行中显示当前阶段，失败或中断只提示已确认的结果 |
| 每步结束时保存的 `run.attempts_json.{composition_version,stages,write_count,expand_count,review_count}`、`run.angles_json[]`、`run.model_trace_json` | 识别历史流程和实际执行的材料、构思、写稿、补写、审稿阶段。读取步骤状态、备选讲法、`reused_from` 及模型厂商和名称。未记录实际模型时不以配置替代 |
| 生成与补写时保存的 `run.draft_json.{title,cover_text,script,duration,duration_revision}`，作者保存时更新的 `drafts.title, cover_text, script` | 以三字段摘要比较生成稿与当前稿得出 `current`，缺少完整文本为未知。显示字数、秒数、最低字数、缺口和是否达标。补写记录取 `state, original_script, expanded_script`，按原时长函数计算前后时长 |
| 每次审稿后保存的 `run.reviews_json[].{executed,logic_passed,hard_issues,issues,edits,watch,attraction_score,author_score}` 及各项引文 | `steps[].review` 展示执行情况、逻辑结论、问题、建议、维度和分数。沿用公开审稿字段过滤，无审稿记录不显示通过 |
| 旧讨论开始及推进时写入的 `draft_discussions.content` 头内 `creator_id,message_ids,entry,task_id,status,phase,rounds,rounds_done,gen,critic,degraded,reverted,content_hash`，发言字段见第六节。迁移时保存的 `run.attempts_json.legacy_discussions[]` | 计算记录类型、进度、轮次、模型、降级、回退和文本是否一致。任务确实匹配且已失败时标中断。无头、缺时间或缺发言时保留可确认内容和提示 |
| 作者点击与滚动时产生的记录键、展开状态、`scrollTop, scrollHeight, clientHeight` 和本地编辑状态 | 仅用于选择、定位和滚动跟随。首次查看从顶部展开，关闭抽屉后丢弃。刷新页面从服务端恢复运行状态 |
