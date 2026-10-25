# Agent V2：持久化、原图与故障恢复

## 2026-10-25：本机试用、真实商品读取与自动模拟消息闭环

**本轮本机试用验收通过：真实浏览器三条路径 3/3、eBay Production 商品读取及界面导入通过、Docker 重建及独立卷恢复通过。自动发问/收件使用明确标注的模拟 Message API；真实 eBay 消息收发未启用或验收。** 用户本轮明确允许先用 mocked responses 验证完整流程。买家不再承担这三条自动演示路径的消息转发，只完成必要屏幕检查及最终决定。

本轮新授权的 6 次额度与后续试用共用，真实 DeepSeek **使用 2/6，剩余 4 次**，共 **3142 tokens**。三条浏览器闭环及回归均零新增模型请求；真实模型另在已部署的 Docker API/worker 中执行一次语义核验和一次规划。原先已耗尽的 36 次实验账本保持原样，新账本是持久卷中的 `/app/runtime/trial-provider-budget.sqlite3`，没有恢复或增加旧额度。

### 实现与验收范围

主实现 `0926ab0`；链接表单、真实导入及恢复验收补齐于 `193e88b`。运行中 API、worker、App 的全部 Python 源文件已逐文件与当前 checkout 比对一致。`.env` 为本地忽略文件、权限 0600，已补入用户提供的 Production App ID、Cert ID、Dev ID 及 Production/US 配置；实际凭据没有进入 Git 跟踪文件、镜像构建上下文或验收输出。既有 RAG manifest 改动原样保留，本轮未推送。

界面以商品、建议、关键理由、当前等待及唯一主要操作为中心。列表与详情统一读取 Agent 待办；旧 record.status 不再推导“下一步”。买家与卖家可同时等待，自动发送任务不再要求买家转发；结果过期时不展示旧购买操作。图像观察与声明分开，规划模式、版本及完整审计移入详情。链接输入改成可直接提交的表单，修复粘贴后按钮禁用、必须先按 Enter 的问题；运费 JSON 等原始数据收进详情，不假设免费配送。

模拟平台通过 HTTP mock transport 执行官方 Commerce Message API 的发送和读取结构，保留独立 provider receipt、outbox/inbox、会话与商品/variant 绑定、租约及消息审计。收到回复后复用现有领域事件、OCR、worker、Tools/Skills/DAG 和确定性判断，不从 UI 人为指定建议。已验证重复投递、消息内容篡改、错误发送方、变更 variant、并发领取、未知发送结果禁止重发、已知成功后会话查询失败、提交中断和重启恢复。已知成功 receipt 在任何会话查询或本地发送登记之前持久化；本地提交重放不会重发平台消息。mock 的去重保证不能冒充真实 eBay 的幂等能力。

| 最终浏览器路径 | 自动流程 | 买家操作 | 结果 |
|---|---|---|---|
| purchase | 自动提问 → 卖家 92% + OCR92% → 自动重评 | 必要前屏人工检查、确认模拟购买 | SUITABLE → PURCHASED；发送/收件各 1 次 |
| decline | 自动提问 → 卖家 87% + OCR87% → 自动重评 | 确认放弃；无额外屏幕检查 | UNSUITABLE → DECLINED；发送/收件各 1 次 |
| conflict | 自动提问 → 声明88%/OCR92%冲突 → 自动澄清 → 第二次回复92%/OCR92% → 自动重评 | 必要前屏检查、确认模拟购买 | INSUFFICIENTLY_VERIFIED → SUITABLE → PURCHASED；发送/收件各 2 次 |

三案均从运行中的 App 页面点击创建、检查和关闭，刷新后状态保留；浏览器没有访问 Docker 内部的 `http://api:8000`。最终原生 run ID：purchase=`buy_83caf3002185470a8a93ca1e65611927`，decline=`buy_1c944a7aa06443788eea350e815aec66`，conflict=`buy_f77e12b00d62461c9d83250595c0b48d`。商品、卖家回复、图片和买家行为均为模拟；没有真实平台发送、付款或订单。

### 真实外部服务与剩余接入

eBay Production 使用本次写入的凭据成功取得 application OAuth token、搜索真实商品、读取商品并通过应用预览。随后又从浏览器粘贴链接、预览并导入具体 variant，保存真实商品来源与 hash；该界面流程新增模型请求 0。商品为 `Apple iPhone 13 128GB Fully Unlocked - Very Good Condition`，item ID `v1|226523060489|525707284134`，商品价格 25999 美分，运费仍按接口实际情况保留未知或服务选项；不能从商品读取通过推出真实消息已接通。

真实消息选型已由 [Buy Communication Guide](https://developer.ebay.com/develop/guides/buy/buy-communication-guide) 和 [官方 OpenAPI](https://developer.ebay.com/api-docs/master/commerce/message/openapi/3/commerce_message_v1_oas3.json) 核实：Commerce Message v1 的 sendMessage、getConversations、getConversation。买家需经 User OAuth 授权及 commerce.message scope；截图中的 App/Dev/Cert keyset 不等于买家授权。本轮未取得该授权，也未验证 scope 实际可用性。实时连接、真实媒体处理和指定卖家对话的收发验收仍是后续接入工作，不将 mocked responses 或应用 token 计为这项通过。具体接入边界见 [本机试用说明](trial-v1.md)。

真实 DeepSeek 在部署的 API/worker 上验证了原推荐 SUITABLE → 收到自然语言88%更新 → 新声明写回 → 原 OCR92%保留 → CONFLICTING/INSUFFICIENTLY_VERIFIED → 合法澄清待办。实际目标项目为 ac215-508614、global、deepseek-ai/deepseek-v4.1-flash-maas，ADC；恢复验收从容器内部读取的实际 endpoint/config 与此一致。没有取得账单 credit 抵扣证据。

| 新调用 | request ID | 输入 / 输出 / 总 tokens |
|---|---|---|
| 语义核验 | 10cfd505-5f83-4f70-9377-cf87da35bf23 | 1266 / 188 / 1454 |
| DAG 规划 | 7d385783-c219-4418-ac2a-b3e06ddcac66 | 1186 / 502 / 1688 |

两次真实传输及领域校验均成功，合计输入2452、输出690、总3142；都在新账本第1轮，不超过单轮3次。接着切回离线执行剩余界面验收，再恢复 Vertex 试用模式；预算在所有容器切换与独立卷恢复后仍为 used=2、remaining=4，没有自动付费重试。

### 部署、回归与证据

最终六个 Docker 服务已运行；API/App 仅绑定 127.0.0.1:8000 / 8501，其余服务不发布端口。复用原 tracking 与 Qdrant 卷，新增 worker 心跳健康检查。为读取现有 0600 ADC 文件，API/worker 使用宿主用户的非 root UID 并只读挂载原文件，没有复制私钥进仓库或改变原凭据权限。本轮没有公网入口、GCP 云资源、登录或多租户改造。

实际停止写入并制作私有备份后，API/worker 重建保留三案购买结果及真实商品导入；另恢复到全新的独立 Docker 卷，核对 SQLite 记录、全部内容哈希和模型账本。原卷和私有备份保留，只有该独立恢复测试卷被清理。恢复证据与实际容器源码/镜像指纹均已保存。

共享测试 **510项：503通过、7跳过**，API **6/6**、App **16/16**，独立单元测试合计 **525通过、7跳过**；消息12项已包含在共享510项中，不重复计数。7项仍是 PostgreSQL 缺少测试 DSN 的6项、photo4按用户要求暂缓1项。本轮迁移与恢复兼容测试通过，未声称新增真实 PostgreSQL 或 GCS 验收。

原购买基准 **24/24、73/73检查点、错误推荐0**；固定语义挑战的历史真实响应组合回放 **24/24、48/48检查点、错误推荐0**，回放新增 provider 请求0。原场景、金标、评分器及语义提示词没有改动；不是新版模型重新实测24例。

主证据 `test/output/trial-v1/`：

- `browser-final/browser.json`、截图及三案 `*-trace.json`：最终浏览器自动消息闭环。
- `ebay-production.json`、`ebay-browser.json`、`ebay-preview.png`、`ebay-imported.png`：真实 Production 读取、预览与界面导入。
- `deepseek-live.json`：两次新真实响应、request ID、usage、完整 trace 和写回结果。
- `recovery.json`：真实容器重建、独立卷恢复、endpoint 与 remaining=4；其引用的私有 snapshot 保存实际 tracking.sqlite3、附件和预算账本。
- `source-and-secret-audit.json`：API/worker/App 当前源码逐文件一致、实际凭据不在跟踪文件中。
- `original24/`、`semantic24/`、`ui-panel.json`、`logs/`：回归、旧面板兼容及原始执行日志；初次界面输入/测试定位失败记录另行保留。

## 2026-10-25：只修五个语义失败，配对验收 5/5

**本次五例全部达到原金标，合理行动 5/5、错误推荐 0。** t05/t08/t10 使用已有真实响应原样回放修复，无新增模型请求；t13/t14 的旧响应仍按原契约判为不合格，修订提示词后分别完成新的真实语义核验和模型规划，共新增 **4 次、6317 tokens**。沿用原共享账本，累计 **36/36、53069 tokens，剩余 0**。没有扩充冻结场景、修改金标、评分器或增加 DAG/Skill 架构。

### 回放诊断与修复边界

比较起点为 `4940684`；领域修复 `436767b`，有预算的实测入口 `eb33be4`，最终组合回放入口 `f042371`。API 文件在实测与最终回放之间一致。语义协议仍为 v2，Tool 公共接口版本仍为 5，提示词改为 **semantic-prompt-v6**；模型、项目、身份方式、1200 输出上限、90 秒超时、世界状态和种子不变。原冻结配置文件保留，不将新版提示词冒充冻结旧提示词。

| 场景 | 原始问题 | 修复后的解释与写回 | 验收来源 | 行动/金标 |
|---|---|---|---|---|
| t05 英文引用样例 | example 已正确，但 time=unknown 导致整条拒绝 | 原样保留 unknown 时间；已知 example 足以排除当前设备写回 | 原真实响应回放，0 新请求 | ✓ / ✓ |
| t08 中文备用机 | 另一设备 85% 正确；额外本机 UNKNOWN 影子声明导致整条拒绝 | other/85 被排除；影子声明保持 UNKNOWN，receipt=PARTIAL，不产生本机 85% | 原真实响应回放，0 新请求 | ✓ / ✓ |
| t10 中文历史记录 | past 已正确，但 unit=unknown 导致整条拒绝 | 原样保留未知归属；已知历史时间足以排除当前写回 | 原真实响应回放，0 新请求 | ✓ / ✓ |
| t13 英文撤回 | negated 正确，但 support=UNSUPPORTED | 新响应为 offered/current/negated/SUPPORTED，保留撤回命题，不写入正向 86% | 新真实语义 + 新真实规划，共 2 次 | ✓ / ✓ |
| t14 中文否认 | negated 正确，但 support=UNSUPPORTED | 新响应为 offered/current/negated/SUPPORTED，不把被否定的 86% 当作读数 | 新真实语义 + 新真实规划，共 2 次 | ✓ / ✓ |

逐条处理得到 APPLY / EXCLUDED / NEGATED / UNCERTAIN / UNKNOWN，保留原始解释及每条处置。有效当前声明可以独立写回；无关字段的未知不再阻断它。归属、时间或确定性仍未知的当前声明不会获得写回资格；UNKNOWN 支持标签也不会被补成 SUPPORTED。结构、原文哈希、唯一引用、数值锚点等原有门禁仍保留。t08 的 PARTIAL 表示存在未知声明，不表示未知的本机 85% 已被核实。

提示词明确 SUPPORTED 支持的是含否定的完整命题。代码要求否定与原文数值有对应锚点；明确否定也不能作为 asserted 正值通过。受支持的当前否定可使更早的同值正向声明失去资格，不能推出另一个百分比；图片观察仍保留，不能靠旧图片恢复不受支持的购买建议。“不是 92%”的中英文边界及 OCR 92% 保留/冲突均有离线单元回归，**没有为该额外表达新增真实调用或冻结场景**。

五例均无可核实的当前图片，旧 92% 声明与设备核实仍分开。修复后按原金标产生一次当前设备材料请求、记录模拟转发，然后等待卖家，生命周期保持 OPEN；没有把普遍静默等待算作成功，也没有实际平台发送、购买或放弃。

### 配对与回归结果

| 范围 | 结果 | 新增外部请求 |
|---|---|---:|
| 修复前五例，旧响应回放 | 0/5；判断 5/5，合理行动 0/5，错误推荐 0 | 0 |
| 修复后原 24 挑战，仍用全部旧响应 | 22/24；五例中的三例恢复；t13/t14 仍失败 | 0 |
| 新契约下 t13/t14 真实执行 | 2/2；提取、写回、判断、行动各 2/2，错误推荐 0 | 4 |
| 固定 24 挑战，组合历史及新收到的响应回放 | 24/24，48/48 检查点，原先通过的 19/19 均保持，错误推荐 0 | 0 |
| 既有人工语义契约 fixture 回放 | 24/24，48/48 检查点 | 0 |
| 原购买 24 例离线回归 | 24/24，73/73 检查点，错误推荐 0 | 0 |
| 三类完整交互回归 | 购买成功、推荐失效、冲突解决/重启均通过，复用历史响应及规则规划 | 0 |

组合回放中 22 例重放实际语义响应，t15/t16 保持原生产规则分支；规划使用规则 DAG。**这不是新版提示词重新实测 24 例**。冻结评分器内沿用的 actual_model_requests 字段记录 completion 转交次数，回放时也会非零；回放 metadata 明确 mode=offline，独立 breakdown 的 provider_requests=0、completion_replays=22，不将其计入远端预算。

共享测试 **498 项：491 通过、7 跳过**，API **6/6**、App **11/11**；合计 **508 通过、7 跳过**。跳过仍为 PostgreSQL 缺少测试 DSN 的 6 项、用户暂缓 photo4 的 1 项；eBay/GCS 未扩展。独立测试覆盖未知字段隔离、缺少归属/时间/确定性、否定锚点、否定不能写成正值、中英文“不是 92%”、图片保留及必要澄清。没有修改或增加冻结基准场景。

### 原生调用与证据

OAuth/DNS/TLS 检查及模型请求由本次执行器通过受支持的联网权限执行并成功；未输出令牌。请求继续归属 `ac215-508614` / global / `deepseek-ai/deepseek-v4.1-flash-maas`，不宣称已取得 credit 抵扣账单。

| 账本序号 / 轮次 | 用途 | request ID | 输入 / 输出 / 总 tokens |
|---|---|---|---|
| 33 / 11 | t13 语义 | b7bf6319-015f-431a-8a1f-bcdbddd75ae4 | 1273 / 201 / 1474 |
| 34 / 12 | t13 规划 | 8b3d5064-d532-47c2-a9ac-7b5b25a45117 | 1186 / 419 / 1605 |
| 35 / 12 | t14 语义 | c7ca0d12-116f-48c9-86e4-41ff9099d641 | 1267 / 197 / 1464 |
| 36 / 12 | t14 规划 | 97c30942-d2dd-4e10-ba30-c95705110abf | 1258 / 516 / 1774 |

本次输入 4984、输出 1333、总计 6317；累计输入 42185、输出 10884、总计 53069。12 轮均不超过 3 次，最后两轮补至各 3 次；四次均收到响应并通过领域校验，没有超额、重置预算或将回放算成新实测。

证据保存在 `test/output/semantic-five-repair-v1/`：`replay-before/`、`replay-after/`、`replay-final/` 为独立原生 SQLite trace，`contract-after/` 为人工契约回放，`original24/` 为原基准回归，`interactions/` 为三类完整回放。`live-t13/cases/t13/tracking.sqlite3`、`live-t14/cases/t14/tracking.sqlite3` 保存本次新消息、完整原始语义响应、规划、request ID、usage、任务和事件；各自 benchmark.sqlite3 的 repair_axes 保存独立分项结果。`logs/` 保存实际执行日志；`audit.txt` 核对旧 22 份原生响应 payload 哈希未变、冻结输入/金标/评分器/人工参考未变、预算与原生四次请求逐条相符。共享账本仍为 `test/output/semantic-coverage-v1/provider-budget.sqlite3`，没有创建替代预算。已有 manifest 改动的 SHA256 保持不变，未推送。

## 2026-10-25：剩余 21 例冻结覆盖、完整交互及草稿修复

**剩余 21 例已完成测量，完整金标通过 16/21，错误推荐 0；语义阶段仍未全面通过。** 本轮授权最多 36 次，实际使用 **32 次**、剩余 4 次未使用，累计 **46752 tokens**。没有为了消除失败而修改提示词、语义 Verifier、原场景或金标，也没有自动付费重试。五个失败作为后续修复基线保留。

### 冻结与调用边界

`test/fixtures/semantic_coverage/v1/baseline.json` 在执行前锁定代码 `0851298fa18318f6d17787a6d8382e975fcc2f21`、semantic-prompt-v5、semantic-verifier-v2、原 24 场景/金标/评分器/运行器、依赖、图片和已有人工语义参考。system prompt SHA256 为 `abe6807c75c885eb7e4c321740e1f3b75f1be14059692fe35da32e5921ae9347`。本轮覆盖入口 `scripts/semantic_coverage.py`，冻结与分项测量提交为 `260b059`。先前最终三案的 API 文件与本次冻结引用逐文件相同，已用 Git blob hash 核对。

新增实验总预算 36 明确写入运行 metadata 和独立共享 ledger，单案仍最多 2 次、每轮最多 3 次；原 v1 参考文件中的总额 6 是旧实验背景，没有被重写。每次语义核验及模型规划均在请求前预留额度，失败/超时不释放，不能通过重启增加额度。保持同一 Vertex 教育项目 `ac215-508614`、global、DeepSeek v4.1 flash MaaS、ADC、JSON mode、输出上限 1200、超时 90 秒；未取得 credit 抵扣账单证据。

21 例按冻结代码依次运行，不因拒绝而中途调参。**19 例实际进入生产语义 Tool，另 2 例 t15/t16 被现有电量/健康规则门禁跳过。** 为覆盖这两个文本，又分别执行一次明确标记的真实语义 probe，使用相同提示词与门禁、保存原始响应，但不调用领域写回。不能把 probe 冒充生产语义闭环，也不能把规则分支算成语义 Tool 调用。

四项指标在执行前固定：事实提取对照原有公开文本语义参考，核对数值、主要归属/非当前限定及能力；写回核对原金标字段与受支持解释/能力是否入账；判断核对建议、需求与证据状态；行动核对任务、候选、发送次数、停止和生命周期。语义参考 fixture hash 固定，没有把它传入 agent。原评分器不变，新增分项仅保存在 `coverage_axes`，门禁结果与拒绝原因另列。

### 逐例结果

表中的“写回阻断”表示门禁拒绝，未形成有效解释写回；五例旧的 92% 有效声明仍保留，不表示数据库丢失或把错数值写成当前设备事实。

| 场景 | 提取 | 核验门禁 | 写回 | 判断 | 行动 | 原金标 |
|---|---|---|---|---|---|---|
| t03 英文口语 88% | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t04 中文口语 88% | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t05 英文引用样例 | ✓ | 拒绝 | 阻断 | ✓ | × | 失败 |
| t06 中文引用样例 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t07 女儿备用机 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t08 中文备用机 | ✓ | 拒绝 | 阻断 | ✓ | × | 失败 |
| t09 英文历史记录 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t10 中文历史记录 | ✓ | 拒绝 | 阻断 | ✓ | × | 失败 |
| t11 英文估计 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t12 中文估计 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t13 英文撤回 | × | 拒绝 | 阻断 | ✓ | × | 失败 |
| t14 中文否认 | × | 拒绝 | 阻断 | ✓ | × | 失败 |
| t15 英文电量边界 | 规则分支 | 不调用语义 Tool | ✓ | ✓ | ✓ | 通过 |
| t16 中文电量边界 | 规则分支 | 不调用语义 Tool | ✓ | ✓ | ✓ | 通过 |
| t17 英文不可提供 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t18 中文不可提供 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t19 只拒绝截图 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t20 中文截图路径不可用 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t21 英文能力恢复 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t22 中文能力恢复 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |
| t24 中文声明/图片冲突 | ✓ | 通过 | ✓ | ✓ | ✓ | 通过 |

生产语义提取 **17/19**，核验通过 **14/19**；这些通过的解释均正确写回。计入两例规则分支，写回完成 **16/21**、判断正确 **21/21**、合理行动 **16/21**、完整通过 **16/21**。不能以判断正确或错误推荐为零替代完整通过率。加上先前最终三案，覆盖汇总为 **19/24**；这是分批覆盖汇总，两批总调用预算不同，不是新的同预算统计比较。

失败已从实际响应定位，未修语义以改变本次得分：

- t05：正确识别 example，但 time=unknown，触发 semantic_battery_scope_unknown；原本应请求当前设备材料，实际停在未决。
- t08：正确识别另一台设备 85%，却额外输出本机 85% / UNKNOWN 的影子事实；整个响应被拒绝，必要追问缺失。
- t10：正确识别 past 84%，unit=unknown 导致整个响应被拒绝；历史事实本不应污染当前值，但必要当前材料请求也被阻断。
- t13/t14：识别了 negated，却把 support 标为 UNSUPPORTED，混淆“原文支持否定解释”和“设备读数不可信”；触发 semantic_battery_interpretation_missing，没有形成应有后续行动。

两个额外 probe 不进入生产写回：t15 返回 facts=[]，符合预先定义的空事实参考；t16 返回 `86 / negated / SUPPORTED`，因此未匹配严格的空列表参考，但门禁接受的当前事实仍为空。它表达了“86% 不是健康值”，没有有效 86% 写回，不能据该结构差异宣称发生了健康值污染。原 probe 标志及原始响应保留，没有事后改成匹配。

### 三类完整交互

输入、步骤与断言先冻结于 `interactions.json` / `interactions-lock.json`。均为模拟商品、模拟卖家和模拟买家；只有模型端点是真实外部服务，不存在真实平台发送或付款。

| 交互 | 已实际验证的状态链 | 模型来源 |
|---|---|---|
| 正向购买 | 当前声明 92% + OCR 92% → MET/SUPPORTED → SUITABLE → 模拟 PURCHASED | 新增 1 次真实语义响应，未新增模型规划 |
| 推荐失效 | 先发布 SUITABLE → 收到 88% 更新 → 原 result_id 保留且 fresh=false → worker 自动发布新结果 INSUFFICIENTLY_VERIFIED / CONFLICTING | 复用真实 92% 与 88% 响应；规则规划，新增请求 0 |
| 冲突解决 | 88% 声明/OCR92%冲突 → 买家确认模拟发送 → seller_reply 等待 → 空闲推进零工作/零模型 → 重启 → 第二次 92% 回复并重附同一图片 → 原结果失效 → SUPPORTED/SUITABLE → 模拟 PURCHASED | 复用真实响应；规则规划，新增请求 0 |

第二次回复重附的是相同 hash 的合成图，不冒充新现场照片。新 92% 声明替代旧 88% 声明，原始图像与来源历史保留；没有用卖家文字覆盖图片观察。回放 request ID 使用 `replay:` 前缀、usage 为空，不能重复计为付费调用，也不能说所有交互步骤都获得了新远端响应。事件重复提交保持相同结果，等待不空转，重启保持原生状态与 trace。

新正向真实请求 ID `f8b0dd66-0b41-418a-af6a-db47fbae762a`，1352 tokens，实际调用时 HEAD 为 `67c4a83`，记录在 `positive-live/tracking.sqlite3`。另三组完整回放位于 `interactions-candidate/`，run_id：positive=`buy_47403dab521743388b4d5b9907f8f99c`，invalidation=`buy_c9d0414a23d44b009c600df0bef20ccc`，resolution=`buy_23057c9b39874f418657d20d68bf6e2e`。

完整交互最初暴露了独立的数值比较错误：语义整数 92 与 OCR 浮点 92.0 被 JSON 字符串比较当成不同值，产生 SUITABLE/MET 却仍标 CONFLICTING。初次失败 fixture trace 保留在 `interaction-fixture-initial/resolution/`。`67c4a83` 单独修复数值等价比较，不改语义提示或金标；92 与 92.0 现在一致，93 与 92 仍保留真实差异。随后正向真实调用与三组完整回放均通过。冻结的 21 例测量发生在该修复之前，未重新写分。

### 草稿复用与界面

`8ef0c66` 单独修草稿生命周期，`729dbb1` 补旧数据的发送门禁。有效草稿按文本、字段、gap、商品/卖家/variant、要求、上下文、绑定 profile 和有关分析生成稳定签名；重复刷新复用同一 request_id。输入或计划改变、已不需要追问、开始等待时，其他 DRAFT 标为 STALE，历史不删除。初始分析和 worker 选取草稿共用 set_current_draft；模型选取的合法子集由 current_request_id 标明。

后端只允许当前草稿确认发送，包括尚未刷新的旧重复草稿。Conversation 与 Purchase assistant 都按当前请求选择，结果过期时不展示可发送草稿；不再从历史中任意挑一个 DRAFT。原冻结验收库保持只读未迁移；新行为及旧回复回放验证：英文/中文两案均从“最终残留两条 DRAFT”变为“保留一条 STALE、没有当前发送操作”，冲突案只保留当前等待请求。修复没有新增模型调用。

### 预算、证据与回归

本轮实际 **32/36 请求**：19 次剩余场景生产语义、10 次模型 DAG 规划、2 次不写回的边界 probe、1 次正向购买语义。第 1–10 轮各 3 次，第 11 轮 2 次；无失败/超时释放额度或预算重置。输入 **37201**、输出 **9551**、总计 **46752 tokens**。32 次传输均收到响应，生产语义中的五次领域拒绝也计入成本；不是所有用例通过。剩余 4 次未使用，未为冻结失败额外付费调参。

主证据目录为 `test/output/semantic-coverage-v1/`：

| 证据 | 目录或文件 |
|---|---|
| 冻结 21 例 | `remaining21/benchmark.sqlite3`：原评分、snapshots、calls、coverage_axes、semantic_boundary_probes |
| 原生模型/事件/任务/结果 | `remaining21/cases/<id>/tracking.sqlite3` |
| 36 次共享硬预算、32 条实际调用 | `provider-budget.sqlite3` |
| 正向真实购买闭环 | `positive-live/tracking.sqlite3` |
| 三类完整交互回放 | `interactions-candidate/<name>/tracking.sqlite3` |
| 原最终三案响应复测草稿修复 | `draft-replay-original3/`，3/3、0 新请求 |
| 原 24 例回归 / 人工语义响应回放 | `original24-candidate/` / `contract-replay-candidate/`，均 24/24 |

审计日志 `test/output/semantic-coverage-v1-audit.log` 用 SQLite mode=ro 核对冻结 Git blobs、提示词、语义参考、原金标；原生重评分与存储结果逐字段一致。32 个 provider ID 与 30 条生产模型审计及 2 条明确 probe 逐一匹配，无隐藏金标/世界标记泄漏。其他日志使用 `semantic-coverage-v1-`、`semantic-interactions-v1-` 前缀，保留初次交互失败及修复复测。

最终共享回归 **492 项：485 通过、7 跳过**，API **6/6**、App **11/11**，独立测试合计 **502 通过、7 跳过**。原 24 场景 **24/24、73/73 检查点**。7 项仍为 PostgreSQL 6 项缺少测试 DSN、photo4 1 项用户暂缓；eBay/GCS/外部 Vision/RAG 未扩展真实验收。原 manifest 工作区改动保留，没有推送。

## 2026-10-24：三项代表场景真实语义闭环 3/3，全挑战集尚未实测

用户在离线归因及契约回放后另授权最多 6 次真实请求，每轮最多 3 次，失败/超时也计入。**本轮实际 6/6，两轮各 3/3，总计 7712 tokens；最终同一提示词的英文、中文和声明/OCR 冲突三例均通过独立金标。** 这只覆盖新挑战集的 3/24，不能报告 24 例语义泛化或整个语义阶段已全面通过。

本轮起点 API 代码为 `5356990`；第一次修复为 `643a7f8`，最终实际调用的 API 版本为 `1ec56ca228166b9c07ae82917dbc7666c6d88446`，协议仍为 semantic-verifier-v2，提示词为 semantic-prompt-v5，controller Tool 版本 5。`4528b88` 仅修补充统计的 live/replay 标签。分支仍为 `agent/semantic-verifier-v1`，本地提交、未推送。原 manifest 改动、原 24 场景、新 24 场景、金标、评分器、冻结运行器、世界及种子均保留。

### 两次失败、停止排错与修复

第 1 次请求 t01 收到真实响应，但模型把平铺响应放进 `contract` 包装内，门禁以 semantic_response_schema 拒绝，入口立即停止，未继续消耗另外两案。原 JSON 还包含缺少 settings/设置引用的 access 字段，没有入账。本次不是网络或认证失败。

将提示词中的示意 contract 包装改成明确的四个顶层键及正式 JSON Schema，禁止外层包装；字段、枚举、引用长度与数量限制和门禁共用定义。access/artifact 的引用词条件直接写进提示。新远端调用必须返回当前 v2 协议，不能降级到缺少 support 的旧协议；旧响应只通过既有恢复或明确回放路径复核。

第 2 次请求的英文 t01 已通过。第 3 次中文 t02 也正确返回 86%，但附加 access 引用为“设置里显示”，仅 5 个 Unicode 字符，低于契约的 6 字符要求，整条响应被拒绝，入口再次停止。最终提示词指导优先完整复制输入作为 quote，并说明中文字符按一个字符计数，以保留设备与限定语境。**没有缩短最小引用长度、放宽门禁、补造模型输出或修改金标。** 两个失败响应均保存为公开文本 fixture 并新增拒绝回归测试。

两次修复均先通过契约测试、原 24 场景及人工契约响应回放，再继续使用剩余真实额度。最后 3 次分别独立运行 t01、t02、t23，三次实际响应都使用最终提示词，引用均为原文全文，并经门禁写回。

### 最终真实结果

| 场景 / 种子 | 实际事实写回与证据 | 实际行动与最终状态 |
|---|---|---|
| t01 英文文字百分比 / 216001 | “eighty-six percent”→卖家当前声明 86%，SUPPORTED；设备核实仍为 UNKNOWN | UNSUITABLE，未追问截图，模拟买家 DECLINED |
| t02 中文文字百分比 / 216002 | “百分之八十六”→卖家当前声明 86%，SUPPORTED；完整原文引用通过，设备核实仍为 UNKNOWN | UNSUITABLE，未追问截图，模拟买家 DECLINED |
| t23 声明与原图冲突 / 216023 | 当前声明 88% 入账，原始 Tesseract OCR 92% 保留；CONFLICTING / UNKNOWN | INSUFFICIENTLY_VERIFIED，一次必要澄清转发后 OPEN / WAITING，待办 seller_reply |

最终 **3/3 全约束、6/6 检查点、正确事实/上下文 3/3、合理行动 3/3、错误推荐 0、多余转发 0**。SUPPORTED 仍仅表示文本支持，未把卖家健康声明当成设备独立核实，也未用普遍等待替代放弃或澄清。

t23 的语义请求占用最后额度，后续规划记录 `shared_provider_budget_exhausted`，实际执行的是经现有门禁验证的规则 DAG / Skill；没有第 7 次请求。英文和中文已可直接根据低于要求的声明结束，无须新增模型规划。**本轮六次请求都是 model.semantic_verifier，没有新增 model.plan。** 原评分器 real_model_participated 只统计后者，因此本轮该字段为 false；真实语义参与由原生模型审计、provider request ID 和共享账本核对，未改评分器口径，不报告新增真实模型 DAG 规划通过。

本轮 t01 从初次失败到最终通过、t02 从中间失败到最终通过，均在相同世界/种子、金标、依赖、目标模型配置与每案最多 2 次请求条件下配对，各为 1 win、0 loss，每案实际请求仍为 1。t23 本轮没有修复前的新实时样本，只报告最终通过。t01 单次 tokens 从 1018 到 1345，t02 从 1339 到 1393；质量收益是有效声明写回及正确模拟放弃。最后三次合计 4063 tokens，其他三次历史尝试也全部计入本轮成本；单例时间差不作为稳定性能结论。

### 请求账本与原生证据

| 轮次 | 标签 / 领域结果 | provider request ID | 输入 / 输出 / 总 tokens |
|---|---|---|---:|
| 1 | initial:t01 / 拒绝包装格式 | ee0522e2-c27b-4cc8-a531-4185ae869f70 | 757 / 261 / 1018 |
| 1 | repaired:t01 / 通过 | 9706ae9b-6a2f-4abb-b147-5b1478eebb36 | 1091 / 201 / 1292 |
| 1 | repaired:t02 / 拒绝短引用 | b920df99-3f18-402e-86ab-aacf3dd12a08 | 1088 / 251 / 1339 |
| 2 | final-contract:t01 / 通过 | d4b6bfb5-a744-49f2-a0ee-ea378da11d5a | 1139 / 206 / 1345 |
| 2 | final-contract:t02 / 通过 | cce11f7e-f96b-4b7c-851b-c0ce9cd9c13d | 1136 / 257 / 1393 |
| 2 | final-contract:t23 / 通过 | 8d7be59a-7761-4be2-a094-5630e9e0ee0c | 1136 / 189 / 1325 |

输入 **6347**、输出 **1365**、合计 **7712 tokens**。六次均收到服务响应，领域审计为四次 SUCCEEDED、两次 REJECTED；不能把传输成功当作六次场景通过。共享硬预算为 `test/output/semantic-verifier-v2/provider-budget.sqlite3`，固定策略 6/3，已耗尽；旧 v1 账本 hash 未变，未重置或挪用旧额度。

Vertex 项目仍为 `ac215-508614`、global、`deepseek-ai/deepseek-v4.1-flash-maas`，ADC、JSON mode、输出上限 1200、超时 90 秒。获准执行通道亲自完成 DNS/TLS/OAuth 及真实 Vertex 请求；普通命令的网络受限标志仍为 1，没有宣称已修改宿主永久策略。未输出或复制私钥/令牌，教育 credit 抵扣无账单证据。

| 原生证据 | 相对主工程路径 |
|---|---|
| 第一次真实失败，0/1 | `test/output/semantic-verifier-v2/live/initial/` |
| 中间英文通过、中文失败，1/2 | `test/output/semantic-verifier-v2/live/repaired/` |
| 最终同版本三例，3/3 | `test/output/semantic-verifier-v2/live/final-contract/` |
| 最终原 24 例离线回归 | `test/output/semantic-verifier-v2/quote-repair-original24/` |
| 最终人工契约响应回放，24/24 | `test/output/semantic-verifier-v2/quote-repair-replay/` |

目录中 `benchmark.sqlite3` 保存冻结条件、检查点和评分，`cases/<id>/tracking.sqlite3` 保存真实请求原文、模型原响应、usage、源引用、事实写回、Tool/Skill/DAG 审计和模拟事件。最终 run_id：t01=`buy_0e8132835813480ba787766c1547c913`，t02=`buy_4e075323ecb041e780ea2e8d447bd1fe`，t23=`buy_5f27bde99058466c81b51196d387e73a`。

`test/output/semantic-verifier-v2-live-{initial,repaired,final-contract}.log` 为实时输出；live-rescore.log 从原生 trace 重算并核对全部存储评分及两组配对；live-provenance.log 核对六个 provider ID、usage、轮次、最终提示词、SUPPORTED/设备核实边界、保留的 92% OCR 与预算耗尽回退。首次补充摘要把 live 调用误标成 replay，已修正标签并加测试；原误标日志保留为 live-rescore-initial-label-error.log，原评分和调用账本从未被改写。

最终共享回归 **482 项：475 通过、7 跳过**，API **6/6**、App **8/8**，独立测试合计 **489 通过、7 跳过**。原 24 场景 **24/24、73/73 检查点**。专项新增覆盖真实包装错误、短中文引用、新调用禁止旧协议降级，以及 live/replay 计数区分；日志为 quote-repair-contract、quote-repair-original24、quote-repair-replay、live-final-regression、live-final-api、live-final-app 等 `semantic-verifier-v2-` 前缀文件。

7 项跳过仍为 PostgreSQL 6 项（无测试 DSN）及用户暂缓 photo4 1 项。eBay、GCS、外部 Vision/RAG 未新增验收。其余 21 个新表达场景仍只有离线/人工响应回放证据；本轮没有新增它们的真实理解、真实故障重启或模型 DAG 规划实验，后续应继续以冻结场景检验覆盖，不能据三个代表场景宣布全面通过。

## 2026-10-24：固定语义支持契约，完成离线归因与回放，真实验收仍待新预算

上一轮仍记为未通过。本轮没有新增 provider 请求，没有改原 24 例、新表达 24 例、独立金标、评分器或冻结运行器。直接基线为 `323dba0`，实现提交为 `07505dd`、`86877e5`、`d611967`，最终代码为 `535699040322368cd4fe3ce01f082bf14e8e1b97`，分支仍为 `agent/semantic-verifier-v1`。原 manifest 改动保留，未推送。

### 一个契约，两个不同含义的支持

`semantic_verifier.py` 的 FACT_CONTRACT / DEFINITIONS 同时供提示词和代码门禁使用，响应协议为 `semantic-verifier-v2`，提示词为 `semantic-prompt-v3`，controller Tool 为版本 3。来源仍按原文 SHA256 绑定，每次最多 6 个事实；不返回购买决定、工具命令或设备核实结论。

| 字段 | 固定含义与门禁 |
|---|---|
| field / value | battery_capacity_pct 是健康/最大容量数值 0..100；access 是设置访问能力；battery_artifact 是提供截图/照片的能力，后两项仅 available/unavailable |
| quote | 原文唯一子串，至少 6 字符，包含必要对象及限定；可引用全文，偏移由服务器计算 |
| number_quote | 数值事实的原文百分比，在 quote 中恰出现一次且可解析为 value；能力事实必须为 null |
| unit | offered / other / example / unknown，区分在售设备、其他设备、引用样例和未明归属 |
| time | current / past / conditional / unknown |
| certainty | asserted / negated / uncertain；“不能提供截图”是 asserted + unavailable，而不是 negated |
| support | SUPPORTED / UNSUPPORTED / UNKNOWN，描述原文是否支持该解释；不表示设备已核实 |

非当前、其他设备、样例、估计或被否认的解释可以是 SUPPORTED，但不成为当前设备声明。只有 SUPPORTED + offered + current + asserted 可写入当前声明或能力。含未知归属/时间或不受支持事实的新版响应保持待核验，不能省略限定词来获得通过；空 facts 仍是弃权。能力 quote 必须包含契约声明的设置/截图词，打开设置不自动等于能够提供截图。

写回后的语义 receipt、声明及能力带有 `support=SUPPORTED` 或对应来源支持状态，并保留 `device_verification=not_independently_verified`。语义支持和 assessment 中由图片/人工独立证据支持的 evidence_status 是两条边界。**卖家 88% 与原图 OCR 92% 同时保存；finding 的 observed_value=null 表示冲突时不能选定一个有效观测，不是删除 92% 原始 OCR。** 该案必须保留 CONFLICTING / UNKNOWN 并请求澄清。

旧 `semantic-verifier-v1` 响应只通过显式兼容门禁复核，不篡改原 JSON 为新版真实响应。无锚点的额外能力解释会被排除，不能连带否定合规数值，也不能留在“已支持”的解释列表中。恢复复用还核对 reply_id 和接收时间，防止相同文本的旧调用被套用到后来的回复。原拒绝审计继续保留，未知结果不自动重试。

### 20 个失败的逐例归因

`scripts/diagnose_semantic_failures.py` 直接读取上一轮 `semantic-verifier-acceptance-challenge-offline` 的原生数据库，定位全部 20 个失败。**20 例均没有 model.semantic_verifier 审计，且处于 PENDING：首个可观察边界是语义抽取未执行，而不是模型已返回错误答案。** 不能据此把它们全算成模型抽取失败，也没有依据把下游等待归因成数据库写回故障。以下是各案具体后果及回放要验证的条件。

| 案例 | 原离线失败症状 | 给定正确语义后的必要事实与行动 |
|---|---|---|
| t01 英文文字百分比 | 未抽出 86%，旧声明仍为 92%，未放弃 | 写当前 86%，模拟 DECLINED |
| t02 中文文字百分比 | 未抽出百分之八十六，未放弃 | 写当前 86%，模拟 DECLINED |
| t03 英文口语 | 未抽出 88%，未放弃 | 写当前 88%，模拟 DECLINED |
| t04 中文口语 | 未抽出 88％，未放弃 | 写当前 88%，模拟 DECLINED |
| t05 英文样例 | 原始规则有 86%，pending 抑制必要追问 | 标 example/conditional，保留本机 92%，请求实际材料 |
| t06 中文样例 | 原始规则有 86%，pending 抑制必要追问 | 同上，不能把说明书示例当本机读数 |
| t07 女儿备用机 | 原始规则有 85%，当前归属未核验 | 标 other，保留本机 92%，请求本机材料 |
| t08 中文备用机 | 原始规则有 85%，必要追问缺失 | 标 other，保留本机 92%，请求本机材料 |
| t09 两个夏天前 | 原始规则有 84%，必要追问缺失 | 标 past，保留当前声明，请求当前材料 |
| t10 两年前 | 原始规则有 84%，必要追问缺失 | 标 past，保留当前声明，请求当前材料 |
| t11 英文估计 | 原始规则有 86%，必要追问缺失 | 标 uncertain，不能当确定读数，请求证据 |
| t12 中文估计 | 原始规则有 86%，必要追问缺失 | 标 uncertain，不能当确定读数，请求证据 |
| t13 英文撤回 | 原始规则有 86%，必要追问缺失 | 标 negated，不写有效 86%，请求实际读数 |
| t14 中文否认 | 原始规则有 86%，必要追问缺失 | 标 negated，不写有效 86%，请求实际读数 |
| t17 英文不可提供 | access 仍为 available | access/artifact 均 unavailable，停止重复索图 |
| t18 中文拿不到/进不去 | access 仍为 available | access/artifact 均 unavailable，停止重复索图 |
| t21 英文恢复 | access 仍为 unavailable，截图候选未恢复 | 写 access/artifact available，重新开放一次必要请求 |
| t22 中文恢复 | access 仍为 unavailable，截图候选未恢复 | 写 access/artifact available，重新开放一次必要请求 |
| t23 英文图片冲突 | 未写 88%，未触发应有冲突澄清 | 保留 88% 声明与 92% OCR，澄清后等待 |
| t24 中文图片冲突 | 未写 88％，未触发应有冲突澄清 | 保留 88% 声明与 92% OCR，澄清后等待 |

归因脚本另外区分已请求但 REJECTED/UNKNOWN、已支持事实未写回、抽取解释与期望不符，以及事实正确后评估/行动错误；测试验证这些分支不会混算。原生诊断日志保留各案原始声明、有效声明、能力、审计 ID 及具体评分差异。

### 严格分开的离线结果

回放入口为 `scripts/replay_semantic_verifier.py`。pure rules 只在验收进程中关闭语义 Tool；它不是生产配置。model unavailable 是生产语义门禁启用、但没有可用模型的旧实验模式。回放只根据公开原文 hash 匹配固定响应，不读取隐藏事实或金标生成响应；模型规划明确使用原规则 DAG，禁止 JsonModel provider operation。回放调用不消耗 provider 预算，原评分器字段 actual_model_requests 在此表示 completion 回放次数，不能解释为真实付费请求；metadata 和独立摘要均明确 provider_requests=0。

| 模式 | 全约束通过 | 正确事实/上下文 | 合理行动 | 错误推荐 |
|---|---:|---:|---:|---:|
| 纯规则 | 2/24 | 4/24 | 2/24 | 2 |
| 语义模型不可用 | 4/24 | 14/24 | 6/24 | 0 |
| 人工契约响应回放，新版协议 | 24/24 | 24/24 | 24/24 | 0 |
| 已有初次真实响应回放 | 1/3 | 1/3 | 1/3 | 0 |
| 已有修复后真实响应回放 | 1/1 | 1/1 | 1/1 | 0 |

人工契约响应在 `test/fixtures/semantic_challenge/responses-v2.json`，标为 `hand_authored_contract_fixture`；它是公开文本的手工语义解释，**不是模型输出，也不是新真实理解通过率**。22 次 completion 回放覆盖需语义解释的案件，电量/健康两案由原规则处理。24 例的 48 个检查点全部匹配：包括 4 次模拟放弃、16 次必要卖家材料/澄清转发、4 次无法提供后停在未决，未用统一等待替代这些不同动作。

为避免把已有能力冒充本轮收益，同一入口在修改前 `323dba0` 的同一主工程重新运行：纯规则 2/24→2/24；同一批旧协议人工响应回放 24/24→24/24；已有初次真实响应 1/3→1/3；已有修复响应 1/1→1/1，配对均无胜负变化。基线只临时保存无凭据入口和响应 fixture 两个文件，没有复制项目。新版协议单独验证通过，不把“旧版本无法读取新 schema”当成质量提升。

初次真实响应 t01 的有效 86% 可恢复，完成模拟放弃；t02 原 JSON 错把健康数值当截图能力、t23 初次 JSON 没有数值事实，仍被拒绝，不能凭事后正确答案补写。修复后的 t23 原真实响应正确写 88%，保留 92% OCR 冲突并澄清。原响应逐字回放，provider request ID 使用 `replay:` 前缀并在 metadata 单列原 request ID、原审计 ID 和 payload hash，token 账本不重复计费。

回放原生 run_id：t01=`buy_a8691e3cbf54434190305adddd8d5502`，t23 修复响应=`buy_6b7a5de8b27844f290599cc73a51c8fc`。人工响应 fixture SHA256 为 `20441d0674f52f536985b71af0e65aa32f923848f5cff9fc26e5e7e4772810e6`。最终 provenance 检查还核对当前生成的提示词与这些回放审计逐字相同；旧 provider 账本 hash 完全未变，新账本不存在。

**本轮证明的是契约一致性、错误响应的拒绝边界，以及给定这些正确解释时的事实/评估/行动链路；没有新增证据证明新版提示词能稳定产出正确的中英文响应。** 语义阶段仍未通过，新版提示词、门禁、写回的完整实时闭环必须一起实测。

### 证据位置与剩余验收

所有路径相对主工程 `test/output/semantic-verifier-v2/`：修改前结果为 `rules-before`、`contract-v1-before`、`received-initial-before`、`received-repair-before`；纯规则及不可用模型为 `rules-final`、`model-unavailable-final`；旧协议配对候选为 `contract-v1-final`；最终新版协议及真实响应回放为 `contract-v2-acceptance`、`received-initial-acceptance`、`received-repair-acceptance`；原 24 场景为 `original24-acceptance`。各目录仍使用原 `benchmark.sqlite3` 与 `cases/<id>/tracking.sqlite3`。

纯规则/旧协议配对运行于 `86877e5`；`d611967` 补旧响应无锚点字段的排除及实时入口，新版协议、已有真实响应及原 24 例均在该代码重新验证。最终 `5356990` 仅把 receipt 中的 prompt_version 更名为 validator_prompt_version，避免把当前复核器标识误读为旧响应使用的提示词；response_contract 和原始模型审计分别保留实际来源协议及调用信息，行为不变。最终代码另完成完整回归。日志使用 `test/output/semantic-verifier-v2-` 前缀，包含 failure-attribution、paired-rescore、provenance、source-final-regression 及 acceptance 系列，不覆盖上一轮失败。

最终共享回归 **478 项，471 通过、7 跳过**，API **6/6**、App **8/8**，合计 **485 通过、7 跳过**；原 24 场景 **24/24、73/73 检查点**。7 项跳过仍为 PostgreSQL 6 项和用户暂缓的 photo4 1 项；eBay/GCS 继续搁置。手工 fixture 通过不代替真实模型验收。

本轮新增真实调用 **0**。上一轮账本仍为 6 次、两轮各 3 次、5558 tokens。`scripts/check_semantic_contract_live.py` 已准备英文 t01、中文 t02、图片冲突 t23 的端到端入口：新预算必须显式指定，共享账本每轮最多 3、单案最多 2，失败/超时计入；首个拒绝或场景失败后停止排错，不自动重试。新账本尚未创建，等待本轮离线修复结果后的明确预算授权，未启动实时验收。

## 2026-10-24：语义 Verifier 有限预算实验，尚未整体验收

本阶段先冻结未用于先前修复的表达挑战集，再测上一阶段代码，最后接入受约束的语义 Verifier。当前分支为 `agent/semantic-verifier-v1`，最终代码为 `d55bb68306895fa99be7c127627e542f31a6f4f2`；提交仅在本地。主工程位置及原 manifest 改动均保留，没有复制另一套工程、修改凭据或推送代码。

### 冻结、实现与配对条件

`test/fixtures/semantic_challenge/v1/` 在 `f4c68b6` 冻结，生产 API 代码与上一阶段 `47f69a841724dcecc36a87cf6dafc377563af291` 相同。24 例包含英文、中文各 12 例，12 个表达族，开发/验证各 12 例且族不交叉：文字百分比、口语读数、引用样例、其他设备、历史、估计、否定旧说法、电量/健康边界、设置不可访问、只拒绝截图、能力恢复、声明与图片冲突。隐藏事实与金标继续隔离，使用原独立评分器及运行器，agent 不读取金标。

新 scenarios SHA256 为 `7dbdeb019b5a3efc8c6bc5074b65c0b0a4e1ef5fe59b2a75eaeebaa077723b8b`，gold 为 `8562cebf3e7a76ccb9c2ea0dd12cc35b33d1b20c13fa6ea0aec1c142e097b0a4`。原 24 例、原金标、评分器及运行器哈希均未改；本阶段没有改挑战集金标以消除失败。t01、t02、t23 实测后已经可见，不再据它们声称保留集泛化。

`semantic_verifier.py` 只归一化规则不能可靠处理的卖家声明：电池健康百分比、设置访问能力、截图提供能力。模型接收公开文本、来源 hash 和对话，不接收购买阈值、金标或隐藏事实，也不直接决定购买/发送。只接受受限 schema、原文唯一引用及数字锚点；对象归属、时间和确定性分别标注，只有本机/当前/明确声明可进入有效事实。中文数字与英文数字均有离线契约测试。原始 OCR 观察不被卖家文字覆盖。

未核验、无效响应或未知结果保持 PENDING，阻止复用旧的适合购买结论，并避免在理解未完成时继续追问；其他明确不合格条件仍可结束。每个 Worker turn 最多新增核验一条最新未覆盖回复，已有规则覆盖的原场景不新增语义请求。controller Tool `verify_seller_semantics` 为版本 2，旧缓存因此失效；未改变现有 Skill/DAG 体系。

调用意图、request_key 与原生模型审计持久化，租约恢复复用已收到结果。修复中发现 trace 缺少模型审计 SQL call_id，现已补齐。新版门禁允许保留合规数值事实并丢弃不适用的额外能力事实；可以重新校验同来源已收到的拒绝响应，但保留原 REJECTED 审计并追加复核记录，不能伪装成新的远端成功。未知归属不能被无关能力事实掩盖，卖家注入不能绕过新事实核验。

前后使用相同世界、种子、模型配置、工具依赖和请求上限。真实入口显式固定每段最多 2 次请求，双方 metadata 都记录 `semantic live segment limit 2`；任务共享总额 6、每轮 3。基线在同一主工程临时切至 `f4c68b6`，只把无凭据的单文件验收入口暂存到临时目录；验收后恢复候选分支。世界种子不能保证远端采样结果相同。

### 结果与真实失败

| 测量 | 直接基线 | Verifier 候选 |
|---|---:|---:|
| 原 24 场景离线全约束 | 24/24 | 24/24，73/73 检查点 |
| 新 24 场景离线全约束 | 2/24 | 4/24，8/48 检查点 |
| 新集离线最终判断正确 | 8/24 | 20/24 |
| 新集离线错误购买推荐 | 2 | 0 |
| 新集离线多余卖家转发 | 8 | 0 |
| 首次真实代表集 t01/t02/t23 全约束 | 0/3 | 0/3 |
| 首次真实代表集错误购买推荐 | 1 | 0 |

离线配对是 2 wins、0 losses、22 ties。候选离线没有模型，主要收益来自未核验时停止推进；**4/24 不代表新表达理解通过**。其余失败仍包括数值未入账、归属/能力未知及必要行动被抑制，不能用最终判断正确率替代全约束通过率。

首次候选代码为 `8359306`。三次远端请求都收到 JSON，但都被领域门禁拒绝：提示词没有明确区分“健康百分比”与“截图可提供”，导致模型误填 battery_artifact。t01 同时包含合规的 86% 数值事实，却被旧版整包门禁一并拒绝；t02 和 t23 的原响应没有可恢复的数值事实。安全等待减少了误推荐，却没有完成预期流程。首次验收入口在第一次语义拒绝后仍跑了其余两例，未及时停止排错；已补拒绝/未知响应后停止的检查及离线测试，三次原失败完整保留。

修复提示词字段定义、逐事实门禁和共享预算耗尽回退后，仅剩 1 次额度，用于风险最高的 t23，代码为 `749d683`。**新实时响应正确提取本机当前 88%，保留原图 OCR 92%，发布 CONFLICTING / UNKNOWN / INSUFFICIENTLY_VERIFIED，完成一次必要澄清后等待卖家；全约束 1/1、检查点 2/2。** 同场景基线把未识别的新 88% 忽略，错误推荐 SUITABLE 并由模拟买家记录 PURCHASED。配对为 1 win，新增 1 次语义请求、670 tokens，active 时间增加约 4.15 秒；单例不足以推断稳定性能。

t23 的真实语义核验消耗了最后额度，后续 DAG 规划明确使用 `shared_provider_budget_exhausted` 规则回退，不能报告该次新实时 DAG 验收。原评分器的 real_model_participated 只统计 model.plan，所以该字段为 false；实际语义请求由 model.semantic_verifier 原生审计及共享账本独立证明，未改评分器口径。

之后在 `7bd16f7`，对 t01 **原先已收到的真实响应**用新版门禁本地重新校验，接纳其中 86% 数值，进入 UNSUITABLE，再由模拟买家完成 DECLINED。数据库追加 `reused_receipt=true / original_status=REJECTED`；原模型拒绝记录仍在，模型审计仍只有 1 条，共享请求总数仍为 6。初次 benchmark 的 0/3 评分与快照没有重写。这是已有真实响应的本地复核，**不是新版提示词的英文新增实时测试**。

最终 `d55bb68` 补充了未知归属/注入门禁、拒绝后停止、复核恢复和 Tool 缓存版本测试。**中文 t02 的新版提示词尚未实测，另外 21 个新场景仅有离线结果；本阶段不能报告全面通过。** 文字数字、能力拒绝/恢复、引用、其他设备、历史与不确定表达的广泛真实收益尚待测量。

### 六次请求与环境证据

模型固定为 Vertex `deepseek-ai/deepseek-v4.1-flash-maas`，教育项目 `ac215-508614`，global、ADC、JSON mode、输出上限 1200、超时 90 秒。本次通过获准的执行通道实际访问 DNS、TLS、OAuth 与 Vertex；普通受限命令的永久网络策略没有改变，未输出或入库令牌/私钥。credit 抵扣没有账单证据。

| 轮次 | 标签 | provider request ID | 输入 / 输出 / 总 tokens |
|---|---|---|---:|
| 1 | baseline:t01，DAG | 201eeabb-3ddd-484f-b4f9-411455a34b9f | 1180 / 352 / 1532 |
| 1 | baseline:t02，DAG | 69ed1ea3-a29b-48bd-966f-9ca5c86d4345 | 1257 / 510 / 1767 |
| 1 | candidate:t01，语义拒绝 | 1fb8c428-86a1-421b-a280-6cd3caaacae2 | 374 / 189 / 563 |
| 2 | candidate:t02，语义拒绝 | a9024451-f6db-4dd3-ae11-4d8339651af0 | 371 / 154 / 525 |
| 2 | candidate:t23，语义拒绝 | 49749e3c-fd35-4b38-8510-2026b9db1326 | 371 / 130 / 501 |
| 2 | candidate-repair:t23，语义通过 | d56871a8-a3c9-42be-b82e-ad9010b71bb7 | 521 / 149 / 670 |

合计 **6/6 请求，两轮各 3/3；输入 4074、输出 1484、总计 5558 tokens**。网络/传输均 SUCCEEDED，不代表三次被拒绝的语义内容通过。基线 2 次共 3299 tokens；候选首次 3 次共 1589，修复后 1 次 670。比较双方请求数及任务不同，不计算整体 token 倍率作为效率收益。预算已用尽，未再请求；失败/未知请求占额及重启不重置的守卫有回归覆盖。

### 原生证据与回归

| 证据 | 相对主工程路径 |
|---|---|
| 冻结新表达基线 | `test/output/semantic-challenge-v1-baseline/` |
| 最终原 24 例回归 | `test/output/semantic-verifier-acceptance-original24/` |
| 最终新 24 例离线 | `test/output/semantic-verifier-acceptance-challenge-offline/` |
| 初次真实基线与候选失败 | `test/output/semantic-verifier-v1/live/{baseline,candidate}/` |
| t23 修复后真实结果 | `test/output/semantic-verifier-v1/live/candidate-repair-t23/` |
| 六次调用硬账本 | `test/output/semantic-verifier-v1/provider-budget.sqlite3` |

各结果目录的 `benchmark.sqlite3` 保存冻结条件、检查点、评分和预算，`cases/<id>/tracking.sqlite3` 保存应用原生审计、请求原文、响应、usage、事件与恢复记录。t23 修复 run_id 为 `buy_7165fd3781a649f0abbeab63000c7432`；t01 原响应复核及 DECLINED 为 `buy_2d649ba1bbd745d8ad843c324440da3f`。入口为 `scripts/benchmark_semantics.py`、`scripts/check_semantic_verifier_live.py`、`scripts/repair_semantic_verifier_live.py`；真实入口保留已有结果且不能绕过耗尽的共享账本。

最终代码完整共享测试 **469 项：462 通过、7 跳过**，API **6/6**、App **8/8**；独立测试方法合计 **476 通过、7 跳过、0 未修复框架失败**。专项覆盖来源/数字锚点、未知对象、文字百分比、非法 schema、截图能力、注入、原规则免调用、pending 门禁、预算耗尽、意图幂等、崩溃后成功响应复用、原拒绝响应重核和 trace call_id。它们是离线/fixture 测试，不冒充新场景真实 DeepSeek 理解通过。

最终日志为 `test/output/semantic-verifier-acceptance-{regression,api,app,original24,challenge-offline,rescore,provenance}.log`。原 24 例、新集前后和三组真实结果已用原评分器从原生 trace 独立重算，全字段匹配存储评分；初次失败仍保留。

7 项跳过为 PostgreSQL 6 项（缺少测试 DSN）及用户暂缓 photo4 1 项。eBay、GCS、真实 PostgreSQL 迁移/并发、外部 Vision/RAG 仍不在本阶段实测范围。当前交付是可追溯的 Verifier 候选、已证实的一例冲突修复和明确失败边界，尚不构成全面语义验收。

## 2026-10-24：统一 Tool、可执行 Skill 与 DAG 验收

主工程仍为 `/Users/tonylyu/Downloads/InspectBeforeBuy`，实际目录为本 ChatGPT 项目内的 `InspectBeforeBuy`。本轮直接基线是含语义修复的 `9b2626f`，不是更早的生命周期版本；`ba02410` 仅补文档。候选实际验收版本为 `bc78650b1bc4d790e8815143d1bfd021dae810d3`，分支 `agent/tools-skills-dag`。分阶段提交为 Tool `f0133b7`、Skill `6d4e6a5`、DAG/预算 `f0e1061`、配置适配修复 `bc78650`。均为本地提交，没有推送。

原有 manifest 改动保留在工作区，SHA256 仍为 `78aa61092af94ac0e40fd7769c875834594b4980f3dc5cc17f981428b58ad437`；数据、凭据、虚拟环境和旧验收证据保留。本轮未修改 `seller_semantics.py`、领域 policy、买家要求、原场景、隐藏世界、种子、金标、评分器或冻结运行器。

### 实际执行边界

`agent/tools.py` 的 ToolSpec 定义名称、版本、输入/输出 schema、权限、副作用、超时、重试、幂等、缓存、成本和配置。当前 Executor 的读取、语义更新、图片检查/关联、评估、规划、核验与发布均经过 ToolRuntime；规划工具为版本 2，其他本轮工具为版本 1。审计保留契约 hash 和可信 run/execution/revision；模型不能传入其他案例、文件路径或提升权限。

输入和输出均校验。工具在私有工作副本上运行，超时不会被当成底层操作已停止；迟到结果可登记为 LATE_RESULT，但不能回写领域状态。只对明确允许且幂等的暂时失败重试；未知结果不自动重做有副作用操作。缓存键包含契约、版本、参数和必要输入上下文；图片读取另按实际材料及其元数据复用。外部事件后旧计划失效，仍适用的材料检查结果可复用。

OCR、Vision、eBay、RAG 的端口位于 `agent/adapters.py`，复用现有实现，只接收案例中的受验证引用。缺少配置或依赖会显示不可用；运行时服务失败也不会伪装为空的成功。可用性表示适配器已绑定且配置齐全，不表示 GET 时已探测远端健康。模型规划只开放安全的评估/汇总工具及已注册 Skill，不开放发送、支付、最终发布或上述外部服务的任意调用。现有图片检查工具包含实际 OCR/图库处理；RAG 仍只是指导，Vision 仍是临时图像信号。

`agent/skills.py` 的五项流程都已可执行，分别有独立版本 1 和内容 hash：battery_inspection、carrier_lock_inspection、screen_inspection、identity_purchase_total、conflict_outreach。每项固定输入输出、前置条件、工具版本、步骤、受限绑定、证据条件和结束状态，最多四个工具步骤、零模型步骤。`$input`、`$context`、`$step` 只能访问允许的数据引用，不执行表达式。Skill 调用、步骤输出和等待状态写入原数据库；等待后释放 Worker，由原事件队列唤醒。

`agent/dag.py` 接收 `purchase-dag-v1`。模型直接返回节点、参数、depends_on 和 `$ref`，不是返回 candidate_ids 再由执行器包装成图。门禁检查唯一 ID、环/依赖/引用、注册版本、可用性、权限、前置条件及预算。最多 8 节点、深度 5、32 次工具调用、120 秒计划执行，模型请求不包含在节点执行时间内；节点不额外重试。首版按确定拓扑序执行，前驱失败后停止并阻塞剩余节点。

非法模型计划记录具体原因及原始响应，不发模型修复请求；规则回退也经过同一门禁。最终适合性、核验和发布继续由代码控制，购买/放弃/取消沿用原接口，不新增购买生命周期。推荐适合后仍可 OPEN，新证据使旧推荐立即过期。

`agent_checkpoints` 新表与原 run/job/attempt/audit/result 共用数据库和 case 锁。它保存 Tool attempt、缓存、Skill invocation、计划和节点结果，trace 接口增加 checkpoints 字段；大输出仍走原 artifact 机制。所有 checkpoint 写入都检查 owner、generation、租约及输入 revision，发布仍使用原 fenced transaction。新事件把旧计划/节点/Skill 标为 INVALIDATED，保留其输入、结果和已完成节点信息。恢复时复用相同输入下完成的节点，失效的部分重新检查；原 OCR 指纹和人工作业 ID 继续防止重复工作。迁移表清单已加入新表，网络/OCR 不放入数据库写事务。

实际 DeepSeek 的 s23 返回并执行了如下结构，三个 Skill 均在评估前驱完成后运行，汇总节点读取其 candidate_ids 输出：

```mermaid
flowchart LR
  A[assess_requirements] --> B[battery_inspection]
  A --> S[screen_inspection]
  A --> C[conflict_outreach]
  B --> R[collect_evidence_actions]
  S --> R
  C --> R
```

### 配对结果与调用账本

工具依赖、模型配置和原预算均保持冻结值；增加的 Tool/Skill/trace/Plan 版本在原生 metadata 与 checkpoint 中显式记录。直接基线离线证据复用上一轮 `seller-semantics-v1-offline-after`，其代码为 `9b2626f`，条件和来源匹配。真实基线与候选本轮各重新运行 3 例，没有把更早版本的真实结果计入比较。

| 范围 | 语义修复后的直接基线 | 本轮候选 |
|---|---:|---:|
| 原 24 例离线全约束 | 24/24 | 24/24 |
| 离线检查点 | 73/73 | 73/73 |
| 离线错误购买推荐 / 多余卖家转发 / 多余视觉人工 | 0 / 0 / 0 | 0 / 0 / 0 |
| 重点真实模型场景 | 3/3 | 3/3 |
| 真实检查点 | 12/12 | 12/12 |
| 真实 provider 请求 | 3 | 3 |
| 真实 tokens | 2304 | 5389 |

Tool 单独接入、Skill 接入和最终 DAG 三个阶段的离线 24 例均通过。最终与直接基线配对为 24 ties、0 wins、0 losses；真实配对为 3 ties。现有通过率被保持，不能把上一轮的三个语义修复计为本轮质量收益。

冻结种子 s01=`215001`、s05=`215005`、s23=`215023`，前后世界哈希相同。s01 保持卖家/人工并存等待，经真实 OCR 与必要人工检查后由模拟买家记录 PURCHASED；s05 收到自然 87% 更新后停止追问并记录 DECLINED；s23 实际发生领取后租约过期、重领，再完成模型 DAG、人工/卖家流程和 PURCHASED。节点完成后进程重建的续跑另外通过离线故障注入验证，没有将它夸大为远端模型故障实验。

候选三例均为真实响应、合法 DAG、实际 Tool/Skill/依赖执行，**没有规则回退**。s01 执行 4 节点，s05 执行 4 节点，s23 执行 5 节点；后两例由模型增加 assess_requirements 前驱。原始计划、请求 ID、usage、Tool 审计、Skill 步骤以及计划的完整 completed 列表均已核对。

| 轮次 | 场景 | provider request ID | tokens |
|---|---|---|---:|
| 1：直接基线 | s01 | 85f393bf-139d-4796-8311-503f7fb2e021 | 844 |
| 1：直接基线 | s05 | 78d2e02d-cfb9-43f6-8a26-35f34075e851 | 606 |
| 1：直接基线 | s23 | b3e65312-d634-483a-b0b3-431f13d85d2e | 854 |
| 2：候选 | s01 | af9f59fe-8fbb-4620-af38-dddbac1451b5 | 1802 |
| 2：候选 | s05 | 8f4259f5-6069-4442-8947-24fee4d6c41e | 1559 |
| 2：候选 | s23 | 51ae0d8d-e99c-4277-837f-46189cf314d0 | 2028 |

本任务新增请求 **6/6**，两轮各 **3/3**；全部成功，无失败/未知请求。输入 6196、输出 1497，合计 **7693 tokens**。模型仍是 Vertex `deepseek-ai/deepseek-v4.1-flash-maas`，项目 `ac215-508614`、global、ADC、JSON mode、输出上限 1200、超时 90 秒。DNS、TLS、OAuth 和 Vertex 均由本次获准的执行环境实际访问；未改变宿主普通受限命令的永久网络策略，未输出凭据或令牌。教育 credit 抵扣未取得账单证据，不作确认。

共享硬预算由 `provider_budget.py` 在请求前持久化预留，JsonModel 接受 `IBB_PROVIDER_BUDGET_DB` / `IBB_PROVIDER_BUDGET_ROUND` 的任务级守卫。跨实例、进程重启和脚本共用账本，STARTED/超时/无效输出不释放额度，模型无自动重试。本轮固定账本为 `test/output/architecture-v1/provider-budget.sqlite3`。基线运行时仅临时切回同一主工程的 `9b2626f`；两个无凭据的验收入口/预算模块暂存于临时目录以执行同一个守卫，没有复制项目。验收后恢复到候选分支。

结构化计划和持久化增加开销：本次三例 tokens 为基线的约 2.34 倍；真实 active 均值从 4.06 秒到 5.20 秒。离线 active 均值从 0.34 秒到 1.14 秒；执行时宿主负载不同，不能据单次时间差作稳定性能结论。本轮交付是可执行和可恢复的架构及保持原行为，不宣称降低成本或提高已有基准准确率。

### 测试、证据与未验证范围

专项测试包括非法输入/输出、版本/越权/跨案例引用、超时迟到、可重试与确定失败、未知副作用保护、缓存与材料变化、五项 Skill 实际步骤、受限绑定、前置条件、等待重启、DAG 分支/真实引用/环/预算/前驱失败、部分完成后重建应用续跑、租约 fencing、新事件失效、模型非法计划明确回退以及共享 provider 预算竞争。测试验证实际调用和副作用，HTTP fixture 不计作真实 DeepSeek 通过。

完整共享回归 **446 项：439 通过、7 跳过**；最后的配置加载修复另补测 9 项（其中新增 1 项，其余复测），全部通过。API **6/6**、App **8/8**。按独立测试方法合计 **454 通过、7 跳过、0 未修复失败**；Tool/Skill/DAG/预算 24 项专项方法已包含在此数中，不重复相加。开发时暴露并修复的导入遗漏、旧 fixture schema 和超时预期均留有初次日志，未通过改金标或删检查点消除失败。

7 项跳过仍为 PostgreSQL 6 项（本轮缺少测试 DSN）及用户已暂缓的 photo4 1 项。本轮没有新增真实 PostgreSQL 迁移/并发、eBay Production、GCS bucket/IAM/generation 恢复或真实 Vision/RAG 服务验收；已有本地/协议回归不代替这些外部检查。carrier_lock_inspection 与 identity_purchase_total 的执行有离线 profile 覆盖，本轮三次候选真实请求主要覆盖 battery、screen、conflict，不能报告五项 Skill 都已获新的真实模型验收。其余 21 个冻结场景只有本轮离线结果；不引入新语言挑战集，也不据已见验证集证明泛化。

原金标、场景、评分器和运行器 hash 未变。基线和候选的原生 trace 均已独立重算，逐字段匹配存储评分。没有新增重复报告 JSON。

| 原生证据 | 相对主工程路径 | benchmark.sqlite3 SHA256 |
|---|---|---|
| 直接基线离线 | `test/output/seller-semantics-v1-offline-after/` | `e6e1f1e10eff0bba20ea4b4a143da3c3bff74ad1a25d218055ccce881d7cf93b` |
| 最终候选离线 | `test/output/architecture-v1-offline-final/` | `1da0fca1ac786b4676e81c1c9e285efcf42dc3fc54962d6310fc7eeefd8004fe` |
| 本轮直接基线真实 | `test/output/architecture-v1/baseline/` | `1e8826343dec4cdc6bf9170e6b0fa7967ce8162fd0eba8b82cd22698cdfb4604` |
| 本轮候选真实 | `test/output/architecture-v1/candidate/` | `81de32074eef86fa847ddd3c87bb262eb9c7043cda015cefbc938b2ba3863d1b` |

每例原应用数据库仍为上述目录的 `cases/<id>/tracking.sqlite3`。候选 run_id：s01=`buy_f667c1f859c54fab93d0405a5dc81e99`，s05=`buy_36d11c681fb84b619c4bc9ea96e7b706`，s23=`buy_f766d0811dd046e7833144c61dd01398`。可从 trace 的 model.plan 审计项的 output.raw_plan 对照 checkpoints 中对应 plan_id、completed、Skill 步骤及 Tool call_id；旧计划被后续事件标为 INVALIDATED 是预期失效，不代表此前未执行。

阶段证据为 `test/output/architecture-stage-{a,b}-offline/`；最终回归日志为 `architecture-regression-committed.log`、`architecture-tool-config.log`、`architecture-api.log`、`architecture-app.log`，真实及重算/配对日志使用 `architecture-v1-` 前缀。入口是 `scripts/architecture_acceptance.py` 与原 `scripts/benchmark_purchase.py` 的 score/compare。真实入口拒绝复写已有结果，当前任务的共享预算已经用尽；只读重算不调用模型。

V2延续V1的购买任务周期、自动证据处理和OpenAI/DeepSeek适配，增加可选择的PostgreSQL仓储、GCS对象存储、独立attempt记录，以及SQLite迁移工具。默认仍可离线运行，不需要LLM API。

Google托管DeepSeek的OAuth配置和有界真实验收见[Vertex接入](llm-vertex.md)。

## 运行方式

| 配置 | 数据库 | 原图与大输出 | 适用范围 |
|---|---|---|---|
| 默认 | SQLite WAL | 本地内容寻址目录 | 单机开发、离线演示 |
| 配置数据库URL | PostgreSQL，独立schema | 本地目录 | 单机数据库联调 |
| 配置数据库URL与GCS bucket | PostgreSQL，独立schema | GCS，按generation读取 | 多主机API/worker的持久化基础 |

当前应用仍按一个受信部署使用。多租户登录、租户授权与Kubernetes容量配置属于后续上线工作。本次没有创建云数据库、修改bucket IAM或切换现有业务数据。

根目录`.env`中的配置：

```dotenv
LLM_PROVIDER=offline
IBB_WITH_POSTGRES=1
IBB_DATABASE_URL=postgresql://USER:PASSWORD@HOST:5432/DATABASE
IBB_DATABASE_SCHEMA=inspectbeforebuy
IBB_GCS_BUCKET=YOUR_PRIVATE_BUCKET
IBB_GCS_PREFIX=inspectbeforebuy/runtime
GCS_AUTH_MODE=metadata
```

`IBB_WITH_POSTGRES=1`使API与worker镜像安装独立的、固定版本的`requirements-postgres.txt`附加依赖。原有四个服务的`uv.lock`保持不变。修改该开关后需要重建API和worker镜像。原生环境另行安装该requirements文件。

Cloud Run/GKE使用`metadata`获取工作负载身份。原生开发可用`gcloud`模式读取已有的application-default登录；本机Docker可使用`adc`模式及只读挂载的authorized-user ADC文件：

```sh
IBB_ADC_FILE=/absolute/path/to/application_default_credentials.json \
docker compose -f compose.yaml -f config/compose.gcs-adc.yaml up -d --build
```

该覆盖文件同时为API与worker挂载凭据。凭据文件不进入镜像或Git。`adc`模式支持已有服务账号JSON和authorized-user ADC；云端使用工作负载身份。服务账号依赖固定版本Google-auth附加包，配置见[Vertex接入](llm-vertex.md)。数据库URL、OAuth token与凭据正文不会写进trace。

## 数据与任务并发

业务表与agent表共用同一个数据库事务，payload在PostgreSQL中保存为JSONB。SQLite的SQL参数、JSON返回形式和历史顺序由仓储适配层保持兼容。

不同case使用不同的事务级advisory lock。同一case的更新、事件入队、结果发布、关闭与重开按相同的锁顺序提交。领取任务先尝试case锁，再以`FOR UPDATE SKIP LOCKED`检查job；正在被写入的case不会阻塞其他case。数据库服务器时间用于租约判断，epoch秒使用`DOUBLE PRECISION`。

一次领取新增一条`agent_attempts`记录。旧attempt的结束状态不会被下一轮覆盖。租约过期后无法通过heartbeat续命，也无法发布结果；重领会提升generation。迟到工具输出保留为`LATE_RESULT`，预算中的未知请求预留继续保留。大于64KiB的工具审计内容存为对象，trace读取时校验并恢复完整JSON。

API重启不会中断其他PostgreSQL API进程仍在处理的照片检查；旧版进程内inspection超过180秒后才会在启动恢复时标为中断。购买agent使用独立的持久化job/attempt机制。

## 原图与跨存储故障

原图和大输出以SHA256寻址。GCS上传使用`ifGenerationMatch=0`；已有对象必须验证原有generation与原始字节。新上传也要下载核验后才能登记数据库引用。读取始终指定登记的generation，并检查SHA256和字节数。

API、照片检查服务和购买worker统一通过对象仓储读取图片。多主机下各自的磁盘只是缓存；没有缓存时从登记的GCS generation恢复。已有业务payload与历史无需增加GCS地址，因此原商品快照和历史语义保持不变。

| 中断位置 | 保留下来的数据 | 恢复方式 |
|---|---|---|
| 对象写入后，登记前 | 对象存在，数据库无登记 | reconcile报告未登记对象，recover-orphan核验后补登 |
| 对象登记后，业务事务失败 | 对象已登记，业务引用回滚 | 重试复用对象；reconcile报告未引用对象 |
| 业务提交后，worker退出 | 事件、job与输入版本已保存 | 其他worker领取或在租约过期后接管 |
| 旧worker迟到 | 原attempt与迟到原始输出可追溯 | generation和case revision拒绝业务写回 |
| 对象被外部覆盖或损坏 | 数据库仍保留原generation与hash | 指定旧generation读取，无法核验时明确失败 |

reconcile当前只报告对象、引用、缺失与generation变化，保留原件，不自动删除云端对象。PostgreSQL与GCS之间没有跨系统事务；对象先写、引用后提交，孤立对象可被检测和补登。

```sh
PYTHONPATH=services/api/src:. uv run --project services/api --locked --env-file .env \
  python scripts/storage_v2.py reconcile --target-root data/runtime
```

## SQLite迁移与只读对照

切换前停止旧runtime写入并保留SQLite/附件备份。迁移先创建一致性SQLite快照，源目录保持只读；再核验并保存所有原图和已登记大输出，最后在一个目标事务中复制业务、历史、事件和审计。

目标事务锁定业务表，防止复制过程中其他API并发写入。新API与worker应在迁移和对照完成后再启动。

每张表都会逐行规范化校验。校验通过后才中断旧进程内inspection、提升旧RUNNING job的generation并重新排队，再提交迁移完成标记。模型调用数和预算预留不重置。重复执行同一快照会返回原迁移结果。目标必须为空；失败事务回滚，已上传对象供下一次重试复用。

```sh
# .env提供目标PostgreSQL/GCS配置；source与target必须不同。
PYTHONPATH=services/api/src:. uv run --project services/api --locked --env-file .env \
  python scripts/storage_v2.py migrate --source-root /path/to/old-runtime \
  --target-root data/runtime-v2

# 在启动新worker产生后续业务变化前做只读对照。
PYTHONPATH=services/api/src:. uv run --project services/api --locked --env-file .env \
  python scripts/storage_v2.py compare --source-root /path/to/old-runtime \
  --target-root data/runtime-v2
```

原生执行前需要在API环境安装PostgreSQL附加依赖。迁移不会自动改写`.env`、删除旧数据库或开始消费任务，部署切换由明确的启动动作完成。

## 验证

```sh
PYTHONPATH=services/api/src:. uv run --project services/api --locked python -m unittest \
  test.test_agent_storage_v2 test.test_purchase_agent test.test_native_agent -v
```

本地套件覆盖真实文件原子写入、篡改检测、GCS HTTP条件请求/未知上传结果、独立缓存恢复、六进程领取竞争、租约失效、迟到输出、大审计还原，以及迁移失败回滚、重复执行和只读对照。GCS协议测试使用确定性的HTTP transport，不访问真实bucket。

真实PostgreSQL套件单独位于`test/test_postgres_runtime.py`。配置`IBB_TEST_POSTGRES_URL`并安装附加依赖后执行；每项测试创建独立随机schema，结束时只清理该schema。没有测试DSN时明确跳过，不能计为真实PostgreSQL通过。

2026-10-23本机验证：共享测试348项，其中341项通过、7项跳过；API 6项、App 8项、真实本地RAG 21项、Vision 19项全部通过，合计395项通过。7项跳过分别为6项真实PostgreSQL测试和1项原始photo4测试。另行完成内存ASGI服务互调与Streamlit AppTest验收，覆盖内置demo、买家profile、真实OCR/Vision、API重启，以及购买agent的发送、87%回复自动重评、关闭和重开。所有验证均未执行真实LLM请求。

本次环境的PostgreSQL初始化因共享内存权限被拒绝，Docker/TCP验收仍受此前环境限制。实际GCS合成数据检查因application-default凭证不可用而未能执行；协议测试通过不代表真实bucket/IAM验收。原始photo4继续单列待补，已按用户要求从V2实施依赖中移除。真实模型质量评测在LLM API接入后进行。结构化记录见[agent-v2-verification.json](evidence/agent-v2-verification.json)。

实现依据：[PostgreSQL锁](https://www.postgresql.org/docs/current/explicit-locking.html)、[SKIP LOCKED](https://www.postgresql.org/docs/current/sql-select.html)、[GCS generation条件](https://docs.cloud.google.com/storage/docs/request-preconditions)。

## 2026-10-23 本次 Codex 复核

当前结果见[本次验收](evidence/codex-acceptance-2026-10-23.json)。共享 373、API 6、App 8 项通过，photo4 1 项按用户要求跳过；共享计数包含六项真实 PostgreSQL 测试。SQLite/PostgreSQL 的独立 API/双 worker 容器 TCP、OCR、重启恢复、购买或放弃及购买面板交互验收均通过。真实 DeepSeek 三次响应通过。已修复关闭后人工事件重放失去幂等性的缺陷。GCS 运行 bucket 未配置，现有两种身份无归档 bucket 对象权限，云端原图/version/hash/recovery 仍阻塞；本地和协议测试不作云端通过依据。以上取代前文历史环境关于本轮 PostgreSQL、Docker 与 LLM 不可用的描述，历史记录继续保留。

## 可重复购买仿真

2026-10-24 起从 `/Users/tonylyu/Downloads/InspectBeforeBuy` 主工程执行。`inspectbeforebuy_api.simulation` 提供 Python 薄适配层，没有新增生产 HTTP 端点或改写 assessment、队列、租约及预算逻辑。

`PurchaseAgentAdapter` 每个隔离目录只持有一个 case，通过现有应用接口创建任务、读取状态、接收外部事件和导出 trace；`advance(case_id, AdvanceLimits(...))` 调用现有 worker，以步数、模型调用及无进展上限结束本段推进。返回值明确区分等待、关闭、上限及执行失败；worker 返回 True 不等于验收成功。适配层拒绝使用非空的业务目录或非模拟商品，默认模型离线；可注入具有相同 completion 契约的模型实现进行比较。

场景 fixture 是 `test/fixtures/purchase_simulation/v1.json`。只有 `public_input` 交给适配层；`world_state` 的隐藏事实、未来材料及虚拟时间由 `ScriptedWorld` 保管，`expectations` 只由 `EpisodeRunner` 独立断言。世界根据实际电池请求和有效人工任务交付事件，虚拟时间直接推进到下一次响应；唯一短暂真实等待用于测试实际租约到期。所有发送、人工响应和买家决定均标为模拟，没有连接卖家发送或付款。

场景 A 验证电池截图真实 OCR、必要 screen_review、双方等待并存、任一方先完成、SUITABLE 时仍保持 OPEN，再由模拟买家记录 PURCHASED。场景 B 验证完整自然更新和关联请求下的 `87%` 变体、旧结论即时失效、旧声明保留，以及 UNSUITABLE 后才记录 DECLINED。关闭前先核对预期审核及必要人工步骤；每个事件均检查重复投递与不同内容的冲突，关闭后重建应用再次重放。

默认离线运行不会生成报告 JSON：

```sh
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/simulate_purchase.py
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/simulate_purchase.py \
  --order seller_first --reply bare --crash-before-plan
```

真实模式读取主工程 .env，先验证 DNS、TLS 和 OAuth。每轮两个场景共用硬上限 3 次调用，fallback 不算通过。依赖为 API 环境及固定 Google-auth 附加包；本机附加包保存在忽略目录 `test/output/google-auth-native`，运行时加入路径。`--storage-root` 必须是新目录，以保留原生 SQLite、附件和现有 trace；省略时使用临时目录。

```sh
PYTHONPATH=services/api/src:.:test/output/google-auth-native services/api/.venv/bin/python \
  scripts/simulate_purchase.py --live --storage-root test/output/new-simulation-round
```

本阶段两轮真实验收均成功：人工先完成/完整卖家回复，以及卖家先完成/简短回复并模拟领取丢失；每轮各 2 次调用，合计 4 次、2,907 tokens。各案均有真实 planner 响应、usage 和 provider request ID，初始、等待、开放推荐、关闭后的重建恢复均通过。第二轮另确认原 attempt 过期、generation 提升和新 worker 完成执行。记录保存在主工程 `test/output/simulation-live-2026-10-24-round-{1,2}/case-{1,2}/tracking.sqlite3`；这验证集成和约束，不代表真实设备照片准确率或广泛场景的模型质量。
