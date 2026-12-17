# R-279 开发设计 · 独立的 OpenAI 目标与按功能切换

2026-12-17 · M280 · [对应需求](../requirements/R-279-openai-switch.md) · 已实现，模拟传输通过，真实账号未测试

## 1. 开发背景

当前 `model_settings.SLOT_KEYS` 为两槽，每槽保留自己的厂商、模型和旧凭据。`frontend_v2/src/pages/prompts/index.tsx` 切厂商时保留表单中的旧值。`api/settings.py` 回传了整个槽位对象，保存分几次提交，再执行两槽各三次测试。普通生成和对标改写都读 `generation_pair()`，选题与杂项共用 `misc` 分组。直接增加厂商或覆盖分组会串用配置，并让无关任务换模型。

选择最小独立改动。保留两槽和各自路由，在四个明确用途之上增加一个可关闭的 OpenAI 选项。只有选中该用途才使用它。优先通过真实稿件评估收益，避免保存即探测和无效重试。作者明确取消新增费用管理功能，沿用原单次输出设置和平台现有机制。

## 2. 涉及的技术

- 复用 FastAPI、Pydantic、SQLAlchemy、PostgreSQL `app_kv`、`background_tasks`、httpx 连接池和现有任务轮询。前端在 React 模型设置页沿用现有控件和过渡，不增加依赖或一级路由。
- OpenAI 文本请求使用 [Responses API](https://developers.openai.com/api/docs/guides/text)，结构化任务遵循[结构化输出文档](https://developers.openai.com/api/docs/guides/structured-outputs)的 JSON 模式与业务校验。仅在支持地区、账号实际具备独立 API 权限且作者显式选择时工作。订阅信息不参与程序判断。
- 先适配已核实的文字型号 [gpt-6.2-sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol) 和 [gpt-6-luna](https://developers.openai.com/api/docs/models/gpt-6-luna)。以本地已验证能力白名单为准，部署时复核可用性。型号不是账户授权证明。复盘另支持 [gpt-6.3-astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra) 的图片和音频输入，仍须分别确认发送。以上均使用模拟传输测试，真实账号权限和效果未验证。

## 3. 开发流程图

```mermaid
flowchart TD
    A[先用旧配置和模拟传输复现问题] --> B[隔离配置与密钥]
    B --> C[完成文本和 JSON 适配测试]
    C --> D[接普通写作和评审及选题和复盘四个调用点]
    D --> E[接设置卡片与显式单次测试]
    E --> F[验证后台恢复和切回]
    F --> G{旧任务和新路由是否均通过}
    G -->|否| B
    G -->|是| H[执行项目回归和页面点检]
```

## 4. 数据流转图

```mermaid
flowchart LR
    U[设置页] -->|用途和型号| K[app_kv 已保存选择]
    K --> S[任务启动时取得路由快照]
    E[服务端环境配置] -->|只传是否已配置| U
    S --> M{显式选中该用途}
    M -->|否| B[原模型和原备用逻辑]
    M -->|是| C{发出前仍启用且支持}
    C -->|否| X[停止该步骤并保留已有结果]
    C -->|是| A[OpenAI Responses]
    E -->|只在服务端解析本厂商凭据| A
    B --> R[既有业务校验和实际模型记录]
    A --> R
    R --> U
```

## 5. 实现细节

### 5.1 设置与隔离

1. `backend/app/config.py` 只在服务端从 `.env` 读取 `ECHO_OPENAI_API_KEY`。新增环境配置后重新加载后端。网页不接收、保存、回显 OpenAI 密钥，不读取浏览器登录状态。固定官方 HTTPS 目的地，禁止将此凭据转给任一旧厂商、代理配置或重定向目的地。
2. `model_settings.py` 维护单独的 OpenAI 型号和能力映射。沿用两槽的 `VENDORS`、`ROLES`、厂商下限和旧键，不把 OpenAI 插入两槽下拉或作为备用。配置缺省 `enabled=false, model="gpt-6.2-sol", uses=[]`。已关闭时用途强制清空。就绪 `ready` 表示已启用、凭据可读且型号受支持，权限只能由实际请求验证。
3. 保留现有两槽旧数据，不复制和迁移旧密钥。读取旧凭据时只允许原槽及其原厂商，遗留凭据首次切厂商前在服务端记下原归属，后续回切按归属读取。原归属无法确定时禁用该旧凭据。其他厂商读各自环境配置。`GET /models` 按字段构造响应，旧 `key` 固定空串，现有槽位表单改成状态提示，保存不得回写清空旧凭据，拒绝新增非空密钥。日志、通知、校验错误及历史自检渲染均只保留脱敏错误类别。
4. 设置仍走 `PUT /models`。在事务内先完整校验槽位、角色、ASR、原有参数、功能路由和可选 OpenAI 字段，再一次提交。原保存助手改为在组合保存时只写不提交，独立调用保留原契约。省略 OpenAI 字段时保持其旧值，旧客户端也不能意外启用。关闭或修复无效配置时允许保存，不能被失效的 OpenAI 凭据卡死。移除保存时的自动探测。

### 5.2 四个用途的路由

| 用途值 | 选中时的调用点 | 未选中、关闭时 |
|---|---|---|
| `writer` | `generation_pipeline.run_generation_pipeline` 普通写作，包括同一普通稿换角度 | 原 `gen_role` |
| `reviewer` | 同一流程的独立质量复核 | 原 `referee_role` |
| `ideas` | `opportunity` 与 `pipeline` 调用 `PersonaService.llm_for("ideas")` 的选题步骤 | 原 `misc` 分组的实际目标 |
| `video_review` | `video_review_evidence.diagnose` 的文字分析，以及 R-282 明确允许的输入 | 现有 `video_review` 功能路由 |

- `llm_router.snapshot(db)` 在原两槽外带只读 OpenAI 选择，统一按上表的用途求有效目标。配置与服务端能力合格后可返回 `slot=openai`。普通写作和评审在各自调用点显式解析，不能直接改共用的 `generation_pair()`，避免影响 `rewrite_debate`。`primary_llm`、`llm_from_snapshot` 和 `PersonaService.llm_for` 对相同用途使用同一选择逻辑。无数据库的工作线程先在调用方取快照，不丢选择，不跨线程共享 Session。
- 已明确选中但凭据丢失、型号无效时停止并指明原因；选题和复盘可保留原始数据、本地计算结果并标明未分析。OpenAI 不参与原两槽的自动备用。明确选择 OpenAI 时设置 `fallback=None` 并关闭通用路由的二次翻倍重试，失败后由作者决定。原模型失败不能擅自尝试 OpenAI。
- 以任务真正开始执行时为配置边界。执行期间保留原快照。每次发往 OpenAI 前用短查询复核开关、用途和型号，已撤销或变更则停止后续外发并标「设置已变化」。已经发送的请求允许结束。没有选用此用途的旧任务不被切换。开启任何一路都不扫描存量视频、不改搜索与语音识别。
- 用 `generation_runs.model_trace_json` 等现有记录展示最终实际采用的模型。`GET /generation-model` 保留 `mode` 为旧基础厂商，补充 `effective_writer`，新前端以实际目标为准。旧写接口只改基础分工，有写稿覆盖时提示使用模型设置，不能误报已切回。

### 5.3 请求、输出与失败

在 `llm_router.build_client` 按实际目标选用新适配器，复用 `llm.py` 的连接池和超时控制。保持业务层 `chat`、`chat_json(require=...)` 以及 `routing()` 的返回契约。普通任务没有工具调用，禁止将工具调用静默丢弃后重发。

- 发 `POST https://api.openai.com/v1/responses`。传 `model`、按原顺序的 `input` 消息、现有单次长度换算的 `max_output_tokens`、`store=false`。文本角色保留，系统指令映射至 developer。按已验证能力发送可选参数，不透传旧供应商专用字段、`temperature` 和 `max_tokens`。JSON 模式附明确 JSON 指令和 `text.format.type=json_object`。
- 仅接受 `status=completed`，按序拼接 `output[]` 中 `type=message` 的 `content[]` 内 `type=output_text` 的 `text`，忽略推理项。拒答、截断、无正文、非法 JSON 或缺 `require` 字段均不能判成功。业务层继续执行事实与来源检查。错误只给状态码类别、供应商、模型与下一步，不回传上游正文。
- 401/403 提示检查服务端凭据和访问权限，404 提示型号或服务不可用，429 提示检查服务状态或账号可用性，超时及 5xx 提示稍后重试；不依据单个 429 推断账号余额。测试仅发一个结构化请求，要求得到布尔型 `ok=true`。明确未验证时标「未测试」。保存、页面初次加载、刷新和切换下拉的请求计数均为零。

### 5.4 页面和测试任务

`frontend_v2/src/pages/prompts/index.tsx` 以服务器值初始化，编辑只改本地副本。禁用未保存配置的测试，展示该操作会向所选厂商发送一条测试消息。按 `target/vendor/model` 认领已有 `model_selfcheck`，配合 `start_task` 相同载荷去重和任务列表轮询恢复。切换时保留上一结果并提示原型号，避免旧测试更新新目标。慢响应只作用于相同任务。保留原两槽的手动单目标测试及旧记录只读展示。关闭、失败和刷新都不自动重试。

## 6. 新增或修改表结构

无物理表、索引或列变化。复用 `app_kv.key/value` 文本及现有 JSON 载体。不在启动时补表。缺新键时只返回默认值，首次保存才写入。

| 载体 | 字段与语义 |
|---|---|
| `app_kv` 新键 `openai_switch` | `value` 为 JSON，`enabled` 布尔总开关，`model` 字符串型号，`uses` 去重枚举数组。未知用途禁止保存，损坏数据按关闭展示并提示 |
| `app_kv` 新键 `model1_legacy_vendor`、`model2_legacy_vendor` | 原槽有历史凭据时在首次保存时写入原厂商标识。已有值不覆盖，无法证明归属时标禁用。两项均不存凭据 |
| `background_tasks` 复用 `kind/payload/status/progress/note/result/error` | kind 沿用 `model_selfcheck`。payload 只含 `target/vendor/model`。状态沿用 pending/running/done/failed，数字进度与阶段说明供恢复。result 含 `target/vendor/model/ok/checked_at`，error 只有安全提示 |
| `generation_runs.model_trace_json` | 各阶段沿用 `used_slot/vendor/model/prompt_key/prompt_version/degraded` 等，槽位可为 openai。旧记录缺值显示未记录，不能用当前选择倒填历史 |

## 7. 接口

沿用现有 API 认证。错误以 `detail` 给安全、可读的原因，字段级错误不包含密钥输入。完整请求仍保留既有模型设置必填项。

| 方法和路径 | 请求 | 响应 | 失败 |
|---|---|---|---|
| `GET /api/settings/models` | 无 | 原结构增加 `openai={enabled,model,uses,models,key_present,ready,capabilities}`，两旧槽也给 `ready,capabilities`。`capabilities={text,image,audio}` 均为布尔值。`effective` 按四用途返回 `target,vendor,model,ready`。只读请求无探测 | 无效新键返回关闭与 warnings，存储读取失败 500 |
| `PUT /api/settings/models` | 原 `model1,model2,gen_role,referee_role,asr_mode,asr_model` 等加可选 `openai={enabled,model,uses}`。例 `{"enabled":true,"model":"gpt-6.2-sol","uses":["writer"]}` 是 OpenAI 子对象 | 200，同 GET。关闭时忽略旧用途，开启且用途为空允许只测试 | 400 未知型号、用途或缺服务端配置，422 结构错误，不部分提交 |
| `POST /api/settings/models/test` | `{"target":"openai"}` 或 model1/model2，只测已保存的目标 | 202，`{task_id}`。相同目标相同型号已排队时复用。结果从任务读取 | 400 目标非法，409 未启用、配置缺失或型号变化，502 入队失败。上游失败记任务 failed |
| `GET /api/tasks?kind=model_selfcheck`、`GET /api/tasks/{task_id}` | 复用现有列表、单项查询，按任务和目标恢复 | 列表或单项。`payload/result` 沿用已序列化的 JSON 文本，展示时解析。无记录显示未测试 | 单项 404，读取失败保留当前值 |
| `GET/PUT /api/settings/generation-model` | GET 无，PUT 保留旧 `mode` | GET 增 `effective_writer`，PUT 原成功格式 | 同厂多槽歧义或写稿已覆盖时 PUT 返回 409，引导到完整设置。旧非法值沿用 400 |

## 8. 数据来源与原始字段明细

| 来源与原始字段 | 落库或派生字段 | 用途、更新时间与空值 |
|---|---|---|
| 作者编辑 `openai.enabled/model/uses` | `app_kv.openai_switch` 对应三项 | 仅保存成功后生效，缺字段按第 5.1 节，未提供整个对象保留旧选择 |
| 服务端环境变量 `ECHO_OPENAI_API_KEY` | 只派生 `key_present`，不落库 | 服务端加载时读，缺失禁止选择。已启用后丢失时提示修复或关闭 |
| 代码中的型号、输入类型与适配器映射 | `models/capabilities` 及派生 `ready`，不落库 | 发布适配器时更新。未知能力一律 false，尚未接媒体时只支持文字 |
| 原 `app_kv.model1_vendor/model1_model/model2_vendor/model2_model`、旧凭据归属及环境配置状态 | 原槽位、归属标记、`key_present/key_from_env` | 读取和保存时核对。旧厂商和模型缺省按原默认值初始化，凭据状态缺失为 false |
| `gen_role/referee_role/feature_route_misc/feature_route_video_review` | `effective` 四项 | 读设置及任务启动时按 5.2 解析，缺旧值沿用项目默认。未覆盖不改原键 |
| 任务种类、作者选择、程序时钟、上游 `status/output[].content[].type/text` | `background_tasks` 安全结果及阶段模型记录 | 第一次请求前和结束时更新。仅测试记录 ok、型号、时间，不存探测正文。正文按原功能保存，拒答和截断均不作成功 |
| 上游 HTTP 状态、超时和本地校验异常 | `error/note`、页面安全提示 | 异常发生时写，未知错误只给具体步骤和重试入口，不复制平台原始响应 |

## 9. 验证方式

先建测试重现原先保存会发六次探测及切换时旧凭据沿用，再按需求第六节验证。使用模拟传输捕获请求目的地、次数和结构，不用真实凭据或真实付费调用。覆盖原双槽互换、含旧键配置隔离、选题与杂项分流、写稿与评审独立、对标改写不受影响、关闭时撤销和旧测试迟到。用文本、推理项在前的 JSON、截断、拒答及错误响应做适配测试。点检冷启动、手机宽度、减少动效、任务恢复。开发阶段再跑 `scripts/verify.sh`，本设计不代表已实施或已连通。
