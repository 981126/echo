# R-287 脚本工作台的模型讨论记录与联网来源

2026-12-22 · M288 · [需求原文与验收标准](../requirements/R-287-draft-discussion-and-sources.md) · 已完成开发。

## 一、开发背景

脚本工作台的 `edit-drawer.tsx` 在查到新普通生成记录后会隐藏讨论标签。`GET /api/drafts/{draft_id}/generation-runs/latest` 只返回最后一次运行。新流程实际经历的构思、写稿、补写和独立审稿分散在运行记录中，无法通过旧讨论消息接口看全。R-263 还将一部分旧普通生成的讨论迁入 `generation_runs.attempts_json.legacy_discussions`，核对后删除了原消息行。

普通生成只在需要外部事实时检索。洗稿和基于原文的讨论会先尝试检索。当前普通生成保存入选文章，洗稿的搜索信息主要在会被覆盖的 `drafts.quality`。`web_search_logs` 没有运行编号，缓存命中也不产生新日志。普通生成在写稿前就把入选项写进日志的 `used`，凭它无法确认最后哪句话引用了哪篇文章。

本次让作者按每次创作查看真实记录、核对公开网页及其对应的稿件原句。保留原搜索条件、模型路由、写稿和复核规则。查看记录不执行生成、补写、搜索、抓取网页或补做审稿。

## 二、涉及的技术

- FastAPI、Pydantic、SQLAlchemy 和 PostgreSQL。`api/drafts.py` 处理参数与错误，服务层负责按博主及稿件查历史、筛选公开字段和核实引用。沿用现有 JSON 文本列。
- `draft_flow`、`generation_pipeline`、`rewrite_debate` 和 `discussion_service` 在各自的运行中留存证据。`evidence` 及豆包、DeepSeek 适配器保留检索结果状态。复用 `draft_status`、后台任务、事件通知和轮询。
- `frontend_v2/src/pages/drafts` 中的 React、TypeScript、受控 Tabs、编辑器、`DraftAiStatus`、讨论跟随滚动和 Framer Motion。编辑页沿用现有生成操作和 R-286 时长摘要，历史详情只读。

## 三、开发流程图

```mermaid
flowchart TD
    A[先用新旧混合草稿复现记录缺失和来源错配] --> B[补齐归属、历史分组和原句定位用例]
    B --> C[在原检索调用中区分各渠道结果]
    C --> D[普通生成按运行保存来源]
    C --> E[洗稿和原文讨论按运行头保存来源及消息归属]
    D --> F[实现历史列表和按次只读详情]
    E --> F
    F --> G[接入固定五个标签、历史选择与进度恢复]
    G --> H[验证兼容性、越权、失败降级、动效及调用次数]
```

## 四、数据流转图

```mermaid
flowchart LR
    A[作者原有创作操作] --> B{创作路径}
    B -->|普通生成或复核| C[本次生成记录及阶段产物]
    B -->|洗稿或原文讨论| D[本次运行头及逐轮消息]
    C --> E{按原规则处理联网材料}
    D --> E
    E -->|无需或不可用| F[记录实际原因]
    E -->|新检索或复用| G[保存候选、选用编号及渠道状态]
    G --> H[核对同次审稿主张或初稿引用编号]
    H --> I[本次来源快照与引用关系]
    F --> I
    J[已校验归属的草稿] --> K[合并运行、旧消息、迁移记录和独立旧快照]
    C --> K
    D --> K
    I --> K
    K --> L[按所选记录只读展示讨论和来源]
    L --> M{当前稿与当次稿相同且原句唯一}
    M -->|是| N[切到编辑并定位]
    M -->|否| O[保留历史原句并说明原因]
```

## 五、实现细节

### 5.1 每次创作有独立记录

**读取边界。** 先取得可见的当前主博主，再查同一 `creator_id` 且 `status != deleted` 的草稿。无当前博主、归属为空、目标不可见或跨博主均不得返回内容。普通运行和父运行还须匹配 `creator_id + draft_id`。讨论、版本和草稿状态按已校验的草稿读取。先校验再读取缓存或任务，不能因传入无效编号退到最新一次。历史与当前稿相同、这次是否通过审稿、是否最新是三个独立判断。

| 数据类型与稳定键 `record_key` | 分组、时间与兼容规则 |
|---|---|
| `generation:{run_id}` | 同稿全部非 `legacy` 的 `generation_runs`，每行一次。保留排队、失败、待补充、待修改、重试、重新生成和仅复核。用运行创建时间，明确复用的父记录只供回看 |
| `discussion:{header_id}` | `draft_discussions.kind=run` 每个头一次。旧消息按同稿 ID 升序，从本头到下一头之前。新消息按本头明确保存的消息 ID 读取，并检查所属草稿。缺头的历史段用 `orphan:{首条消息ID}` 单列，不拼进相邻运行 |
| `legacy:{run_id}:{起始消息ID}` | 对每一条 `status=legacy` 的 `legacy_discussions` 依原消息 ID 排序，以同样的运行头边界拆分，保留无头段和原始时间。不能拿迁移时间当创作时间。没有可读消息时仍保留该次历史提示 |
| `snapshot` | 只有未绑定轮次的旧 `quality` 来源时单列“历史来源，未记录所属轮次”。不产生虚构讨论或引用位置，不选取时间最近的日志补配 |

合并时只对同一草稿中原消息 ID 和内容完全一致的迁移副本去重。无消息 ID 的旧数组按原下标稳定保留并用 `index-下标` 代替起始编号，空数组用 `empty`。有冲突或无法判断分组的消息单列“历史记录，轮次不详”。列表按真实开始时间倒序，同一时间按类型和数值 ID 固定排序，未知时间与独立旧快照排在末尾。一次运行内按实际执行顺序、旧消息按原 ID 正序。空字段或局部 JSON 损坏只影响该项，标记“未记录”或“部分记录无法读取”，不阻断其他历史。

**新写入。** 普通生成直接用现有 `run.id`。旧式原文讨论已在检索前建头，洗稿需把现有建头步骤提前到创建草稿之后、检索之前。任务执行器只向这两类工作函数的运行时参数副本传入真实 `task_id`，保留原入队去重条件。运行头记录任务、入口、博主、阶段与检索快照。新消息、系统说明均使用本次显式 `header_id`，在同一短事务中插入消息并将其 ID 追加到本头。更新头时锁定并合并原 JSON，结束、异常、回退仅改对应字段，不能用“最后一个头”回填本次证据。锁不跨网络请求。

任务入队前核验主博主与草稿，排队后按原归属执行，不能取切换后的博主上下文。起跑、写回与失败处理均核验任务和记录归属。旧任务没有显式关联时仅沿用已有运行头和历史边界，不凭任务时间或同名选题认领消息。失败保留已提交的阶段和来源。服务重启沿用中断处理，核对已关联任务的失败终态，避免遗留运行头一直转圈。旧快照在首次被新生成或讨论覆盖之前先提取轻量来源保存为 `quality.unassigned_search`，之后各质量写入路径保留该字段。新洗稿和旧式讨论写 `quality.discussion_header_id` 防止当前快照重复出现。历史读取本身不写库。

### 5.2 模型讨论展示什么

1. 普通生成按本次留痕显示查找材料、构思、写稿、可选补写、独立审稿和结果。模型取该阶段 `model_trace_json` 中实际返回的厂商、模型与槽位。作者指定讲法、选用旧角度、按题直写、复用旧稿分别说明来源。后台材料查找和程序校验不标成模型发言。只有计数、缺少实际输出时显示尝试次数或失败阶段，不补造对话、评分、思维过程或模型名称。
2. 构思展示当时的讲法、关键追问和已有备选。写稿展示当次产物。有补写时明确标注初稿与最终送审稿，不能把补写后的成稿标为初稿。独立审稿依原顺序显示有记录的评分、原句、问题及建议。只复核时明确标识复用的稿件与这次审稿。待补充展示实际问题，待修改、失败和中断保留已有内容。仅历史记录可见时不能执行采用、撤销、回滚、重跑或把历史正文写入编辑器。原操作仍在当前稿的对应入口。
3. [R-286](R-286-one-minute-scripts.md) 的 `draft_json.duration` 只读显示字数、预计秒数和达标情况。`expand_count` 或补写记录证明确已触发时才出现补写阶段。按需展开补写前后原稿，各自按 R-286 的提词器计数方法显示字数、秒数及距 240 字的缺口。两份统计不混用。标明进行中、已选为送审稿、仍不足、待补信息、失败或中断，未返回的正文留空并说明。初稿达标不加空阶段。适用 R-286 的运行在补写后仍不足时停在待补充，不由本页启动审稿或旧讨论。
4. 旧原文讨论、洗稿和迁移记录显示真实初稿、评审、修订、系统说明、轮次、实际模型、降级与回退。头部配置和每条实际出结果的模型分开。缺模型写“历史未记录模型”。第 0 轮为初稿，保留独立收尾修订。新头按实际完成的评审和修订对数记已完成轮次，中断不把已完成轮数归零。未曾生成或讨论的手写稿显示空态。

### 5.3 联网条件、候选与选用

- 普通链沿用 `requires_external_facts`。选题、指定讲法、待验证改动、作者补充和附带材料中，任一命中现有 `_EXTERNAL_HINTS` 字串才符合检索条件，例如政策、健康、新闻、数据。沿用父次资料的选角、重试、仅复核按现有分支处理，复核或复用审稿失败前的原稿不为补资料重搜。洗稿和旧原文讨论按原入口尝试搜索。手写保存、选区改写、打开详情和切换记录都不触发。站内作者素材、对标原文及选题依据不计入联网来源。
- 复用 `gather_online_cached`。成功证据缓存按博主、选题、素材、人设和检索参数隔离，现有有效期 1 小时。命中复制本次来源与渠道摘要，清空旧日志 ID，标记缓存。复用已核验的父次材料标明来源运行，只复制候选和选用关系，清除旧引用与定位结果。重新核对本次稿件。没有新请求时不冒充本次新搜。
- 沿用既有检索规则。豆包和 DeepSeek 各按配置请求，单路数量限制为 1～50。清理代码下载页、黑名单、营销和无关结果。搜索词分词集合不超过 6 项时，标题及摘要至少重合 1 项，否则至少 2 项。规范 URL 相同或标题分词交并比达到 0.8 按原逻辑合并。按重合项数加 2 倍渠道内相对名次、再加 `0.2 × min(正文长度/4000, 1)` 降序，平分沿用原顺序。候选是此时的去重结果，排除被拒绝项。
- 按原选择结果记录选用项。无选文模型时按排序及配置上限取，默认最多 3 篇。有选文模型时沿用现有选文池和默认 2～3 篇范围，失败或不足按原规则补足。实际不足如实展示。给排序后的候选分配本次局部编号，选择时连同编号复制。按选用顺序将 `online:1` 等证据 ID 映射到该候选。编号只在本次有效。留存全部轻量候选，不能被旧 `public_items` 默认前 20 条截断。保留旧模型输入与既有编号顺序。
- 两家适配器当前可能把 HTTP 失败、超时和空结果都变为 `[]`。在原请求处理处分路记录状态，兼容原列表调用。按真实返回区分正常、空、失败、超时、未开启和缓存。到并发截止时间仍未完成的渠道记超时。结果为空的历史日志没有足够证据时只能显示“历史状态不详”。不能用日志有无判断是否执行过搜索。
- 汇总先区分未触发、不可用、执行中和复用。实际请求全部失败或超时才判失败。至少一路成功时，去重候选非空为有结果，候选为空但有原始项为全部筛除，正常返回均无原始项为无返回。任一成功且另一路出错或超时要同时标部分失败。未启用的渠道不计失败。

### 5.4 什么可以标为已引用

1. 页首计数按同次去重来源计算，候选包含选用，选用包含已引用。同一来源对应多条原句只计一篇。列表每篇只出现一次，优先显示已引用，其次仅选用，再列其余候选，组内维持实际选用顺序或候选排名。缺少完整候选清单时显示“候选未完整记录”，数量未知返回 `null`，明确为零才写 0。
2. 普通生成用该次已通过原事实校验的 `draft_json.claims[].evidence_ids` 对应同次 `evidence_json.online_sources[].id`。只接受真实存在的 `online:N`。按 `field` 读取标题、封面或正文，缺省为正文，非空 `text` 必须逐字出现在该次快照。多个来源、多个原句保留对应关系，按来源、字段、原句去重。无效编号、作者素材 ID、模型另写的网址、孤立的日志 `used` 均不能认作引用。当次 `attempts_json.stages.facts.status=completed` 且主张数组有效才据此确认引用数。未完成核实时显示“引用待核实”，缺校验记录的历史稿标明“历史未记录核验结果”。不把入选数填进引用数。
3. 洗稿及旧式讨论只认初稿返回的有效选文序号，按 `resolve_used` 的 1 起始范围核实，去重并标“初稿引用”。没有句子映射时说明无法定位。旧快照的三份清单只按同一快照内唯一、非空的规范 URL 合并，不能靠相似标题配对。无法合并的条目保留原清单标签，关系和总量不详。旧 `quality.sources` 只代表当时保存的初稿引用，`outline_drift` 提示正文可能已变。不能用论点关键词推测具体句子。迁移或旧稿没有可靠对应关系时仅展示留存材料和证据范围。
4. 定位对象是稿件中的原句。先用当次标题、封面、正文的 `content_hash` 与当前 `draft_hash` 对照，校验当次审稿对应的内容。只有三项一致、原句在目标字段连续且恰好出现 1 次，才允许定位。重复命中保留原句并提示“有多处相同原句”。改稿、回退到不同稿、缺快照、找不到原句均停留在历史证据，不跳到近似句。点击时前端还要核对当前编辑值和未保存状态，按原文在目标控件内重新查找，不能混用 Python 字符下标和编辑器位置。定位只切页签、滚动、高亮，不保存、不改字。
5. 仅使用检索结果中合法的绝对 HTTP 或 HTTPS 原文地址，要求有效主机，无用户凭据、控制字符和危险协议。前后端均校验，新窗口加 `noopener noreferrer`。无安全链接保留标题及来源信息并提示“未记录可打开的原文链接”，仍可核对独立成立的稿件原句。只用纯文本展示摘要和消息，禁止执行网页内容或按模型返回的任意地址自动抓取。

### 5.5 状态、交互与隐私

| 场景 | 页面规则 |
|---|---|
| 工作台抽屉 | 固定顺序为“编辑、模型讨论、联网来源、正文对比、版本”。去掉按最新生成类型隐藏讨论的条件。原专注写作模式保持全屏，退出后可见五个标签。未保存稿不请求不存在的 ID。编辑页已有摘要用本次生成或讨论编号跳转，无法核实编号时只打开相应标签并提示选择记录。原对比、定稿、版本回退及编辑能力保留 |
| 首次进入和重开 | 讨论和来源共用所选记录，默认进入本稿正在执行的一次，否则最近一次。历史来源单列可选。按当前主博主和稿件隔离选择，重开先重新校验记录仍属于本稿。用户在看旧轮次时，新任务只作提醒。无记录、未加载、读取失败分开，读取失败只重试 GET |
| 运行中 | 按 `queued/running`、阶段、当前轮数和实际模型显示状态，复用三点动效、增量进入及新消息提醒。原任务事件触发刷新，沿用工作台 3 秒轮询和入队初期 6 秒空窗保护。切页、刷新或重开先从服务端恢复。仅首次进入运行中的记录或距底部不超过 24 像素时自动跟随。终态停止轮询并重取当前记录、草稿和版本，保留未保存的编辑 |
| 搜索状态 | 区分未触发、未配置或未开启、搜索中、失败、无返回、全部被筛除、有候选未选用、已选用待核实、已选用未引用、已引用和历史未记录。部分渠道失败保留成功项并标明不完整。缓存与沿用上次材料单独标注。任务失败不抹去已取得的资料 |
| 切换与防串漏 | 请求键包含主博主、草稿、记录、视图。切换时取消旧请求并丢弃过期响应，先停止旧轮询及事件订阅。不同稿件间不复用正文占位，同一记录刷新保留已有内容。标签和详情短淡入，手机允许横向浏览五个标签，支持减少动态效果，避免整页重挂或闪白 |

只返回明确列出的字段。搜索短语可能含作者原稿，展示前去除敏感片段，无法安全处理时隐藏。异常仅转为可操作的状态和提示。旧系统说明、模型消息及链接同样处理凭据和错误详情。严禁原样下发整段运行头、任务载荷、原始检索结果、网页正文、模型请求、内部推理、系统提示词、人设全文、密钥或原始异常。兼容旧入口时同步过滤新增内部 JSON，避免借草稿列表、最新运行、旧讨论和状态接口泄露。

### 5.6 验收与验证方式

1. 开发先补失败用例。构造同稿三次普通运行、两次洗稿或旧讨论、一个内含多次讨论的迁移记录、无头消息及独立旧快照。核对顺序、逐条内容、实际模型和稳定键。切换历史、覆盖质量摘要、重开、回退后仍能按原次查看，互不串用。验证历史 GET 前后数据库内容不变。
2. 模拟无关键词、渠道关闭、双路空、全被过滤、单路失败、双路超时、缓存、复用父次、同文双源、超过 20 个候选、无效序号、重复句、跨字段同句、改稿和危险链接。核对来源分层、状态和定位。对比改造前后生成调用次数，打开和刷新记录新增联网、模型及后台任务次数均为 0。
3. 覆盖仅复核、指定讲法、补写全部状态、旧资料缺字段、后台中断及重启。模拟错误 ID、跨稿、跨主博主、已删除、无当前博主、旧响应晚到和敏感日志，核对各入口无法越权或泄露。桌面和手机点检五个标签、历史切换、跳转定位、原文链接、自动跟随、刷新恢复、滚动、减少动态效果及编辑未保存保护。开发完成后运行接口冒烟、前端交互测试、`scripts/verify.sh` 和服务健康检查。

## 六、新增或修改表结构及逐字段描述

不新增表、列或索引，不迁移、不回填旧数据，无 Alembic revision。以下是既有 JSON 文本列中拟增加的键及读取约定。实现时同步数据库文档中的 JSON 说明，接口约定见第七节。

| 位置 | 字段、类型与含义 | 写入时点与缺省 |
|---|---|---|
| `generation_runs.evidence_json.search` | 对象，本次搜索快照。原 `online_sources` 仍按选用顺序供生成与校验使用 | 判断搜索条件、命中缓存或取得结果时更新，未保存则走旧数据兼容 |
| `draft_discussions.content`，仅 `kind=run` | 新增 `entry`（`rewrite/discuss`）、`creator_id`（主博主）、`task_id`（真实任务）、`message_ids`（本次消息 ID 数组）、`status`（任务状态）、`phase`（当前阶段）、`search`（搜索快照） | 建头时写身份和空数组，阶段变化、收发消息、检索完成、初稿和终态更新。保留原 `gen、critic、rounds、rounds_done、degraded、reverted`。旧头无新键按历史读取 |
| `drafts.quality` | `discussion_header_id` 为本次旧式讨论头 ID。`unassigned_search` 为未绑定的旧轻量来源快照 | 首次覆盖旧资料前保护旧快照。无旧来源不增加空快照。原 `run_id` 继续只指普通运行 |
| `search.state、mode、parent_run_id` | 状态字符串，取 `not_needed、disabled、searching、failed、empty、filtered、ready、unknown`。获取方式为 `live、cache、reuse、unknown`。复用时记录已核验父运行 ID | 无来源证据用 `unknown`，无父次为 `null`。部分失败从各渠道状态计算。结果有候选即 `ready`，引用阶段另算 |
| `search.providers[]` | `provider` 渠道、`state`（`disabled/running/ok/empty/failed/timeout/unknown`）、`cached` 命中缓存、`query` 安全搜索短语、`raw_count` 原始数、`kept_count` 该渠道过滤后数量 | 各渠道返回或超时时写入。数量未知或短语不可展示为 `null`。渠道数量不可相加充当全局去重数 |
| `search.candidates[]` | `id` 本次局部编号、`title` 标题、`url` 安全原文链接、`site` 站点、`date` 原发布时间、`providers` 渠道数组、`summary` 可公开的简短摘要 | 按既有排序保存。只取明确摘要或片段，最多 200 字，不从网页正文截取。未知字段留空 |
| `search.selected[]、initial_cited_ids、complete` | 选用数组各含 `id` 候选编号、`evidence_id` 当次选用编号、`reason` 选择理由。`initial_cited_ids` 为初稿有效引用编号数组。`complete` 表示是否完整保存候选清单 | 选文完成后写选用关系，初稿声明后写引用，未知为 `null`，已确认没有为 `[]`。普通生成的引用按原 `claims` 读取，不重复保存。旧快照缺完整性证据为 `false` |

## 七、新增或修改接口

沿用应用鉴权。新接口只读，路径 ID 为正整数，`record_key` 只接受第 5.1 节的类型和编号。正常返回 200，非法格式或视图返回 422，无权访问返回 403，不存在、已删除或记录与草稿不匹配返回 404。错误统一用安全的 `detail`。历史缺字段和无来源均正常返回，不触发补跑。

| 方法及路径 | 请求 | 响应、兼容和错误 |
|---|---|---|
| 新增 `GET /api/drafts/{draft_id}/history` | 无请求体，打开相关标签或状态变化时读取 | `{draft_id, active_key, items}`。`active_key` 为该稿执行中的记录键，无则 `null`。`items` 为倒序轻量摘要，空为 `[]`，不带正文、原始 JSON 或来源详情 |
| 新增 `GET /api/drafts/{draft_id}/history/{record_key}` | 查询 `view=discussion`（默认）、`sources` 或 `revision` | `{draft_id, record, view, data}`。`record` 与列表摘要同形，只加载指定一次、一个视图。未记录该视图返回空数据和原因，禁止回退其他记录 |
| 加强校验的 `PATCH /api/drafts/{draft_id}` | 沿用编辑器提交的标题、封面字、正文等可选字段，空请求体对象也须检查归属 | 返回原草稿详情并过滤内部快照。无权访问 403，草稿已删除或不存在 404，字段不合法 422 |
| 加强校验的 `GET /api/drafts`、`GET /api/drafts/{draft_id}`、`GET /api/drafts/{draft_id}/versions` | 原列表筛选、分页或路径 ID | 保持草稿数组、单稿及版本数组形状。无当前主博主列表返回空，历史只对可见草稿开放。列表和详情不附加新快照及补写两份正文 |
| 加强校验的 `GET /api/drafts/{draft_id}/generation-runs/latest`、`GET /api/drafts/{draft_id}/discussions`、`GET /api/drafts/{draft_id}/debate-status` | 原路径 ID，无请求体 | 依次为最近一次生成摘要、旧消息数组、`state/kind/note/actor/phase/round/rounds` 及兼容 `status`。最近一次不存在仍为 404，旧消息可为空。原接口保留现有用途，不透传新增内部字段 |
| 沿用 `POST /api/drafts/generate-async`、`POST /api/drafts/{draft_id}/rework` | 前者传 `topic、query_source、origin`，后者可选 `angle_id、supplement、retry、review_only` 之一 | 生成返回 `task_id、draft_id、run_id`，重跑返回 `task_id、run_id、message`。原请求错误 400/422，冲突 409。每次实际新运行各留一条记录 |
| 沿用并校验 `POST /api/drafts/{draft_id}/discuss` | 无请求体，仅原有适用稿件 | `{task_id,message}`。缺原文或正文为 400，存在新普通生成仍为 409。历史查看不调用 |
| 沿用 `POST /api/benchmark/rewrite`、`POST /api/benchmark/rewrite-source` | 前者传 `key、title、text、benchmark_name、post_id、work_id、tags`，后者传 `video_id、post_id、work_id` 中一项 | 沿用 `{task_id}`。无主博主或素材不可用按原入口报错，入队后的失败随原任务反馈。创建草稿后绑定本次运行头 |

**新增响应字段。** 可选标量缺失用 `null`，数组无项为 `[]`。记录只含本稿数据，前端不解析数据库 JSON。

- 摘要 `record` 含 `record_key`、`kind`（`generation、rewrite、discuss、legacy、orphan、snapshot`）、`action`（具体操作，普通稿区分生成、重新生成、重试、仅复核）、`created_at`（原始时间）、`status`（`queued、running、needs_input、needs_review、succeeded、failed、interrupted、unknown`）、`stage`、`current`（与已保存稿一致）、`quality_passed`（当次质量通过）、`reverted`（有回退标记）、`has_revision`（可查看补写）和 `notice`（安全提示）。
- `discussion` 的 `data` 含 `steps、rounds、rounds_done、degraded、duration、notice`。`steps[]` 含 `kind、round、status、created_at、actor、model_label、text、reused_from、review`，依次为阶段或消息类别、轮次、阶段状态、时间、角色、真实模型、可见产物、复用记录键、审稿信息。`review` 仅取评分、逻辑结果、维度、原句、问题和建议，按第八节白名单投影。时间、模型或轮数缺失不得用当前设置填补。
- `sources` 的 `data` 含第六节的 `state、mode、providers、complete`，以及 `reused_from`（同稿复用记录键）、 `partial`（部分渠道失败）、`counts`（`candidate、selected、cited`）、`citation_state`（`pending、confirmed、initial、unknown`）、`items、notice`。每项为公开候选字段加 `selected、reason、cited、quotes`。`quotes[]` 含 `field、text、location`，定位状态为 `unique、changed、multiple、missing、unknown`。缺可靠句子映射时为空。旧来源仅能核实名单时保留名单，未知关系不填否。
- `revision` 的 `data` 含 `state、original_script、expanded_script、original_duration、expanded_duration、notice`。按本次已有正文分别计算与 R-286 `duration` 同形的只读统计，不写库。缺哪份正文就将该份正文与统计置空。没有补写时仅提示原因，不从其他记录或当前稿补正文。

## 八、数据来源与原始字段明细

| 来源与原始字段 | 落库、展示与更新时间 | 缺失处理 |
|---|---|---|
| 作者输入及草稿 `drafts.id、creator_id、status、title、cover_text、script、version`，当前主博主 `creators.id、kind、deleted_at` | 按请求校验归属和稿件可见性。标题、封面、正文即时计算内容一致性，前端另查未保存编辑值 | 无可见主博主或草稿拒绝详情。缺当次正文不定位 |
| `generation_runs.id、creator_id、draft_id、status、stage、created_at、updated_at、quality_passed、error`，`input_context.parent_run_id、angle_id、review_only、retry、origin` | 创建、推进和结束时由原任务保存。计算记录键、顺序、实际操作及复用关系，错误只给安全说明 | 父次不匹配不复用。无可靠结果不宣称通过 |
| `evidence_json.pitch、questions、limitations、online_sources`，`angles_json、selected_angle_json、blueprint_json` | 构思完成时记录讲法、追问和旧版备选。`online_sources.id/title/url/site/date/provider/providers/reason` 是本次已选外部依据。`references` 是站内样本 | 无新快照仅展示已保存的外部入选资料，旧 `summary` 可能含网页正文，不直接下发 |
| `attempts_json.stages、write_count、expand_count、review_count、legacy_discussions`，`model_trace_json.pitch/writing/expand/review` 内 `vendor、model、used_slot` | 尝试和完成时记录阶段、次数、完成时间、复用来源与实际模型。迁移数组按原消息字段读取 | 缺阶段不补造。未记录模型显示历史提示 |
| R-286 `draft_json.duration.chars、seconds、min_chars、missing_chars、met`，`duration_revision.original_script、expanded_script、state` | 分别对应有效字数、预计秒数（字数除以 4，不取整）、最低字数、差额、达标，以及补写前后文本和状态。写稿及补写阶段由 R-286 更新 | 状态为 `running、accepted、too_short、needs_input、failed、interrupted`。无补写不存两份正文，本需求不重新判定时长 |
| `draft_json.title、cover_text、script、claims[].field/text/evidence_ids`，`reviews_json[].content_hash、executed、logic_passed、author_score、attraction_score、watch、issues、hard_issues、edits` | 写稿、复核时生成。按原审核结果展示，维度只取 `score、quote、reason`，问题取 `dimension、quote、problem、fix`，建议取 `quote、replacement、reason`。服务端核对原句与外部证据 ID | 未审核、未校验、未定位分别提示，不把缺分当零分 |
| `draft_discussions.id、draft_id、round、kind、actor、content、used_slot、vendor、model_id、created_at`，迁移数组同名字段 | 原消息生成时写入。运行头保留配置、轮次、降级、回退及第六节新增信息。普通消息保留可见正文及真实模型 | 旧头缺入口时统称历史讨论，无可靠时间不推断 |
| `drafts.quality.search_queries、online_sources、references、sources、outline_drift`，原始初稿返回 `sources` 序号 | 分别为历史搜索信息、候选、选用、初稿引用和论点漂移提示。新任务检索和初稿完成时分步留存到本次运行头 | 无明确轮次单列，已丢失内容不补造。`drafts.source_ref` 仅为对标原素材 |
| 豆包 `Result.WebResults[].Title、Url、SiteName、PublishTime、Summary、Snippet、Content`，DeepSeek `results[].title、url、site_name、date、summary、snippet、content` | 原适配器在本次检索时归一为标题、链接、站点、日期、摘要和正文。渠道名由程序标注。正文仍仅用于原检索筛选及生成，轻量快照只存第六节公开字段。豆包在适配器用 `Content` 兜底 `summary` 之前单独提取公开摘要 | 缺站点可取合法域名，缺日期留空。调用失败和成功空结果分开 |
| `evidence` 的 `sources、selected、queries、log_ids`，`web_search_logs.draft_id、creator_id、source、query、results、used、created_at` | 快照直接取本次服务返回结果。日志按现有机制留存，不能跨次配对或用作成稿引用判据 | 缓存无新日志仍可有来源。日志写入失败不影响已有快照 |
| `background_tasks.id、kind、status`，`app_kv` 中 `draft_ai:{draft_id}` 的 `state、kind、phase、actor、round、rounds、note` | 任务执行时更新，供原状态条、刷新恢复与中断核验。历史详情按本次归属读取 | 状态键已清除时看对应运行终态，不能把其他任务进度显示在历史记录中 |
