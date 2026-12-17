# R-280 开发设计 · 陈皮脚本质量与真实采用反馈

2026-12-17 · M281 · 已实现，离线回放通过，作者盲评待验证 · [产品需求](../requirements/R-280-author-script-quality.md)

## 一、开发背景

陈皮的 20 次有正文的生成记录反复使用同一套结构和表达。`author_assets.retrieve_author_assets` 只为事实、观点和经历算相关度，另外按 `updated_at` 取结构、表达各两条，检索又会写使用次数并刷新时间。全量重建时逐篇抽取的结构和表达通常是候选，聚合只取按 ID 升序的前 12 篇。`core/style_profile.py` 先删标点再查句尾，`opening_sample.first_sentence` 也丢失问号。开头关键词触发整篇重发和最终拦截，已有作品回测与真实留存不一致。

本期修改普通生成、局部编辑的本人参考及相关反馈。保留 R-263 事实校验、R-266 样本和防照抄、R-267 显式绑定及 R-278 编辑器。洗稿、纯手写、旧版讨论仍走原入口。保留现有模型，按 [R-279](R-279-openai-switch.md) 支持可选切换。R-281、R-282 分别补上自己的来源解析函数，不能成为本期启动或手写生成的前置条件。

## 二、涉及的技术

- FastAPI/Pydantic 做请求校验，服务层沿用 `draft_flow → generation_pipeline`、`author_assets`、`generation_validators`、`draft_publish`。SQLAlchemy 批量读取已有表，Python 标点分句、字符二元组余弦、原文区间比对。无新增向量服务、全量付费提取或模型训练。
- React/TypeScript 沿用 `GenerationRunPanels`、`edit-drawer`、`focus-writer` 和现有发布效果卡。轮询 `background_tasks` 和最近运行，按 `draft_id + run_id` 防旧结果覆盖。折叠区用现有淡入、位移动效，减少动态效果时取消位移。
- 按 R-279 在任务启动时分别解析 `writer` 和 `reviewer`，保留原有单次 token 设置和两槽分工。OpenAI 是默认关闭的独立目标，只有明确选中的用途可用，调用前再次检查授权。选段改写继续走原 `draft_meta` 路由，不能隐式跟随写稿切换。

## 三、开发流程图

```mermaid
flowchart TD
    A[普通生成或重做] --> B{校验账号和来源}
    B -->|失败| X[返回错误且不建空稿]
    B -->|通过| C[创建运行与后台任务]
    C --> D[本地检索本人材料并按需查证]
    D --> E{关键材料齐全}
    E -->|否| H
    E -->|是| F[一次输出角度 蓝图 正文及引用]
    F --> G{结构和事实依据有效}
    G -->|否| H[待补信息或待核实]
    G -->|是| I[独立审稿]
    I -->|拒绝或异常| Z[保留原稿和阶段结果 提示原因]
    I -->|有疑点| H
    I -->|通过| J{正文及版本未变}
    J -->|否| K[保留候选和作者新版]
    J -->|是| L[保存核验结果及稿件版本]
    H -->|作者修改并点复核| G
    L --> M[作者定稿并绑定作品]
    M --> N[本地比对成片及去重回填]
```

## 四、数据流转图

```mermaid
flowchart LR
    A[本人视频和转写] --> C[连续原话与场景]
    B[已确认人设及个人资产] --> C
    D[定稿版本和评价] --> C
    E[用户输入与可选来源] --> F[(generation_runs)]
    C --> F
    G[核实过的外部事实] --> F
    F --> H[生成与独立复核]
    H --> F
    H --> I[(drafts 和 draft_versions)]
    J[绑定作品及成片时间轴] --> K[实际采用比对]
    I --> K
    L[五秒完播率及可比样本] --> K
    K --> M[(drafts.performance.adoption)]
    M --> N[效果卡和按作品去重的统计]
```

## 五、实现细节

### 5.0 本轮口播质量修正（以下旧流程有差异时以本节为准）

本次沿用 R-280 普通稿、回炉与复核的页面、任务及 API。两个新提示词键 creator_script 和 creator_review 独立注册，旧 author_script_compose、author_script_verify 留档，不读取旧版内容作为新模板的前后缀。既有提示词、KV、版本和原稿不重置。写作与复核各一次，JSON 结构、引用类型与校验要求由运行时传入。失败不自动换模型或重新生成。原先按题面词触发的固定问答顺序退出普通写作。实测 DeepSeek 写稿曾因推理耗尽上限而没有返回正文。仅 DeepSeek 的 writer 和 reviewer 两种用途在 JSON 请求中传入 `thinking.type=disabled`，不扩大输出额度，不改其他用途及供应商。

1. 本地只读取一次当前博主已发布的非广告去重语料。按本人 transcript.sentences 的 sentence 时间轴在开头五秒以内累计有效字数，跨界句按重叠时长比例估算，静默占用时间。排除时间倒置、重叠、不足五秒及前五秒有效字数不在 5～50 之间的样本。汉字、英文字母和数字各算一个有效字。至少三条取中位数，否则按每秒约四字粗估。估读片段只截成稿开头，保留标点，不能当作成片实测值。
2. 增加与本题直接相关的历史作品参考。核验本人账号、平台、非广告和本地视频关联，按作品去重。取启用抖音账号最新一份私有快照，优先用原始 item.metrics 的 view_count、completion_rate_5s、completion_rate、subscribe_count、comment_count。缺时回退 douyin_post_metrics 对应列和同日 platform_post_stats 的 plays、comments。按播放量至少 1000、同账号同指标可比视频至少 5 条分别排分位，完整完播只比同一时长档。千播涨粉和千播评论分别用新增关注及评论数乘 1000 后除以播放量。无值不补零。按五秒、完整观看、关注、评论依次各找一条至少第 75 分位的相关作品，最多四条。去掉泛词和连接词，中文短主题匹配完整 2～3 字，长句匹配连续四字，英文按词取样。仅当题面本身只有大类时允许单靠“面试”等泛主题入选。开场依据标题或原文匹配，只取开头一至两句。其余参考从第二句起截取包含主题的连续一至三句，片段均限 8～110 字。分位并列用中秩，按命中词数、分位、发布时间、帖子编号降序，作品不复用。只参考写法，不把成片数据当作某句的因果，也不由评论数推断情绪。
3. 先按作者与启用状态过滤事实、观点、经历，只用原题提取的具体词检查原句。先排除无关引文再取前六项，避免同一大类的旧故事或补充中的否定用词挤掉主题。按引文检索前 40 个匹配，按原题和原话的词频余弦、引用作品数、素材质量降序，编号升序。指定角度所需的素材和复核的原依据优先重新核实，未通过原文与归属检查不保留。人设保留标签、禁区和适用条件。提取每个参考片段开头最多五句，优先完整保留一句不超过 36 字的反问或感叹，否则取一条短句。其余长句只看头五字、尾三字和停顿，短于 8 字保留。完整原话供独立核对和作者查阅。原文、人设、运行时的格式要求和创作要求都参与重试摘要。
4. 写作比较不同切入方式，选一个开场把整篇讲完，未选开头独立于角度列表。以实际正文为准，最多保留两条不超过 60 字的备选，过滤连续 8 个有效字照搬样本及与正文起句、其他备选相似度达到 0.8 的开头，不强改手写开头。审稿只读成稿、要求和原始依据，不传写稿人的自评分或备选。第一项引用必须落在估读片段里，后续推进点须出现在开头之后，其他项能定位正文，要求具体理由。拒绝用重复承诺充当兑现。正文中通过来源校验的本人亲历完整句只豁免一次相同原话的防抄检查。写稿已给出正文但角度证据不足时保留候选待核实，不覆盖作者已有正文。新稿仍核实原有事实、禁区、作者感、指定改动与正文摘要。五秒留人、中段推进、吸引力、作者感分别至少 4/5，关注理由、讨论或共鸣各至少 3/5，不完整、低分或逻辑有误保留候选待改。原有旧记录不按新契约重算。
5. 不改表和路由。沿用 generation_runs 的 evidence_json.references（video_id、post_id、title、quote、focus、value、percentile、comparison_count、snapshot_date），blueprint_json.hook.alternatives（未选开场），attempts_json.stages.opening_check.preview（text、characters、sample_count），reviews_json 最后一项 watch（first5、hold、follow、response 各含 1～5 的 score、原句 quote、判断 reason）。每次写稿或复核时留档，GET /api/drafts/{draft_id}/generation-runs/latest 随既有 evidence、blueprint、attempts、review 返回。既有错误处理、权限、恢复与并发保护不变。稿件已改时标明为旧结果，空字段兼容历史稿。

### 5.1 来源与权限

取当前主博主 ID，无主博主直接报错，不放宽为全库。旧入口仅传 `topic/query_source` 时维持可用。`origin` 是可选的严格对象，不接受客户端的 `evidence`、作者 ID 或任意引用正文。解析在创建占位稿前完成。已接入的分支才加载对应解析器，不吞掉解析器内部错误。未接入分支返回 409，普通请求不导入后续模块。

- `topic` 使用 `opportunity.resolve_topic_source(db, creator_id, source_id)`。只允许 `task:<正整数>:<从 0 起的结果下标>`、`hot:<正整数>`、`comment:<正整数>`。任务须为本人的已完成 `opportunity_weekly/opportunity_clusters/opportunity_gap`。按 R-281 校验热榜、评论和可见范围。服务端记录原推荐和依据，`origin.angle` 可保留作者调整后的讲法。
- `review` 使用 `video_review_service.resolve_review_origin(db, creator_id=..., source_id=..., angle=..., experiment=...)`。`source_id` 为 `video_reviews.id` 的正十进制字符串。核对账号、已完成状态、选定建议或标题，有实验内容时须与保存的改法一致。
- 解析成功将快照放在 `input_context.origin.evidence`。它解释为什么写，不能直接作为亲历证据。将标题、评论、模型建议和作者亲笔补充分段传入，禁止把来源文本标成“作者本次输入”。留痕不存整份任务、音视频、凭据。重做继承原始快照，不因榜单更新改题。重新核对当前归属、已撤销或删除的材料，失效内容仅作历史提示并剔除，关键来源失效时提示重选。旧入口的 `query_source` 来源不明时只作背景。

### 5.2 分句、检索与作者行为

1. 样本取同一作者 `videos.is_ad=false` 且有发布时间或能关联本人已发布帖的可用视频，去除 mock、空转写、重复作品和本次盲评隔离项。按 `work_id` 或同一转写规范化哈希归并，优先校对完整、发布时间较新的版本，最后按视频 ID 稳定排序。用非空 `corrected_text`，否则 `transcript_text`。原文区间按选中字段的 Unicode 字符从 0 起算，左闭右开，保留换行与标点，展示前校验切片。
2. 一次扫描保留 `。！？!?…` 和换行边界，合并连续终止符，尾部引号归本句。只有可读字符才计句，末句无标点照计。问句和感叹句分别用含对应终止符的句数除以有效句数，保留 3 位，`？！` 同句可各计一次。无有效句返回空，整篇无终止标点仅供原话查找，不推断语气，统计单列未标点篇数。`first_sentence` 保留原标点再分类，`classify_opening` 数字型须有实际数词，不能因“今天”的“天”命中。复用原样本更新任务本地重算类别与统计，覆盖旧程序统计，未重算前旧统计不进普通生成。
3. 遍历全部符合条件的转写，按句滑动取连续 2～5 句，优先 60～220 字，最少 30 字，最多 260 字，选与 150 字差距最小的完整窗口。无断句的长文可截 150 字并标“原文片段，断句不明”。候选附原文出处、位置和场景。场景按下列顺序首个命中取主类，保留其余命中为辅类。输入用主题、所选角度与真实问题判别，样本文本用同一规则，没命中不强套。

| 场景 | 匹配线索 | 希望参考的行为 |
|---|---|---|
| 还原对话 | 成对引号或“他问、你问、他说、我说、怎么回” | 怎样代观众发问、接住对方的话 |
| 讲经历 | “有一次、当时、后来、亲历、经历” | 怎样交代场景、做选择、讲结果 |
| 拆解判断 | “为什么、到底、值不值、该不该、凭什么、要不要、是不是、还是、怎么决定、怎么判断、更合适、怎么办、该…吗”等 | 怎样质疑前提、给出例外或作比较 |
| 给方法 | “怎么、怎样、如何、办法、步骤、先…再、哪些、哪里、把握”等，“怎么回”归入应答 | 怎样把建议放进具体场景 |
| 未分类 | 以上均未命中 | 只看话题相关性与作者指定范本 |

4. 本人事实/经历/观点单独走现有 `validate_asset_evidence`，必须是有效原文和当前作者，已失效、广告、跨账号及未确认的推测排除。保留 TF-IDF 前 40、二元组余弦 ≥0.08，按余弦、独立视频来源数、作者确认强度、ID 排序，最多 6 条。作者原话与手动确认的当前立场矛盾时提示作者，不替作者决定。禁区和红线全部保留，其他已确认人设按适用条件、匹配度、确认强度排序取前 8 条，输入长度不足先删低相关例句，不能删红线。
5. 取样先去掉自动生成的“从「…」切入”包装，保留问题原文。去掉“怎么、如何”等问法后，按字二元组和英文词计算窗口原话覆盖题目词的比例 c，另算与标题、主题、原话拼接文本的余弦 r。作者指定范本按保存顺序优先，其余按 `0.5×c + 0.3×r + 0.1×同场景 + 0.1×同主题` 排序。有原话覆盖或 r≥0.08 时不掺纯场景样例。普通候选不到同组普通最高分一半时剔除，范本不受此限制。没有相关材料和指定范本时，最多用一个同场景片段并注明用途。相同分数优先近期发布、较小视频 ID、较早起句。一个作品至多一窗，候选间字符二元组集合交并比 ≥0.75 去重。上一轮同一窗口若有同场景、分差 ≤0.05 的替代项优先换用，作者指定范本和同次重试例外。
6. 默认最多 5 窗，沿用作者设置 3～8 的上限，总计不超过 1000 字。只取能完整放入的窗口，不强行补满。取所选视频能逐字对上的结构和表达摘录各最多 2 条，无法回源就只用原话。禁用按更新时间直接取前两条的逻辑，检索不写资产使用奖励。历史开头参考按同一作品去重，真实同话题开头可作提示，普通生成的本人样例禁止混入同行。同行参考仍可在选题、对标功能查看。
7. 改稿参考只取当前作者其他稿件中相邻的 AI 版本与作者手动定稿差异，最多一对、每边 ≤120 字。撤销、回滚、自动保存、重做前快照、未采用稿和未改动段落均不作为新偏好。保留原版本对比和回滚功能。选定窗口与作者改稿只教表达、质疑前提的方式及问答顺序，不从文本揣测表情、音色或未说过的行为。没有合格参考时仅用明确人设、作者输入与可核实事实，标明材料不足。选区改写复用同一筛选函数、最多 1 窗，不追加研究或整稿生成。

### 5.3 两次调用、校验与恢复

真实接口回归补充（R-280）。附带材料前 160 字也参与人设、样例和资产检索，不取得事实引用资格。人设保留全部禁区，其余只选核心风格或和题目有交集的标签。模型比较同题的三个开场，写出可连续念出的 script，再据此填写标题、角度、推理和引用。讲法由本题与本人表达决定。写作消息带现有查重范围和阈值，避免先模仿原句再被拦截。审稿对照本人原话里的接话与判断，要求指出具体差异。程序仍独立验证数值、经历、指定角度、开场和兑现，不增加重写轮次。模型输入省去资产排名和原文字段坐标，完整原文与位置仍保留在 evidence_json。先前的 SHA-256 种子升级只影响旧键。新键首次注册 v1，保留自定义、候选和回滚版本。

普通回炉从 drafts.script、original_script 和同稿最近一次 generation_runs.reviews_json 生成 input_context.rework，最多取 1000 字，短稿保留全文，长稿保留首尾各 200 字和最多三处 200 字改动，无法定位改动则取中段 600 字。保留仍可唯一定位的问题，硬问题优先，最多三条。仅供写作参考，不作为亲历或数字凭据。失败重试复用该快照，切换角度、补材料与单独复核不继承。指定备选时如本次仅返回追问，先保留追问，不把历史角度当作这次的新稿。复用现有 JSON 字段和接口，前端交互、后台进度和错误状态不变。

正文只有在明确针对观众的假设之后、80 字以内出现让对方试说或换句话说的引导，并紧接一对中文引号时，才把引号内不超过 180 字的台词从未声明亲历的扫描中排除。中间若出现作者自述或别的引号则不适用。成对引号只框住“我做过”这类经历动词本身时，视为讨论措辞。带具体经历的完整引语仍校验。另识别明确请观众打开录音后试说一句的成对引号，仅在正文中排除试说台词，不豁免随后的自述。标题、封面、数字校验及主动声明过的经历保持原检查。新草稿已通过本地核验但审稿服务异常时，按原版本和摘要检查并发变更。未修改的占位稿可直接读取正文，阶段保留 review，状态为 failed，质量不通过，禁止静默切换模型。

1. 入口、定时普通生成和重做共用一条链路。先走本地选择。涉及可变外部事实时复用现有可信来源或搜索缓存。只查证缺失的关键事实，相同查询和相同链接去重，失败则去掉非关键断言，缺核心依据返回 `needs_input`。不得把评论、人设描述、风格例句或模型回答当作外部事实。
2. **第一次调用**经本次生成方快照一次返回 `idea、openers[]、angles[]、selected_angle_id、blueprint、title、cover_text、script、shells、claims[]、questions[]`。`idea` 只用于起稿，预想常见说法、试做方法、难处及应对，不写入正文。沿用 `validate_angles`，最多 3 个角度，作者适配、依据、观众价值、差异性各 0～25，总分 ≥65，必填与来源检查不变。作者明确选择的有效角度优先，否则按总分、观众价值、差异性降序再按角度 ID 升序。要求生成方按同序写所选稿。结果不一致时保留候选并提示核对，不在后台换角度重写。重做指定角度时复用最近合法备选和有效证据。蓝图写清真实问题、一个判断、依据、反例及兑现位置。每项建议有前提，叙事、评论类可没有行动步骤，禁止把核对清单逐条念进正文。
3. 对“千万别”“万一”等口语组合过滤误判，真实金额仍需逐项核实。亲历主张要逐句匹配被引经历原文，否定、数字、条件不能改。对写成但事实检查未过的稿保留正文，允许手改后单独复核，不自动重新生成。以新提示词键 `creator_script`、`creator_review` 注册到现有目录并通过 `get_prompt` 读取。保留旧版本留痕，标明普通生成实际生效键，禁止覆盖作者自定义旧版本。一次响应逐段执行 `validate_angles/validate_blueprint/validate_claims`，分别记成功阶段。无稿且无合格角度只提一个影响结论的问题，有稿则保留并标明待核实。对标题、封面、正文分别核对原文和引用，`claims[].field` 只允许这三类，旧稿缺省正文。亲历只接受可追溯的本人经历或明确署名的作者补充，数字需精确数值和单位或可复算，不能子串命中。来源缺失、冒用、红线、原文矛盾直接待核实。
4. 开头检查保留空正文、抄袭及真实来源约束。首句超过 25 字、前 70 字未命中词表、旧禁用起手和承诺出现位置超过 30% 降为可解释提示，绝不自动重写；找不到承诺原词只标“需核对”，由独立复核检查语义。检查前 150 字与供参考的开头是否连续重合 ≥8 字，引用的真实提问、作者明确指定原句须能定位到许可来源，不能给整篇豁免。普通稿弃用 `_ensure_opening` 的付费改开头，保留可回放的旧规则测试夹具。
5. **第二次调用**评审方使用独立消息，读取原始任务、实际成稿、必要样本和引文，返回现有 `logic_passed/hard_issues/issues/author_score/attraction_score`，核对选定的角度、承诺和反例，增加 `promise_quote/payoff_quote`，指定了讲法或实验时还须给可定位的 `angle_quote/experiment_quote`，以及可选 `edits[]`。须逐字校验承诺和兑现的正文位置，检查有无未登记的事实、虚构经历、缺条件、套话或未回应选定问题。作者感或吸引力低于 4 标记为待核实，四项 watch 引文及评分另按 5.0 检查。局部建议含原句、替换句、理由，原句仅匹配一处才允许预览。替换句不得新增程序识别到的数值或命中作者禁区，默认不替换。质量未通过、输出不可用或无证据时不自动再写、再评或换模型。复核与写稿上下文隔离，即使两个角色配置相同也不声称用了两个不同模型。
6. `compute_quality_passed` 要求各必要阶段通过、真实写作和独立评审均执行、事实与逻辑通过、无硬问题、审核正文哈希和标题封面摘要与当前内容完全一致。审核意见不自动改变原文。编辑、应用建议或回退均使变更内容的通过标记失效。作者主动“复核当前稿”仅对新文本本地检查并独立审一次，沿用来源，重新核对声明。未填补的关键缺口直接待补。复核任务须按同草稿的 `parent_run_id` 验证真实写作和提纲记录，在新运行中分别记载复用的阶段与实际执行的评审。复用阶段不虚记调用，不能靠伪造计数通过；无有效父运行时不提供此操作。旧运行的判断不被覆盖。手动改稿不覆盖 `original_script`。
7. 普通成功新稿的默认付费文本调用共 2 次。关闭这两步旧版无效输出翻倍重试和质量循环，不影响其他路由。初次生成的版本快照不触发额外模型差异分析。仅真实作者定稿、有有效修改或明确评价时按原学习入口去重处理。必要的外部研究按事实缺口单独执行。优先保存并复用已核实的原文，不为了减少调用而跳过复核。按 R-279 记录实际采用的模型，不把上传整条视频当成写稿前提。
8. `generate_draft` 任务按草稿互斥，阶段只展示真实执行情况。写回前核对原始版本号及内容摘要，若稿件已变则保留运行候选，作者预览后手动应用。失败重试只复用同一作者、来源和输入摘要、提示词及有效材料均未变化的已完成阶段。仅评审失败且正文有效时只重试评审。条件改变重新起运行，保留上次稿件与来源。过期后台结果不得改更新的草稿状态。

### 5.4 真实采用与回填

- 只根据 `draft_json.claims[].evidence_ids` 中能在原稿逐字定位且来源有效的个人资产判定引用。仅被检索、只用于风格模仿、无证据、原稿已删改且不匹配者均不给资产奖励。比较时统一去空白、标点、英文字母大小写，保留数字和否定词。以原文完整断句为单位，最少 8 个有效字符。在定稿和实片中均须唯一完整句匹配，同样的数字、否定及前提，子串或相似改述一律标“待判断”。未引用资产的段落仍可显示稿片文字匹配状态。
- 绑定时锁定对应本人帖子与草稿，按同一稿件生成版本找到原始运行。以最近实际定稿或本次绑定前保存的发布快照固定 `version_id`，将该版之前对应的 `ai_generate` 快照与运行哈希匹配。若缺失或多义，只展示作品数据。成片只用同一账号且与 `post.local_video_id` 一致的真实转写。没有明确对应的本地成片不把草稿参考视频当作成片。原稿、定稿、实片的匹配区间均可追溯。
- 仅 `timeline_precision=sentence` 且匹配句完整位于 0～5000 毫秒、同口径 `finish_5s_rate` 和分位可用、可比样本 ≥5 时，在该开头旁显示五秒对比；跨过第 5 秒、时间粗略、样本不足或归属不明都不推断该句表现。保留作品总体指标，不把数据贴给中段内容，不声称因果。
- `draft_publish.refresh` 更新 `drafts.performance.adoption` 的当前快照，同一 `creator_id + post_id` 只计一次。不同草稿共绑该帖时，若原始运行不唯一则只展示作品、不计入素材反馈。按作品、资产和角色去重后按发布时间及帖子 ID 倒序取最近 5 个不同作品的有效分位中位数供查看，重复刷新、并发、解绑、改绑均由当前有效绑定重算。没有历史明细的旧汇总不摊回旧帖子。旧 `draft_performance` 聚合跳过 `post_id` 已绑定行。R-282 的实验由作者另行确认，重做和复核继承来源时不拷贝旧 `review_verification`，段落文字匹配不能替作者确认改法。
- 禁止 `mark_assets_feedback` 和 `_writeback_assets` 再用互动总量或分位覆盖同一 `usage_stats.performance`。旧混合值存档保留、不参与排序。查询已采用记录时按本人的有效绑定批读，首期不把留存用于事实、经历或人设排序。作者偏好只来自可回源的主动改稿和评价，`completed/rejected` 不批量奖罚全部参考；学习任务相同定稿版本与反馈只处理一次。

### 5.5 回测与验收

1. 冻结本次 77 条非广告转写的 ID、原文哈希、旧版基础开头规则和当时 19 条高留存标记。旧规则按完整转写、无额外样例和蓝图执行，复现 45、11 条未过。缺少快照或语料已变时单列差异与新分母，不伪造同批结论。新规则按原因分列提示和硬拦截，单纯格式拦截为 0。用相同的多场景请求回放检索，输出每次样本 ID、场景、原文命中和重复组合比例。候选充足的异场景用例须有不同的相关原话，缺少候选允许重复并注明原因。
2. 先离线测中文、英文、连续标点、无标点、问句开场、套话误命中、低相关和跨账号样本。构造丢引文、删否定词、换数字、缺评审、同一帖子重复刷新、解绑后再绑和重做并发编辑。模拟网关断言正常 2 次，第一次不合法后 0 次自动重试，未选用 OpenAI 时 0 次向其外发，正文被改不能沿用通过结果。
3. 试评 6 题，熟悉、相邻、陌生各 2；另冻结正式 20 题，沿用 R-263 的领域集合。职场、时间管理、创作者经营、教育、情绪 5 题，日常决策、关系、消费、科技、数码工具 5 题，出行、家居、汽车、运动、饮食 5 题，健康常识、财务常识、法律常识、亲子、公共热点 5 题。以陈皮实际覆盖情况标记迁移距离，加入需识别错误前提和不可虚构亲历的情境。题面只给原始需求，不给参考作品结论。
4. 在检索、统计和缓存构建前，按作品及相似稿件隔离参考答案、跨平台副本、同题旧稿、发布转写、派生资产、人设原句、范本、改稿、开头样本、复盘和来源快照；来源不明的聚合摘要不用于盲评。规范化二元组集合交并比 ≥0.75 的近重复素材一并隔离。使用独立只读样本投影，禁写正式资产和推荐，禁用留出内容的搜索结果。两组使用同题、同材料截止时间，旧稿不满足隔离条件时重跑合规对照或标记缺组。随机 A/B，映射与评语分开保存，作者打完分再揭晓。
5. 试评可录性 ≥4 的新稿至少 5/6，作者整体偏好新稿至少 4/6。正式 20 篇像本人、前五秒想留下、中段想看完、还想听作者讲、讨论或共鸣、可直接录六项均分各 ≥4/5，可录性 <3 的至多 2 篇。关键常识错误、虚构事实、承诺未兑现均为 0。未完成组不悄悄删分母。真实模型回测由作者明确启动，缓存已完成的题目与版本，支持中断续测，不在启动、迁移、CI 或页面刷新时自动付费。工程验收另跑 `scripts/verify.sh`、接口冒烟、前端切页恢复与动效点检，单列尚未完成的人评。

**2026-12-17 本机回放记录**

开发时首次留存的语料快照有 78 条非广告真实转写，含 19 条高留存样本。旧规则拦下 46 条，其中高留存 11 条。按新规则回放，单纯格式硬拦截为 0。设计时的 77 条未单独冻结，不将两批当成同一批。6 道试评题与独立 20 道正式题分别命中 6、20 组不同的原文组合，逐条检查引用区间。检索覆盖不代表成稿质量。

在后端目录运行 `PYTHONPATH=. .venv/bin/python scripts/r280_acceptance.py`，加 `--formal` 切换到独立题组。默认仅回放本地取材和开头规则。只有手动加 `--generate` 才向已配置的写作模型发送同一批隔离材料，对比上一版 author_script_compose 和新版 creator_script 的初稿，每题各生成一次。两组展示相同语速下的五秒估读和全文。评审及发布效果另测。分组文件保存在本地忽略目录 `.tmp/r280/<作者编号>/{trial,formal}`。填写 `blind.json` 后运行同组的 `--score`，缺组或未填完不揭晓。该盲评未调用真实模型，作者评分和后续发布表现待验证。

**同题写稿实测**

调试期间用同一选题比较多个中间版本。首次写稿因推理耗尽而无正文，之后拿到 22 篇候选，9 篇通过本地前置检查并进入模型审稿。其中 7 篇的前五秒获 4 分，9 篇的中段均为 3 分，全部保留为待核实。调试覆盖 Flash 和临时 Pro 对照，未改用户的默认路由。样本没有进入正式草稿库。分数来自模型，不能外推到真实留存和转粉，也不能当作最终版本在独立题组上的通过率。后续仍需验证作者盲评与成片表现。

## 六、新增和修改的表结构

不新增物理表、列或索引。复用现有 JSON 文本，缺少新键视为旧稿，旧审核不可冒充新版已核验。仅下列字段在本期扩充语义，开发时同步 `docs/DATABASE.md`。若实现最终需要物理改表，先同步设计并使用 Alembic。

| 表及字段 | 类型与逐项含义 |
|---|---|
| `generation_runs.input_context` | JSON。保留 `query_source`。`origin.kind` 来源类型、`source_id` 来源编号、`angle` 所选讲法、`experiment` 单个待验证改变、`evidence` 服务端依据。`supplement` 为本人追加说明，`base_version` 与 `base_hash` 为任务开始版本和内容摘要，`parent_run_id` 指向重做或复核前的运行 |
| `generation_runs.evidence_json` | JSON。保留 `author_assets/online_sources/questions`。增加第 5.0 节的 `references[]`。`samples[]` 每项有 `video_id/transcript_id/title`、`field` 原字段、`start_char/end_char/quote` 区间与原句、`scene/reason/score` 场景与入选依据、`purpose` 用途。`limitations[]` 未选范本、材料缺口和时间精度限制。`edit_pair` 为可空的版本 ID 对与前后摘录 |
| `generation_runs.angles_json/selected_angle_json/blueprint_json` | 候选含拒绝原因、实际所选角度、经校验的写作提纲及 `hook.alternatives`，首调从同一响应拆出，缺失不得标完成 |
| `generation_runs.draft_json/reviews_json` | 初稿及按字段定位的引用。评审追加 `watch` 分项意见、`promise_quote/payoff_quote` 原句、`edits[].quote/replacement/reason` 修改提议、`content_hash` 标题封面正文合并摘要，原正文 `script_hash` 保留 |
| `generation_runs.attempts_json/model_trace_json` | `pipeline_version` 标记 R-280，`watch_version=1` 标记新审稿，`stages.opening_check.preview` 保存估读，`stages` 各阶段完成情况，`opening_check.warnings` 软提示，`issues` 硬错误，`write_count/review_count` 实际次数。模型记录保留各阶段实际槽位、厂家、模型、提示词版本及是否降级。复用阶段标来源运行，不虚增次数 |
| `drafts.quality` | 现有通过状态加 `content_hash` 与 `run_id` 绑定核验版本，`warnings` 存非阻断提醒。编辑后比较摘要，旧结论仅供历史查看 |
| `drafts.performance.adoption` | JSON。`post_id/run_id/version_id/video_id` 绑定依据，`state` 为 matched、partial、unknown 或 unavailable。`segments[]` 含 `quote` 原句、`asset_ids` 有效引用、`in_final/in_video` 三态、`start_ms/end_ms` 可空时间、`opening_percentile` 可空分位、`reason` 降级原因。`checked_at` 为核对时间。解绑随效果清除 |
| `author_assets.usage_stats` | 历史 `performance/published` 不再读取为评价权重，不删除原始值。使用效果来自上行有效作品去重视图，不维护第二份滚动计数 |

## 七、接口与错误

沿用原响应字段及鉴权。`POST /api/drafts/generate-async` 请求示例

```json
{
  "topic": "面试结束时该问什么",
  "query_source": "",
  "origin": {
    "kind": "topic",
    "source_id": "task:123:0",
    "angle": "怎样问清岗位为什么空出来"
  }
}
```

| 方法与路径 | 请求 | 成功响应和错误 |
|---|---|---|
| `POST /api/drafts/generate-async` | `topic` 必填，`query_source` 可省略；`origin` 可省略，提供时 `kind/source_id/angle` 必填，`experiment` 可选字符串 | 200 `{task_id,draft_id,run_id}`。400 空题或无主博主，422 结构、编号或额外字段错误，404 来源不存在或他人，409 尚未接入、未完成、失效或复盘建议不符 |
| `POST /api/drafts/{id}/rework` | 保留 `{}` 全重做、`{angle_id}` 换角度。可选 `{supplement}` 补充、`{retry:true}` 重试或 `{review_only:true}` 复核已保存稿，四项互斥 | 200 `{task_id,run_id,message}`。400 空题、空稿或补充为空，403 越权，404 无草稿，409 正在生成或版本不符，422 角度非法或参数冲突 |
| `GET /api/drafts/{id}/generation-runs/latest` | 无请求体 | 原有运行信息加 `origin/evidence.samples/evidence.limitations/review.edits/attempts/quality_passed`，冲突时给 `candidate` 供预览。403 越权，404 无记录 |
| `GET /api/tasks/{task_id}` | 现有轮询，无请求体 | `status/progress/note/error/result`，404 无任务。模型或网络失败为后台 failed，记录阶段和可读原因。待补、待核实以运行状态为准 |
| `GET /api/persona/style`、`PUT /api/persona/style` | 读无参数，写保留 `avoid_words/anchor_ids/sample_count` | GET 保留原字段并加 `sentence_count/question_ratio/exclaim_ratio/unpunctuated_count`，无统计比率为 null；PUT 保留 `ok/avoid_words/anchor_ids`。400 参数无效，404 非本人范本 |
| `POST /api/drafts/rewrite-selection` | 既有 `text/before/after/title/mode` | `{text}` 仅返回候选。400 空选区，422 超限或模式非法，502 模型异常 |
| `POST /api/drafts/{id}/publish`、`GET /api/drafts/{id}/publish`、`DELETE /api/drafts/{id}/publish` | POST 为 `post_id` 与可选 `video_id/publish_url`，GET 可传 `refresh=true`，DELETE 无请求体 | 读写返回 `draft_id/post_id/performance`，扩展 `adoption`。未绑定返回空，解绑返回 `{draft_id,unbound:true}`。404 无草稿，403 草稿越权，400 作品或视频无效 |

局部替换和候选确认走现有编辑器保存与版本接口，不增加自动覆盖端点。所有新增来源错误均在付费与建稿前返回。

## 八、数据来源与原始字段明细

| 来源及原始字段 | 落库与用途 | 更新和空值 |
|---|---|---|
| 作者输入 `topic/query_source/supplement`，选题或复盘页面的 `origin.kind/source_id/angle/experiment` | `generation_runs.topic/input_context`，区别作者意图和来源 | 提交时存，旧请求无来源正常，空主题拒绝 |
| R-281 读取 `background_tasks.id/kind/status/payload/result`、`hot_topics.id` 或 `topic_ideas.id`，返回 `title/angle/sources/quotes/author_refs/track/reason` | `input_context.origin.evidence` 的标题、原角度、出处、观众话语、作者材料、方向和推荐理由 | 提交当时快照，引用缺失按 R-281 处理，不能伪造评论 |
| R-282 读取 `video_reviews.id/post_id` 与完成状态、已存建议，返回 `review_id/post_id/title/target_metric/observation/quote/start_ms/end_ms/limitations` | 同上，供创作展示上一条证据、时间和观察目标 | 提交时校验，缺原句和时间存 null，未完成拒绝 |
| 本人 `videos.id/creator_id/work_id/is_ad/title/main_topics/published_at`、`transcripts.id/video_id/asr_provider/corrected_text/transcript_text` | `evidence_json.samples`，口播原文和位置。程序计算问句、感叹比例、场景和相似度 | 每次检索读现存数据，不另发 ASR 请求。无效样本跳过，无可靠标点比率留空 |
| `persona_tags.creator_id/status/category/layer/label/description/conditions_json/evidence/confirm_strength` 与 `app_kv` 的 `style_anchor_video_ids/style_sample_count/ai_no_words` | 现有 `drafts.persona_version` 及本次样本和限制说明，决定禁区、范本、条数与措辞 | 每次生成按当前作者读取，缺范本按场景筛，缺设置用现有默认 |
| `author_assets.id/creator_id/asset_kind/status/content/context_json/evidence_refs`，其中原引文含 `video_id/transcript_id/quote` 或 `draft_id/version_id/quote` | `evidence_json.author_assets`，校验事实、经历与归属 | 每次生成与重做复核，找不到原文剔除 |
| `draft_versions.id/draft_id/source/script/note`、`feedback.id/draft_id/comment` 与 `drafts.original_script/script/status` | `evidence_json.edit_pair`、真实偏好候选、发布比对依据 | 定稿、明确评价或绑定时取，作者没有改动则无学习样本 |
| 已有联网查证返回标题、链接、摘要和来源 ID，生成模型和评审的结构化响应 | `evidence_json.online_sources` 及第六节生成与评审字段，分开记录事实来源与模型意见 | 优先复用有效查证。外部结果为空不虚构，模型失败不计通过 |
| `platform_posts.id/account_id/local_video_id/platform/publish_time`、`creator_accounts.creator_id`、`transcripts.sentences[].text/start_ms/end_ms` | 本人绑定和成片核对，写 `drafts.performance.adoption`。时间精度取转写顶层 `timeline_precision` | 绑定、重绑和刷新重算，无逐句时间不评价具体时段 |
| 平台已入库 `douyin_post_metrics.post_id/snapshot_date/finish_5s_rate`、`platform_post_stats.post_id/stat_date/plays`，程序 `build_comparison` 产出 `value/baseline/percentile/sample_count` | `drafts.performance.metrics` 和有效开头分位，无额外平台请求 | 沿用绑定立即、手动强刷、6 小时缓存和每日刷新。缺值为 null，分位为 0 仍是有效数据 |
