# R-285 素材卡片、博主和平台账号逻辑删除与历史数据复用

2026-12-22 · M286 · [需求原文与验收标准](../requirements/R-285-soft-delete-and-reuse.md) · 已实施，迁移版本为 `r285softdelete`。

## 一、开发背景

2026-12-22 北京时间 00:17 和 00:22，PostgreSQL 拒绝删除两条 `platform_posts` 记录，依次命中 `sync_jobs_post_id_fkey` 和 `platform_post_comments_post_id_fkey`。只读核对确认前者有 1 条同步记录，后者有 26 条评论且已绑定本地素材。`api/works.py::delete_item` 先删统计和选题，再删作品。`api/videos.py::delete_video` 在事务提交前就删除文件，并解除关联、删除转写。数据库回滚无法恢复已删除的文件。修复必须移除卡片删除路径中的文件删除、解绑和物理删除。

`creator_service.delete_creator` 拒绝删除有账号等关联的博主，`api/creators.py::remove_account` 直接删账号。现有页面先创建博主，再单独保存平台账号，无法在写入博主之前识别旧身份。库内已有同一抖音用户 ID 同时属于主博主和对标博主的情况。`platform_posts` 又按平台和外部作品 ID 全库唯一，误用旧账号会将作品更新到错误归属。

## 二、涉及的技术

- PostgreSQL、Alembic、SQLAlchemy 负责隐藏时间、行锁、原记录恢复和查询过滤。FastAPI 和 Pydantic 负责输入与响应。路由只做参数处理和错误映射，判断集中在服务层。
- 沿用 `creator_service` 处理身份、层级和账号，`video_query`、`works_service`、`library_service` 处理卡片，`benchmark` 与 `platform_sync` 复用可见博主和账号条件。保持 `api → services → models` 依赖方向。
- 沿用 TikHub 数据源、抖音账号数据策略、`platform_sync` 后台任务、`sync_jobs`、事件推送及轮询。前端使用现有 React、TypeScript、TanStack Query、确认弹窗和动效组件。

## 三、开发流程图

```mermaid
flowchart TD
    A[在隔离测试库复现两种外键失败和本地文件丢失风险] --> B[补充身份冲突、单独隐藏和最新七条的失败用例]
    B --> C[迁移四个可空时间字段并核对存量可见性]
    C --> D[改卡片删除、绑定去重、缓存和批量结果]
    C --> E[改博主与账号删除、层级过滤和同身份恢复]
    E --> F[复用原账号后台刷新主页和七条指标]
    D --> G[联调确认框、两步表单、动画和进度恢复]
    F --> G
    G --> H[运行接口回归、浏览器点检、迁移检查和全量门禁]
```

## 四、数据流转图

```mermaid
flowchart LR
    A[作者确认删除] --> B{对象和保护规则}
    B -->|当前或最后一位主博主| C[拒绝并说明原因]
    B -->|允许| D[仅写所选对象的隐藏时间]
    D --> E[按父级、账号和卡片分别过滤]
    E --> F[合并去重后计算列表、计数和标签]
    G[重新填写平台、主页或用户 ID] --> H[解析身份并核对角色、父级和原账号]
    H -->|无历史匹配| I[正常新建]
    H -->|矛盾或归属不符| J[提示修正并保留输入]
    H -->|唯一可恢复| K[清除目标自身的隐藏时间并复用原 ID]
    K --> E
    K --> L[提交后为恢复对象安排后台同步]
    L --> M[读平台主页和最新七条作品]
    M --> N[按作品 ID 写有效指标，缺失保留旧值]
    N --> O[任务进度和结果通知]
    O --> F
```

## 五、实现细节

### 5.1 区分独立删除和随上级隐藏

| 判断 | 规则 | 作用范围 |
|---|---|---|
| 博主可见 | 自身 `deleted_at IS NULL`。对标还要求其 `parent_id` 对应可见主博主 | 管理列表、切换、素材筛选、对标、账号查询及后台选人 |
| 账号可管理 | 所属博主可见且账号自身 `deleted_at IS NULL` | 账号行、账号数、粉丝汇总、配置和详情。禁用账号仍可管理 |
| 账号可参与同步和展示 | 可管理并满足该入口原有的 `enabled` 条件。自动同步、对标和素材展示均要求启用 | 按名称、按 ID、全量、定时、批量、重新对标、指标补采和已排队任务都检查删除状态。保留禁用账号原有的手动验证规则 |
| 素材库云端成员可见 | 账号可展示且 `platform_posts.library_hidden_at IS NULL` | 单帖或合并卡的成员、卡面平台、指标、搜索及标签 |
| 素材库本地卡可见 | 所属博主可见、自身 `library_hidden_at IS NULL`，并且没有应由云端卡承载或应随云端隐藏的绑定 | 本地列表及统一素材库。独立未绑定的本地视频不随某个平台的删除而隐藏 |

删除上级只标记该上级。读取时沿归属关系检查，不批量修改子项的删除时间、启用状态、账号凭据和外键。恢复上级只清除它自己的标记。例子是先删抖音账号、再删博主、最后凭 B 站账号恢复博主，抖音账号仍需在原博主下单独配置。若用先前单删的账号识别出原博主，先恢复博主并明确提示该账号仍隐藏，需要在原博主下点“+ 账号”恢复。原先单删的素材在以上操作中始终隐藏。

素材卡片的隐藏只用于素材展示和选卡。原草稿、复盘、发布效果、历史对标证据和统计关联继续按原 ID 读取，不以素材卡片的隐藏标记删除或重算历史数据。博主与账号的隐藏则要挡住相关业务入口，含旧筛选参数、链接、后台选人和账号授权访问。查询指定的隐藏对象不能退回当前博主或全库。

### 5.2 删除、绑定和分页

1. 沿用卡片 `kind/type/id` 和稳定键区分本地视频、单帖和合并作品。校验对象存在及归属，用一个短事务处理一张卡。只对空的隐藏时间写入应用当前时间。已隐藏的同一目标重试返回成功且不改首次时间。不存在返回 404，非法类型拒绝处理。禁止调用 `unlink`、`db.delete`、批量删除或清空绑定。
2. 本地卡只写 `videos.library_hidden_at`。云端单帖只写对应平台作品。合并卡按 `work_id` 锁定作品和成员，校验同一博主后标记整组原成员，包括暂时因某平台停用而未展示的成员，保留 `works` 和所有绑定。单帖已被合并时拒绝用过期单帖卡误删，提示刷新后按当前卡片操作。账号删除只影响对应平台，不写成员的素材标记。
3. 构建本地排除集合时先看全部绑定，再过滤云端可见成员。按 `platform_posts.local_video_id`、`videos.platform_post_id = 平台:外部作品ID` 和同属作品的 `videos.work_id` 核对，不能只从过滤后的帖子推导。仍有可见平台时仅生成那张云端卡，全部隐藏时不再生成本地替身。自动合并、手动合并排除隐藏卡和不可用账号，拆分不得清掉隐藏标记或解除隐藏成员的历史关系。重新同步按原作品 ID 更新，绝不重置隐藏时间。
4. 在 `library_service._build_cards` 合并去重后，按现有 `date、kind、id` 倒序生成 `total`、标签候选、筛选结果、`filtered_total` 和游标。`visible_videos_query` 与 `list_works` 使用相同条件。`cards_version` 按可见范围计算并包含影响显示的博主、父级、账号启用与删除状态以及卡片变动，先校验归属再读缓存。删除和恢复后的首次读取须正确，不等待 20 秒缓存过期。
5. 前端单删、批量共用确认与删除逻辑。批量按稳定键去重，逐项调用现有接口，单项失败继续下一项。只移除成功项，按卡片数汇总，失败项保留选中。取消旧列表在途请求，更新已加载分页，再让受影响的素材、作品、博主、时间线和对标查询失效。被删除的筛选博主从已保存及已应用条件中清除并回到当前主博主。保留其余筛选、瀑布流列和滚动位置，卡片退场后补位，禁止整墙重挂或闪白。

### 5.3 博主和账号删除保护

- 切换主博主、删除主博主、改变主博主身份共用按 ID 升序锁定可见主博主的短事务。事务内重新读取当前标记和数量。只剩 1 位时优先提示保留最后一位，其余情况下当前主博主要求先手动切换。删除不调用自动选主逻辑。禁止通过切换、编辑、设为对标等接口激活隐藏记录。
- 删除非当前主博主、对标或单个账号后立即提交，停止为其新增自动任务。任务出队、发起下一批请求和写回前重新检查原主博主、所属博主、账号及启用状态。已经删除的目标终止后续处理，记录跳过原因，不触发重新对标。任务不能写入删除字段。
- 现有对标新增按钮受 `hasBenchmarks` 限制。所有可见主博主均保留“+ 对标”，对标行不允许再挂子级。保留原启用开关与角色开关各自的用途。

### 5.4 身份识别与恢复事务

**输入与证据。** 新建时使用 `kind、parent_id、name、note` 和首个账号。单独添加账号以路径中的 `creator_id` 为准。平台只取抖音、小红书、B 站。主页和 ID 去首尾空白，平台 ID 按字符串精确比较，保留大小写。解析受支持的主页路径或分享短链，去掉无关跟踪参数、片段、尾斜杠，保留小红书 `userId` 等身份参数。只在平台相同且两边有值时比较。昵称、显示名、头像、空值和标题均不作为证据。链接解析放在加锁之前，避免在事务中等待网络。

**匹配顺序。**

1. 手填 ID 和链接解析出的 ID 都存在且不同，返回 400。只有短链解析失败时，可用已填写的有效 ID，或对比历史记录中完全相同的有效分享地址。没有可用 ID 且无法唯一找回带 ID 的旧记录，提示填写完整主页或平台 ID。禁止将短链尾码当用户 ID。
2. 在同一平台中取“非空平台用户 ID 完全相等”或“规范主页完全相等”的历史及可见候选。优先核验 ID。相同主页对应两个不同的非空 ID，或两种证据在同一范围内指向不同记录时返回 409。不能按创建时间、相似度或昵称择一。
3. 新建主博主只匹配原 `kind=owner`。新建对标只匹配 `kind=benchmark` 且 `parent_id` 和所选可见主博主相同的记录。单独“+ 账号”只匹配原 `creator_id` 下独立删除的账号。先按这些条件缩小范围，允许已有同 ID 的主博主和对标博主分别找回各自的记录，不读取另一身份的文案或凭据。
4. 范围内恰好一条可恢复记录才清除目标标记。该身份已可见且未删除、同平台位置已被其他可见账号占用、多条合法候选、仅命中范围外对象时返回 409，提示对应操作，不泄露其他账号详情。没有任何历史命中才走正常新增。编辑账号不得通过更换平台或改写用户 ID 绕过上述校验。
5. 新建流程将名称与备注暂存在页面，配置首账号后一次提交。允许明确选择“仅保存博主”走原无账号创建，名称不能触发恢复。已有博主“+ 账号”只在原博主下操作。进入保存事务后，对规范化的平台身份加 PostgreSQL 事务级咨询锁，同一身份的并发提交串行复查候选，同时锁定目标博主和账号行。原 ID、创建时间、归属、启用状态、频率和历史关联不变。新填的非空名称、备注、昵称、已核实的链接可更新，空输入和表单默认值不覆盖旧配置。恢复主博主不切换当前主博主。
6. 账号和博主同一事务提交。冲突、取消、事务失败都不留新博主。账号凭据按已有专用服务保存，未明确修改就沿用原配置。显式提交的新凭据在身份提交成功后、发起同步前校验，失败提示已恢复但需更新凭据，重试使用返回的原账号 ID。凭据不写入任务、日志和新增响应字段。
7. 新增或恢复时，未主动更改授权不触发前端的凭据必填校验。用于识别博主的账号若此前已被单独删除，该次只恢复博主，返回 `account_id=null` 和操作提示，不写该账号的配置或凭据，不为它发起同步。其他直接恢复的可用账号按下节处理。

### 5.5 恢复后只更新每个账号最新 7 条

1. 恢复博主时取其本人直接拥有、未独立删除且已启用的账号。只恢复一个账号时限该账号。沿用 `platform_sync` 任务，固定 `reason=restore、scope=daily、top_n=7`，携带提交时的 `owner_id、creator_id` 和排序去重后的 `account_ids`。不随当前主博主切换而改变范围。没有符合条件的账号就说明原因，不创建空任务。相同恢复请求只在隐藏变可见时入队一次。
2. 在 `platform_sync` 中复用主页、作品和统计写入逻辑。恢复分支只获取主页、作品元数据和指标。避免普通 daily 附带的评论正文抓取、媒体队列、B 站历史回补和全体对标补采。沿用预算预检、计费和限速。仅补齐确有必要的缺失元数据。缺视频或缺转写可沿用原有的单卡同步入口，已有原稿、转写稿、校对稿绝不覆盖。
3. 按账号用 `resolve_data_policy` 选取来源。该抖音账号开启且凭据有效时用创作者中心，未配置或主动关闭时用公开接口。已开启但凭据失效时跳过该账号并提示更新，不能借其他账号凭据。小红书、B 站走各自数据源。
4. 恢复分支在平台适配器截断前保留该页候选，先排除无效 ID，按平台作品 ID 去重，再按发布时间降序取 7 条。时间相同保留平台原顺序，缺时间排在有时间之后。首批不足 7 条、有明确后续且游标或页码可前进时最多再取 1 页。平台无更多、重复页、游标不前进或达到 2 页即停止。仍有更多却不足 7 条时提示实际更新数量。单独隐藏的作品占用原有名额，不为凑足 7 张可见卡多处理第 8 条。无作品的正常响应和平台请求失败分别提示。
5. 用 `(platform, platform_post_id)` 查历史，不排除素材已隐藏的行。查到后必须再次核对 `account_id`，只更新本账号的同一作品。命中其他账号时跳过该作品并记录归属冲突，禁止重挂或写入其他账号的统计。不存在才新建，遇唯一键竞争回读并重新核对。旧作品保留 `local_video_id、work_id`、文件、文案及显示标记。历史归属冲突不在本次自动合并。
6. 恢复时必须实际取新数据。优先取本次列表的有效字段，缺字段时仅在上述 7 条内按平台补查。绕开“当天已有快照”“超过 48 小时”“有非零旧播放量”等复用判断。抖音公开播放按最多 2 个作品 ID 一批定向查询，按返回 ID 配对，不能调用面向全部对标的历史补采。手动全量同步仍由作者点原按钮触发，常规同步和定时调度范围不变。
7. 在适配层将缺字段、无法解析、负数、公开接口不可信的播放 0 与平台明确返回的有效 0 分开，再转整数。每个字段独立选择本次可信值，同等来源允许下降到真实 0。抖音播放优先取有效创作者数据，其次取作品统计接口，最后取可信公开值。失败、缺字段或低可信占位 0 均不抹掉已有有效数字。当天按唯一键更新，之前日期的快照不变。整条请求失败不写假快照。
8. 仅写当天行。当天行不存在且有新有效值时才新建，往日记录只读，缺失项取各自最近有效值。整条没有新有效值时不写快照。已沿用和从未取得的字段分别记在 `platform_post_stats.extra` 的 `retained_fields`、`unknown_fields` 中。以后的有效写入清掉相应标记，保留其他扩展项。主页同理，以 `creator_account_snapshots.raw` 中的本地附加字段 `_echo` 保存这两组标记，不修改平台原始字段。页面展示上次有效值或“—”，部分失败说明未更新项。

### 5.6 后台反馈与验证

- 提交成功后立即显示旧数据。沿用 `pending/running/done/failed`、`task.update`、`sync.job` 和查询轮询。`background_tasks.id` 用于任务详情，`sync_jobs.id` 用于同步记录，两者通过任务范围和返回的关联信息识别，不混用编号。切页和刷新时按任务类型、状态和目标 ID 找回进度，不依赖页面计时器。
- 成功项和失败项分别计数。部分失败保留成功结果并显示具体原因，全部失败或全部因凭据失效跳过时不能报同步成功。入队失败不回滚已恢复的身份，提示“已恢复，数据未更新”。“重试”沿用原目标 ID，带 `reason=restore`，复用同一恢复分支，不能退回普通同步或扩大到其他账号。终态刷新博主管理、对标、素材库和相关统计。快速连续提交、切换主博主、同步中再次删除均不能写错对象。
- 先在隔离测试库建立有同步记录、有评论、含多平台绑定和已有校对稿的样本，复现原失败。逐项比对删除前后的外键、文件内容及各表行数。再测目标重复删除、并发恢复、切换与删除竞争、单删与上级隐藏叠加、同 ID 跨身份、0/3/7/10 条作品、当天旧快照、缺字段、真实 0、超时、账号失效。
- 用模拟平台核对实际请求的作品 ID 集合、原账号和任务次数，断言第 8 条未写入、历史文案未改变、重复下载与转写次数为 0。桌面和移动端点检确认取消、批量部分失败、空列表、滚动补位、删完最后一个对标后的新增入口、重开页面找回任务。开发完成后执行 `scripts/verify.sh`、接口冒烟、页面和服务健康检查。

## 六、新增或修改表结构及逐字段描述

计划用一份 Alembic revision 迁移下列四列，基于开发时实际 head（当前为 `r267draftpost`）。均为 PostgreSQL `timestamp without time zone`，可空，默认 `NULL`。按 `core.timeutil.now()` 写入应用本地时间，默认北京时间。既有行无需回填，原有禁用状态不转换为删除。

| 表与新增字段 | 何时写入 | 空值和恢复语义 |
|---|---|---|
| `creators.deleted_at` | 主博主或对标博主自身首次删除时间 | 空表示本人未单删。父级不可见时仍继承隐藏。恢复本人时清空 |
| `creator_accounts.deleted_at` | 单独删除平台账号的时间 | 空表示未单删。仅在原博主下恢复该账号时清空，独立于 `enabled` |
| `videos.library_hidden_at` | 素材库本地卡首次删除时间 | 空表示未从素材库单删，仍受绑定去重和上级可见性限制。普通同步和博主恢复不清空 |
| `platform_posts.library_hidden_at` | 单帖或合并卡删除时，各成员首次隐藏时间 | 空表示成员未单删。已隐藏成员不因同步、重新配置或合并重新显示 |

不新增表。`works` 的素材库展示由可见成员决定，无需再存一个可能与成员冲突的开关。保留 `uq_platform_post`、`uq_post_stat`、`uq_acct_snap` 以及视频、转写、草稿、评论、复盘、任务等外键。`extra` 和 `raw` 沿用原有 JSON 文本列。开发时同步模型和 `docs/DATABASE.md`，不用应用启动逻辑补列。回退前导出四列和记录 ID，回退只撤新增列，需知旧版本会重新展示已隐藏内容。

## 七、新增或修改接口

以下均由现有应用鉴权保护。未注明的成功状态为 200，错误说明沿用 `detail`。字段类型或枚举不合法返回 422，记录不存在返回 404，身份冲突、角色保护和过期操作返回 409。事务失败回滚并返回可理解的错误，不向前端暴露 SQL、凭据或原始异常。标注“沿用”的接口保持原方法与数据结构。

### 7.1 删除与查询

| 方法与路径 | 请求 | 成功响应及变化 | 失败或空结果 |
|---|---|---|---|
| `DELETE /api/videos/{video_id}` | 本地卡 ID，无请求体 | `{ok:true,hidden:true,changed:true}`。重复调用 `changed:false` | 404 不存在，409 卡片已改变需刷新 |
| `DELETE /api/works/{item_id}` | 查询 `kind=post`（默认）或 `kind=work`，分别传平台作品行 ID、合并作品 ID | `{ok:true,hidden:true,removed:N}`，兼容原字段，N 为本次新隐藏的成员数，重复为 0 | 404 不存在，409 成员或归属冲突，非法 kind 返回 422 |
| `DELETE /api/creators/{creator_id}` | 博主 ID，无请求体 | `{ok:true,hidden:true,changed:布尔值}`，不切换当前博主 | 409 当前或最后一位主博主，404 未找到 |
| `DELETE /api/creators/accounts/{account_id}` | 账号 ID，无请求体 | 同上，只影响该账号 | 404 未找到或所属博主不可见 |
| `GET /api/library` | `creator_id、cursor、limit` 和原平台、状态、标签、关键词等筛选 | 返回可见卡的 `items、total、filtered_total、facets.tags、next_cursor、has_more` | 空列表各计数按筛选实际值，指定隐藏博主不返回其他博主数据 |
| `GET /api/videos`、`GET /api/works` | 原 `creator_id` 和各自筛选、分页或 `slim` | `{items,total}`，本地及云端列表遵守卡片隐藏与账号过滤 | 无可见内容为空列表 |
| `GET /api/works/by-post/{post_id}` | 平台作品行 ID | 返回原云端条目，只带可见成员 | 素材库深链目标已隐藏返回 404。原草稿或复盘的已存内容保留 |
| `GET /api/creators`、`GET /api/creators/current`、`GET /api/creators/{creator_id}/accounts` | 分别无参、无参、博主 ID | 可见博主数组、当前主博主摘要、未删除账号数组。重新计算 `account_count、followers_total、avatar` | 空数组或原未配置摘要，明确查询隐藏博主账号返回 404 |
| `GET /api/benchmark/top`、`GET /api/platform/creator-summary` | 无参 | 分别返回 `{owner_id,owner_name,benchmarks}` 和 `{items}`，剔除已隐藏博主和账号 | 对标为空返回空数组，无当前主博主时对标接口维持 400 |
| `GET /api/platform/posts` | 原 `creator_id、account_id、platform、kind、limit、offset` | `{items,total}`，排除隐藏博主和账号。单独隐藏素材不清除该账号的真实作品历史 | 无匹配为空，不能因参数失效放宽范围 |
| `POST /api/platform/videos/{video_id}/bind-links` | 传入 `links` 平台作品链接映射 | 已有作品校验可见性和归属，新作品从该素材原博主的已启用账号中选取，返回 `{ok,bound,errors}` | 404 素材不可见，409 缺少归属，400 无有效链接或账号 |
| `POST /api/platform/posts/{post_id}/to-material`、`POST /api/works/to-local` | 前者传作品行 ID，后者用表单传 `work_id` 或 `post_id` 及原文件和文案字段 | 返回 `{ok,video_id}` 及原接口的文件信息。新建本地视频沿用作品原博主 | 404 素材不可见，409 合并成员归属不一致 |

批量删除沿用逐卡接口，无需新增批量路由。编辑抽屉的 `DELETE /api/videos/{video_id}/video` 和 `DELETE /api/videos/{video_id}/cover` 保持独立，卡片删除不得调用。

作品列表与详情的 `latest_stat`、博主管理的账号摘要都透传两个可选的字段名数组 `unknown_fields` 和 `retained_fields`。前者显示“—”，后者显示最近有效值并标明本次未更新。存在数组且字段不在其中时按本次有效值显示，明确返回的 0 也显示 0。两数组都不存在的旧记录才使用原平台和来源判断，不能把未知的旧播放量当真实 0。

### 7.2 配置、恢复与同步

| 方法与路径 | 请求 | 成功响应及变化 | 失败或降级 |
|---|---|---|---|
| `POST /api/creators/parse-link` | 补注册现有解析函数。请求 `{platform,home_link}` | `{platform,platform_user_id,nickname}`，昵称可空，解析不落库 | 400 平台、链接错误或无法解析，允许手填 ID |
| `POST /api/creators` | 原 `{kind,parent_id,name,note}`，新建专用输入增加可选首账号 `account` | 原 `CreatorOut` 加 `account_id、restored、sync_task_id、sync_warning`。`id` 为最终博主 ID。仅保存博主或匹配账号仍单独隐藏时账号 ID 为空 | 400 缺少必要信息、父级无效或链接与手填 ID 不符，409 与既有身份或归属冲突。失败不留空博主 |
| `POST /api/creators/{creator_id}/accounts` | 原博主 ID 和账号输入 | 原 `AccountOut` 加 `restored、sync_task_id、sync_warning`。`id` 为最终账号 ID | 400 身份信息缺失或链接与手填 ID 不符，404 原博主不可见，409 存量身份冲突、平台已占用或归属不符 |
| `PATCH /api/creators/accounts/{account_id}` | 账号 ID 与原账号表单 | 原 `AccountOut`。同 ID 可更新主页或昵称，禁止改绑历史数据 | 400 链接与 ID 不符，404 不可见，409 变更身份 |
| `POST /api/creators/{creator_id}/activate`、`POST /api/creators/{creator_id}/benchmark` | 分别无请求体、`{on:布尔值}` | 原主博主信息或 `{ok,id,kind,parent_id}`，共用主博主保护 | 404 隐藏对象，400 目标角色非法，409 当前或最后一位主博主受保护 |
| `POST /api/platform/sync` | 沿用 `scope、creator_id、account_id、top_n`。重试传 `reason=restore`。已有任务时传 `retry_task_id=原后台任务 ID`，从 `sync_jobs.stats.task_id` 读取。服务端复核原归属和账号范围，固定 daily 和 7 条。普通全量仍为 `scope=initial` | `{task_id,scope}`。首次恢复由后端自动入队，前端不再重复触发 | 404 目标不可见或原任务不匹配，409 同范围任务进行中或没有可用账号，422 非法参数。凭据或预算失败通过任务反馈 |
| `GET /api/platform/jobs` | 沿用 `limit、status` | `items[]` 带 `id、creator_id、account_id、status、progress_done、progress_total、progress_note、message、stats` | 无记录返回空数组，读取失败保留进度并轮询 |
| `GET /api/tasks`、`GET /api/tasks/{task_id}` | 沿用 `kind=platform_sync&status=pending,running` 或任务 ID | 任务数组或单条任务，使用 `id、status、progress、note、payload、result、error` | 列表可空，详情 404 时回查同步记录，禁止自动重复入队 |

账号输入沿用 `platform、nickname、home_link、platform_user_id、enabled、sync_frequency、extra_config`，链接与用户 ID 至少提供其一。首账号和新增账号可选传入仅写的 `douyin_credential`，仅在用户主动更改时提交，复用既有凭据校验与保存服务。独立修改仍走 `PUT /api/creators/accounts/{account_id}/douyin-credential`，返回既有状态摘要，凭据无效返回 400。创建响应使用专用模型显式声明新字段，防止被响应模型过滤。`restored` 为布尔值，`sync_task_id` 为可空整数，`sync_warning` 为空字符串或可展示的原因。入队失败时仍返回已恢复的 ID 和警告。

其余已有入口复用同一可见性判断。隐藏对象的直接编辑、授权、手动同步或对标准备请求返回 404。`POST /api/platform/sync-all`、`POST /api/benchmark/rerun` 和定时任务在选人时排除隐藏对象。`POST /api/works/merge`、`POST /api/works/auto-merge`、`POST /api/works/{work_id}/split` 保留原请求与成功响应，自动操作跳过隐藏成员，手动操作遇过期或隐藏成员返回 409 并要求刷新。

## 八、数据来源与原始字段明细

### 8.1 作者输入、已有记录及程序计算

| 来源 | 原始字段 | 落库或返回字段及用途 | 更新时间与空值处理 |
|---|---|---|---|
| 作者在博主表单输入、选择的入口 | `name、note、kind、parent_id` | `creators` 同名字段。判断主博主或哪位主博主名下的对标 | 新建或明确编辑时写。主博主父级为空，对标需有效父级。空备注不覆盖找回的旧备注 |
| 账号表单与主页解析 | `platform、home_link、platform_user_id、nickname`。抖音主页 `/user/{sec_user_id}`，小红书 `/user/profile/{id}` 或 `userId`，B 站 `space.bilibili.com/{uid}` | `creator_accounts` 同名字段。用于精确匹配。`creator_id` 来自最终选定博主，平台 ID 与库内主键 `id` 分开使用 | 提交时校验，链接和 ID 均缺失时拒绝账号请求。解析失败不得拿昵称补 ID |
| 已有博主及账号配置 | `creators.id/kind/parent_id/is_current/deleted_at`，`creator_accounts.id/creator_id/enabled/sync_frequency/deleted_at` | 原记录 ID、角色、归属、启用状态和同步频率。计算账号数、是否允许切换及是否入队 | 删除或恢复时只改目标标记。父级缺失的对标不可选。没有匹配按第 5.4 节处理 |
| 账号自己的授权状态 | `douyin_creator_credentials.account_id/enabled/status` 及是否有凭据 | `resolve_data_policy` 返回公开、创作者或暂停策略。页面只用状态摘要 | 每次同步前检查，缺失或关闭用公开数据，开启且失效时提示修复 |
| 作者确认删除的卡片和程序时间 | `kind、type、id、work_id`，`core.timeutil.now()` | 第六节四个时间列，合并卡成员共用一次操作时间。`hidden、changed、removed` 由受影响行计算 | 确认后写一次，取消不写，重试不刷新首次删除时间 |
| 本地素材、作品与文案 | `videos.id/creator_id/title/filename/cover_path/platform_post_id/work_id`，`platform_posts.local_video_id/work_id`，`works.id/creator_id/title`，`transcripts.video_id/source_text/transcript_text/corrected_text/asr_status` | 直接复用标题、文件、绑定、原稿、转写和校对稿。只读历史关联，不复制到新博主或新视频 | 组卡、恢复时读取。缺文件不清文案，只有原稿或校对稿也不自动覆盖 |
| 统一素材库查询 | 原有可见成员、`tags、main_topics、publish_time、created_at` 和筛选参数 | 计算 `items、total、filtered_total、facets.tags、next_cursor、has_more`，不另存计数 | 读取或缓存失效后重算，空列表计数 0，无下一页时游标为空 |
| 后台任务和同步记录 | `background_tasks.id/kind/payload/status/progress/note/result/error`，`sync_jobs.creator_id/account_id/status/progress_done/progress_total/progress_note/stats/message` | 关联任务、显示排队和进度，记录成功、跳过、失败数及原因。任务结果携带对应的 `job_id` | 入队、执行、结束时更新。总数尚未知时用进行中动效，任务中断显示失败并允许重试 |

### 8.2 第三方主页数据

按现有 TikHub 适配器的响应路径说明。以 `creator_account_snapshots.account_id + snapshot_date` 定位当天一行，原响应记入 `raw`。下表的五个数字或文本依序映射为 `nickname、followers、likes_total、posts_total、following`。有效昵称也更新 `creator_accounts.nickname`，远端头像可用时按原逻辑更新头像缓存，保留手工上传的头像。

| 来源与请求参数 | 原始响应字段 | 用途、更新时间与空值 |
|---|---|---|
| 抖音 `GET /douyin/app/v3/handler_user_profile`，`sec_user_id` | `data.user` 下的 `nickname、follower_count、total_favorited、aweme_count、following_count`，头像 `avatar_thumb.url_list[0]` | 恢复时刷新主页。缺失字段保留最近有效值，缺头像沿用旧图 |
| 小红书 `GET /xiaohongshu/app_v2/get_user_info`，`user_id` | `data.data` 下的 `nickname、fans、liked、note_num_stat.posted` | 恢复时更新前四项。该响应未提供的关注数和头像保持原值 |
| B 站 `GET /bilibili/app/fetch_user_info`，`user_id` | `data.data.card` 下的 `name、fans、likes、videos、attention`，头像 `face`。作品数另可取 `data.data.archive.count` | 恢复时刷新。对象型数字读 `count` 或 `total`，缺失时保留原值，不能用缺省 0 覆盖 |

### 8.3 作品、动态指标和来源优先级

账号来自恢复事务锁定的 `creator_accounts.id`。作品身份写 `platform_posts.platform、platform_post_id、account_id`，其余元数据按下表映射至 `title、desc、publish_time、cover_url、raw`。统计通过作品数据库主键关联 `platform_post_stats.post_id`，以应用当天 `stat_date` 更新。数字按“播放、点赞、收藏、分享、评论”顺序写 `plays、likes、favorites、shares、comments`。只在本次最新 7 条内更新。更早的行保留，触发全量同步后按全量流程更新。

| 来源与原始列表 | 作品身份和基础字段 | 动态字段、落库来源和缺失处理 |
|---|---|---|
| 抖音公开 `GET /douyin/app/v3/fetch_user_post_videos`，`sec_user_id、count`，取 `data.aweme_list[]` | `aweme_id、desc、create_time、video.cover.url_list[0]`。标题取描述中的标题部分 | `statistics.play_count/digg_count/collect_count/share_count/comment_count`。`source=tikhub`，普通公开播放 0 按未知处理。缺互动字段时定向读取 `fetch_one_video_v2` 的 `data.aweme_detail.statistics` |
| 抖音创作者 `POST /douyin/creator_v2/fetch_item_list`，按原账号授权及 `start_time、end_time、count、fields` 请求 | 从 `items/list/objs/aweme_list` 读取 `id/item_id/aweme_id` 中首个有效值，取 `description、create_time、cover.url_list[0]` | `metrics.view_count/like_count/favorite_count/share_count/comment_count`，兼容 `play_count/digg_count/collect_count`。`source=tikhub_creator`，有效 0 可写。授权失败保留历史并停止该账号采集 |
| 抖音作品统计 `GET /douyin/app/v3/fetch_video_statistics`，`aweme_ids` 每次最多 2 个 | 从 `statistics_list/list/items` 取 `aweme_id/item_id/id`，只匹配本批目标 | `play_count、digg_count、share_count、comment_count`，`source=tikhub_statistics`。无收藏字段时沿用列表值。返回乱序按 ID 对齐，漏项不写零 |
| 小红书 `GET /xiaohongshu/app_v2/get_user_posted_notes`，`user_id、cursor`，取 `data.data.notes[]` | `id/note_id、title/display_title、desc、create_time/time`，封面取 `images_list[0]` 中首个可用地址 | `view_count/likes/collected_count/share_count/comments_count`，`source=tikhub`。未知播放不覆盖旧值 |
| 小红书 `GET /xiaohongshu/app_v2/get_video_note_detail`，请求 `note_id` | 按请求的笔记 ID 对齐，读取 `data.data` 中的 `note`、首项或笔记对象，兼容 `interact_info` | 补取 `view_count`（旧 `pre_view_count`）、`liked_count`（旧 `likes`）、`collected_count、share_count、comments_count`。缺失的字段保留上次有效值 |
| B 站 `GET /bilibili/web/fetch_user_post_videos_v2`，`uid、page_num、page_size`，取 `data.data.archives[]` | `aid` 存为 `aid:{aid}`，取 `title、desc、pubdate/created、pic` | `stat.view/like/favorite/share/reply`，`source=tikhub`。缺字段按 `aid` 查 `fetch_video_detail` 的 `data.data.View.stat`，转发取 `share`。`danmaku、coin` 沿用 `extra` |

只有有效且归属一致的作品才能更新。字段缺失不代表数字归零，旧来源与本次返回同时存在时按第 5.5 节逐项判断。`updated_at` 用于使卡片缓存失效，不能当平台发布时间。`platform_post_comments`、`drafts`、`video_reviews` 和历史 `sync_jobs` 均保留，不因逻辑删除或恢复清空。
