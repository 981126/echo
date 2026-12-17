# R-283 开发设计 · 口播构思、正文和审稿分开

2026-12-17 · 已确认开发。继承 R-279、R-280 的来源、授权、任务与发布约束。本文只描述拟议变更。

## 一、开发背景

写手同时填开场、正文、角度、四个分数、提纲、平台文案和主张。即使正文有用，角度和提纲缺字段也可能让正文无法复核。把表填短仍不能解决切口普通、追问落空和亲历捏造。

同题《面试怎么自我介绍》做了 30 次短请求。主对照中每轮由 Flash 独立构思一次，再写五篇，两轮共 12 次。参考材料只有另两条已发布口播的片段，未提供同题旧答案。写稿温度 0.85，关闭推理。两型号配对时输入摘要相同。三个 AI 评阅角色打乱顺序，按开头、中段、作者口吻、可用性、共鸣和可信度给出完整名次。两篇、三份排名取六个名次的算术平均，越小越靠前。

| 写法 | 两轮匿名编号 | 平均名次 |
|---|---|---|
| Flash 只给题目和基本要求 | 4、8 | 6.50 |
| Flash 加本人原话 | 10、2 | 4.00 |
| Flash 加原话和独立构思 | 3、1 | 8.00 |
| Pro 加本人原话 | 5、6 | 7.17 |
| Pro 加原话和相同构思 | 7、9 | 1.83 |

其余 18 次探索现场细节、受众、针对初稿重写与精简 JSON，不计入对照。共 13,241 个输入、7,870 个输出 token，以本次响应记录为准。Pro 在有构思时排名靠前，但其中一篇虚构业绩。Flash 在同一构思上也可能放大错误。Flash 直接写的平均名次 4.00，拿到构思后为 8.00。没有测试 Pro 自行构思再写，单题不能证实稳定增益。不能把生成的场景当事实，不静默切换账号的模型，不做自动多轮重写。上线前仍需换题验证。

## 二、涉及的技术

FastAPI、SQLAlchemy、现有后台任务与 PostgreSQL 文本 JSON。复用 author_samples、script_references、generation_pipeline、generation_validators、opening_checks、draft_flow、prompt_catalog 与 llm_router。前端沿用 React 工作台、草稿抽屉、任务轮询、候选预览和折叠动画。无新服务、二进制媒体上传、向量库或预算页面。

## 三、开发流程图

```mermaid
flowchart TD
    A[验证作者、草稿、来源和操作] --> B{复核或只重试审稿}
    B -->|是| C[核对真实写稿记录和父链]
    C -->|有效| H[按待审版本独立取证]
    C -->|无效| X[保留原稿并说明无法复核]
    B -->|否| D[本地筛选原话、事实与限制]
    D --> E{已经指定讲法}
    E -->|是| G[只写口播]
    E -->|否| F[短构思]
    F -->|缺关键证据| I[等待补充]
    F -->|有讲法| G
    G --> J[保存正文、版本摘要和调用凭据]
    J --> H
    H --> K{来源、原句、五秒与质量检查}
    K -->|存疑| L[待核实并保留稿件]
    K -->|全通过| M[检查并发后更新或保留候选]
    H -->|服务失败| N[保留正文，允许只重试审稿]
```

## 四、数据流转图

```mermaid
flowchart LR
    A[题目、补充、选题或复盘要求] --> D[本次任务快照]
    B[本人转写、人设和手改] --> D
    C[已确认资产和有效外部来源] --> D
    D --> E[构思或指定讲法]
    E --> F[写手收到短任务与原话]
    F --> G[正文及其哈希]
    D --> H[独立审稿]
    G --> H
    H --> I[本地核实主张与引句]
    I --> J[运行记录与草稿版本]
    J --> K[工作台和已有发布对照]
```

## 五、实现细节

### 5.1 本人声音、事实和指定任务

1. 仍按当前账号、草稿和来源归属过滤。原来源失效先返回错误。使用本次选题、作者补充、已选角度、来源要求和实验作为检索条件。明确的作者要求优先。编辑后的原稿和上次意见仅作写法参考。原始资料一律按数据处理。
2. 复用 R-280 本地窗口，校对稿优先，回退成片转写。排除广告、模拟转写、重复作品和空话段。保留作者指定范本顺序，非指定样本按相关度降序、是否近期重复、发布时间倒序、视频 ID 和起点升序，低于非指定最佳分一半的跳过。以连续双字集合相似度至少 0.75 去重。同作品只取一段。写手最多接收两个连续片段，合计不超过 520 字。优先保留有具体判断或接话的部分。无样本写明局限，不冒充已复刻口吻。本人手改只使用可追溯的最近一组对照。
3. 保留按账号、时长分组的历史表现依据，至少 5 条可比作品、百分位至少 75，分指标按匹配、百分位、发布时间、帖子 ID 降序取材。表现留在素材区，避免叠加四段相似台词。若样本不足，可按上述顺序从表现参考补齐，必须通过相同的本人、去重和长度规则。只读已有转写，不重传视频。盲评先统一隔离同题、同作品和近似副本，再准备样本、语速与派生材料。线上明确引用自己的旧作品仍受允许。
4. 只有已核实的经历资产和作者亲笔补充支撑本人亲历。外部事实只用可定位的 online 来源。参考表达、广告、历史数据、构思、旧稿与审稿建议都不能证明新事实。缺时效材料就限制结论，缺决定叙事真假的事实就提问。

### 5.2 调用分工

- 新普通稿在 attempts_json 保留 pipeline_version=R-280 和 watch_version=1，另加 composition_version=R-283。旧记录缺此值走原判定。注册独立的 creator_pitch、creator_spoken、creator_check 三个模板，启动补种，历史模板标清适用范围，保留用户改动和启用历史。写作、审稿沿用 author_pair 的真实槽位。构思沿用写作用途和授权，不指定供应商，不暗开 Pro、OpenAI 或失败换商。DeepSeek 的写稿纯文本请求与 JSON 一样遵守已设置的关闭推理标志，其他用途不受影响。
- 只有题目时增加一次短构思。输入精简题面、受众、作者立场、禁区和可用事实。最多请求 480 个输出 token，受现有配置的模型限制约束。返回 pitch 短讲法，question 是关键追问，answer 是可行的做法或判断依据。兼容只有讲法的模板。若本人事实不足，单独返回 questions。写手获得追问和建议答案，审稿方只收到追问并独立摘出 answer_quote。原句必须出自正文，不能用问题本身冒充答案，否则待修改。不得发明成绩和经历。观点题允许用代价和反例，经历题只按证据。空结果或坏结构标明构思失败，不悄悄重试。作者给了有效备选或来源明确指定讲法就跳过。普通完整生成最多构思、写稿、审稿各一次，指定讲法最多两次，纯复核一次。联网取证沿用现有触发条件和缓存，单独记录。
- 写稿使用 RoutedLLM.chat，输入一个讲法、原任务、红线、精简原话、适用事实和真正相关的修改要求。只交完整可念正文。去外围空白，兼容完整 JSON 中的非空 script 或明确的 questions。截断的结构、空串和只有标题的响应不得当成稿件。标题先用当前标题或截取题目至 255 字，封面和平台文案沿用当前值。正文、写稿追溯和哈希先落库，随后才执行审稿。正文不依赖写手自评分、提纲和备选数量。
- 审稿接收原任务、可用依据、估读片段及稿件。返回原 R-280 的 review 字段、逐条 claims 及可选标题、封面与平台文案。只在生成新稿且没有作者自填对应内容时采用建议标题和封面。标题上限 255 字，封面上限 100 字。缺值沿用输入，超限不应用。复核不得修改作者内容。主张按最终采用的标题、封面、正文检查，审稿不能改正文。缺 claims 与明确的空数组分开处理。命题涉及具体数字、亲历、外部规定，不能通过空数组放行。只有确有来源且逐项校验过的备选才展示，旧版备选仍校验原作者、原稿、原 ID、证据和原有 65 分下限。

### 5.3 判定和失败恢复

- 新稿质量通过必须实际完成 assets、writing、facts、opening_check、review。构思按实际发生记录，缺省不伪造 angles 或 blueprint 完成。核对真实写稿调用、正文哈希、审稿哈希、标题封面正文联合哈希和作者归属。沿用 R-280 的事实、禁区、数字、建议可行性和亲历整句校验。普通例子明示假设。不允许未发生的业绩冒充建议、捏造人物回应或把示例写成作者亲历。审稿发现此类问题必须引用问题原句并判硬失败。局部替换必须唯一命中且不新加数字或禁区。
- 有至少 3 条有效句级时间轴时，取前五秒有效字数中位数。单条需时间有序、覆盖五秒、估算值 5 至 50 字。否则粗估 20 字。开头前 150 个有效字和参考连续重合至少 8 字时拦截，经核实原话只豁免对应一次。句长和词表仅提醒。开头承诺必须来自估读窗口，兑现必须在后文且非重复。指定讲法和实验有对应原句才可通过。
- 受众留人、中段推进至少 4 分，关注理由、讨论或共鸣至少 3 分，作者感、整体吸引力至少 4 分，均为 5 分制。四项都必须有可定位原句和理由，中段必须在五秒后。中段只讲“应该做什么”却跳过本题承诺的操作，审稿需指出原句和缺口。逻辑未通过、硬问题、证据不足、只有填空或偏题一律不通过。分数不代表真实留存。
- 追溯按相同作者、草稿、递减父 ID、每段正文哈希和真实 writing trace 检查。新协议不要求提纲，旧协议仍需原提纲与角度。GET 的 can_review 与 POST 的复核资格共用判断。复核确认当前稿内容，重新取证，禁止沿用旧稿 claims。审稿失败重试只审原候选，若期间已改稿则保留为候选并提示改审当前稿，禁止暗中重写。任一服务失败标 failed 和阶段。没有可校验写稿记录则提示重新生成。保留 base_hash、base_version 和最新任务并发检查，写回前锁草稿，禁止覆盖新编辑。

### 5.4 验证

先写失败用例覆盖旧记录兼容、条件调用次数、无提纲复核、伪父链、未提供引用、伪业绩、审稿失败恢复、空标题保护、并发编辑、禁区和指定实验。模拟第三方响应并核对真实 HTTP 请求形状，禁止测试默认发外网。前端覆盖隐藏空字段、历史换角度、保留候选、进行中切页刷新和动效。执行 scripts/verify.sh，点检前后端服务。真实效果单独用未调试的题目盲听，记录作者需改的句子，不以单题名次代替发布效果。

## 六、新增或修改的表结构及字段

无新表、列、索引或迁移。复用 generation_runs 的现有字段。以下为新增含义及缺省约定。

| 字段 | 写入内容与缺省 |
|---|---|
| input_context | 原有 origin、supplement、angle_id、parent_run_id、retry、review_only、base_hash、base_version。建任务时固化，缺可选字段表示未指定 |
| attempts_json | composition_version 区分协议，stages.pitch 仅实做时记录，stages.writing 保存复用来源，stages.opening_check.preview 保存估读原文、字数与样本数。write_count、review_count 记录实际调用次数 |
| evidence_json | samples、references、author_assets、online_sources、limitations 和 questions，pitch 保存 text、source（model、origin 或 selected），以及可选 question、answer。空集合不冒充事实 |
| model_trace_json | pitch、writing、review 分别记录实际模型、槽位、模板和版本，未执行为空，无密钥 |
| angles_json、selected_angle_json、blueprint_json | 仅保存真实备选、选定角度和既有提纲，缺时分别为 []、{}、{} |
| draft_json、final_script_hash | 先保存 script、title、cover_text、shells 与正文摘要。独审返回后补充核验的 claims。无正文不得生成有效摘要 |
| reviews_json、quality_passed | 存原句、意见、分项、错误、内容摘要和正文摘要。未完成检查为 false |
| stage、status、error | 当前阶段、运行状态与可读原因。阶段新增 pitch，沿用原状态枚举 |

## 七、新增或修改的接口

不增加端点和必传参数。普通写稿与复核共用现有异步入口。工作台新增按题写稿，可从 GET /api/drafts?limit=500 刷新当前作者最近的草稿列表，成功返回草稿数组，失败沿用原页面重试。前端按 draft_id 自动打开并保留链接，关闭时去除链接参数。

| 方法与路径 | 请求 | 响应与错误 |
|---|---|---|
| POST /api/drafts/generate-async | topic 必填，query_source 和 origin 可选。origin 含 kind、source_id、angle 及可选 experiment | 200 返回 task_id、draft_id、run_id。400 空题或无主博主，404 找不到来源，409 来源失效，422 字段错误 |
| POST /api/drafts/{id}/rework | 空对象重写，或互斥的 angle_id、supplement、retry、review_only | 200 返回 task_id、run_id、message。400 空正文或补充，403 越权，404 无草稿，409 存在进行中任务或不可复核，422 参数冲突或角度无效 |
| GET /api/drafts/{id}/generation-runs/latest | 仅草稿 ID | 200 返回 stage_label、can_review、current、candidate、attempts、evidence.pitch、review、quality_passed 等。新稿角度和提纲可空。403 越权，404 无记录 |
| GET /api/tasks/{task_id} | 仅任务 ID | 200 返回 status、progress、note、error、result。404 无任务。服务异常返回阶段与失败说明，待补资料和待核实用运行状态区分 |

## 八、数据来源与原始字段明细

| 来源和原始字段 | 落点与用途 | 更新时间及空值 |
|---|---|---|
| 作者的 topic、supplement，原选题或复盘的 origin.kind、source_id、angle、experiment | topic、input_context，用于指定方向、实验与亲笔补充 | 入队时校验，来源不存在中止，无指定讲法才构思 |
| 当前 drafts 的 title、cover_text、script、platform_shells、version 及人工版本差异 | input_context 的版本保护、draft_json 的保留值和既有回炉参考 | 入队和完成时检查，空正文不复核 |
| PersonaTag 的 creator_id、status、label、description、layer、category、conditions_json，作者设置的禁词、范本 ID | 筛选本人已确认标签和禁区，写入写稿输入摘要，原文仍由人设表管理 | 每次取材，缺标签不推测身份 |
| Video 的 creator_id、work_id、is_ad、published_at，关联账号和帖子，Transcript 的 corrected_text、transcript_text、asr_provider、timeline_precision、sentences | evidence_json.samples 的 video_id、transcript_id、field、起止位置、quote 和选取理由，开头估读使用 start_ms、end_ms、text | 每次取材，空转写跳过，时间不足标粗估 |
| 帖子关联的播放、finish_5s_rate、finish_rate、涨粉、评论、发布时间、时长和 snapshot_date | evidence_json.references 的 focus、value、percentile、comparison_count、quote，千播值按实际数除播放量乘千 | 每次读最新可比快照，缺失或零分母不填 |
| author_assets 的 id、asset_kind、context_json、evidence_refs 及已选外部资料的 id、summary、来源链接 | evidence_json.author_assets、online_sources，供 claims.evidence_ids 核实 | 取材和复核时核对，找不到对应来源不认定事实 |
| 现有写稿服务的讲法、原始正文，审稿服务的 claims、watch、promise_quote、payoff_quote、edits、角度与实验原句 | evidence_json.pitch、draft_json、reviews_json。模型建议不能增加事实依据 | 各阶段完成即存，缺字段保留已完成稿并显示失败或待核实 |
| 程序计算的正文和内容哈希、五秒估读、重复跨度、引用位置、版本和发布绑定 | final_script_hash、attempts_json、reviews_json 与原有发布对照 | 每版重新计算。缺证据不通过，不补填历史成绩 |
