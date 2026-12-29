# R-293 晨报本机隔离自测记录

## 2026-12-29 同文重写、认领核稿、封面和提示修订

本节对应报告所在提交，父提交 `c5fb39cc15ee62f591080e9360042adca51fae57`。Orca 本机 echo 仓库 `1afbef36-a34f-4103-819e-9e1ab9dca0f5`，任务树 `/Users/yeah/orca/workspaces/echo/echo-morning-mail-fix`，分支 `981126/echo-morning-mail-fix`。已复核主根与任务树共用 `/Users/yeah/document/project/echo/.git`、原树干净、起点及目标路径。变更限定于 draft_flow、generation_pipeline、history_safety、pipeline、notify 五个服务，[专项测试](../backend/tests/test_r293_delivery_guard.py)、[需求](../requirements/R-293-morning-mail.md)、[设计](../development-design/R-293-morning-mail.md)、[里程碑](milestones.md)及本报告。无表、接口、调度时间或前端改动。

两份验收包和提示证据只作只读核查。以下是自建等效用例，未执行附件代码或回放外部原套件。在本树已忽略的 `.tmp/.r293-audit-941d7c` 从冻结对象导出源码，以独立 HOME、空环境、受限网络和模拟模型、上游、SMTP 运行。使用临时 SQLite 和仅监听专用 Unix 套接字的独立 PostgreSQL 16.2，验证后关闭临时实例。未使用真实库、邮件、模型、凭据或生产配置。

### 同一组新增测试在两库的结果

下表每个数字按单库计算，PostgreSQL 和 SQLite 结果相同。用同一测试文件分别加载原版及修订版代码，原版每库 37 失败、4 通过，修订版每库 41 通过、0 失败、0 跳过。

| 用例 | 原版 | 修订版 |
| --- | --- | --- |
| test_rewrite_eligibility | 同文 8 项旧资格仍在，异文 2 项通过 | hold_rewrite、hold_fact_rewrite、hold_logic_break、hold_loc_break、hold_fact_break、hold_exp_break 六变体与缺料、异常均撤销资格。中断重试漏报也不能恢复。候选为空，最佳和补发均停止。两项异文未采纳对照仍保留原稿与正常发送 |
| test_previous_stale_approval | 1 项仍读旧合格标志 | 1 项通过，按同作者、稿件、正文和后续运行排除已失效历史资格 |
| test_changed_before_claim | N22–N31 共 10 项均多发一次 | 10 项均仅保留首轮两次 SMTP 尝试，已接受项保持，原拒收项暂停核对。偶数摘要、奇数最佳，依次为删除、撤销、复核低分、复核异常、编辑正文 |
| test_hold_until_claim_commit | 两类均能在核稿后改稿 | 两类均锁至认领提交，SMTP 前已释放。原稿未变仅重试明确拒收项 |
| test_outbound_cover | 10 项失败，正常建议和已有业务封面 2 项通过 | 12 项通过。protocol_cover 经两轮审稿及定位专项、内部批注、复制评语、长标识、地址、令牌、口令、标签均受检。protocol_archive 验证合法主张和来源保留，额外 note 不进 draft_json |
| test_preexisting_cover_retry | 两类历史封面均外发 | 两类均省略风险封面，保留原始存储、正常封面和原批签名 |
| test_prompt_and_anchor | 4 项缺完整提示，原有精确比对已生效 | 4 项通过。截取实际首审与纠正请求，两轮说明例外优先级、结构、正反例和证据。仅精确指定原句可恢复，子串、其他原句或实质意见均阻断 |

N22–N31 由独立连接控制交错，补发已初读原稿，另一连接先提交变更。PostgreSQL 的 N22–N25 通过 pg_blocking_pids 确认等待回执记录的行锁，N26–N31 在锁定回执前同步。SQLite 在写事务开始前同步。另用第二连接在认领提交前验证写锁冲突，PostgreSQL 得到 55P03，SQLite 报忙或锁定。此前并发争抢、重入、回执不明、事务回滚等用例随专项重跑。

### 封面传播和脱敏核查

另用逐字段独立合成标记，每库 9 个风险输入和 3 个对照。修前两库合计 18 失败、6 通过，修后 24 通过。每库从审稿 cover_text 到成稿快照的封面、草稿、版本、候选读取结果，风险命中均从 9 降至 0。摘要、最佳、摘要补发、最佳补发的 HTML 和模拟 SMTP 解码正文各从 9 降至 0。候选表本身仅关联草稿，回执、错误、站内通知与候选行均未命中。已有封面、正常建议和无封面对照正常，合格正文不变。允许业务标题、平台文案和必要评审记录保留，不将内部归档等同于外发。未输出标记内容。

### 验证命令与边界

- 在隔离后端运行 `python -m pytest -v tests/test_r293_morning_mail.py tests/test_r293_recovery.py tests/test_r293_delivery_guard.py --tb=short`，352 通过、0 失败、0 跳过，含两库各 173 项及 6 项独立测试。上述另行扫描的 24 项未计入。
- 隔离源码根目录 `scripts/verify.sh` 首轮后端 1659 通过、5 失败。隔离环境缺公共 CA 证书包和预构建前端产物，补齐公开证书包并在隔离目录构建后，相关 29 项通过。重跑全量门禁通过，核心 16、pytest 1664、Vitest 53 文件 351 项，均无失败或跳过。ruff、mypy 203 文件、ESLint、TypeScript、Vite、42 表及成对文档检查通过。pytest 有 2 条警告，ESLint 有 10 条警告，Vite 提示大包。按现有脚本因 API.md 已删除跳过路由校验。
- 10 个文件逐字节比对。新增行静态扫描覆盖私钥、带认证的 URL、常见密钥格式、长编码串、配置赋值和邮件地址。仅匹配到测试中的一个保留域合成地址，无实际凭据命中。隔离补丁 `.tmp/.r293-audit-941d7c/result.patch` 已校验可在原版正向、修订版反向应用。
- 本地 main 为 `4e5fdb2`，本地缓存 origin/main 为 `03a7eb5`，均为父提交祖先。没有联网核实远端。发布前仍需重新核对远端与核准版本。未合并、推送、部署或补发。
- 认领提交后发生的编辑无法撤回已认领的邮件。未做多机断电、真实模型稳定性或投递验证。无明显标识的自然语言内部意见、首审漏识别的语义问题仍需人工判断。部分独立长编号可能被保守隐藏。

## 历史记录 · 首版复验后的本地修订（c5fb39c）

本节对应 `c5fb39c`，父提交为 `683da68eea761bdccdde7f6fdf3fdd1e3daef193`。首版和之前的基线均保留。工作树为 `/Users/yeah/orca/workspaces/echo/echo-morning-mail-fix`，分支为 `981126/echo-morning-mail-fix`。写前用本机 Orca 和 Git 两次核对了 echo 仓库 ID `1afbef36-a34f-4103-819e-9e1ab9dca0f5`、工作树归属、起点、与主根共用的 `/Users/yeah/document/project/echo/.git` 和目标路径。主根 main 当时在 `4e5fdb2`。未切换分支、改写历史或操作其他工作树。

本轮变更为后端 services 下的 pipeline、notify、draft_flow、generation_pipeline、generation_validators，测试 [test_r293_morning_mail.py](../backend/tests/test_r293_morning_mail.py) 和 [test_r293_recovery.py](../backend/tests/test_r293_recovery.py)，以及[产品需求](../requirements/R-293-morning-mail.md)、[开发设计](../development-design/R-293-morning-mail.md)、[里程碑](milestones.md)和本报告。没有新表、接口、依赖、页面或调度时间变更。

### 独立复现与隔离

两组复验报告、对照表、步骤表和压缩包只作只读证据，未执行附件脚本。自行编写等价的触发器、合成稿件和模型返回，使用项目真实任务、校验、落库及 MIME 组装路径。所有 SMTP、模型和上游边界均使用替身。沿用下方首版记录的空环境、对外 IP 禁止、独立 HOME 和临时数据目录。本树没有真实配置文件。数据库测试之前核验了仅本树 Unix 套接字可达的 PostgreSQL 数据目录和空监听列表。

- PostgreSQL 16.2 使用临时 echo_test 和项目迁移。SQLite 每例在任务树临时目录新建文件，启用 WAL，复制 ORM 表结构时去除三处仅 PostgreSQL 支持的时区默认表达式。两套夹具都绑定了任务、调度和路由的会话工厂。项目 conftest 会运行 PostgreSQL 迁移，即使只筛选 SQLite 用例也必须先准备隔离测试集群。
- 仅在隔离环境中运行 `cd backend && python -m pytest -v tests/test_r293_recovery.py tests/test_r293_morning_mail.py --tb=short`。最终 270 通过、0 失败、0 跳过。其中 PostgreSQL 和 SQLite 各 132 项，每库为原有 65 项加新增 67 项。另有 6 项纯校验无需数据库。
- 改业务代码前，首版对首组新增用例每库 12 通过、33 失败，合计 24 通过、66 失败。两库都能复现下述五项和审稿问题。首次业务修复后这 90 项全部通过。追加边界时每库另发现 3 项失败，分别是回执历史冲突、旧父记录中断、复核排队仍可选。再追加的最佳标记冲突、质量凭据丢失也在每库各失败 2 项。逐项修复后均通过。下文计数属于专项子集，不重复相加。

### 最终项目检查

同一隔离环境执行 `scripts/verify.sh`，退出码 0。后端 compileall、ruff、mypy（203 个源文件）通过，test_core 16 项、后端 pytest 1,582 项、前端 Vitest 53 个文件共 351 项均为 0 失败、0 跳过。专项已包含在后端总数中。前端 ESLint 0 错误、10 条已有警告，TypeScript 与 Vite 构建通过。另有 2 条 Python 依赖弃用警告、未标注函数体的 mypy 说明和前端大分块提示。文档检查通过，42 张表、需求和设计成对。项目已删除 API.md，脚本按原逻辑跳过路由文档检查。全量测试沿用项目 PostgreSQL 环境，双库覆盖范围仅为上述专项。

### 投递五项与恢复

|场景|首版复现|PostgreSQL 修订后|SQLite 修订后|
|---|---|---|---|
|E11 摘要拒收、最佳受理、done 回滚|普通重跑摘要链接换稿|原摘要相同，仅补一次|同左，通过|
|E12 最佳拒收、摘要受理、done 回滚|重跑最佳稿号变化|仅补原最佳，和站内目标相同|同左，通过|
|E26 摘要拒收、待补索引插入失败|摘要换稿|索引丢失仍仅补原摘要|同左，通过|
|E16 明确拒收后禁止回执写回|sending 无原批引用|保留原批引用和 sending，零次补寄|同左，通过|
|E29 两份低分理由含合成敏感标记，一份缺料|命中持久记录或派生输出|待审 2、需补充 1，标记零命中|同左，通过|

- `test_recover_original` 对两库都使用真实触发器，故障移除后换会话，通过后台任务普通运行并再次重入。每批只写三稿、选优一次，预置高分旧候选未混入。发送前禁止批次落库时，首次和后续均无 SMTP 尝试，没有站内最佳。
- `test_missing_or_changed_evidence`、`test_lost_quality_proof`、`test_edit_between_channels` 与 `test_overlapping_recovery` 覆盖普通和强制重入、批次丢失或损坏、回执丢失或矛盾、最佳标记冲突、原稿和选题修改、摘要后改稿、补发时并发进入。每库均通过。未确认的类别不自动重发，原批存在时 force 也不能重选或重写。零合格失败仍可手动重做。
- E01、E02、E15、E20、E25 对应 `test_submission_boundary`。E03 至 E05 对应 `test_accepted_receipt_fault`，三类接受后分别禁止回执更新，两库都只保留 sending 且没有重复 SMTP。E06 至 E09、E21、E22 由变更、删除、质量、封面和候选行测试覆盖。E10、E18、E19、E24 对应 `test_multiple_attempts`，包括未知摘要与明确拒收最佳分开处理。E13、E14、E17、E23、E27、E28 复用原专项的逐篇混合、上游异常、认证、模型超时、无关告警、无候选场景。下方首版 A 组映射仍适用。

### 审稿组复现与例外

|场景|首版自测复现|修订后两库各自实测|
|---|---|---|
|quote_only、auto_valid|即使定位依据明确，改对一次仍待审|每库 `test_pure_location` 14 项通过。纯定位一写两审、原稿未变、最终质量复算通过。三稿中仅一稿合格，仅其进入摘要和最佳|
|misquote_rewrite、missing_source_rewrite、failed_rewrite、broken_fact_rewrite|写稿中断后同文漏报能合格|每例待审、失败、仍待审。另测首版明文依据与缺标记的空父记录，仍拦截|
|logic_flag|明确逻辑不通过后复核漏报能合格|同文仍待审，即使首次只在普通意见中描述矛盾|
|post_runtime、post_llm、post_marked|普通异常后旧候选仍可用，另两例存在敏感输出|排队时撤销资格，异常、低分后读取为空，直接选优和恢复均无 SMTP|
|审稿组 17 类脱敏与 E29|每类在旧版至少一处命中或候选断言先失败|两库均通过下列渠道扫描|

`test_review_boundaries` 的 19 个参数含 E29、logic_flag 和 17 个异常场景。后者逐一为 fix_timeout、retry_fail、throw_manual、unsafe_note、unsafe_claim、failed_rewrite、loss_during_review、review_runtime、review_llm、broken_fact_rewrite、post_note、misquote_rewrite、missing_source_rewrite、post_runtime、post_llm、post_marked、marked_review。扫描草稿、生成记录、质量、内部证据、任务结果与错误、KV、通知、事件、运行详情、解码邮件、日志及格式化堆栈。只检查合成标记，不承诺能识别任意自然语言中的隐私。

**旧样例与正例的区别**。原附件 quote_only 的自由文字仍表示正文缺少动作，不能从高分和替换引文证明该意见已解决。对应 legacy 反例仍待审。恢复正例使用同一个三字段格式，首审通过保留问题码和已有分项原句给出明确定位依据，完整契约也可带 dimension。程序核验前后唯一变更和原句的唯一位置，按[设计中的正反例](../development-design/R-293-morning-mail.md)留存解决依据。没有按附件文本特判。未将旧包中缺少该依据的原样返回算成正例通过。

**人工核实与环境边界**。首审从未指出的纯语义矛盾、遗漏普通外部事实、来源存在但含义相反仍需人工核实。未执行整份外部套件、真实外呼、实机浏览器、真实定时等待、跨机故障和断电测试。本次覆盖数据库事务回滚，不证明断电恢复。SQLite 未跑 PostgreSQL 迁移兼容性测试。SMTP 受理不代表送达。完全失库无法承诺留痕，历史无凭据批次和结果未知项须人工核对。

---

## 首版记录（683da68）

### 版本和隔离

- 对照基线为 `03a7eb5ff275c3fe3f41f5581d6e73373296c58f`。任务分支为 `981126/echo-morning-mail-fix`，工作树为 `/Users/yeah/orca/workspaces/echo/echo-morning-mail-fix`。以包含本记录的本地提交为交验版本。开发前和追加回归前均复核了本机 Orca 归属、Git 根、分支、共用目录和目标文件实际位置。
- 证据来自两份只读基线报告及本分支自行编写的 [回归用例](../backend/tests/test_r293_morning_mail.py)。报告中的数字描述旧版合成样本。下表使用相同场景编号方便核对，未运行附件中的外部脚本，也未以报告代替本轮执行结果。
- Python 3.14，独立虚拟环境。PostgreSQL 16.2 临时集群仅监听任务树内权限为 0700 的 Unix 套接字目录，无 TCP 监听。创建后先校验实际数据目录和监听配置。连接串和 PGHOST、PGPORT 均显式指向这份实例，项目迁移测试自行建删的库也在该实例内。
- 清空继承环境，独立 HOME、TMPDIR 和数据目录。测试命令在 macOS 沙箱中禁止对外 IP 连接和读取主仓。无真实配置文件，测试使用合成稿、模拟模型、模拟热点、内存 SMTP 和应用内 TestClient。使用项目 conftest 的邮件拦截和密钥置空。R-138 需要一个非空 ASR 配置值，只给隔离进程传入无效占位符，ASR 仍设为 mock。
- 静态检查和前端依赖预先在本树准备。未操作生产、主仓工作文件、其他树或真实数据库，未向外投稿或发信。未启动面向真实数据的应用实例。

## 命令和结果

仅在上述临时集群和测试隔离已就绪时执行。项目 conftest 会清空指定的测试库，不能将命令套用到已有数据库。pytest 的环境选项 `-o addopts=` 只消除项目和脚本叠加的两次静默选项，以便显示总数。

|命令|通过|失败|跳过|
|---|---:|---:|---:|
|`scripts/verify.sh` 纯逻辑 test_core|16|0|0|
|`scripts/verify.sh` 后端 pytest|1,383|0|0|
|`scripts/verify.sh` 前端 Vitest（53 个文件）|351|0|0|
|`cd backend && python -m pytest -q tests/test_r293_morning_mail.py --tb=short`|71|0|0|
|`cd frontend_v2 && npx vitest run src/pages/drafts/draft-progress.test.tsx src/pages/drafts/spoken-script.test.tsx`|7|0|0|
|`cd backend && python -m pytest -q tests/test_r138_model_settings.py`|7|0|0|

专项测试也在全量门禁中执行，不累加。首轮全量后端 1,354 项通过、2 项失败，均为原 R-138 保存模型设置时缺少 ASR 配置。仅补齐隔离环境占位值后原文件通过。追加用例在修改前暴露了明确拒收后不能补寄、同一正文漏报、最终提交失败、认领失败原文外泄等缺口。混合故障复测又发现摘要补寄后会丢失最佳的待核对提醒，修正后专项通过。

最终 `scripts/verify.sh` 退出码 0。compileall、Ruff、mypy（203 个文件）、ESLint、TypeScript 与 Vite 构建、42 张表及成对文档检查通过。项目已删除 API.md，原脚本按设计跳过路由文档对照。pytest 2 项依赖弃用警告，ESLint 10 项既有警告，Vite 提示部分分包超过 500 kB。测试日志留在本地被忽略的 `.tmp/verify-final.log`、`.tmp/qa3.log` 和 `.tmp/front.log`。

## 修改范围

- `backend/app/services/generation_pipeline.py` 修改审稿、同稿事实保留和结构化业务终态。原有 `generation_validators.py` 门槛不变。
- `backend/app/services/pipeline.py` 汇总逐篇结果、仅选择本批合格候选并处理安全重入。`backend/app/services/notify.py` 处理邮件与回执。`backend/app/scheduler.py` 保留站内通知并取消晨报重复告警。
- `backend/tests/test_r293_morning_mail.py` 新增专项。R-133、R-140、R-208、R-240 与 R-288 的相关测试同步调整发信替身、采集报告参数和脱敏断言。
- [产品需求](../requirements/R-293-morning-mail.md)、[开发设计](../development-design/R-293-morning-mail.md)、[里程碑](milestones.md)与本记录。无表结构、前端代码、定时配置或生产配置变更。

## 审稿与原始证据

|旧版表现或风险|本轮复测与用例名|
|---|---|
|错引先于审稿报告保存，掩盖其他判断| `test_quote_only_once` 验证一次写稿、最多两次审稿。仅改错引时走完整事实和质量门槛，有效硬问题保留且仍待审。再次错引、删改问题、缺少列表或主张均不放行。重审超时记技术失败。|
|空引文、数字类型、标点、重复定位| `test_quote_must_be_text`、`test_even_overlapping_quotes_must_be_unique`、`test_no_extra_call_for_other_issues` 验证类型、有效文字、唯一位置和错误分类。有效硬问题、缺字段或低分不会自行加审。|
|一处错引掩盖另一处实在的硬问题| `test_correcting_one_quote_cannot_remove_another_real_issue` 要求纠正一项时保留另一项。删除后维持待审。|
|同稿另起复核，漏报真实逻辑问题或漏登外部事实| `test_same_morning_script_cannot_lose_findings` 覆盖删除、改写、单独漏掉无来源事实、把原主张降为观点。连续两次同稿复核仍待审，未重写正文。|
|原句纠正后数字、亲历、来源可能漏查| `test_retry_never_bypasses_author_or_number_checks` 和 `test_quote_only_once[source]` 通过真实校验拦下无依据数字、亲历和虚构来源。原 R-263、R-283、R-284 的作者与补充证据测试随全量执行。|

## 生成、交付与脱敏

|基线编号|本轮场景、断言与入口|
|---|---|
|A01、A02、A03、A23、A28| `test_morning_from_review_to_mime` 从模拟模型回答进入实际审稿、生成、候选落库和 MIME。串行与并发首篇待审均继续执行。两待审一缺料及三待审仅有一封状态、一次站内失败，混合通过只保留合格稿。|
|A04、A11、A24| `test_partial_and_rerun` 先放同日高分旧候选，摘要和最佳均排除旧稿。强制重跑已受理类别不重发。`test_changed_draft_blocks_retry` 在配置恢复前修改原稿，停止补发。|
|A05、A20、A22、A25、A26、A29| `test_upstream_and_scheduler`、`test_worker_error_never_exposes_raw_detail`、`test_zero_by_actual_status` 验证上游中断、认领异常、直接抛错、后台失败、站内通知和无关告警。未获认领不盲发。两条晨报旧告警路径已退出。|
|A06、A07、A08、A09、A21| `test_retry_only_rejected_without_regeneration` 分别拒收摘要、最佳、两封、缺配置和真实任务入口摘要拒收。普通重跑只补未成功的类别，三篇只生成一次，已接受方没有第二次接收。任务完成可带邮件异常，恢复后提示清除，站内最佳仅一条。|
|A10、A15、A16、A31| `test_mime_error_and_unknown_are_independent`、`test_best_receipt_and_retry`、`test_failed_status_retries_only_until_accepted` 覆盖 MIME 构造失败、SMTP 退出失败、明确拒收、拒绝字典、认证异常和提交超时。退出异常不推翻已获得的成功回执。组信故障在共用的发送实现注入，未单独对状态模板重复注入。|
|A12、A13、A27| `test_failed_status_retries_only_until_accepted` 对状态邮件注入拒绝字典，检查失败、恢复、重复调用、随后生成成功。每类独立认领，首次状态失败不改变业务失败标记。|
|A14、A32| `test_overlapping_scheduler` 在正常邮件或全败状态信的 sendmail 内阻塞，再由另一线程运行真实调度回调。此时业务状态为 running，三篇只运行一次，零合格仅一次 SMTP 尝试、一次失败通知。`test_best_concurrent` 另验证最佳通知和回执的并发争用。|
|A17、A18、A19、A20、A21| `test_pipeline_routes_and_worker` 使用应用内 POST /api/pipeline/run、GET /api/pipeline/status 和同步派发的真实任务执行器。检查任务、状态和通知。技术失败另用合成哨兵检查日志、事件、任务字段、生成错误、草稿质量、KV、通知和解码后的邮件。|
|A30| `test_a30_final_commit_fails_after_smtp_acceptance` 在最终 done 提交时注入异常，再次运行仍仅两封已接受邮件。`test_post_acceptance_write_failure_stays_fenced` 单独模拟 SMTP 接受后回执写回失败，保留 sending，重试只记跳过。|
|其他边界| `test_empty_candidates`、`test_unstarted_candidates_are_not_timeouts`、`test_old_best_marker_does_not_imply_acceptance` 区分正常无候选、已有候选未执行、历史推送标记无法证明受理。|

## 验证限制

- 新的同稿约束针对已知问题和登记过的事实。初审从未报告的语义矛盾、未登记的普通外部事实、来源编号有效但摘要与主张相反，仍需人工核实。无法还原旧版没有保存的审稿信息。引用逐字可定位也不能证明其与判断在语义上相关。
- 未测试真实模型、SMTP、最终投递、真实上游、真实 07:00 等待、浏览器实机、跨机器抢占和进程断电。并发使用同机独立线程和 PostgreSQL 会话。写库故障用受控异常模拟。数据库完全不可用时无法保证留下回执或通知，需依赖服务端排查。
- 仅支持原有单收件人配置。日内失败的生成任务需手动重跑，可能再次产生创作开销。待核对状态不自动释放，已获接受不表示到达收件箱。诊断和重试规则见[开发设计](../development-design/R-293-morning-mail.md)。
