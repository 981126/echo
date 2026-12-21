# R-286 灵感与选题生成至少一分钟的口播文案

2026-12-22 · M287 · [产品需求与验收](../requirements/R-286-one-minute-scripts.md) · 已完成开发

## 一、开发背景

灵感随手记和选题页最终都调用 `draft_flow.start_generation`。前者把随手记原文放入 `query_source`，后者传 `origin.kind=topic`。旧选题池接口只传题目。工作台、对话、复盘等入口也会走普通生成流程，看到题目、原文或 `source=ai` 都不足以判断是否要执行一分钟要求。

`creator_voice` 只建议通常写 250～380 字。`generation_pipeline` 目前在写稿后检查正文非空，随后进入独立审稿。`opening_pace` 用本人历史样本估计开头五秒，无法代替整篇验收。提词器默认每秒 4 字，但显示秒数向上取整，237～239 字都能显示 01:00。后端的 `core/transcript.py` 对空白和舍入的处理也不同。

本次是作者对 R-280 字数规则确认的特例。仅指定入口整篇写稿时，正文不够 240 字允许多调用一次写稿模型。R-284 的取材、开头、主张核验、独立审稿和作者手改保护继续有效。

## 二、涉及的技术

- FastAPI 接收原有请求，`api/inspiration.py`、`api/drafts.py`、`api/platform.py` 确定入口，`services/draft_flow.py` 创建或继承写稿要求并提交 `generate_draft` 后台任务。
- `generation_pipeline.py` 负责计数、保存初稿、补写、核验和结果提交。`creator_voice.py` 组织写稿材料，`generation_validators.py` 复算达标条件。沿用现有模型路由、提示词版本和预算。
- SQLAlchemy、PostgreSQL 保存 `generation_runs` 与草稿版本。沿用 `background_tasks`、`draft_status`、现有任务事件与轮询。
- React、TypeScript 复用提词器的 `promptText` 和 `spokenCharCount`。灵感、选题、工作台和专注写作使用相同口径。用 pytest、Vitest 和浏览器验证。

## 三、开发流程图

```mermaid
flowchart TD
    A[先用假模型复现短稿被当作完成] --> B[为计数和各生成入口编写边界测试]
    B --> C[在生成记录保存入口和最低字数]
    C --> D[写稿后计数并保存短稿]
    D --> E[实现单次补写与中断保护]
    E --> F[将最终正文送审并复算通过条件]
    F --> G[接入进度、缺口、候选预览和手改保护]
    G --> H[核对调用次数、版本、重试、刷新与并发编辑]
    H --> I[运行完整门禁及桌面和手机点检]
```

## 四、数据流转图

```mermaid
flowchart TD
    A[灵感或选题的已核实来源] --> B[创建草稿和带时长要求的生成记录]
    B --> C[原有取材和写稿]
    C --> D{有可读正文吗}
    D -->|缺材料或无效| E[待补信息或写稿失败]
    D -->|有| F{正文至少 240 字吗}
    F -->|是| G[按最终正文生成五秒估读和哈希]
    F -->|否| H[先保存初稿并占用一次补写机会]
    H --> I{补写结果}
    I -->|达标| G
    I -->|仍短或缺事实| J[保留初稿和已返回的候选，待补充]
    I -->|异常或中断| K[保留初稿并显示失败]
    G --> L[仅审最终稿，核对事实和质量]
    L --> M[校验草稿归属、版本和本次记录]
    J --> M
    K --> M
    M --> N[安全回填或只供预览，通知并刷新状态]
```

## 五、实现细节

### 5.1 确定适用范围

1. 由服务端根据入口写入 `input_context.duration_rule`。灵感用 `inspiration`，新版选题用 `topic`，旧选题池用 `topic_pool`。只在成功校验来源后记录，客户端不能自行设置或关闭门槛。保留原有 `origin` 的 `topic/review` 契约，无须把灵感伪装成选题卡。
2. 灵感按 `note_id` 核对当前主博主和记录归属。沿用现有提炼流程，模型不可用时允许使用原文截取的题目，文字为空则拒绝。只有成功入队后才把随手记标为已用并关联草稿。选题的 `task:任务号:序号`、`hot:编号`、`comment:编号` 交给 `resolve_topic_source` 核验，保留作者选定的角度。旧池按该条灵感原有可见范围核验，禁止从别的主博主名下取用。
3. `start_rework` 在创建子记录时显式继承父记录的 `duration_rule`，包括重新生成、换角度、补充、重试和仅复核。历史记录没有此字段就保持原行为。重新写整稿可以有一次新的补写机会。只检查现稿、重试独审、恢复页面及读取历史不会触发补写。
4. 不改变提炼标题、选题推荐、复盘采用、每日任务、直接输入题目、对话、洗稿、局部编辑的原始规则。`composition_version` 继续使用原有 R-284 等值，避免破坏旧稿复核、作者建议和撤销逻辑。

### 5.2 计数、显示和边界

- 仅处理 `script`。前端使用 `spokenCharCount(promptText(script))`。后端按 `frontend_v2/src/pages/prompter/prompter-text.ts` 的顺序实现同等纯文本转换，并用同一组样例核对。去除 Markdown 定界符、排版前缀、水平线、表格分隔行、代码围栏、HTML 标签、链接目标和空白，保留显示文字、图片替代文字、表格单元格内容、正常标点。按现有 JavaScript 字符串长度对齐，含表情与扩展字符的样例需跨端一致。标题字段、标签、封面和来源数据不得拼入。
- 设计数为 `n`。`seconds=n/4`，`missing_chars=max(0,240-n)`，`met=n>=240`。使用计数判断，禁止先取整或相信模型自报字数。空白、只有排版标记、任务占位文本都没有有效正文。只有缺料问题走 `needs_input`，无有效输出走写稿错误，不消耗补写次数。
- 编辑区用当前输入即时计算，生成记录用该次持久化正文计算，两者有差异时明确标出版本。展示沿用分秒格式，但当向上取整会把不足 60 秒显示为 01:00 时，改用真实秒数，例如 239 字显示 59.75 秒。专注写作和默认提词速度的总时长也避免这一误报。自定义提词速度只影响播放，不改变写稿门槛。
- 280～380 字是写稿建议，不增加最高字数或另一个通过条件。沿用本人语速的前五秒质量检查，不以整篇默认语速重算它。

### 5.3 只补写一次

1. 在 `writing_message` 生成的本次写稿请求中附加篇幅目标与事实约束，避免只改默认提示词而被库内启用版本覆盖。首稿返回后立即计数。达标按原流程审稿，`expand_count=0`。
2. 首稿为 1～239 字时，在调用补写模型之前，以短事务锁定并重读当前生成记录。校验运行仍有效、草稿可写、未被更新任务接管、`expand_count=0`。保存原文、字数和正文哈希，记录写稿已完成，设置 `stage=expand`、`duration_revision.state=running`、`expand_count=1` 后提交。写入「正在补写」进度。重复消费不能再次占用。进程中断由现有启动清理流程标记失败，不重放调用。
3. 补写复用写稿模型、本次已核实的材料、选定讲法与禁区，传入首稿和缺口。按下列顺序选择能支撑原题的新增信息。先补原稿没有讲清的关键动作与依据，再补原有材料能证明的细节，仍不足可给明确标为假设的示例。禁止复述段落凑字、编造数字、亲历或新来源。缺少必要事实时返回一个具体问题。输出完整新正文，不能把首稿和新稿直接拼接。
4. `_call_model` 对 `expand` 走与 `writing` 相同的纯文本或缺料问题解析，写入独立模型记录。复用 `creator_voice` 与写稿预算，补写禁用自动重试和额外模型兜底。只补正文，不重复提炼、选题、取材、联网、构思。按现有流程，有指定讲法时通常写稿和审稿各一次，未指定讲法时可能增加一次构思。上述次数不含灵感提题或必要检索，篇幅最多多用一次写稿调用。
5. 补写达标后，`draft_json.script` 改为最终稿并重算统计。独审请求只传最终稿的标题、封面、正文、平台文案以及原任务和事实依据。现有流程会序列化整份 `data`，必须排除 `duration_revision` 等留痕，防止初稿混入审稿。重算五秒估读、正文哈希、内容哈希、主张及其证据定位。沿用 R-284 的禁区、事实、作者感、兑现和开头检查，任何一项不通过都不能仅凭长度判成功。
6. `compute_quality_passed` 对有规则的记录从实际送审正文再次计数。要求正文达标、哈希和独审匹配、原有检查全部通过。若使用补写，要求本次写稿和补写均有完成记录、模型可追溯、补写次数为 1，且送审文本与补写结果一致。仅复核和重试审稿沿用已核验的写稿父记录，不要求再有写稿调用。

### 5.4 结果、重试与并发保护

| 实际结果 | 生成记录与页面 | 后续行为 |
|---|---|---|
| 首稿或补写稿达标 | 保存最终稿并进入 `review`，沿用原有质量判定 | 审核通过才为 `succeeded`。质量问题仍为 `needs_review` |
| 补写后仍短 | `state=too_short`，`status=needs_input`，显示「待补充」和缺口 | 保留首稿为本次可编辑或可预览的稿件，补写稿另存。未达标不送独审，不发完成通知 |
| 补写只返回缺料问题 | `state=needs_input`，问题放入 `evidence_json.questions` | 显示当前问题及「补充并重试」。不把问题当作正文 |
| 补写异常、超时、格式错误或重启 | `state=failed/interrupted`，生成记录为 `failed`，保留阶段 `expand` 和原文 | 给简明失败原因，允许作者明确重新生成。重启后从已保存初稿恢复预览。不能只返回失败字典让后台发成功通知 |
| 审稿中断 | `status=failed, stage=review`，保留待审的最终正文与来源 | 「重试审稿」复用原正文和材料，只补审。若原稿已被改动，不覆盖新内容 |
| 仅复核一篇手动剪短的稿件 | 仅审当前正文，显示审稿意见和时长缺口，`quality_passed=false` | 不生成替代稿，不写回旧版本，不自动补写 |
| 草稿被修改、删除或已有更新任务 | 重新检查 `creator_id、draft_id、base_version、base_hash` 和最新运行 ID | 变动时不覆盖、不清除新任务状态。可见且归属匹配的候选可预览，已删除或无权访问则停止展示 |

- 落稿前复用 `finish` 的加锁与版本比较。首次生成只有占位稿时，短稿待补充或补写失败可回填初稿供编辑，并明确未经审稿。重启中断若仅保存了候选，提供只读预览和复制。已有正文时保留原稿，扩展 `candidate` 的返回条件以覆盖带有效短稿的 `needs_input`。仅传预览所需字段，不能连带返回两份留痕。
- 写入编辑区的 AI 稿按原规则同步 `drafts.original_script` 和 `draft_versions.source=ai_generate`。补写前后的内部候选只随生成记录保存。保留并发手改、旧版本和已经确认的反馈，自动补写不计作人工采用或手改样本。
- `needs_input` 在后台任务层可以是 `done`，业务仍为待补充。卡片、抽屉、通知和任务详情以生成记录判定。`draft_status` 的旧 `failed` 展示通道须识别待补充提示，不显示为中断。技术异常持久化必要数据后通过原任务异常路径通知。
- 创建任务时按钮显示「提交中」，灵感提题沿用已有请求，尚未得到任务 ID 时只显示本次请求状态。入队后按草稿 ID 和运行 ID 恢复，沿用任务事件和轮询。阶段切换局部更新文案与加载图标，保留文本、选区和滚动，不因轮询重挂编辑器。终态停止轮询并刷新卡片和抽屉，旧请求晚到不覆盖当前稿。

### 5.5 验证计划

- 先写失败用例。用同一批纯文本、Markdown、表格、链接、表情和换行样例对照前后端。核对空稿、1、200、236、237、238、239、240、241、280、380、381 字。短稿不得因格式、标题或取整越过门槛。
- 用假模型记录实际调用。覆盖 `239→240`、`220→235`、缺事实、超时、返回空、首稿已达标、补写达标却事实不通过、仅复核、审稿失败后重试。断言每次整稿自动补写不超过一次，补写后只审最终稿，旧句不再出现在新稿引用里。
- 覆盖三个入口、任务来源失效、账号切换、同稿并发编辑、进程重启、失败后人工重新发起和新旧稿共存。模拟其他入口返回短稿，验证原有行为与模型调用数不变。
- 桌面和手机点检提交、待补充、切页恢复、断网重连、只读预览和恢复编辑。完成开发后运行 `scripts/verify.sh`、接口冒烟和前端交互检查。

## 六、新增或修改表结构及逐字段描述

不新增表、列或索引，不回填旧记录。以下是既有文本列的 JSON 内容及原字段使用约定。新键缺失时，旧记录沿用原语义。

| 表与字段 | 字段说明及空值处理 |
|---|---|
| `generation_runs.input_context.duration_rule` | 对象。`entry` 为 `inspiration/topic/topic_pool`，`source_id` 为已核实的原始编号字符串，`min_chars=240`、`chars_per_second=4` 为本次固定标准。无对象不启用 |
| `generation_runs.draft_json.duration` | `chars` 为本次保留正文的字数，`seconds` 为未取整秒数，`min_chars` 为门槛，`missing_chars` 为非负缺口，`met` 为是否达标。没有可读正文时不填 |
| `generation_runs.draft_json.duration_revision` | 仅补写时存在。`original_script` 为补写前的完整初稿，`expanded_script` 为模型实际返回的补写全文，无可读结果时为空。`state` 取 `running、accepted、too_short、needs_input、failed、interrupted`，其中 `accepted` 仅表示已选为送审稿。两稿字数用同一算法分别计算 |
| `generation_runs.attempts_json` | `expand_count` 为实际占用的补写机会，缺失取 0。`stages.expand.status` 记录阶段结果，完成时写 `completed_at`。保留 `write_count、review_count、revision_count、composition_version` 原义 |
| `generation_runs.model_trace_json.expand` | 与写稿一致，`used_slot` 为实际槽位，`vendor` 为供应商，`model` 为实际型号，`prompt_key、prompt_version` 为提示词与版本。缺失不猜测，不替换 `writing` |
| `generation_runs.stage、status、quality_passed、error` | 新进行阶段 `expand`，沿用原有业务状态。未达到要求时通过标记为假，原因保存可展示的提示。保留原有终态 `done` 阶段，结合补写记录判断走过的步骤 |
| `generation_runs.draft_json.script、final_script_hash、reviews_json` | 分别保存本次选定的正文、正文校验值与真实审稿结果。没有执行审稿时不构造审稿意见 |
| `drafts.quality.duration` | 仅在回填对应稿件时复制轻量时长统计，用原有 `run_id、content_hash` 对照。内容已改则按当前文本重算，历史结果标明对应旧版 |

## 七、新增或修改接口

不新增写接口。以下均沿用访问令牌和当前主博主归属校验。参数结构错误返回 422。后台失败通过任务及草稿状态反馈。

| 方法与路径 | 请求 | 响应和变化 | 错误 |
|---|---|---|---|
| `POST /api/inspiration/{note_id}/develop` | 随手记 ID，无请求体 | `{task_id,draft_id,run_id,topic}`，在服务端标记灵感入口 | 400 内容为空或缺主博主，404 记录不可用，409 提炼时已切换主博主 |
| `POST /api/drafts/generate-async` | `topic`、可选 `query_source`、`origin`。选题传 `{kind:"topic",source_id,angle}` | `{task_id,draft_id,run_id}`，仅通过核验的选题入口启用 | 400 题目为空，404 来源不存在，409 来源失效或未就绪，422 来源格式错误 |
| `POST /api/platform/topic-pool/{idea_id}/generate` | 灵感行 ID，无请求体 | `{ok,task_id,draft_id,run_id}`，记录旧池入口 | 404 记录不可用，400 缺有效题目或主博主，409 来源失效或主博主切换 |
| `POST /api/drafts/{draft_id}/rework` | 空对象为重新生成。`angle_id、supplement、retry:true、review_only:true` 互斥 | `{task_id,run_id,message}`，继承本稿要求。补写失败后的普通重试按新一轮整稿处理，按钮明确显示「重新生成」 | 400 空补充，403 越权，404 草稿不存在，409 运行中或不可重试，422 动作冲突、角度无效 |
| `GET /api/drafts/{draft_id}/generation-runs/latest` | 草稿 ID | 沿用 `run_id、status、stage、stage_label、current、quality_passed、candidate、error`，增加是否适用一分钟要求的 `duration_required`、可空 `duration` 与 `expand_state`。`stage=expand` 显示「正在补写」。不返回补写全文或内部请求 | 403 越权，404 无草稿或无生成记录 |
| `GET /api/drafts/{draft_id}/debate-status` | 草稿 ID | 沿用 `state、kind、phase、note`，补写时 `phase=expand`，未执行时允许为空 | 403 越权，404 草稿不可见 |
| `GET /api/drafts`、`GET /api/drafts/{draft_id}` | 原列表筛选或草稿 ID | 沿用列表和详情的 `debate、quality`，有适用数据时附 `quality.duration`，不带补写全文 | 列表可空，详情 403 越权或 404 不存在 |

## 八、数据来源与原始字段明细

| 来源 | 原始字段 | 落库、用途、时机与缺失处理 |
|---|---|---|
| 作者随手记和题目提炼 | `inspiration_notes.id、creator_id、text`，提炼返回的题目 | 入队时写 `generation_runs.topic、input_context.query_source、duration_rule`，关联 `inspiration_notes.draft_id`。提炼失败沿用原文前 80 字，无文字不生成 |
| 作者选题和任务推荐 | `topic、origin.kind、source_id、angle`，`background_tasks.kind、status、payload.owner_id、result.owner_id` 及结果的 `items` 或 `clusters` 中的 `sources、quotes、author_refs` | 入队前核对任务已完成、主博主与卡片位置。题目写 `generation_runs.topic`，保留 `input_context.origin` 及核验后的 `origin.evidence`。任务缺失、未完成或卡片已失效则提示刷新 |
| 热榜、评论与旧选题池 | `hot_topics.id、title、platform、topic_date、raw`，`topic_ideas.id、title、source、creator_id、post_id、snapshot_date` 和关联作品的归属 | 新版由现有选题服务重读事实，核验后存入上述依据。旧池沿用可见行的题目与编号，入队后标记 `topic_ideas.used`，不伪造角度。失效来源不进入写稿 |
| 作者重新生成、补充或复核 | 请求的 `angle_id、supplement、retry、review_only`，同一草稿上一次的 `id、input_context.duration_rule` | 子记录建立时写 `input_context.parent_run_id` 并复制原要求，保留实际动作。旧记录没有要求就不添加，复核或重试审稿只复用核验过的稿件 |
| 写稿、补写模型 | 启用的 `creator_voice`、本次取材、讲法、正文或 `questions[0]`、实际模型标识 | 写入 `draft_json.script、duration_revision、evidence_json.questions、model_trace_json`。无调用无记录。空响应或接口异常保留已取得的正文 |
| 本地计数与版本判断 | 当前 `script`、`drafts.version`、正文及内容哈希、最新生成 ID | 写入 `duration`、`final_script_hash` 和原有版本保护字段。在写稿、补写、审稿及回填前复算。编辑中的计数只在前端显示 |
| 独立审稿 | `logic_passed、hard_issues、watch、claims、edits` 和模型标识 | 按本次最终正文写入 `reviews_json、draft_json.claims、model_trace_json.review`。只保存实际返回且通过结构校验的结果，缺证据不判通过 |
| 现有任务与通知 | `background_tasks.id、kind、payload.draft_id、payload.run_id、status、note`，`app_kv` 的 `draft_ai:{draft_id}` | 各阶段更新进度，结束时清理运行提示或保留可操作的失败信息。状态缺失时重读生成记录，不重新提交 |
