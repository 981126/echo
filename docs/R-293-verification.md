# R-293 晨报本机隔离自测记录

## 版本和隔离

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
