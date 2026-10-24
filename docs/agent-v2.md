# Agent V2：持久化、原图与故障恢复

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
