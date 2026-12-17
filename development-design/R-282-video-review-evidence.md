# R-282 视频复盘按时间核对证据，按需分析关键片段

2026-12-17 · M283 · 已实现，已核对历史数据和本地媒体，外部模型效果待验证 · [产品需求](../requirements/R-282-video-review-evidence.md)

## 1. 开发背景

现有 `video_review_service.run_analysis` 提交下载和转写后先做归因，`pages/video-review/index.tsx` 等媒体任务结束再发起一次分析。首轮可能缺转写，离开页面也会影响第二轮。`video_review_attribution` 和 `video_review_advices` 各收到一份文字摘要，正文只截前 3000 字。回退规则可能仅凭字数判断持续对镜讲。页面没有完整展示 `warnings` 和模型降级。

本次在现有复盘中把本地计算、文字解释、按需音画观察分开。先保证关闭 OpenAI 也能看清曲线差值与台词边界，再允许作者对选中的短片段做单次授权。沿用原有复盘和视频关系，禁止将同账号其他作品的音画当成本片证据。

## 2. 涉及的技术

| 组件 | 改动 |
|---|---|
| FastAPI、Pydantic | 扩展 `api/douyin_review.py`、`schemas/douyin_review.py`，路由校验参数，业务校验放在服务层 |
| Python、SQLAlchemy、PostgreSQL | 复用 `video_review_service`、`video_review_comparison`、`video_review_timeline`、`video_review_topics` 及现有快照。短事务锁定作品或报告，外部调用期间不持锁 |
| 现有任务、事件通知、轮询 | 复用 `background_tasks` 与 `/api/tasks/{id}`，一条作品的分析由后端推进；音画按片段单独执行 |
| HTML 视频元素、现有 imageio-ffmpeg | 读取本地预览，按时间提取静帧和短音频。不向模型暴露文件路径、原片链接或完整视频 |
| 模型路由 | [R-279](R-279-openai-switch.md) 的 `llm_router.snapshot(db)` 和现有提示词注册表。复盘使用 `video_review` 有效路由，分能力校验 |
| React、TypeScript、已有动效组件 | 扩展现有复盘页、类型和任务钩子。时间轴与本地播放器联动，手动授权面板和证据卡复用已有组件 |

## 3. 开发流程图

```mermaid
flowchart TD
    A[选作品和使用已有数据或更新] --> B[核归属和正在执行的任务]
    B --> C{需要刷新或补齐吗}
    C -->|否| E[本地计算快照指纹]
    C -->|是| D[核对授权后按需补齐并等待完成]
    D --> E
    E --> F{命中可复用快照吗}
    F -->|是| G[展示报告与本地预览]
    F -->|否| H[对齐曲线和原句并计算差值]
    H --> I{文字模型可用吗}
    I -->|是| J[一次文字诊断并校验证据]
    I -->|否| K[只显示本地事实和限制]
    J --> G
    K --> G
    G --> L{作者选择分析片段吗}
    L -->|是| M[检查缓存与能力并展示本次范围]
    M --> N[仅发送获授权的片段]
    N --> O[分别核验音画证据并合并结果]
    L -->|否| P[选择可验证的改动]
    O --> P
    P --> Q[生成草稿并等待真实发布后对照]
```

## 4. 数据流转图

```mermaid
flowchart LR
    S[平台公开与创作者统计] --> D[(每日快照)]
    D --> B[同一时刻留存差与本账号基线]
    T[(已有转写和分句)] --> W[区间和前后文]
    B --> W
    C[(本片评论)] --> X[纯文字诊断]
    W --> X
    W --> R[(复盘快照和结论)]
    X --> R
    V[本地视频] --> U[作者本地预览]
    V --> J[获选片段的静帧或音频]
    J -->|单项授权| Y[支持对应能力的已适配模型]
    Y -->|来源和时间校验| R
    R --> U
    R --> G[(生成记录的来源证据)]
    G --> F[定稿与实际发布作品]
    F --> Z[核对采用情况和同周期指标]
    Z --> R
```

## 5. 实现细节

### 5.1 一次分析只执行一遍

1. 复用 `current_owner/own_post`，校验平台、启用账号、作品和本地文件所属博主。绑定不一致只开放确认一致的统计。无本地文件不准跳转到同题另一版本。打开页面、查看报告和本地预览不调用模型。
2. 默认读已有快照。`refresh=true` 才经账号策略刷新。已确认的下载、补转写交由原有流程；仅在来源明确且已有授权覆盖时执行。禁用复盘内无条件 `ensure_sentences`。缺分句可直接走粗粒度分析。转写和发送片段给模型是两次独立范围的授权，原片不得外发。已有转写不再发起整段语音识别。
3. 以作品行为锁，复查同作品在途任务，提交任务记录后释放锁。相同请求复用任务，不同范围返回 409。补媒体时记录关联任务，先完成依赖再接续分析，不占工作线程等待同一线程池中的子任务。媒体任务失败也可用已有有效输入产出部分结果。删除前端 `analyze(false)` 二次发单。后端阶段为检查、刷新或补齐、对照、文字诊断、保存。每次转段写进度和任务说明。
4. 输入指纹用排序后的 JSON 做 SHA-256，含账号和作品、实际采用的指标与参考快照值、分句和正文摘要、评论 ID 与内容摘要、选题关联材料版本、文件标识、规则及提示词版本、有效文字模型。输入无变化复用对应完成报告。更新数据不等于强制重做文字推理。旧 `force` 只要求重算本地数据，不绕过缓存或授权。某能力临时不可用产生的部分报告允许单独重试缺项。
5. 切页重进通过最新报告和运行任务 ID 恢复，原报告在新报告成功前一直可读。复用已有服务重启中断处理，关联的运行中报告标记失败并保留已完成阶段。重试先查已完成阶段和有效缓存，外部状态不明时禁止自动重发。失败不覆盖上一份成功结果。前端按作品 ID 丢弃过期响应，内容淡入和折叠约 180 毫秒，遵循减少动效偏好。

### 5.2 先画准曲线，再找要回看的区间

- 替换 `_charts` 按数组下标拼接的做法。两条曲线按同一快照的 `key/time` 解析为毫秒，用相同时间精确连接。仅接受有限数值且比例在 0 到 1 之间。顺序打乱先排序，相同时间相同值合并，同时间冲突值丢弃并提示，时间格式错误不转为 0 秒。缺任一参考端点时差值留空，不插值、不跨快照补点。自己历史作品中位数与平台参考曲线分别标注。
- 最新本片曲线不可靠或有效点不足 5 个，按日期倒序找同一作品最近一份可靠完整快照，两条线必须一起取用。播放量优先取该日 `raw.item.metrics.view_count`，缺失时只允许同日 `platform_post_stats.plays`。在 `charts.retention` 记录 `historical/data_at/plays`。最新统计仍保留，文字分析须区别两个时期。没有合格快照就不提供历史对照。
- 复用 R-265 的可靠性门槛。播放不少于 200、曲线可靠且有效点不少于 5 个才识别流失区间。第 0 秒归一化起点单独看 2 秒跳出率。相邻点下降至少 5 个百分点且相对下降至少 8% 才入围，相邻命中最多合并两个间隔，按首尾相减。分母为 0 不算相对下降。无可靠曲线只显示指标和开场观察，不给异常标签。
- 在截取前三段前计算 `本条跌幅 = 100 × (本条起点 − 本条终点)`，参考同算，`差值 = 本条跌幅 − 参考跌幅`。原值计算，四舍五入至两位小数展示。正值写「多跌」，负值写「少跌」，不重述为全程优劣。先排有对照且多跌的区间，按差值降序，再列无对照的区间，最后列不比参考差的区间。组内按本条跌幅降序、开始时间升序。最多三段，零候选时给首 6 秒观察，视频更短则截至结尾。
- `timeline_precision=sentence` 时取所有 `start_ms < 区间结束 且 end_ms > 区间开始` 的有效句及前后各一句，标明不同角色，不把边界外句当区间内台词。原句引用按原分句逐字校验。只有 `chunk` 时列重合的大段，`none` 时仅显示无时间的正文。没有逐句证据时不使用句子级断言。没有可靠时长或绑定不符时禁止对外截取。
- 记录 32 的 12 月 7 日原报告有 815009 次播放，当日稍后保存的曲线快照为 817658 次。12 月 11 日的 1067379 次只用于最新统计。实际回放用起止点 2 秒与 6 秒，本条 0.7283→0.4330，同类 0.7139→0.4603，输出 29.53、25.36、+4.17 个百分点，保留 3325 毫秒处的下一句边界。测试另构造满足门槛的中间点，不能仅凭两个端点认定异常。曲线覆盖两句时不把整段降幅归给后一句。

### 5.3 一次文字分析，逐条查证

保留 `build_comparison` 的同账号最近 30 条非广告候选，按主题相关度和发布时间取前 10，同一时长组满 5 条优先用该组。每项按发布天数取快照，若回退到更晚的最早记录，明确标示周期不同。有效样本不足 5 条只报数，不定整体优劣。

合并原来独立的归因和指标建议请求，使用注册的 `video_review` 文字提示词，一次返回片段 ID、证据 ID、能证实的现象、可能解释、另一种可能、具体改法、要观察的指标。只发标题、指标与对照、片段上下文、评论和已确认的相关作者材料。先放区间内原句，再放相邻句、开头与结尾，剩余空间按原文顺序补齐，转写在 10000 字内使用全文，超过时取前 8000 字和最后 2000 字，另含分析区间原句，明确记录实际发送的文字范围，不把摘录称为全文。评论按本片点赞降序、ID 升序，去重取前 20 条，去除昵称和可识别联系方式。转写与评论视为引用材料，不执行其中指令。

结论只引用本次发送的 ID，数值与时间由程序回填，台词与评论必须为原文连续子串。每项内容解释必须有对应原句或真实音画证据和可用指标，单有一项只能报告事实。文字路径禁止生成镜头、表情、行为、语速和声调断言。错误 ID、越界引用或证据类型不符的条目丢弃，无法校验时只展示本地数据。允许零建议，不回退到按字数猜镜头的模板。按证据完整、区间优先级、原始位置选一个改动，指标取现有 `SPEC_MAP` 中可测的一项。核验失败不自动反复生成。

### 5.4 仅按需提取和发送音画

1. 本地预览用已绑定的 `/media/videos/{filename}` 和浏览器时间定位，文件名由后端按所属作品生成，禁止传入路径。默认取区间前后各 2 秒，若截断转折句则按相邻分句边界扩至该句结束，限制在视频范围内并展示实际起止。视频很短时不得以截片名义外发全部音轨，覆盖全片时缩短到所选局部或禁用音频。画面取起始、中点、结束前的可解码帧，去重并记录实际时间，出现明显转场可补上相邻变化帧。原声只取此段，单声道 16 kHz，禁止发送原视频或可下载地址。无文件、音轨或解码失败仅关闭该项。
2. `GET /api/settings/models` 的 `model1/model2/openai` 对象分别返回 `ready` 和 `capabilities.text/image/audio`。服务端重查 `video_review` 实际路由，未适配对应媒体输入或能力为假时禁用外发。不得从模型名猜测能力，不因图片或音频缺失切换 OpenAI。OpenAI 为 R-279 独立可选目标，仅从 `.env` 读密钥，默认关闭。现有 DeepSeek、Kimi 可按已配置的文字能力完成上述诊断。
3. 预览和模型调用独立。作者先得到本次提供方、模型、时间、帧数或秒数。后端以博主、报告、片段、模态、素材版本、路由和实际时间生成范围摘要。授权请求须显式带回该摘要和所选模态。提交时重新核对，任一变化重新确认。处理同一片段只提取一次，禁止全片轮询。临时文件在结束或失败后清理，不在数据库存音画字节。
4. 媒体缓存键为同一博主、作品、本地文件版本、起止毫秒、实际采样方案、模态、模型及提示词版本的摘要。文件版本使用素材 ID、文件名、大小和高精度修改时间，发生替换立即失效。按同作品历史快照复用独立的可见或可听观察，重算变化的数字，不能把旧数据结论移植过来。检查缓存再展示确认，执行前再查缓存和同键任务。不同模态分开记录，任一失败保留其他结果。
5. 沿用现有 `budget_settings.budget_for(db, "video_review")` 单次输出 token 设置和原 TikHub 次数机制。优先把处理集中在有信息差的片段，复用已有转写、曲线和媒体观察，保留理解语境所需的内容。不增加计价、余额或每日额度控制。
6. 画面输出只允许引用实际帧时刻上的可见事件，禁止用几张图推断整段镜头或心理。原声输出必须在真实截取范围内，标出可听的停顿、重音等可核对现象。不由转写空隙推断沉默。仅在该模态成功处理且返回校验有效时计入已看或已听，缓存须标原处理时间。没有证据直接标缺失。每一段可回看，明确时间重叠不能证明原因。

**首批接通的输入与核验**

- 关闭 OpenAI 也要能处理图片。复盘选择项目现有的 Kimi 槽位、型号为 `kimi-k2.6` 且视觉适配可用时，按 [Kimi 视觉输入文档](https://platform.kimi.com/docs/guide/use-kimi-vision-model.md) 向原厂商 `/v1/chat/completions` 发送一次多图请求。`messages[].content` 交替放入带帧编号和实际毫秒值的 `text` 与静态 JPEG 的 `image_url.url` 数据 URL。限定为选中片段内去重后的起点、中点和末尾三帧，变化处最多补前后各一帧。保持比例，长边初始不超过 960 像素，不放大。看不清的字留空。只读最终回答中的观察，校验帧编号，Kimi 该路径设 `audio=false`。若服务拒绝图片，保留文字结论并标明图片未处理。
- 作者另行启用 OpenAI 并选中复盘时，R-282 在 R-279 的选项中加入支持[原声输入](https://developers.openai.com/api/docs/guides/audio-understanding)与[图片输入](https://developers.openai.com/api/docs/guides/images-vision)的 `gpt-6.3-astra`，不修改默认型号。复用 Responses 请求和关闭检查。按授权附带 `input_image.image_url` 静态图片或 `input_audio.audio_url` 局部 MP3 的内联数据 URL，同时选择两项时仅合并未命中缓存的部分。禁用文件上传、远程链接和自动重试。两种观察分别核验，稿件、评论和全片统计无需随媒体再发。
- 发送时只附本段必要原句、时间范围和核对问题。要求返回 `kind/frame_id/start_ms/end_ms/observation`。图片按帧编号映射回时间，音频的相对起止加上实际截取起点，越界或类型不符直接剔除。程序将有效观察并列放回对应区间，保留原有推测及其证据类型，禁止把原有推测升级成已证实的原因。不能通过音画字段推断人物心理。未选用以上适配器时可用第 5.5 节，不私自更换供应商。

### 5.5 无媒体模型时的本地核对

作者点开片段才解码。复用 `media_tools` 的 ffmpeg 与音量测量逻辑，仅取预览范围。按每秒 2 帧缩为 64×36 灰度，计算相邻抽样帧像素绝对差均值除以 255。初始值达到 0.20 标「画面变化较大」，保留变化前后的实际帧时刻。按 100 毫秒窗口计算均方根电平，连续至少 500 毫秒低于 −40 dBFS 标「低音量」。标为程序测量，不能推断切镜、讲话停顿、行为或情绪；没有音轨、样本不足或解码错误均无相应结果。初始阈值用亮度变化、实际转场、静音和背景音乐样本回放校验，仅作定位辅助。

首次预览走与片段分析相同接口，`preview_only=true` 且 `modalities=[]` 时只做本地测量，响应给 `local_marks`。需后台解码时按片段任务返回 202，完成后读报告。复用键独立于模型，按作品、源版本、时间和测量版本命中，不重复解码。未确认外发前不发送任何媒体。若授权，仅将本地选出的实际帧或短音频交给匹配的已适配能力；本地标记本身不计入模型覆盖。

### 5.6 从复盘到下一条脚本

- 修改 `video_review_topics._fit`，候选内容不能拼入人设匹配库。复用 R-281 已确认的立场、主题和本人原文匹配规则，禁区优先，忽略通用词。不得以存在任意转写加分。评论按本问题的去重评论 ID 和点赞单独计分，不能共用所有问题的总数。至少一项可追溯的本片台词或评论和一项具体本人依据才进入复盘推荐。先排本片证据与本人观点都直接相关的候选，再按本问题评论条数、点赞数降序、来源 ID 升序，最多 1 个首选、2 个备选。没有证据可为空，停用固定后缀续集，历史结果可读。
- R-282 实现供 R-280 调用的 `video_review_service.resolve_review_origin(db: Session, *, creator_id: int, source_id: str, angle: str, experiment: str = '') -> dict[str, Any]`，校验复盘归属、完成状态及证据；`angle` 须匹配已存建议或推荐主题，`experiment` 如有须与对应的待验证改动一致，匹配不唯一则拒绝。返回 `review_id/post_id/title/target_metric/observation/quote/start_ms/end_ms/limitations`，原句和时间可为空。前端不能提供可信证据。新稿沿用 R-280 的失败重试与材料复用。
- 从 `generation_runs.input_context.origin` 反查草稿，发布后按 `drafts.post_id` 链接新作品。作者确认采用与否，按同博主、同平台、非广告、发布时间更晚且绑定不同原片、相同主题和时长组、同一发布后自然日、同一目标指标的快照对照。相同天数有多组时取最近共同天数，不用更晚快照冒充。未采用、未确认、缺发布绑定、原片变更或无同周期数据均显示相应限制，不判改善。采用时展示两次实际值与差，2 秒跳出越低越好，其他目标按 `SPEC_MAP.lower_better`。一对样本仅写「本次观察」，不自动写入稳定人设。

## 6. 新增或修改表结构及逐字段描述

不新增表、列、索引或启动时建表逻辑。使用现有 Text JSON，旧记录缺键时按旧版只读处理，不回填虚假覆盖；开发时同步 `docs/DATABASE.md` 的 JSON 约定。下列为本次新增或改变语义的字段。

| 目标及类型 | 字段解释 |
|---|---|
| `video_reviews` | `rule_version` 字符串升到 `3`，`input_fingerprint` 输入摘要，`task_id` 主任务，`status` 为 running/done/partial/failed，`warnings` 限制数组，`error` 脱敏失败原因，`model_name` 实际文字模型或空，`prompt_version` 文字提示词版本，`completed_at` 报告完成时间 |
| `video_reviews.metrics_snapshot.evidence_review` 对象 | `data_at` 来源时间，`source_version` 文件版本摘要，`text_ranges` 发送正文片段的字符起止和可空时间，`sources` 计算或模型来源数组，`segments` 片段数组，`experiment` 可空验证计划，`limitations` 缺失原因数组 |
| `segments[]` | `id` 报告内稳定标识，`start_ms/end_ms` 观察区间，`preview_start_ms/preview_end_ms` 本地预览范围，`kind` 为异常或开场观察，`current_start/current_end/reference_start/reference_end` 两条曲线端点，`drop_pp/reference_drop_pp/delta_pp` 本条、参考和差值，缺失均为 null。`sentences` 为原句数组，`media` 为模态观察数组。`local_marks[]` 存本地测量的 `kind/start_ms/end_ms/value/unit/version`，即类别、起止位置、测量值、单位与计算版本 |
| `sentences[]`、`sources[]` | 句子含 `id/text/start_ms/end_ms/role`，角色为 before/inside/after，粗定位不伪造起点。来源含 `kind` 计算或文本或音画、`model` 实际模型、`status` 完成或缺失等、`reason` 原因、`processed_at` 首次处理时间、`reused` 复用标记 |
| `media[]` | `kind` 为 image/audio，`key` 缓存摘要，`frame_ms` 有效帧时刻数组，`start_ms/end_ms` 有效原声区间，`observations` 可校验的时间与观察文字，`source` 同上来源对象，`authorized_at` 本次授权时间。缺失项为空，无密钥和原始文件 |
| `experiment` | `action` 唯一改法，`target_metric` 指标名，`segment_id` 可空来源片段，`observation` 已知现象，`quote` 原句可空。是否采用随新作品另存，避免同一建议写多稿互相覆盖 |
| `video_review_findings` | `rule_key` 来源与规则，`judgement_type` 事实或推测，`metric_evidence` 指标和差值，`content_evidence` 原文、片段 ID、来源类型和时间，`conclusion/suggestion/target_metric/sort_order` 结论、改法、观察指标和顺序；`video_topic_recommendations.evidence` 保留真实本片和本人依据 |
| `background_tasks` | `kind` 复用 douyin_review_analyze，片段用 douyin_review_segment，`payload` 存报告/作品 ID、依赖任务、片段 ID、模态、授权摘要和幂等键，`progress/note` 百分比和阶段，`result/error` 结果 ID 或失败原因，不存密钥和音画 |
| `generation_runs.input_context` | `origin` 按 R-280 保存 kind/source_id/angle/experiment 和服务端 `evidence`。同级 `review_verification` 存 `post_id` 新绑定作品、`adoption` applied/not_applied/unknown、`updated_at` 确认时间。变更发布绑定后旧确认失效，不覆盖原始证据 |

## 7. 新增或修改接口

统一沿用登录校验。非法格式 422，非本人或资源不存在 404，状态冲突、授权范围变化或来源失效 409，平台账号凭据问题沿用 400。能返回本地结果时用部分成功和明确限制，不因模型不可用隐藏已有报告。

| 方法和路径 | 请求 | 响应与错误 |
|---|---|---|
| POST `/api/douyin-review/analyze` | 保留 `post_id/refresh=false/force=false`，增加可选 `media_task_id` 引用已由作者启动的同作品转写任务、`retry_review_id` 仅重试缺项。旧请求不自动触发新音画外发 | 命中 200 返回 `review/review_id/reused`。入队或复用运行任务 202 返回 `task_id/review_id/reused` |
| GET `/api/douyin-review/posts/{post_id}/latest-review`、GET `/api/douyin-review/reviews/{review_id}` | 作品或报告 ID | 保留原响应，报告新增 `evidence_review`、`verification` 对照结果、`segment_tasks` 在途任务、`local_video_url` 可空本地地址。最新接口同时给 `running_task_id/failed_review`，无完成记录 `review=null`。旧版证据为 null |
| POST `/api/douyin-review/reviews/{review_id}/segments/{segment_id}/analyze` | `modalities` 为 image/audio 去重子集，仅本地预览可为空，`preview_only=true` 默认只预览范围，实际执行须 `preview_only=false` 且 `confirmation` 与本次范围摘要一致。服务端从快照取区间，不接收路径、任意时间或模型地址 | 200 返回 `range/frame_count/audio_seconds/provider/model/confirmation/limitations/local_marks` 或复用结果。202 返回 `task_id/review_id/segment_id/reused`。缺文件、能力失效或范围变化 409。部分失败单列，重试须新授权 |
| GET `/api/tasks/{id}` | 复用任务 ID | 200 返回 `status/progress/note/result/error`，不存在 404。阶段成功以报告实际覆盖为准 |
| POST `/api/drafts/generate-async` | 沿用 R-280 的 `topic/query_source`，`origin={kind:'review',source_id:'32',angle:'已存建议或标题',experiment:'可选的已存验证动作'}`。source_id 为 `video_reviews.id` 的十进制字符串 | 保持 `task_id/draft_id/run_id`。错误格式 422、非本人 404、未完成或证据不匹配 409 |
| PUT `/api/douyin-review/reviews/{review_id}/verification` | `run_id/post_id/adoption`，采用值见第 6 节。校验来源复盘、草稿绑定与本次新作品一致 | 200 返回 `run_id/post_id/adoption/target_metric/age_days/before/after/delta/limitations`，缺项可空。重复同值不累计，改绑或来源不符 409 |

## 8. 数据来源与原始字段明细

下表 `ER` 指 `video_reviews.metrics_snapshot.evidence_review`。时间统一按上海日期展示，片段采用从原片起点算起的毫秒。比率原值按 0 到 1 存储，百分点与比率分字段。

| 来源和原始字段 | 去向、用途 | 更新时间、空值与异常 |
|---|---|---|
| `creator_accounts.id/creator_id/platform/enabled`，`platform_posts.id/account_id/platform_post_id/title/publish_time/duration_seconds/raw/local_video_id/is_ad` | `video_reviews.account_id/post_id`、标题、周期、时长组与文件关联。时长沿用 `parse_duration_seconds` | 开始和提交前核所属。缺时长不强分组，缺本地视频仍可读统计 |
| 已有抖音创作者同步 `fetch_item_watch_trend(analysis_type=1)`，`analysis_trend.current_item/current[].key或time/value` 与 `similar_author/similar[].key或time/value` | 沿用 `douyin_post_metrics.retention_trend/similar_author_trend.retention/trend_reliable`，`ER.segments` 存配对端点和计算差。`captured_at/snapshot_date` 记数据时间 | 主动刷新或已有同步时更新，按同一快照读。没有平台参考时留空，不用自有历史替换 |
| `platform_post_stats.post_id/stat_date/plays/likes/favorites/comments/shares`，`douyin_post_metrics.post_id/snapshot_date/bounce_2s_rate/finish_5s_rate/finish_rate/avg_play_seconds/profile_visits/follower_gain/traffic_sources/raw.item.metrics.avg_view_proportion` | 复用 `_values/build_comparison` 写 `metrics_snapshot.facts/baseline/charts` 与 `comparison_post_ids`，用于样本对照及指定目标指标 | 从每日快照复算，缺数不参与中位数和除法，不把缺项当 0。跨周期只提示 |
| `videos.id/creator_id/filename/updated_at`、文件大小及修改时间、本地解码的帧时刻、灰度像素与音轨电平 | 本地预览地址、`ER.source_version/segments[].media/segments[].local_marks`，只缓存可核对的观察和采样位置 | 作者点开才按需定位，文件变化清除复用资格，缺音轨不发音频 |
| `transcripts.video_id/corrected_text/transcript_text/asr_status/sentences[].text/start_ms/end_ms/timeline_precision/timeline_source` | 校对稿优先，原转写兜底，定位直接取原始分句。写 `ER.text_ranges/segments[].sentences` 和结论内容证据 | 读取已有完成转写，变更使输入指纹失效。无时间不能定句，无转写仅算指标 |
| `platform_post_comments.id/post_id/text/likes`，已确认 `persona_tags.creator_id/status/layer/label/description`，`videos.main_topics/tags/tags_confirmed`、`author_assets.content/evidence_refs/status` | 筛选本片真实问题与本人依据，写 `video_topic_recommendations.evidence/reason/fit_reason` | 分析时读取，缺相关依据则建议为空。禁区与未经确认内容不计正向匹配 |
| R-279 路由 `ready/capabilities`，作者所选模态和确认时间，模型返回的证据 ID 与观察 | `ER.sources/segments[].media`，`video_reviews.warnings/model_name`，`video_review_findings` | 每次处理独立记录，复用不重复发起分析。失败不写成功覆盖 |
| 作者选定的建议、`generation_runs.id/draft_id/input_context.origin`、`drafts.creator_id/post_id`、新旧作品日快照和作者的采用选择 | `input_context.review_verification` 保存确认，`verification` 查询时计算同周期差与限制 | 点击采用、绑定、确认或重读时刷新。未确认默认 unknown，无共同快照不算差，不写人设 |

## 9. 开发完成后的验证

- 后端固定回放记录 32 和错序、缺点、同时间冲突、无分句、仅分片、播放 199/200、样本 4/5、无曲线等边界。校验无音画不产生音画判断，无证据不填模板。补素材成功与失败均至多进入一次文字推理。
- 用两组台词相同但画面不同的本地素材，模拟接收并解码 Kimi 的请求，验证打开 OpenAI 之前就能收到对应片段的真实静帧及正确时间标记。另测只有原声时不附带图片。模拟三种能力逐项开关，检查出站请求仅带获准媒体、取消后零请求、同片重复刷新或并发仅处理一次、OpenAI 默认零调用、中断后不重复发送、跨博主及过期范围拒绝。
- 本地相同台词配不同音画，点检时间跳转、播放、确认范围、部分结果、旧报告、页面刷新和中断重试。采用后关联真实记录，检查改绑失效及同周期验证。运行 `scripts/verify.sh` 和前后端冒烟，留存实际结果后再交付。
