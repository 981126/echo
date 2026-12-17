# R-281 开发设计 · 选题去重、热点接通与跨领域挖掘

- [对应需求](../requirements/R-281-topic-evidence.md) · 2026-12-17 · M282 · 已实现，已用本地数据和模拟任务核验
- 对接 R-280 来源契约。R-279 为可选模型切换，默认关闭 OpenAI。复盘页推荐归 R-282。以下为拟开发方案，窗口、阈值和取样比例是首版可验证的默认值。

## 1. 开发背景

`topic_mining.fetch_and_store` 写 `hot_topics`，灵感池也读取该表，`opportunity._weekly_pack` 却读 `topic_ideas.source='hot'`。应用中找到的灵感写入路径 `platform_sync.pool_ideas_from_comments` 写的是评论。本次快照热榜累计 2,840 条，热点灵感 0 条。周包现在还会把热点统一设为需求 1、点赞 0。

`_llm_comment_clusters` 先从全局未使用评论按赞取 60 条，再过滤和归类。本次快照按此路径取样，过滤前 60 条仅 8 种文本、本人 0 条。周包走本地聚类，灵感池按日取本人的评论，两者不套用这个样本结论。现有 `samples` 取作品标题，生成时易丢掉原话。`score_title` 用「知识」扩展词时，「猫为什么喜欢纸箱」和「为什么面试突然没了下文」均得 1 分。

**交付目标**为接通周灵感包的热点来源，先去重再排序，分开主博主与同行的评论。推荐保留来源、观众原话和创作角度。

## 2. 涉及的技术

| 位置 | 变更 |
|---|---|
| `backend/app/api/{topics,opportunities,platform}.py` | 延续 FastAPI 原路径，解析当前主博主、入队和兼容字段。任务状态沿用 `api/tasks.py` |
| `backend/app/services/{topic_mining,ideas_service,opportunity}.py`、`core/ideas.py` | SQLAlchemy 批量读、来源归属、去重和本地排序。单独区分主题实词和泛词，复用 `_clean/_norm/_sim`、现有禁区规则及作者原文校验 |
| `services/prompt_catalog.py`、`scheduler.py` | 复用已有 `opportunity_comment_cluster/opportunity_gap` 注册和版本机制、现有周报任务，不加平台、模型、队列或定时任务 |
| `frontend_v2/src/pages/topics.tsx`、`hooks/use-task-scope.ts` | React Query 存本主博主的原始灵感。任务结果和产生该结果的任务编号成对保存。复用 Framer Motion、`waitTaskResult` 与写作入口 |

## 3. 开发流程图

```mermaid
flowchart TD
    A["打开选题，确定主博主"] --> B{"选择操作"}
    B -->|抓取更新| C["沿用平台抓取，保存成功来源"]
    C --> D["刷新当日灵感，保留旧周包并提示更新"]
    B -->|查看灵感| D
    B -->|提问榜、周包、缺口| E["绑定主博主并创建或恢复后台任务"]
    E --> F["分来源去重、筛选、排序，准备本地结果"]
    F --> G{"有新材料需要模型归纳？"}
    G -->|是| H["只处理去重后的候选，逐条核验引用"]
    G -->|否| I["本地结果及原因"]
    H -->|失败或不合格| I
    H -->|通过| J["保存任务结果，分组显示"]
    I --> J
    D --> K["查看原话或调整角度"]
    J --> K
    K --> L["一键生成，后端按归属还原来源"]
    L --> M{"有效？"}
    M -->|是| N["打开 R-280 对应草稿"]
    M -->|否| O["保留输入，提示刷新依据"]
```

## 4. 数据流转图

```mermaid
flowchart LR
    A["平台热榜或联想"] --> B["hot_topics"]
    C["topic_ideas 评论原文"] --> D["本人、名下对标分池"]
    E["creators / creator_accounts / platform_posts"] --> D
    D --> F["不同原话、作品与来源引用"]
    B --> G["选题候选合并与排序"]
    F --> G
    H["确认人设、作者原话、已讲标题"] --> G
    G --> I["background_tasks.result"]
    I --> J["task 编号与原始数组下标"]
    B --> K["hot 或 comment 原始编号"]
    C --> K
    J --> L["服务端校验、重读并生成证据快照"]
    K --> L
    M["作者选定角度"] --> N["generation_runs.input_context.origin"]
    L --> N
```

## 5. 实现细节

### 5.1 统一热点读取

- 周包与缺口从 `hot_topics` 读上海自然日今天至前 6 天，保留灵感池按日查询。周包不再依赖 `topic_ideas.source='hot'`，不复制历史记录。热点刷新只在作者点击或现有调度触发，生成周包不会重新抓取。
- 同平台同日同原题利用已有唯一键。重复抓取时仅用非空的新热度、链接更新旧值。给新记录的 `raw` 合并 `source_kind`，区分 `trend`、`suggestion`、`mock`。旧记录无标识为 `unknown`，显示「平台收录」，不宣称实时榜单。已知模拟记录不参与正式推荐。
- 同一平台同类同日先按规范化标题去重，再按可解析的非负热度降序排名，空值不参与热度加分。跨平台和跨日同题折为一张卡，保留各平台最新出处。只用每个平台内部排名，热度不跨平台求和。先过滤禁区再记入候选。统一记录平台状态、抓取条数、实际新增、更新及未变化数，单平台失败保留其他成功数据。

### 5.2 评论先去重，再分配候选

1. 任务创建时固定 `owner_id`。近 30 个上海自然日按 `source='comment' AND used=false` 批量读必要列，不提前按赞截取。主博主本人为 `creator_id=owner_id`，同行必须是 `kind=benchmark AND parent_id=owner_id`。作品存在时经 `post.account_id → creator_accounts.creator_id` 核对。缺作品、广告、归属冲突或不明的记录不进推荐，计入排除数。灵感池原始评论沿用当日、本人范围。
2. 原文单独保留。比较键做 Unicode NFKC、`_clean` 去提及与表情、`_norm` 去标点空白并小写。沿用 `_low_value` 排除纯赞美和不足 4 字的噪声；含有效提问的以原始标点辅助判断。询价、代做、闲聊和求联系方式不进推荐，模板下载只保留在原始池。空键丢弃。按 `(creator_id, post_id, 比较键)` 跨日折叠，取最新的原文、日期和编号，点赞取最大值。再按 `(本人或同行, 比较键)` 合并，保留不同作品和博主编号。不把累计收录次数、点赞和不同原话数当作人数。
3. 各池独立按提问优先、涉及作品数降序、最新收录日降序、最高赞降序、代表编号升序取样。本地最多本人 250、同行 250。AI 取本人 30、同行 30，单侧不足可用另一侧补足总量 60，保留原来源。之后在同池内用 `_sim≥0.75` 归组，短句不足 8 字只完全匹配；不足 4 条跳过模型。模型每组须有至少两个有效同侧编号，只对同池成员编号分组，越界、重复、跨池编号删除，未覆盖的有效问题回落本地分组。
4. 同一问题在提问榜按池展示。`limit≥2` 时两池有数据各留至少一席，从本人开始交替取，某侧不足再补位。周包合并同一需求，但 `quotes` 明确保留两种身份。`samples` 继续承载旧作品标题供旧展示，原话只来自 `topic_ideas.title`。展示不同原话数和作品数，禁用「N 人问」。

### 5.3 推荐理由与扩边

- **作者信息。**只用当前作者已确认立场、话题和禁区，近期 30 条非广告发布作品的主题与确认标签，以及通过原文复核的本人 `viewpoint/experience`。从 `ideas_service.persona_profile` 的候选词移除「怎么、如何、为什么、是不是、知识、经验、教程、干货、方法、其他」等泛词，保留长度 2～12 的具体词。禁区先挡。只有泛词交集得 0 分，无有效画像标「待判断」。原始灵感仍可由作者自选。按批读取作者出处并核对原句，选题阶段不调用会增加作者素材使用次数的写稿检索。
- **合并证据。**按相同规范化标题或 `_sim≥0.75` 合并近似问题，短句规则同上。热点与问题至少命中同一具体对象或语义动作，或共同的多个非泛词、长达 4 字的共同具体短语，才可以把评论作为该热点的相关提问。只能标「相关问题」，不能推断评论针对该事件。缺少评论保留空数组。本人依据优先选经过原文核对的单句，按匹配分降序、编号升序只取 1 条。每句 8 至 180 字，命中具体对象、连续四字短语、至少两个非泛词或同一动作才可作为直接证据。例如“优化简历”和“简历写得差”可以关联。作品标题同样要有具体关联，标签只证明主题相关。每批同一句本人原话用一次，同一作品标题或标签最多两次。
- **熟悉方向。**问题或热点与本人作品主题或已确认立场至少共享 1 个具体词，且能指出一条具体观众问题或一条相关本人原话。**拓展尝试。**新场景关键词未出现在已讲标题及所引原话中，同时存在真实的新问题或近期热点、可引用的本人既有观点，两者通过同一具体问题连接。候选需记录旧观点、新场景与待讨论的问题。例如「任务分配」连接到此前未讲的「AI 办公」。无交集、无可核对依据的跨界题只留在原始池。
- **生成角度。**本地优先用原问题作切入点，配上能实际引用的作者观点或热点原题。只有热点和作者观点时，提出可检验的问题，保留两份出处，不推断事件细节。缺口增强只让现有模型根据最多 20 条入围记录及每条最多一条本人引用、三条观众原句、最近 40 条已讲标题返回 `candidate_id/title/angle`。限定只能引用提供的编号，来源、引文、评分和身份由程序填入。空角度、标题复述、无引用、禁区和重复的结果丢弃，用本地候选补位。无合格题时返回空列表和原因。
- **去已讲与排序。**对本人的 `used/done` 稿及非广告已发布视频按各自最近 400 条标题比对。完全一致剔除，`_sim≥0.62` 标可能已讲，只有存在此前标题未提及的明确新场景和原始问题才保留并标「旧题新问题」。各方向独立计分，命中本人原话 +3、本人观众提问 +3、至少两名同行出现同一需求 +1、近两日热点 +2、其余七日内热点 +1、该平台当日热度前 20% 且至少 5 个有效值 +1。每项只计一次，两档新鲜度互斥。相同分按最新来源日期降序、来源编号升序。周包前五席中有合格拓展题则保留一席，有合格热点也保留一席，可以是同一题；少于两席按总分取。其余按分补齐，返回数仅为上限。缺口优先未讲的拓展题。排序分只解释推荐顺序，不是预测播放量。

### 5.4 结果复用、任务与页面状态

- 本地周包、规则去重、展开原话和换批不发外部请求。保留既有 TikHub 次数管理、提问榜聚类与缺口增强。相同输入优先复用有效结果，新问题合批分析，原文按候选编号引用，避免重复发送。没有有效输入就跳过；模型超时或响应损坏时保留可用本地结果并说明原因。已有定时任务和聊天工具使用同一逻辑，不新加预热。
- `find_running_task` 按 `kind+owner_id+limit+use_llm` 中适用项匹配，后台始终使用创建时的主博主。缓存按作者、日期、输入数据版本与参数隔离，采集成功或人设变化后失效；若无法保证时效则直接重算本地周包。沿用后台 `pending/running/done/failed`，用已有三参 worker 的 `update` 写进度。任务结果内保持原始数组顺序。
- `useTaskScope` 按主博主编号分开存储。显式保存最近一次成功的 `{taskId,data}` 与运行中的任务号，恢复时先核对归属。保持旧结果可见，成功再一并替换；失败或轮询超时保留可恢复编号并提示，重试先查原任务。按原数组下标绑定卡片后才能分组、筛选和排序。前端用现有切换动效，移动端折行，遵从减少动画偏好。切换主博主清掉旧页面结果并隔离查询键。

### 5.5 将推荐交给写稿

`opportunity.resolve_topic_source(db, creator_id, source_id)` 返回 `{title,angle,sources,quotes,author_refs,track,reason}`。R-280 在创建草稿前调用，服务端生成 `origin.evidence`，作者最终讲法放在 `origin.angle`。来源文本只作引用，同行的内容不得当作作者经历。

| source_id 格式 | 解析和归属 |
|---|---|
| `task:125:0` | 正整数任务号和从 0 开始的原始数组下标。仅接受 `done` 的 `opportunity_weekly/opportunity_gap` 的 `items` 或 `opportunity_clusters` 的 `clusters`。`payload.owner_id`、`result.owner_id` 均须等于当前主博主，先校验来源编号、原文和引用归属，再读取该卡 |
| `hot:81` | 按 `hot_topics.id` 加载公共原始热点，重新检查当前禁区。直接自选无观众证据时返回空列表 |
| `comment:92` | 按 `topic_ideas.id` 读取 `source=comment`、归属本人且与作品一致的原话。同行只能从已核对的本人任务卡引用 |

只接受上述格式，拒绝额外的客户端证据。无归属的旧任务可走原有无 `origin` 的手动写稿路径，明确提示历史结果无可验证来源，不能自动补成新卡。新卡缺来源时不回退到无证据生成。首次生成保存服务端快照，再次打开草稿不依赖任务保留期。

## 6. 新增或修改的表结构及字段

不新增表、列、索引或约束，无 Alembic 迁移。沿用现有 Text JSON，以下为增量契约。实现时同步 `docs/DATABASE.md` 的 JSON 说明。兼容旧记录，不重写存量。

| 表与字段 | 内容、逐字段含义 |
|---|---|
| `hot_topics.raw` | `source_kind` 为来源类别，历史缺省 `unknown`，保留原 JSON 其余键。`heat/url` 同日重复抓取可用有效新值更新 |
| `background_tasks.payload` | 三类推荐新增 `owner_id` 主博主编号，保留 `limit` 总条数上限、`use_llm` 是否沿用模型聚类 |
| `background_tasks.result` | `owner_id` 所属主博主，`generated_at` 生成时间，`engine` 为 local 或 llm，`note` 可读降级或空态说明，`warnings[]` 含 code、message。`counts` 中 hot、mine、peer 各含 raw 原始行数、unique 去重后数、selected 入选卡数，另有 excluded 按原因计数。`clusters/items` 兼容旧键 |
| 每张卡 | `title` 选题，`angle` 建议讲法，`reason` 推荐依据，`track` 为 familiar、explore 或 raw，`score` 排序分，`duplicate` 是否相近，`new_context` 新增场景或空，`question_count` 不同原话数，`post_count` 作品数。保留旧 `slot/tier/matched/samples/count` 等字段，其中 count 为不同原话数，samples 为作品标题 |
| 卡片 `sources[]` | `kind` 为 hot 或 comment，`id` 对应源记录编号，`platform` 平台，`title` 热点原题或原作品名，`date` 收录日，`post_id` 作品编号，`url` 可用原链接，`heat` 原始热度，`source_kind` 榜单或联想类型。不适用项为空 |
| 卡片 `quotes[] / author_refs[]` | 原话项 `idea_id` 对应来源、`side` 为 mine 或 peer、`creator_id` 来源博主、`post_id` 作品、`text` 原文。作者项 `kind` 为 asset、tag 或 video，`id` 记录编号，`video_id` 可核实作品，`text` 逐字原句或标签文字。无证据为空数组，标签不能显示为本人原话 |
| `generation_runs.input_context.origin` | R-280 写 `kind=topic`、`source_id`、`angle`、可选 `experiment` 验证目标及 `evidence` 快照。原始推荐角度保留在快照，作者修改只影响外层 angle。原有 query_source 不变 |

## 7. 接口、请求、响应和错误

沿用现有鉴权。查询参数均可省略，无需请求体的 POST 仍可空提交。未列出的账本、归因、发布关联和每日创作接口不改。

| 方法与路径 | 请求 | 成功 | 错误或降级 |
|---|---|---|---|
| `GET /api/topics/hot` | `date`，默认今天 | `date,total,items[]`，保留 platform/title/heat/url/score/matched，补真实 id、source_kind、匹配状态 | 空列表正常，不能用前端负数下标当来源 |
| `GET /api/platform/topic-pool` | `date`，默认今天 | `date,total,items[]`，本人评论去重，保留 id/source/title/detail/post_title/platform/likes，补 post_id 和匹配状态 | 无本人时无本人评论，不返回其他账号数据 |
| `POST /api/topics/refresh` | 无 | `{task_id}`，完成 `fetched,platforms[]`，每平台有 platform、status、fetched、added、updated、unchanged、note | 部分失败显示具体平台，全失败保留旧数据并给原因 |
| `POST /api/opportunities/comments` | `limit=15` 限 1～50，`use_llm=true` | `{task_id}`，结果 `clusters[]` 及第 6 节字段，保留 total_comments/scanned | 不能调用模型则本地分组 |
| `POST /api/opportunities/weekly` | `limit=20` 限 1～40 | `{task_id}`，结果 `items[]`、covered_count 和第 6 节字段 | 无合格结果返回空数组与原因 |
| `POST /api/opportunities/gap` | `limit=6` 限 1～12 | `{task_id}`，结果 `items[]` 和第 6 节字段 | 增强失败时仅返回可核验的本地候选 |
| `GET /api/tasks/{task_id}` | 现有正整数任务号 | 原 TaskOut，status、progress、note、error、payload、result。result 仍为 JSON 字符串，前端沿用 waitTaskResult 解析 | 404 任务不存在。失败读 error，旧结果字段缺失按历史数据展示 |
| `POST /api/drafts/generate-async` | 保留 `topic,query_source`，选题页传 `origin={kind:"topic",source_id:"task:125:0",angle:"…"}`，可选 `experiment` | R-280 返回 `task_id,draft_id,run_id`，打开 `/drafts?id=<draft_id>` | 422 格式错误，404 来源不存在或越权，409 未完成、证据失效或相应功能未上线 |

三类推荐入口无当前主博主返回 409 并提示先选择。参数类型错误 422，limit 数值沿用截断。异步失败通过任务结果的 `warnings` 或错误信息说明，不能把平台失败显示成成功抓到 0 条。

## 8. 数据来源与原始字段明细

| 来源与原始字段 | 存放字段及用途 | 更新时间与缺失处理 |
|---|---|---|
| 现有抖音 TikHub `data.data.word_list[].word/hot_value`，公开源 `data.word_list[].word/hot_value` | `hot_topics.title/heat`，平台为 douyin | 现有抓取时更新。空标题跳过，无热度或链接留空 |
| B 站 TikHub `data.data.trending.list[].show_name/keyword/heat_score`，公开源 `data.list[].title/stat.view/short_link_v2` | 同表 title 优先 show_name 后 keyword，heat 为源热度或播放数，url 为合法链接，平台 bilibili | 同上，不将播放数与其他来源热度直接比较 |
| 小红书 TikHub `data.data.sug_items[].text`，公开源 `data.items[].word/hot_value` | 同表 title、heat，平台 xiaohongshu。前者 raw.source_kind=suggestion | 联想词不补热度，空列表不伪造趋势 |
| 适配器类型、程序日期、数据库编号 | `hot_topics.platform/raw.source_kind/topic_date/id` → sources 的平台、类别、日期和编号 | 抓取时写，id 由数据库生成。无可用日期不进近期推荐 |
| `platform_post_comments.text/likes/post_id` 经原有同步，`platform_posts.id/title/account_id/is_ad`，`creator_accounts.id/creator_id/platform` | `topic_ideas.id/source/title/likes/post_id/post_title/creator_id/platform/snapshot_date/used` → quotes 与 sources。标题列是评论正文，作品标题独立保存 | 同步时入池，生成推荐时重核。空正文或归属异常跳过，缺赞按 0 仅用于排序，不传昵称 |
| `creators.id/kind/parent_id/is_current` | payload.owner_id、result.owner_id、quotes.side 与授权范围 | 入队及生成稿件前核对，无主博主不合并全部账号 |
| `persona_tags.id/creator_id/status/layer/category/label/description` | 具体词、禁区、author_refs 的 tag 项，限 confirmed | 推荐时读。缺项用可核实作品，否则待判断 |
| `videos.id/creator_id/status/is_ad/title/main_topics/tags/tags_confirmed/published_at`、`drafts.id/creator_id/status/title` | 作者主题、已讲判断与 author_refs 的 video 项 | 生成时读取，空标题跳过，发布时间缺失按编号倒序，不把草稿当已发布视频 |
| `author_assets.id/creator_id/asset_kind/status/content/evidence_refs`、`transcripts.video_id/corrected_text/transcript_text` | 只取 active，核对引用的 video_id、quote 是否在本人原文连续出现，写 author_refs 的 asset 项 | 按需批量复核，校对稿优先，原转写兜底，证据不全跳过 |
| 程序聚合、受限模型输出、作者手动调整 | 第 6 节各结果字段、题目与建议角度。作者输入仅写 origin.angle，未改则用卡片角度 | 任务完成时固化结果，写稿前再核验。缺模型结果回落本地，引用失效要求刷新 |

## 9. 开发与验证次序

1. 先加回归用例复现周包读错表、60 条仅 8 种且本人被截掉、泛词误匹配。验证无热点灵感时合格热榜可入选，重复点赞不叠加，旧榜和非所属对标被剔除。
2. 实现本地筛选和任务兼容，验证同题双来源、无评论、仅同行、旧题新场景、低样本、跨账号并发、重复输入复用、失效引用及错误任务类型。用固定数据比较改造前后去重覆盖与作者可用题目，真实快照数字不作永久门槛。
3. 对四类卡片及两类原始来源做接口和页面联调，检查筛选重排后原下标、角度调整、刷新恢复、局部失败、旧结果、移动端和减少动效。联测 R-280 的输入来源和打开对应草稿。开发完成后按仓库要求执行 `scripts/verify.sh` 并做前后端冒烟。本阶段仅写文档。
