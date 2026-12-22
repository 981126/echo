# R-291 同步补齐视频和本地封面、复用公开视频和原始转写、素材库筛选与恢复开发设计

2026-12-23 · M292 · 已完成 · [对应需求](../requirements/R-291-sync-video-download.md)

## 一、开发背景

| 问题 | 已核实的证据 | 这次要改变的行为 |
|---|---|---|
| 更新指标后没有开始下载 | `platform/tikhub.py` 的 `_real_post_stats` 和三个视频源解析函数对同一作品调用相同详情 GET。`operations.run_step` 对已认领步骤抛出 `OperationPending`，`media_ensure._download_pick` 把它包成无视频源。实际失败任务及其已完成的详情回执吻合，三个平台均已用模拟响应复现 | 取一次详情，同一轮的指标、图片和视频解析共用结果，保留 R-288 的写入及付费防重 |
| 7 条只入队 2 条 | `platform_sync.sync_account` 在截断后按全库作品键过滤其他账号，`restore_sync._refresh_account` 单独判断冲突。旧主博主隐藏后作品仍占据唯一键 | 每个账号独立建帖，仅在同一平台账号、同一公开作品下复用经验证的视频和原始转写 |
| 同步完成但没有文件 | 下载路径曾报 `EPERM`。`run_card_sync_queue` 先取评论，异常会跳过媒体。下载后转写异常又会丢失下载计数。博主进度条对一般 `done` 固定显示完成 | 在每一步提交真实结果，区分目录、平台、预算、授权与转写错误，提供定向重试 |
| 卡片有图，抽屉无图 | 示例合并作品的三条平台记录有远端地址，`platform_posts.cover_path` 和 `videos.cover_path` 全为空。`_ensure_covers_batch` 忽略异常，单卡同步未补封面。`library_service` 可回落到远端，`GET /api/videos/{video_id}` 只看本地视频字段 | 同步逐帖保存有效平台原图，读端统一用本地图片，单项失败不再沉默。旧记录没有具体失败证据，不推定为权限问题 |
| 素材误删后无法找回 | R-285 只写 `library_hidden_at`。`library_posts` 和 `visible_videos_query` 在组卡前排除隐藏行，`cards_version` 只统计正常记录 | 在素材库增加专用的删除状态查询和恢复入口。复用隐藏时间，不放宽普通详情、编辑、同步或其他页面权限 |
| 点赞输入框露出浏览器原生箭头 | `pages/videos/index.tsx` 的两个 `type="number"` 输入框未设置局部外观 | 仅这两个输入框隐藏箭头，保留原值和边界判断 |

**范围变更。** 本次调整 R-285、R-288 中“同一外部作品只能归一个本地账号”的实现。保留其原身份恢复、隐藏语义、禁止跨博主覆盖的约束。R-251 的历史补图继续执行，SVG 仅可做占位。普通和定时同步每账号前 7 条，全量与账号恢复更新补平台封面但不跑视频或语音识别。旧数据按命中修复，不在启动、迁移或读取详情时批量跑外部请求。

## 二、涉及的技术

| 位置 | 修改职责 |
|---|---|
| FastAPI `api/platform.py`、`api/videos.py`、`api/works.py`、`api/tasks.py`、`schemas` | 保留原同步入口，校验单项重试，返回范围内的明细、本地封面候选与可操作状态 |
| `services/platform_sync.py`、`restore_sync.py`、`platform/tikhub.py`、`outbound.py`、`operations.py` | 账号内建帖、同轮详情复用、调用回执和预算，分开记录评论、封面与媒体结果 |
| `services/media_ensure.py`、`media_downloader.py`、`media_naming.py`、`ingest.py`、`asr_progress.py` | 共用文件验证、落盘、原始转写复用、转写防重与阶段提交 |
| `services/platform_assets.py`、`library_service.py`、`video_query.py`、`core/thumbs.py` | 使用现有 HTTP 客户端、Pillow 和本地目录，验证原图、生成缩略图、统一选图和绑定校验 |
| `api/library.py`、`services/library_service.py`、`video_query.py`、`works_service.py`、`pages/videos/types.ts` 和 `index.tsx` | 素材库三种删除状态的组卡、计数和游标，恢复前加锁校验，单卡与多选交互，局部隐藏点赞箭头 |
| PostgreSQL、SQLAlchemy、Alembic | 调整账号内作品唯一约束，补充文件来源和版本证据。复用 `sync_jobs`、`background_tasks`、`operation_receipts` |
| React、TypeScript、TanStack Query、Framer Motion | `pages/creators` 的卡片与进度，`pages/videos` 的素材、抽屉与 `use-card-tasks`，`components/ui/cover-image.tsx` 的本地候选回退，现有事件流加轮询 |

## 三、开发流程图

```mermaid
flowchart TD
    A[同步或单项重试] --> B{目标可见且归属明确}
    B -->|否| C[拒绝或记录跳过原因]
    B -->|是| D{本次范围}
    D -->|常规同步| E[按账号获取作品或定位已选素材]
    D -->|仅补封面| F[逐个检查目标平台原图]
    D -->|仅补视频| G[检查已有文件与可复用来源]
    E --> H[保存本账号记录和数据结果]
    H --> F
    H -->|允许下载| G
    H -->|按原规则采集| I[独立记录评论结果]
    F --> J{本地原图可用且版本一致}
    J -->|否| K[获取图片并验证后落盘]
    J -->|是| L[已有封面]
    G --> M{文件来源}
    M -->|当前身份已有| N[保留本地文件]
    M -->|同账号公开文件| O[为目标身份建立独立文件名]
    M -->|缺失| P[检查目录并下载到临时文件]
    N --> Q[保留原稿 优先复用原始转写 再按需识别]
    O --> Q
    P -->|保存成功| Q
    P -->|失败| R[记录各阶段结果]
    Q --> R
    I --> R
    K --> R
    L --> R
    H --> R
    R --> S[汇总并更新卡片 抽屉和通知]
```

各分支只等待本次要求的步骤。失败、跳过、待核对也必须写入结果。先做隔离复现测试，再实现归属、下载与展示，最后按第九节验收。

素材库查询与恢复使用独立流程，和账号恢复更新分开执行。

```mermaid
flowchart TD
    A[选择删除状态和其他条件并查询] --> B[限制博主和账号范围 按状态组卡]
    B --> C[计算标签 数量和分页]
    C --> D[单卡恢复或多选后确认]
    D --> E[逐卡检查身份 绑定和删除版本]
    E -->|当前仍可恢复| F[同一事务清除目标删除时间]
    E -->|已正常| G[记录无需修改]
    E -->|不可见或发生变化| H[保留原数据并提示原因]
    F --> I[汇总结果 更新列表和计数]
    G --> I
    H --> I
```

## 四、数据流转图

```mermaid
flowchart LR
    A[操作编号和目标 ID] --> B[操作回执和账号校验]
    B --> C[平台列表和同轮作品详情]
    C --> D[本身份平台作品]
    D --> E[本身份快照 评论和复盘]
    C --> F[平台图片地址]
    F --> G[本地封面原图和缩略图]
    G --> D
    D --> H[核实公开来源及内容版本]
    I[同账号已验证的公开文件与原始转写] --> H
    H --> J[本身份视频绑定与原始转写]
    K[作者上传和编辑] --> L[本身份自定义封面 原稿 校对稿和标签]
    D --> M[统一选图和文件状态]
    J --> M
    L --> M
    M --> N[素材卡片与编辑抽屉]
    B --> O[任务及逐步结果]
    G --> O
    J --> O
    O --> P[同步记录 事件通知和查询恢复]
    P --> N
    U[作者选择的博主 删除状态和点赞范围] --> V[素材库列表查询]
    W[视频与平台帖的归属 绑定和隐藏时间] --> V
    V --> X[分页卡片和可恢复版本]
    X --> Y[作者确认所选卡片]
    Y --> Z[按操作编号核验并清除目标隐藏时间]
    Z --> W
    Z --> AA[操作回执和恢复结果]
    AA --> V
```

## 五、实现细节

### 5.1 确定范围和身份

1. 保留现有入口的授权。提交时固定发起人、目标博主、账号、作品和操作编号。沿用 `_match_account` 的账号新增和恢复边界。用 `visible_accounts` 核对博主、父级、账号未删除，再显式过滤 `enabled=True`。素材操作再用 `library_posts`、`get_visible_video` 和绑定校验排除单独隐藏、错绑和不在本次范围内的记录。异步执行前、文件绑定和转写提交前重读目标。切换当前博主不能改变原任务的目标。目标已删除、归属改变或停用则停止对应项。
2. 普通同步沿用平台前 7 条截断，在范围内按有效外部作品 ID 去重，保留第一次出现的顺序。空 ID、空 `aid:`、重复、隐藏和冲突均记录去向，不向后补位。恢复同步沿用 R-285 的最多两页、去重后按发布时间倒序取 7 条，时间相同保留平台顺序，未知时间排末尾。全量、每周和素材库已选范围不扩大。无作品的正常响应与列表请求异常分别返回，已取得部分页时保留成果并标记不完整。
3. `sync_account` 的预加载、`_ensure_post` 的兜底查询和恢复更新均按 `(account_id, platform, platform_post_id)`，包含本账号隐藏行。命中只更新允许变化的字段，保留隐藏、绑定和编辑信息。仅命中别的身份时，须由当前账号的有效列表确认作品，平台与非空平台用户编号必须一致，作者字段明确不符时拒绝。允许为当前账号新建独立行，旧行保持不变。不同用户编号、账号来源矛盾、无可信依据均记 `ownership_conflict`。并发插入以新唯一约束裁决，冲突后只回读相同三元组，单项失败用保存点隔离，不回滚同批成功项。
4. 按本地 `post_id` 关联快照、评论、复盘和草稿。同步检查 `api/platform.bind_video_links`、`api/videos._bound_platform_posts`、`platform_sync._bound_platform_posts`、`video_query.visible_videos_query`、`metrics._platform_breakdown`、`opportunity`。优先匹配同归属的直接绑定、合并作品，再用本博主唯一匹配的 `platform:external_id`。缺归属或多候选不取全库第一条，手填链接不能凭相同外部编号获取他人数据。两处评论灵感去重按所属博主、日期和标题过滤。手填链接和相似标题均不构成公开视频证明。

### 5.2 同一次同步只取一次相同详情

- 在有媒体需求的同步边界创建一份随调用传递的内存映射。键由操作编号或定时任务批号、数据源、公开权限范围、接口路径、规范化参数和刷新轮次组成。只允许三个平台的公开单帖详情与 B 站播放地址进入。创作者中心、Cookie 请求、评论、列表、转写和其他付费调用不能命中这个映射。不同操作不共享，外部编号保持字符串。同步所有博主时，主页、列表、评论和授权查询按账号 ID 区分 `operation_stage`，同账号重放仍使用原步骤键。公开详情执行者以本轮公开请求键认领，不能继承某个并发调用者独有的步骤键。
- `sync_pool` 的 `copy_context` 和 `tasks.start_task` 启动的工作线程需拿到同一个映射引用。首次请求用短锁放入一个 `Future`，释放锁后由唯一执行者调用原 `paid_call → _get_once → _reserve`。其余消费者等待并复用同一结果，包括先取指标再下载、批量先提交媒体后取指标两种顺序。仅保留所需字段，禁止修改共享响应，按完成的任务范围释放引用。全量只处理封面时按页释放，不缓存全库详情。
- `run_step` 仍负责持久防重。仅同一轮内存中的已知结果可读。进程重启、原请求超时或回执无法证明响应时，先核对已保存资源和原任务，仍不能确定则记 `pending_check`，不再付费发送。确定拒绝、预算耗尽、凭据失效、网络错误与正常无视频分开处理，不能统一吞成 `None`。凭据失效按 R-239 禁止该账号外呼。
- 图片或视频地址明确失效时，先试同次详情已有的不同备用地址。全部返回 401、403、404、410 等失效响应，且媒体地址来自允许刷新的公开来源时，按作品最多补取 **1 次**新详情，使用独立的 `operation_stage` 标记刷新轮次，图片和视频共用。B 站播放地址需要时也最多刷新一次。详情已明确拒绝或结果未知、磁盘故障、纯超时不触发刷新。所有真实请求仍走原预算、限速和可确认未发出的退费逻辑。

### 5.3 复用公开视频和原始转写

**两种标识用途不同。** 本地账号 ID 确定谁能修改业务记录。公开资源用 `(platform, platform_user_id, platform_post_id)` 的稳定摘要检索，使用现有 `step_key` 对规范化字符串计算，去掉类型前缀存 64 位十六进制值。不同身份不共用 `Video`、`Work` 或 `Transcript` 数据行。公开视频通过各自独立的本地文件名共用，原始转写按相同文件版本复用一份只读文字快照。

| 顺序 | 可用证据与动作 | 不满足时 |
|---|---|---|
| 1. 检查本身份 | 先以请求的本地视频、当前帖绑定、同一合并作品的可见视频顺序收集候选。排除其他博主和隐藏素材。优先可读非空真实文件，再按直接绑定优先和视频 ID 升序。显式指定本地素材时不改绑到另一素材 | 空名、`__cloud__`、目录、零字节和文件丢失视为缺失。读取被拒绝时提示权限问题，不能覆盖原文件 |
| 2. 确定公开来源 | 本次可见平台账号与源记录三项标识一致，当前身份能从公开列表或公开详情确认作品。仅登记由公开接口实际取得并下载的那个平台帖。合并作品不能把抖音文件登记成另外两平台的原始文件 | 私密、仅凭登录可见、来源为手工上传或导入、人工换片、来源账号不明、平台明确报告视频版本不符时禁用跨身份复用 |
| 3. 选择可复用副本 | 只在内部查询上述公开标识，核实媒体目录内普通文件、非符号链接、内容摘要相符。先取同时有匹配转写的，再取仅视频，平级按 `videos.id` 升序。原博主隐藏不影响已验证的公开副本。仅允许读取公开文件和下述原始文字，不能把隐藏记录加入普通可见查询 | 同一来源有多份不同内容且无法确定当前版本时不猜测。缺少可靠来源从目标账号正常下载，无法确认归属则停止 |
| 4. 建立本身份绑定 | 在同一视频目录用独占硬链接创建目标自己的文件名，保持 `videos.filename` 唯一。文件系统明确不支持硬链接时用校验过的本地副本，不请求平台。以当前作品标题命名，目标有占位行时更新原行，缺行才创建。文件与 `local_video_id` 绑定成功后计 `reused` | 原件变化时丢弃本次临时结果，重新核对。权限和空间不足单独报错，不以重新下载规避 |
| 5. 复用文字 | 目标已有有效转写则保留。只取同一公开标识、`raw_file_sha256` 与文件摘要相等、`asr_status=done` 且去空白后非空的 `transcript_text`。只写目标缺少的原始文字、匹配摘要和完成状态。展示时优先目标自己的校对稿，缺失时显示原始文字 | 不复制 `source_text`、`corrected_text`、标签、时间轴、提示词、供应商配置、凭据、草稿、私有指标及复盘。无可复用原文再按现有自动转写限制处理，保留已有手改文字 |

**历史文件。** 不批量信任旧文件名。仅在命中同账号作品且来源标记为旧版未知时按需核实。新旧两侧平台用户编号及作品编号须一致，以公开接口的作品归属为准。历史任务须能唯一对应同一个平台来源、帖子和文件。优先使用结构化下载结果。旧 `card_sync` 无结果时要求单帖直接绑定、任务明确记录该平台下载成功、文件创建和最后写入及本地视频建档均在该次任务起止时间内，且不存在后续替换、改绑或来源矛盾。若有平台提供的同版本文件校验值，须核对一致。仅有标题、时间相近或“同步完成”均不足。原始文字另需同次成功自动转写证据、转写创建时间处在同一任务区间、真实识别来源和有效正文。任一证据不足仅放弃对应资源的跨身份复用，保留原资料。验证时计算文件摘要，只在目标新绑定上登记来源，不改写历史身份。

**后续修改。** 共享文件只读，改名、替换和移除只作用于当前文件名，禁止以 `wb` 打开已发布文件。替换先独立写新文件，提交后再解除旧文件名，清除该素材的公开来源和转写版本资格。保留原文字，不把旧文字当成新文件的原始识别结果。已有人工校对稿在自动识别提交时加锁重读，非空不覆盖。手动明确发起的新识别只更新自己的记录，不反向改另一身份。

### 5.4 下载、并发和失败边界

1. 原来的 `card_sync` 与 `platform_media` 共用补齐逻辑。身份内按博主和可见合并作品归一，无合并时取直接绑定视频或单帖。不同入口指向同一目标时用相同标识。先按平台优先级抖音、小红书、B 站，再按帖 ID 升序检查可复用公开副本，均无才按相同次序取视频。B 站保留音画合并及现有可用的 yt-dlp 兜底。单平台明确失败可试下一可见来源，不借用其他账号的 Cookie。
2. 用现有 PostgreSQL 事务级 advisory lock 对目标和步骤短暂串行化，查两个任务类型中相同范围的在途项，复用已有负责人。合并卡的评论与封面按帖子执行，视频由一项负责，其他项关联它的任务号。先有负责人再公布关联，评论普通异常只记评论失败。预算不足停止新增受限请求，已经保存的结果不回滚。平台返回未知结果时不重发该步骤。
3. 跨身份只合并已证实为同一公开资源的下载与原始转写。用公开标识在短事务内认领执行中的媒体阶段，在 `background_tasks.result` 内记录内部标识。并发跟随者先提交自己的等待状态，不持数据库锁等待，不暴露原身份任务号。只跟随已开始执行的负责人，不等待队尾未执行项。负责人提交阶段结果后跟随者重查公开文件和文字，分别建立自己的绑定。负责人失败或中断时标明原因，未知结果需核对，不连锁重发。未完成的请求范围不能因仅有补图任务就丢掉视频，反之亦然。
4. 确需写文件时先用后端进程在对应目录实际创建、写入、关闭并清理唯一临时文件。区分 `EACCES/EPERM/EROFS`、`ENOSPC` 和其他 I/O 异常。无需写盘的已有资源照常可用。预检后真正写入、发布、绑定失败也要记录。禁止改权限、删原文件或把完整路径、带签名地址写进通知。
5. 视频流写同目录临时文件，沿用单地址 180 秒和连续读取 45 秒超时。验证成功响应、文件非空且能用现有 FFmpeg 识别视频流后独占发布，重名换名重试。失败清理本次临时件。最终短事务重验平台、目标和原绑定，写视频、关联和阶段结果，提交失败清理本次新文件。只有确认保存并绑定后计新下载。转写失败、退避和通知失败不能抹去已保存的视频。
6. 自动转写沿用 `import_plan`、`input_version`、`asr_progress`、已受理任务号和已完成片段。沿用 `asr_max_attempts`（默认 3）和退避。相同文件的原始识别已完成就不再调语音识别。只重试封面、刷新状态和回执重放均不调用转写。

### 5.5 逐平台保存封面与统一展示

1. **触发点。** 博主普通、定时、全量和恢复在本账号作品提交后逐帖检查本轮封面。单卡与批量同步先展开实际可见的合并成员。`inspect_media` 将缺封面和视频、转写分开判断，视频已齐也能仅投递补图任务。没有绑定帖的本地卡不取平台封面。已有历史修复 `_backfill_account_covers` 复用同一检查，排除本轮已试项，按发布时间降序、ID 降序每账号最多 200 条缺图，历史额外补图只用已存图片地址，独立计数，不计入前 7 条。恢复和单卡不扫描历史。
2. **检查版本。** 路径必须是封面目录内可读普通原图，长度大于零且 Pillow 能解码出正宽高。空名、丢失、占位 SVG、缩略图孤件、损坏图片都需补齐。版本以平台图片资源标识为先，否则取不含签名和过期参数的稳定图片路径。签名轮换不反复下载。标识变化或曾更新失败时取新图。旧原图有效但没有版本记录时，使用更新前的图片地址建立原图版本基线，再和本次比较。没有旧地址时保留旧图并尝试获取本次图片。只从本次匹配的地址成功取回才能标记新版已保存，旧地址仍可用不能抵消新版失败。
3. **取图。** 优先本次详情及列表中的新地址，再试该帖已存地址，去重后每轮最多 3 个，按原顺序。仅使用由对应平台适配器确认的图片地址，保留来源请求头和现有单次 8 秒超时。返回失效或缺地址时按 5.2 复用或更新详情，能从已有响应解析时不再扣一次额度。有可信新地址才重试。明确图文也要保存可用封面。原地址请求失败、无图片字段、图片无效、平台限制分别记录。
4. **发布。** 图片下载与解码在数据库事务外完成，沿用 `_ensure_web_image` 对不可直接显示格式的转换。用唯一临时文件完整写入、重新校验和独占发布，再校验帖子归属与版本，更新 `platform_posts.cover_path`、确认后的 `cover_url` 及已保存的来源标识。保留全尺寸可显示图片，另生成宽 400 缩略图。缩略图失败不影响原图。新图失败保留旧原图，标为更新失败。新图切换前在同一事务内解除已确认的旧镜像引用，仅处理本身份绑定且 `videos.cover_path` 仍等于该帖旧平台路径的记录，防止旧图被误判成用户自定义图。禁止将占位 SVG、视频帧、浏览器缓存或只有远端 URL 计作成功。
5. **统一选图。** `library_service` 批量加载绑定视频的 `cover_path`、归属和候选平台帖，详情复用同归属的 `_bound_platform_posts`。两者按有效自有图优先，再按抖音、小红书、B 站及帖 ID 升序取本地原图，按路径去重。新下载和转本地不再把第一帖图片名复制到 `videos.cover_path`。旧路径与平台帖共用时视为平台引用，失效则跳过，无法判断来源的旧有效独立图保留。不可见平台不能借旧引用回流。缺图时显示「无封面」和相应补图操作。
6. **展示与维护。** `CoverImage` 按候选逐一尝试缩略图和原图，解码失败或 `naturalWidth=0` 再试下一张，候选用尽停止。更换素材或候选后重置错误状态。`GET` 不发外部请求、不落盘补原图。列表不逐卡查询数据库或反复解码全库原图。同步时完整验证图片，读取时按路径、文件大小和最后修改时间缓存解码结果，发现丢失立即跳过。素材改名、换图、移除、旧 SVG 清理先检查是否仍被任一平台帖或视频引用，有引用则保留文件。移除自有封面后重读候选，抽屉仅更新图片相关字段。每次新图用新文件名，更新卡片版本和查询缓存，防止旧缩略图继续命中。


### 5.6 阶段结果、恢复与重试

- `sync_jobs.id` 表示一轮数据同步，`background_tasks.id` 表示实际执行任务。入队时持久化账号、作品和任务的对应关系，结束或中断时保留。单卡数据请求返回后继续跟踪 `media.task_id`。批量按输入位置回填，每个键保留结果，重复目标共用任务。单卡指标失败不能丢掉已提交的封面、视频任务。没有资格发起后续请求时要注明未执行原因。
- 按原列表顺序展示每个平台帖，先按账号 ID 升序分组。`progress_total` 是本轮作品数，`progress_done` 对每个已明确去向的作品只加一次。列表阶段结束转为显示真实媒体阶段，整体未完成时进度不提前显示 100%。历史补图另列，不占本轮分母。
- 平台数据、评论和封面按帖计数。视频和转写按归一后的素材计数，合并卡成员指向同一个视频结果。只统计本轮要求的步骤。对每类资源，成功、已有、复用、跳过、失败、待核对、进行中各组互斥。跳过必须提供原因。缺视频导致的未转写不重复算下载失败。
- 任务、回执和同步明细按目标可见性过滤，只返回允许展示的字段。广播事件只提供追踪进度所需的本任务编号、状态与安全提示，通知不含其他身份的详情。原任务状态保留 `pending/running/done/failed`，展示结论 `outcome` 独立计算。仍有执行项显示 `running`，其后有未确定项显示 `pending_check`。要求的步骤全失败为 `failed`，部分失败、归属冲突或受阻为 `partial`，正常零作品为 `empty`，其余已达到目标为 `complete`。已有、复用、合并去重及明确的纯图文跳过可正常结束。所有视频失败而数据成功须显示「数据已更新，视频下载全部失败」。通知、博主卡、素材卡采用同一结论。旧任务没有结构化结果时不从提示语反推成功。
- 使用 `sync.job`、`task.update` 触发查询，终态按任务 ID 补查。沿用博主进行中 4 秒、空闲 15 秒和素材进行中 5 秒的轮询兜底。按原身份和任务 ID 在当前窗口保留未结束操作的引用，刷新时同时查原回执和活动任务。最近 50 条同步或 200 条任务没有目标时按已知 ID 直查。任务先于素材列表返回时暂存，到卡片出现后再匹配，旧事件不覆盖较新任务或已确认终态。服务重启沿用现有中断清理，保留已提交步骤。
- 单项重试在服务端重新判断缺项。`video` 只补视频及成功后缺失的原始转写，已有视频直接跳过。`cover` 只补目标范围内未成功保存的封面。两者不刷新统计和评论。新点击使用新操作编号，双击、网络重放和刷新核对沿用原编号。原结果不明时查询原任务，不直接再发。重试结果显示在对应行，保留首次任务的历史统计。提交和结果切换沿用现有过渡、稳定卡片键与图片尺寸，禁用重复按钮，窄屏、键盘和减少动态效果模式均可使用。

### 5.7 素材库删除状态和点赞筛选

1. `deletion` 取 `all/normal/deleted`，对应「全部、正常、删除」。省略为 `normal`，显式非法值返回 422。`status` 仍指发布状态。沿用 `filters` 与 `applied` 两份状态，点击「查询」或在标题框按回车才应用。`echo_v2:videos:filters.v1` 沿用原字段，读写时排除 `deletion`。进入、刷新和清除筛选都回到正常，清除时保留原博主。查询键包含已应用的范围和所有条件。新条件从第一页开始，清空旧选择。切换身份不显示上一个身份的占位数据，过渡期禁用旧卡的操作。
2. 只在素材库列表按需读取已隐藏数据。沿用 `visible_creators`、`visible_accounts`、`enabled=True` 和当前选定博主约束，先排除不可见的父级、博主及不可用账号。仅调整素材自身的隐藏时间条件。保留 `display_posts` 对错绑的遮蔽和写入时的严格校验。独立本地卡按 `videos.library_hidden_at` 判断，仍用所有绑定关系排除已绑定视频，含旧的单向绑定。云端卡按 `platform_posts.library_hidden_at` 判断，`_CLOUD_POST_FIELDS` 预载该列。其他读写调用继续默认只看正常素材。
3. `normal` 取隐藏时间为空的成员，`deleted` 取有隐藏时间的成员，`all` 取两者。先按范围选成员，再用原有 `v/p/w` 键组独立视频、单帖、合并作品，合并卡在同一范围只出现一次。`deletion_state` 按本次展示成员取 `normal/deleted/partial`，仅「全部」可能出现 `partial`。附可恢复的平台列表和版本，部分已删除卡在「全部」仅提供勾选、恢复，保留正常成员。删除态卡仅提供列表识别与筛选所需字段，不开放隐藏视频详情和写入口。
4. `total` 和 `facets.tags` 从该范围的去重卡片计算。叠加原有条件后得 `filtered_total`，再分页。按 `date,kind,id` 倒序，同日同类同号时追加 `key` 作为游标末项，防止单帖与合并卡同号漏项。兼容旧游标，跨条件不复用。默认 20 条，上限 100。正常范围沿用原缓存，`all/deleted` 先按需直接查询，避免误用只跟踪正常行的 `cards_version`。返回为空、查询失败和加载中分开显示。
5. 保留 `likesMin/likesMax` 的 `type="number"`、`min={0}`、空值和键盘输入。仅在两个输入框的局部样式使用 `appearance: textfield`，对 `::-webkit-inner-spin-button` 和 `::-webkit-outer-spin-button` 设置 `-webkit-appearance: none`、`margin: 0`。无全局数字框样式。筛选沿用 `_likes_of`，未知值排除，任一平台的同一有效值同时满足已填上下限即命中，等号算命中。无上下限时不检查点赞。

### 5.8 单条与批量恢复素材

1. 用同一个单卡接口。单条提交一张，批量确认时固定已勾选的可恢复卡片，按卡片键去重，沿用逐卡处理方式，一次确认、逐条提交、逐条反馈。只对选中的正常卡开放「删除所选」，存在可恢复项时禁用同步和合并。无适用项或处理中禁用对应按钮，取消确认不发请求。没有按筛选条件恢复整库的写入口。
2. 列表为可恢复卡计算 `restore_version`。以实际博主、卡片键、可见成员按 ID 升序的账号、作品和视频绑定、各自完整隐藏时间（含空值）生成稳定摘要。独立视频取自身归属、独立性、ID 和隐藏时间。合并卡包含同组正常成员的状态，便于发现成员变化。摘要只用于判断列表是否过期，实际写入权限由服务端重查。无权限恢复或正常卡不返回可用版本。
3. 素材库写路由接入 `OperationRoute`。区分当前主博主的请求上下文和卡片实际归属，允许按原权限选择对标博主。单张卡用一个操作编号，重放仅核对原结果，同编号改目标或版本返回冲突。锁定独立视频或未合并的单帖，合并卡先锁 `Work` 再按 ID 顺序锁成员，校验归属、绑定、账号启用、独立性和本次删除版本。原目标已正常且身份、关联有效则返回无需修改。重新删除、改绑、单帖并入作品、合并成员变化或归属冲突时拒绝旧操作。外部身份不可见时不返回其资料。
4. 独立视频只清除自身隐藏时间。单帖或合并作品仅清除当前范围内与确认版本一致的已删除帖的隐藏时间。不按 `work_id` 无条件更新整组，不改变不可见或未选中的记录。每卡一个事务，任一写入失败整卡回滚，其他卡继续。保留文件、转写、文案、互动数据、绑定和原主键，不执行账号恢复、平台请求或媒体任务。
5. 按卡区分已恢复、已经正常、失败和待核对。成功或已经正常的移出选择，失败与未参与的保留，全部处理完且没有剩余才退出多选。失联时按原操作编号查回执，切页或刷新后恢复已提交项的核对状态，不自动发送未提交的写请求。明确失败且仍有权限的卡刷新后可单独重试。
6. 删除和恢复共用列表刷新规则。取消旧读请求，按博主和查询条件更新对应缓存。成功项从不再符合的范围移出一次，「全部」更新状态并保留卡片，不向其他分页手插记录。失效相关素材库与作品缓存，重读卡片、标签、计数和游标，保留当前筛选及滚动位置。回读失败保留已确认的结果并提示重试读取。按稳定卡片键做淡出、状态切换和列表位移动效，兼容减少动态效果。

## 六、新增或修改表结构及逐字段描述

不新增业务表。Alembic 迁移 `r291syncmedia` 接在 `r288operations` 之后，已同步模型和 `docs/DATABASE.md`。

| 表与字段或约束 | 类型与空值 | 读写规则 |
|---|---|---|
| `platform_posts.account_id` | 既有非空整数外键 | 指向本地账号。新增唯一键的第一列，禁止把其他身份的旧行改挂到目标 |
| `platform_posts.platform` | 既有非空 varchar(20) | 平台类型，新唯一键第二列 |
| `platform_posts.platform_post_id` | 既有非空 varchar(200) | 外部作品编号，新唯一键第三列，同一账号内不得重复 |
| `uq_account_platform_post` | 唯一约束 | 在事务内先创建上述三列约束，再删除旧 `uq_platform_post(platform, platform_post_id)`。保留原主键、外键、`uq_post_stat` 和 `ux_platform_posts_local_platform` |
| `platform_posts.cover_source_key` | 新增 varchar(64)，可空 | 成功保存原图时写图片稳定标识的摘要。空表示历史未知或尚未成功。新图失败不推进版本。可与当前 `cover_url` 的稳定标识对照判断是否仍需更新 |
| `videos.public_source_key` | 新增 varchar(64)，可空，普通索引 | 核实公开来源后写平台、平台用户编号和作品编号的摘要。空值表示旧记录待验证。手工来源、换片和主动移除写空字符串，禁止按旧记录采信 |
| `videos.public_file_sha256` | 新增 varchar(64)，可空 | 此公开视频保存或复用时的文件内容摘要。绑定时计算，跨身份复用前复核。来源失效、换片、移除时清空 |
| `transcripts.raw_file_sha256` | 新增 varchar(64)，可空 | 成功识别或复用原始文字时绑定实际输入文件摘要，手改校对稿不变。旧记录未知、替换、移除或无法证实时为空 |

素材筛选和恢复不新增表或列，复用以下字段。`works` 不增加删除标记。

| 现有字段 | 类型与空值 | 读写规则 |
|---|---|---|
| `videos.library_hidden_at` | 可空 DateTime | 独立本地素材的删除时间。空为正常，删除时写时间，明确恢复时置空。绑定视频不跟随平台卡片改写 |
| `platform_posts.library_hidden_at` | 可空 DateTime | 每个平台帖的删除时间。空为正常，合并卡逐成员判断。恢复只清空经校验的目标成员 |

不删除、不合并、不搬迁既有作品和文件。升级前检查现有约束与三列重复项。降级先按旧双列分组，若任一组多行则中止并报告数量，不用删数据解决冲突。允许降级时先恢复旧约束再撤新约束和新增字段。应用启动不建表补列。

**既有 JSON 字段**继续使用原列类型。旧字段保留，新增键缺失按未记录处理，不写回旧任务。

| 字段 | 内容和更新时间 |
|---|---|
| `platform_posts.raw` | 在原平台数据内标记可核验的公开账号 `r291_public_uid` 或私有来源 `r291_private`。已存的旧数据没有标记时校验原始作者、公开性和下载证据，无法确认时不跨身份复用 |
| `background_tasks.payload` | 沿用 `post_id/work_id/video_id/job_id`，按范围补充目标 `creator_id`、`account_id` 和 `part`（`all/video/cover`）。入队时保存目标信息。素材卡的指标与评论完成后，另存 `sync_stages`，仅含本轮 `post_id/data/comments`。读取任务时按帖子编号合并到结果中，避免与并发媒体写入互相覆盖。接口隐藏内部键 |
| `background_tasks.result` | JSON 文本，分步保存 `outcome`、`video_id`、`download`、`transcript` 和 `posts[]`。每帖含 `post_id/platform/data/comments/cover`。各阶段为 `{state, reason_code, reason, retryable}`。内部认领标识只供后端去重，API 序列化前移除。通用任务的成功、失败收尾均合并已有阶段结果 |
| `sync_jobs.stats` | 沿用 `accounts[].queue` 的帖子与任务编号对，增加 `outcome`、`summary` 和未入队项的原因。无媒体队列的全量、恢复也保存本轮各帖的封面结果。按任务主键批量组装明细，汇总只在对应阶段完成后推进 |
| `operation_receipts.result_ref` | 保存原任务、目标和结果标志。保留单卡 `media.task_id/status`、批量 `items[].media` 及单项重试回执。素材恢复沿用 `creator_id`、`video_id/post_id/work_id` 和 `ok/changed`。仅存必要编号和枚举，不存文件路径、详情正文、签名链接、其他身份编号或转写文字 |

## 七、新增或修改接口

所有路径沿用现有鉴权和可见性。写入沿用 `Idempotency-Key` 和 `X-Expected-Creator-Id`，操作重放再次核验目标。成功默认 200，已受理任务用任务 ID 查询，原操作待核对返回 202 及 `operation_id/state`。通用错误为 401 未授权、404 目标不存在或不可见、409 身份切换或操作编号冲突、422 参数非法。明确的单项业务错误保留安全原因，不向客户端返回供应商正文或绝对路径。

| 方法与路径 | 请求 | 响应及变化 | 特殊失败 |
|---|---|---|---|
| `POST /api/platform/sync` | `scope`、可选 `creator_id/account_id/top_n`，恢复沿用 `reason=restore/retry_task_id` | `{task_id,scope}` 不变。普通任务含媒体，恢复和全量仅增加封面检查，不启动视频 | 400 无可用主博主，409 同范围正在运行或无可恢复账号 |
| `POST /api/platform/sync-all` | 无请求体 | `{task_id,creator_count,skipped}`，按原范围跟踪各博主结果 | 400 无可执行目标，409 已有同批任务 |
| `POST /api/platform/posts/{post_id}/sync`、`POST /api/platform/works/{work_id}/sync`、`POST /api/platform/videos/{video_id}/sync` | 对应本地行 ID，无请求体 | 保留数据结果和 `media`，增加逐帖数据结果。即使只缺图也返回真实任务号。`media.status` 为 `started/duplicate/skip`，前两者含 `task_id`，跳过含原因 | 400 无法执行。部分失败且有已受理任务时保留编号和分项错误 |
| `POST /api/platform/posts/sync-batch` | `items[]` 含 `key,kind,id`，云端另有 `type=post/work`，沿用每批 20 条 | `items[]` 按输入顺序逐项返回 `key,ok,message,posts,media` 和数据结果。`ok` 只代表数据部分 | 单项不可用仅影响该项，整批非法 400 或 422 |
| 新增 `POST /api/platform/media/retry` | JSON 含必填 `part=video/cover`，`post_id/work_id/video_id` 三选一正整数。传 `post_id` 补图只补该帖，补视频按可见合并作品归一 | `{status,task_id,part,reason_code,reason}`。`started` 新任务，`duplicate` 原任务，`skip` 已齐且 `task_id=null`。回执重放返回原编号 | 404 不可见，409 绑定变化、结果待核对或条件尚不可重试，422 多目标、缺项或非法枚举。执行中的磁盘和平台错误写任务结果 |
| `GET /api/platform/jobs` | 沿用 `limit/status/job_id`，增加可选 `creator_id` 过滤最近记录 | `items[]` 保留原进度和 `stats`，附汇总。指定 `job_id` 才附 `media_items[]`，包含目标、本轮任务、标题、平台、逐项结果和可用操作 | 无可见记录返回空数组，旧记录无明细返回空值 |
| `GET /api/tasks`、`GET /api/tasks/{task_id}`、`GET /api/operations/{operation_id}` | 任务列表沿用 `status/kind/limit`，单项传对应 ID | 任务仍返回 `status/progress/note/error` 及 JSON 字符串 `payload/result`。回执返回 `state/result_ref/task_status`。限制新增同步明细为当前可见范围，终态事件后可重查 | 404 目标不可见。查询错误只重试 GET |
| `GET /api/events` | 沿用现有事件订阅 | `sync.job` 与 `task.update` 触发当前可见范围重读，事件不附内部复用标识或其他身份内容 | 断开后轮询兜底，恢复连接后按编号核对 |
| `GET /api/library` | 新增 `deletion=normal/all/deleted`，默认 `normal`。保留 `creator_id/cursor/limit/platforms/status/video/ad/kw/tags/likes_min/likes_max` | 保留 `total/filtered_total/facets.tags/items/next_cursor/has_more`。卡片增加 `deletion_state`、`deleted_platforms`（数组）、`restore_version`（不可恢复为 null）及下行的封面字段，`hasVideo/local_video_id/filename` 按同一文件规则判断 | 422 非法删除状态。无匹配返回空数组，列表无图时 `cover_url` 为空串 |
| `GET /api/videos/{video_id}` | 视频 ID，沿用原可见性 | 保留 `cover_url`，新增 `cover_candidates`（有序本地 URL 数组）、`cover_origin`（`custom/platform/none`）、`cover_missing_count` | 不可见 404。详情无图时 `cover_url` 为 null，候选为空 |
| 新增 `POST /api/library/restore` | JSON 含 `creator_id`（卡片实际归属，仅原无归属独立素材可为 null）、`video_id/post_id/work_id` 三选一正整数、必填 `restore_version`。单条和批量每卡用同一格式 | 返回 `ok=true`、归属和指定的目标 ID、`changed`。恢复成功为 true，原目标已正常为 false。按卡统计，不创建同步任务 | 404 不可见或账号不可用，409 版本、绑定、归属或操作编号冲突，422 目标或版本格式错误。写入失败回滚该卡，结果不明查原回执 |
| `GET /api/videos/{video_id}/media-meta` | 素材 ID | 保留 `kind/exists`。按实际文件状态判断，保存、替换或移除后清除旧探测缓存 | 不可见 404。文件缺失返回 `exists=false` |
| `POST /api/videos/{video_id}/cover`、`DELETE /api/videos/{video_id}/cover` | 上传沿用 `multipart file`，移除无请求体 | 保留 `VideoOut`，成功后前端按原 ID 重读详情的选图结果。仅处理自有封面 | 400 格式无效，409 素材变化，写入失败保留原图 |
| `POST /api/videos/{video_id}/video`、`DELETE /api/videos/{video_id}/video`、`POST /api/platform/videos/{video_id}/bind-links` | 上传 `multipart file`、移除无请求体、绑定沿用 `{links}` | 前两者保留 `VideoOut`，换片清除共用资格。绑定保留 `{ok,bound,errors}`，限当前归属，不以手填链接证明公开来源 | 400 文件或链接无效，409 归属不明或关联已更新 |

**阶段契约。** `state` 按阶段取 `pending/running/updated/downloaded/existing/reused/done/skipped/deferred/failed/pending_check/not_requested`。封面 `downloaded` 表示新原图已落盘。常见 `reason_code` 包括 `ownership_conflict`、`hidden`、`no_video`、`source_unavailable`、`cover_missing`、`cover_invalid`、`video_dir_denied`、`cover_dir_denied`、`disk_full`、`credential_invalid`、`budget_exhausted`、`request_unknown`、`asr_failed`。没有错误时原因可空。`summary` 按 `posts/video/transcript/cover` 分组列出总数及各状态数。前端根据阶段和 `retryable` 提供对应操作，不解析中文错误文本。


## 八、数据来源与原始字段明细

以下外部字段取自仓库已有平台适配器。平台可选字段要用模拟响应验证，有效值按实际返回解析。表中“内存”表示本次调用使用，不新增第三方响应副本。

| 来源 | 原始字段 | 落库字段或去向、用途 | 更新时间和空值规则 |
|---|---|---|---|
| 作者在素材库选择的条件 | `creatorId/deletion/status/platforms/video/ad/kw/tags/likesMin/likesMax` | 转为列表参数，点赞上下限对应 `likes_min/likes_max`，不改业务表 | 应用筛选时查询。删除状态缺省为正常，点赞空白省略，数字 0 保留 |
| 现有素材与平台关系 | `videos.id/creator_id/work_id/platform_post_id/library_hidden_at`、`platform_posts.id/account_id/work_id/local_video_id/library_hidden_at`、`works.id/creator_id`、账号所属博主与可见性 | 派生卡片键、`deletion_state/deleted_platforms/restore_version`，按 5.7 组卡和计数。仅明确恢复时清除对应隐藏时间 | 列表读取和写前复核。空时间为正常，没有已删除平台时返回空数组，无有效版本禁止提交 |
| 素材库点赞筛选 | `platform_post_stats.post_id/stat_date/likes/extra`、卡片 `latest_stat.likes/unknown_fields` | 使用原最新快照与字段可用性规则，匹配区间。查询与恢复均不更新快照 | 查询时读取，缺失或未知不命中已填的上下限 |
| 作者确认恢复 | 卡片实际 `creator_id`、目标 ID、`restore_version`、操作编号 | 提交后原回执记录目标与 `changed`，前端按已确认的单卡结果计数，版本无需新增列 | 每次确认时固定，缺参数拒绝。结果不明只核对原操作 |
| 作者点击、页面上下文 | `creator_id/account_id/scope/top_n/reason`、单卡 ID 或 `items[].key/kind/type/id`、`part` | `background_tasks.payload`、`sync_jobs.creator_id/account_id/post_id/scope`，限定范围 | 提交时校验并固定。普通同步未指定博主时沿用当前主博主，重试目标缺失拒绝 |
| 前端操作协议 | `Idempotency-Key`、`X-Expected-Creator-Id`、方法、路径和有效参数 | `operation_receipts.operation_id/scope/action/request_digest/state/result_ref`，核对重放 | 首次认领及完成时更新，重放不改变原输入，旧请求无编号时仍查活动任务 |
| 已配账号 | `creators.id/kind/parent_id/deleted_at`、`creator_accounts.id/creator_id/platform/platform_user_id/enabled/deleted_at` | `platform_posts.account_id/platform` 与公开来源匹配，内部读取账号授权状态 | 入队、执行和写入前复查。缺平台用户编号不能跨身份共享，禁用或不可见时停止 |
| 抖音公开作品列表和详情 | `data.aweme_list[]` 或 `data.aweme_detail` 下的 `aweme_id/author.sec_uid/desc/create_time/statistics`、`video.cover.url_list[]` | `platform_posts.platform_post_id/title/desc/publish_time/cover_url/raw`，核对请求账号，统计按本身份写快照 | 拉取时更新。作者明确不符拒绝，缺封面保留旧可用地址，不用空值抹图 |
| 抖音创作者中心 | `id/item_id/aweme_id`、`description/create_time/cover.url_list[]`、`creator_readings` 解析的指标 | 当前账号的 `platform_posts`、`platform_post_stats` 和 `douyin_post_metrics`，只用本人授权 | 启用且有效才读，失效明确提示。私有接口返回本身不证明作品公开 |
| 小红书列表和详情 | `data.data.notes[]`，详情由 `_note_payload` 解包，`id/note_id/title/display_title/desc/create_time/time`，`images_list[0].url_list[]/url/url_size_large` | 作品编号、标题、描述、发布时间、`cover_url/raw`。核对列表请求的 `user_id` 与返回作者 | 每次列表或详情返回时解析。无视频流的图文仍保存平台图片，详情缺图则使用本帖已存地址 |
| B 站列表和详情 | `data.data.archives[]`、`data.data.View` 的 `aid/bvid/title/desc/pic/pubdate/created/stat` | `platform_post_id=aid:<编号>`、标题、描述、封面地址、发布时间、原始字段及当日快照 | 每次获取时解析。`aid` 为空不建帖，缺图保留已有图，归属冲突停止 |
| 三平台公开指标 | 抖音 `play_count/digg_count/collect_count/share_count/comment_count`，小红书 `view_count/liked_count/collected_count/share_count/comments_count`，B 站 `view/like/favorite/share/reply` | `platform_post_stats.post_id/stat_date/plays/likes/favorites/shares/comments/source/extra` | 按原优先级和增量规则更新。公开未给出的播放量不覆盖已知值，可信 0 和缺失分开 |
| 作品评论 | 原适配器输出 `CommentData.text/likes/user_nick` 和当前帖 ID | `platform_post_comments.post_id/platform/text/likes/user_nick`，按原配额生成当前博主的评论灵感 | 仅常规采集，空列表是 0 条，异常单独记录，不删历史 |
| 抖音视频源 | `video.play_addr.url_list[]`、`video.bit_rate[].bit_rate/play_addr.url_list[]` 和本帖 `video_url` | 列表首选地址沿用 `platform_posts.video_url`，其余地址仅内存，按已有低码率策略解析 | 下载时去重。过期时按 5.2 有界刷新，详情无效与确无视频区分 |
| 小红书视频源 | `video_info_v2.media.stream` 的 `h264/h265/h266/av1` 各档 `video_bitrate/master_url/backup_urls` | 内存，按上述编码顺序、档内最低可用码率，备用地址沿用最多 3 个 | 解析时使用，明确图文跳过，接口异常不当作图文 |
| B 站视频源 | `View.pages[0].cid`、`View.bvid`、播放响应 `dash.video/audio` 的 `id/baseUrl/backupUrl` 或 `durl[].url` | 内存，选有效音视频流合并或直链，保留原下载兜底 | 缺流按既有规则回退，仍无有效视频则保存安全原因 |
| 本地文件与程序计算 | `videos_dir/covers_dir`、文件类型、大小、解码结果、内容摘要、系统错误码 | `videos.filename/public_source_key/public_file_sha256`、`platform_posts.local_video_id/cover_path/cover_source_key`，`hasVideo` 按实际文件派生 | 发布时提交，读取和复用前检查。临时文件、占位和损坏文件不算有效。`updated_at` 随有效变更推进 |
| 历史下载证据 | `background_tasks.kind/payload/result/status/note/created_at/updated_at`、原帖绑定、视频和转写建档时间、文件时间 | 仅内部校验。验证通过在目标记录写公开标识及版本，不复制历史业务行 | 跨身份命中旧版资源时按 5.3 核实，时间证据缺失或冲突则不推断 |
| 语音识别或经验证的原始转写 | 实际音视频输入版本、识别结果 `text`，或匹配的 `transcripts.transcript_text/asr_status/raw_file_sha256` | 目标 `transcripts.video_id/transcript_text/asr_status/raw_file_sha256`。原身份自己的 `source_text/corrected_text` 保持独立 | 识别成功或复用时写入。识别结果为空不标成功。仅复用不产生新的识别、校对和打标费用 |
| 作者上传和编辑 | 上传 `file`、`title/source_text/corrected_text/tags/is_ad/ad_price` | 本身份 `videos.filename/cover_path/title/tags/is_ad/ad_price` 和 `transcripts.source_text/corrected_text` | 上传、移除或保存时更新。无自定义图按 5.5 选平台图，未提交字段不改 |
| 阶段和界面结果 | 任务进度、可读文件、绑定提交结果、各阶段错误类别 | `background_tasks.status/progress/note/error/result`、`sync_jobs.progress_done/progress_total/message/stats` 和通知。封面候选、缺失数和可重试性按读取时现状计算 | 每步完成及终态写入，刷新时只读。缺明细返回未知，不做付费补查 |

## 九、开发后的验证计划

回归测试使用隔离 PostgreSQL、临时视频和封面目录以及模拟的平台、语音识别和图片响应。已复现并修复合并作品与本地卡指标失败影响媒体结果、详情失败阻碍已有地址补图等情况。前端用模拟响应点检桌面和窄屏，包含减少动态效果。下表列出验收范围。

| 测试组 | 核对方式和通过条件 |
|---|---|
| 同次详情与并发 | 三平台分别测指标先返回、视频先返回、补图先返回和同时发起，正常每个相同详情实际发送 1 次。B 站额外播放地址单计。过期时最多 1 轮刷新。双击、同键重放、超时、429、预算仅剩 1、服务中断不重复提交未知操作。保留 R-288 非详情防重断言 |
| 账号隔离和迁移 | 验证迁移升级、无冲突降级和重复外部作品下拒绝降级。调整 R-285 现有同 UID 冲突断言，保留异 UID、错绑、隐藏、手工绑定和原行未修改的反例。测试双可见及旧身份隐藏、恢复，7 条中已有 2、可复用 3、缺失 2。第二次下载和识别各 0。对比两边的校对稿、私有指标、评论、广告字段、封面、任务和文件 |
| 视频与转写 | 测同一目标从两页并发、合并作品首平台评论失败、备用来源、已有视频缺转写、已保存视频后转写失败、已受理片段、中途换片、旧来源不可信。下载次数、识别次数、内容摘要和绑定关系逐项断言 |
| 封面复现 | 建 1 条已下载已转写的合并素材、3 条平台帖，远端有地址而本地均空。分别从博主管理、素材单卡、批量和仅补图触发。成功时 3 张可解码全尺寸本地图片、视频下载 0、转写 0，重复时新增图片写入 0。覆盖空路径、占位 SVG、假 JPG、404、签名变化、同名竞争、旧图换新失败和自有图移除。R-251 正常文件测试使用实际临时图片 |
| 存储及反馈 | 分别模拟视频和封面目录拒写、写满、写入中断、数据库提交失败。成功项保留，无半成品，无伪成功。仅重试缺项时不刷新指标评论，统计数、通知和可操作按钮一致 |
| 接口与页面 | 冒烟第七节入口。桌面和手机检查打开示例类型的抽屉、刷新、切页、快速切换、断线恢复、正在编辑时补图和跨身份切换。清浏览器缓存、禁用外部图片网络，确认两处请求本机 `/covers/`、原图可读、`naturalWidth>0`。无白闪、无进度倒退、无旧身份内容残留 |
| 删除状态和点赞 | 先复现隐藏卡无法查找。覆盖默认、清除、刷新、三态、非法枚举、组合条件、空结果。独立本地、单帖、绑定视频和合并卡组装后验证数量与标签。超过 20 张分页，包含同日同号单帖与合并作品。测试点赞 0、未知、空、等于边界及多平台分别命中单侧。桌面、手机检查两个输入框各状态无箭头，其他输入框不受影响 |
| 恢复与隔离 | 各类型卡逐个恢复，覆盖部分已删除的合并作品和停用成员，验证不可见博主、停用账号、错绑和跨身份被拒。比较前后文件摘要、文字、关联、互动和主键。仅目标隐藏时间清空，平台、下载、转写调用均为 0。正常同步不撤销删除，素材恢复不触发账号恢复 |
| 批量与并发 | 「全部」混选、取消、未勾选项、部分失败重试、同卡事务回滚、重复点击、异窗已恢复、再次删除和成员变化。校验各范围计数、标签、已选项和游标，读回失败不再显示过期结果。断网、刷新后只核对已发送操作。检查切换无白闪、进度和按钮状态 |
| 交付 | 更新数据库文档并执行 `scripts/verify.sh`，核对后端健康、前端页面和关键交互，再按仓库交付流程处理分支 |
