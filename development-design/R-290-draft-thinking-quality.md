# R-290 脚本工作台「AI思考」末尾展示质量检查开发设计

2026-12-22 · M291 · 已实现 · [对应需求](../requirements/R-290-draft-thinking-quality.md)

## 一、开发背景

R-289 已用 `view=thinking` 一次读取所选记录的依据、来源和过程。现在编辑页 `GenerationRunPanels` 的「质量检查」依赖最新生成记录，时间线的独立审稿又渲染了部分相同的内容。直接将编辑页组件放到历史详情下面，会把最近一次的开场提示、评分和可写按钮带给其他轮次。

R-290 将完整报告放在「AI思考」第四区，复用选中记录已返回的审稿步骤。最新生成接口继续用于核对当前稿操作资格。保留旧版脚本体检、生成自检、讨论和版本流程，不改变评分、写稿、补写、联网检索或审稿触发规则。

## 二、涉及的技术

| 层次 | 涉及位置和职责 |
|---|---|
| React 与 TypeScript | `frontend_v2/src/pages/drafts/draft-history.tsx` 在 `ReadingArea` 中追加第四个 `Section`。`history.ts` 描述新增的只读字段。`history-reading.ts` 沿用各记录的阅读状态 |
| 质量展示 | 从 `generation-run-panels.tsx` 移出质量面板。将 `history-discussion.tsx` 现有审稿明细整合到单一报告组件，时间线只保留步骤摘要。编辑页仍负责可执行操作和版本同步 |
| 状态与交互 | `edit-drawer.tsx` 继续持有编辑内容、最新运行、冲突、采用和撤销状态。沿用 TanStack Query、任务事件、Framer Motion、Tiptap 选区和项目现有组件 |
| FastAPI、SQLAlchemy | `backend/app/services/draft_history.py` 复用 `visible_draft`、`history_detail`、`_review`、`history_safety`。`review_edit.py` 继续判定可采用的建议、保存版本和撤销。路由与写入协议保持兼容 |

## 三、开发流程图

```mermaid
flowchart TD
    A[进入 AI思考或切换记录] --> B[核对博主和稿件并读取所选记录]
    B --> C{读取结果}
    C -->|不可见| D[清除失效内容]
    C -->|读取失败| E[只读重试]
    E --> B
    C -->|有记录| F[创作依据]
    F --> G[联网搜索]
    G --> H[AI 创作过程及审稿摘要]
    H --> I[质量检查]
    I --> J{本次审稿状态}
    J -->|运行中| K[显示进度并跟随现有任务更新]
    K --> B
    J -->|未执行或缺失| L[说明原因并保留其他内容]
    J -->|已记录| M[显示当次报告]
    M --> N{本次末审与最新可编辑稿匹配}
    N -->|否| O[只读回看]
    N -->|是| P[按资格提供定位或采用]
    P --> Q[定位回编辑页或同步采用后的正文与版本]
```

## 四、数据流转图

```mermaid
flowchart LR
    A[当前博主和 draft_id] --> B[历史记录索引]
    B --> C[所选 record_key]
    C --> D[thinking 详情]
    E[同轮 reviews_json 和 attempts_json] --> D
    D --> F[时间线的步骤与简短结论]
    D --> G[最后一区的完整报告]
    H[最近生成记录与修改权限] --> I[核对运行编号、版本和建议]
    G --> I
    J[本地编辑状态和已保存正文] --> I
    I -->|只读或不匹配| K[显示报告及受限原因]
    I -->|定位| L[切到编辑页并选中原句]
    I -->|作者明确采用| M[复用 review-edit]
    M --> N[当前正文、版本留底和操作回执]
    N --> O[更新编辑器并重读当前状态]
    O --> H
    O --> B
```

## 五、实现细节

### 5.1 单栏排版与信息分工

1. 保持顶层「编辑」「AI思考」「正文对比」「版本」。复用现有记录选择器、阅读容器和 `Section`，固定顺序为**创作依据 → 联网搜索 → AI 创作过程 → 质量检查**。四区首次默认展开，第四区折叠键为 `quality`，与其余三区互不影响。没有历史条目的手写稿继续使用 R-289 的整页空态。
2. 第四区用现有 `ShieldCheck` 图标和标题右侧结论。正文依次展示总体结论及评分、前 5 秒估读、观看维度、内容核对、问题及改句。沿用 `Badge`、`Button`、`ThinkingDots`、主题变量、等宽数字、提示色、细分隔线和 `softIn`。窄屏行内换行，保留键盘焦点、`aria-expanded` 和减少动态效果支持。
3. 独立审稿步骤保留模型、时间、执行状态和短结论，删除重复渲染的评分、问题和建议正文。旧版 `critique`、`revise` 等发言保持原内容。一次运行有多份结构化报告时，默认展示末次结果，较早的报告按原步骤顺序列在第四区，点开只读。无法确认末次报告时不可将上一轮当作最后结论。
4. 编辑页删除原「质量检查」显示块和仅为其准备的重复渲染。保留「查看AI思考」、补充、预览候选、换角度、重新生成、复核、撤销、改稿冲突提示，以及旧版「脚本体检」「生成自检」。编辑器继续保持挂载，历史选择不改变编辑页的操作目标。

### 5.2 数据归属与结果判定

- 沿用 `owner + draft_id + record_key + view` 隔离查询和阅读状态。校验当前可见稿、记录键及响应视图。新稿按同博主、同稿件的 `generation:<run_id>` 读取。旧讨论、迁移消息、孤立消息和未归属资料沿用原归属规则。不能凭时间接近、正文一致或列表位置关联最新运行。
- `data.discussion.steps` 已包含公开审稿对象。新增的 `data.quality` 只提供末审所在步骤、开场检查和建议原始下标，避免重复传输整份报告。序号在当前响应内从 0 开始计算。服务端以原始 `reviews_json` 末项为准，只有它是有效对象时才指向相应的审稿步骤。缺失、已过滤、越界或步骤类型不符时按缺失处理。
- 将 `public_latest` 中开场预览和提醒的清理逻辑复用于所选运行的 `attempts_json.stages.opening_check`。只有该轮有记录时才展示。来源、模型和审稿对象分别沿用该轮公开字段，禁止返回原始提示词、密钥、模型内部推理或供应商错误正文。
- `record.current` 只代表标题、封面文案、正文与已保存稿一致。多次生成可能同时一致。历史报告的当时结论与当前稿可否操作分开判断。版本变动、已采用、已撤销或待复核时，即使文本恢复一致，也不得把旧结论当作当前稿的通过标记。

| 判断条件，按从上到下的优先级 | 质量区表现 |
|---|---|
| 所选任务排队或运行中 | 显示实际阶段，审稿阶段显示检查中。已保存的中间结果只供阅读 |
| 失败、中断或待补充 | 显示对应状态及安全提示。仍保留本轮已产出的可读内容，不显示本轮已通过 |
| 末次审稿明确未执行、没有报告或执行状态缺失 | 分别显示未执行评审、未记录报告或状态未记录。只有一条审稿步骤占位也不能推断通过 |
| 已执行，状态为 `needs_review` 或逻辑与事实明确失败 | 显示待修改或未通过，列出已记录的问题和建议 |
| 末审已执行、步骤完成、运行成功且 `record.quality_passed=true`，逻辑与事实未明确失败 | 展示该次质量通过。历史或已变更稿加上「当时结果」或「当前稿需复核」说明 |
| 其他情况 | 仅展示已有结论。无可靠结论时提示未记录，禁止按分数推算是否通过 |

评分沿用已有 1 至 5 分范围，仅接受有效数值，排除布尔值、空值和越界值。维度按 `first5 → hold → follow → response` 排列，缺失单项省略。开场估读只用已有字数、片段和样本数，有效样本数大于 0 时显示样本依据，否则显示粗估。硬问题优先于一般问题，建议保留当次存储顺序。

### 5.3 定位、采用和撤销

**共同前提**是当前博主仍可查看同一草稿、选中键等于 `generation:<latest.run_id>`、所看的报告为该轮末审、当前内容和版本仍匹配，且未发生未保存修改、冲突或并发写入。历史轮次和早先的审稿报告只读。无权时清空详情，无法确认权限时仅保留可读部分。

| 动作 | 输入、校验和结果 |
|---|---|
| 定位原句 | 取所选报告的原句，重读对应记录和已保存稿并核对当前运行。复用 R-289 正文选区映射，要求原句非空且在正文和编辑器映射中唯一。成功才切到编辑页、选中并滚动到原句。跨格式、重复、原句缺失或切换中无法确认时留在原处提示。定位不要求它是联网引用 |
| 采用这处 | 复用 `reviewEdit`，以最新运行的 `current`、`can_apply_edit`、版本、摘要和修订标识为准，按末审建议的原始下标提交。发送中禁用重复操作，应用成功后同步正文、修订标识、版本列表和最新运行，返回编辑页提示需复核 |
| 仅替换这句 | 保留旧流程在匹配当前稿时的本地替换及原保存方式。必须原句唯一、替换非空且未发生冲突。不得把旧流程的本地替换作为新版采用失败后的降级方式 |
| 撤销 | 继续从编辑页调用相同写接口，使用服务端返回的有效 `undo_version_id`。采用后 `current=false` 属正常状态，不能据此把撤销按钮一同禁用。撤销后重新取最新状态，保留需复核标记 |

新版采用严格遵循 `review_edit._resolve` 和 `_edits`。仅支持 `composition_version=R-284`、阶段 `done`、运行状态 `succeeded` 或 `needs_review`，且稿件未归档或删除、没有更新运行或进行中任务。审稿已执行、稿件归属、内容及正文摘要、原始版本和 `quality.run_id` 均需通过原有校验。

原始建议列表只考虑前两项，原句、替换和原因都必须是非空字符串。替换不能与原句相同，原句须在正文中唯一，替换不能引入原句中不存在的数字。`can_apply_edit` 表示存在可用建议，单项仍须校验。按原始列表枚举后再过滤，利用现有 `_edits` 的有效下标映射公开建议。被清理后文本有变化的建议只读。首项损坏、第二项有效时，第二项仍提交 `edit_index=1`，禁止将过滤后的行号当作写入下标。后端持锁复核，不信任客户端提供的展示顺序。

### 5.4 进度、异常与切换

- 沿用 `task.update` 和运行中每 3 秒轮询。读取第四区无需另发一次历史请求。切页或重开时读取已有任务，结束后刷新一次，停止轮询。不会因打开报告或采用建议自动执行复核。
- 继续在抽屉会话内按记录保存折叠、展开及阅读位置。时间线下方新增报告后，原来的容器底部已不等于时间线末尾。用时间线末尾作为新增步骤的定位目标。只在该区展开且作者已跟随至末尾 24 像素内时跟随更新。阅读依据、历史稿或质量报告时保持位置，点击「有新消息」回到过程末尾。
- 切换记录、稿件或博主时中止旧读取与定位。写请求返回后先核对抽屉会话、稿件和本地改动，避免把迟到的响应应用到另一篇稿或强制切走正在看的记录。修订成功时使本稿历史索引及相关详情失效，重新核对当前稿标记，保留历史结果。
- 纯读取错误只重试 GET。写入中断或响应缺失时复用现有幂等回执、修订标识和最新稿核对流程。已提交成功但刷新失败时明确提示已保存、待核对。遇到冲突保留本地手改，禁止静默重发一笔新操作。

### 5.5 开发验收

1. 先用抽屉回归用例验证旧页面仍有质量面板、时间线重复显示及新增第四区缺失。开发后断言四区顺序、首次展开、独立折叠、跨记录恢复、历史只读、原有编辑和旧稿体检入口均正常。
2. 隔离库构造同稿同文两轮、不同博主、多个审稿结果、末项损坏、仅旧讨论、运行中、未审稿和开场信息缺失等场景。核对选中轮次、分数边界、字段脱敏和旧视图兼容。重复 GET 不写库、不外呼。
3. 覆盖建议原始下标 0 和 1、前项无效、第三项越界、新增数字、重复原句、采用后撤销、撤销后待复核、双击重放、修订冲突和写后刷新失败。定位验证跨格式、切换中取消和保留未保存正文。
4. 隔离环境执行 `scripts/verify.sh`、接口冒烟及浏览器点检。检查浅色、深色、窄屏、键盘和减少动态效果，录制切换过程确认无空白闪帧。检查时间线新增步骤时不抢走第四区阅读位置。

## 六、新增或修改表结构及逐字段描述

不新增或修改表、列、索引和约束，无需迁移、回填或启动补列。`data.quality` 是组合详情的临时响应对象，与已有 `drafts.quality` 列分开。浏览报告不产生数据库写入。

| 现有表 | 涉及字段和原有用途 |
|---|---|
| `generation_runs` | `id, draft_id, creator_id` 确认归属。`status, stage, quality_passed` 保存进度和结果。`reviews_json, attempts_json, model_trace_json` 记录审稿、开场检查和实际模型。`draft_json, input_context, final_script_hash` 用于原文和版本校验 |
| `drafts` | `id, creator_id, status` 控制可见与可编辑范围。`title, cover_text, script` 用于核对内容。`version, edit_revision` 防并发覆盖。`quality` 保存当前稿的审稿关联及修改状态 |
| `draft_versions` | `id, draft_id, title, cover_text, script, tags, source, note, created_at` 记录版本归属、内容、来源、动作及时间。新版采用前留底，采用和撤销后仍按原规则保存版本 |
| `background_tasks, operation_receipts` | 复用任务的 `kind, status, payload` 判断是否忙碌。复用回执的 `operation_id, item_key, state, result_ref` 识别同一次写操作。前端不读取原始任务参数或回执内容 |

## 七、新增或修改接口

沿用现有路径，仅给 `thinking` 读取结果增加可选字段。下表说明本次涉及的读写契约，GET 均无请求体。

| 方法及路径 | 请求、响应和错误 |
|---|---|
| `GET /api/drafts/{draft_id}/history/{record_key}?view=thinking` | 路径为稿件 ID 和编码后的记录键。保留 `draft_id, record, view, data.basis, data.sources, data.discussion`。新增 `data.quality`，结构见下。非法键或视图返回 422，非当前博主 403，稿件或记录不存在 404。没有审稿资料返回 200 和空字段。`discussion, sources, revision` 旧视图保持原样 |
| `GET /api/drafts/{draft_id}/history` | 根据稿件 ID 取 `items, active_key, draft_id`，沿用原选择器。空列表返回 200，可见性和参数错误同上 |
| `GET /api/drafts/{draft_id}/generation-runs/latest` | 读取最新运行的 `run_id, draft_id, current, base_version, base_hash, can_apply_edit, undo_version_id, quality_passed` 等字段以校验操作。404 无最新运行时关闭可写操作，不影响可见旧稿阅读 |
| `GET /api/drafts/{draft_id}`、`GET /api/drafts/{draft_id}/versions` | 读取已保存稿的归属、标题、封面、正文、版本及修订标识，或获取版本列表。失权、删除时清除失效内容。修订后版本列表单独加载失败不改变写入结果 |
| `POST /api/drafts/{draft_id}/review-edit` | 保留 `Idempotency-Key` 和 `X-Expected-Draft-Revision`。请求含 `run_id, base_version, base_hash`，另传 `edit_index` 或 `undo_version_id` 二选一。成功返回 `script, version, version_id, hash, quality_passed=false, edit_revision`。沿用原有重放核对流程。无权 403，稿件或审稿不存在 404，版本冲突、失效或忙碌 409，字段非法 422 |

`data.quality` 的三个字段

| 字段 | 约定 |
|---|---|
| `review_step_index` | 可空整数，指向 `data.discussion.steps` 中本次最后一份审稿报告所在的步骤。若原始末项不可用则为空 |
| `opening_check` | 可空对象，含 `preview.{text,characters,sample_count}` 和 `warnings[].detail`。仅返回本轮可公开字段，缺少提醒时为空数组 |
| `edit_indices` | 与公开末审 `edits` 逐项对应的数组。结构上可采用的项保留原始下标 0 或 1，其余为 `null`。不授予写权限，最终仍由最新运行和服务端写入校验决定 |

缺少新增字段的旧响应仍能展示已记录的审稿内容，不能安全映射时只读。接口认证失效统一走原有 401 流程。无新增模型调用、搜索调用、写接口或事件类型。

## 八、数据来源与原始字段明细

下表用 `run` 指经归属校验选中的 `generation_runs` 记录，`review` 指其 `reviews_json` 中对应的审稿对象。所有模型产出均读取已有快照，作者查看时不刷新第三方数据。

| 来源、原始字段及保存时机 | 展示、判断与空值处理 |
|---|---|
| 生成任务创建及执行时写入 `run.id, draft_id, creator_id, stage, status, quality_passed` | 形成记录键和当前阶段，结论遵循 5.2。缺少通过证据时不显示通过 |
| 各阶段执行时写入 `run.model_trace_json` 的 `vendor, model, model_id` 及 `attempts_json.stages.*.completed_at` | 取公开步骤的 `model_label, created_at`。缺失则标明未记录，不用配置模型替代实际执行模型 |
| 开场检查时保存 `run.attempts_json.stages.opening_check.preview.{text,characters,sample_count}` 和 `warnings[].detail` | 程序清理文本和非负整数，得到同轮估读片段、字数、样本数和提示。坏项省略，不重新估读 |
| 审稿模型返回并保存的 `review.executed, logic_passed, attraction_score, author_score` | 分别说明是否执行、逻辑与事实结论、吸引力和作者感。沿用 `_review` 类型检查、范围过滤及空值处理 |
| 审稿时保存 `review.watch.{first5,hold,follow,response}` 下的 `score, reason, quote` | 显示各维度评分、理由和对应原句。缺少合规分数时省略该项，缺少原句时不显示定位 |
| 审稿时保存 `review.promise_quote, payoff_quote, angle_quote, experiment_quote, answer_quote` | 对应开头承诺、正文兑现、指定讲法、复盘实验和回应追问。空值省略，不能确认归属的引文不提供定位 |
| 审稿时保存 `review.hard_issues[], issues[]` 的 `dimension, problem, quote, fix`，`edits[]` 的 `quote, replacement, reason` | 显示问题维度、描述、原句、修复建议以及改写前后和理由。`review_step_index, edit_indices` 在读取时计算，不单独落库。缺失建议或原始位置不可核对时禁用采用 |
| 生成、审稿及作者保存时留下的 `run.input_context.base_version, attempts_json.composition_version, draft_json.script, final_script_hash`，`review.script_hash, content_hash`，`drafts.quality.run_id, content_hash, changed` | 沿用原校验产生最新运行的 `current, can_apply_edit, base_hash, base_version, undo_version_id`。任一关键证据缺失时不放宽权限 |
| 作者输入和保存后的 `drafts.title, cover_text, script, version, edit_revision`，编辑器本地选区、未保存和冲突状态 | 定位时比较正文及唯一位置。版本或本地内容变化时保留作者改动。抽屉折叠、选区和阅读位置不写库 |
| 作者主动采用或撤销时由现有写流程更新 `drafts.script, version, edit_revision, quality` 并写入 `draft_versions` | 修订后 `changed=true`，`passed, quality_passed, review_executed` 清为假。重新读取后显示待复核。原生成记录及历史审稿结果不变 |
