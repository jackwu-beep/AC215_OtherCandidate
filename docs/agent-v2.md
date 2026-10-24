# Agent V2：持久化、原图与故障恢复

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
