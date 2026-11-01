# InspectBeforeBuy 本次接管与验收

2026-10-24 第二阶段已建立[冻结场景集与基线评分](purchase-benchmark-v1.md)：以 4cf82cb 为比较起点，24 个场景、整族划分的开发/验证集、独立金标和固定评分器。正式离线 21/24 全约束通过，真实模型代表集 5/6，通过 SQLite trace 保留三类语言边界失败；本阶段 6 次调用预算已用尽，后续不得将其余 18 例称为真实模型通过。

2026-10-24 主工程已统一到 `/Users/tonylyu/Downloads/InspectBeforeBuy`。该入口解析到当前 Codex 项目的 `InspectBeforeBuy` 目录，分支为 `agent/simulation-v1`。开发副本的 71 个文件已逐项核验后同步，本地基线为 `4bc3504`，标签为 `baseline/purchase-agent-2026-10-24`；同步前 HEAD 另有 `baseline/pre-agent-sync-2026-10-24` 标签。主工程独有 manifest 修改、数据、虚拟环境、其他 .env 字段和既有凭据位置均保留，未推送。以下 2026-10-23 记录保留为历史，关于当时采用 Documents 副本及无需同步的说明不再是本阶段工程入口。

本阶段可重复仿真入口为 `scripts/simulate_purchase.py`，契约及用法见 [Agent V2 的仿真说明](agent-v2.md#可重复购买仿真)。两个场景及两种响应顺序均通过离线测试；两轮真实 DeepSeek 分别调用 2 次，共 4 次、2,907 tokens，完成购买与放弃闭环，包括实际 OCR、必要人工检查、同时等待、事件重放、领取丢失后租约恢复及四个阶段的应用重建。真实模型仅参与现有候选行动选择，其余步骤复用现有代码；角色及设备材料均为模拟。

本阶段不新增验收报告 JSON，结果直接显示在终端和聊天。原生 agent SQLite/附件及完整模型 trace 保存在 `test/output/simulation-live-2026-10-24-round-1/` 与 `test/output/simulation-live-2026-10-24-round-2/`，每轮两个 case 目录。可通过适配层 `observe`、`export_trace` 读取，读取和关闭后的 `advance` 不会调用模型。eBay/GCS 不计作本阶段阻塞。

## 2026-10-23 历史记录

2026-10-23 本次 Codex agent 已直接完成可用范围的修复与验收。当前结果以 [本次完整记录](evidence/codex-acceptance-2026-10-23.json) 为准；历史 Work 阻塞和用户 Terminal 成功报告继续保留。

## 工程位置与权限

本轮用户指定的开发与验收工程是 `/Users/tonylyu/Documents/Codex/2026-10-23/new-chat/InspectBeforeBuy`，分支 `agent/purchase-lifecycle`。其暂存、未暂存和新增工作均保留，Git index 指纹未改变。

`/Users/tonylyu/Downloads/InspectBeforeBuy` 是指向 Codex 管理目录旧 `milestone2` checkout 的符号链接。两个 checkout 具有相同 HEAD，但逐文件初检时源代码、测试、文档、配置已有 67 项差异（本轮后续新增证据另计）；Downloads 另有独立的 `data/manifests/rag_index_v2.json` 修改。无需先同步到 Downloads 才能继续本轮工作，未经合并核验不应覆盖任一副本。本轮只复用 Downloads 的 API/App Python 环境，明确通过当前工程的源码路径加载代码；没有同步、提交、推送或部署。

默认命令环境仍有 `CODEX_SANDBOX_NETWORK_DISABLED=1`，Google DNS 失败且不能写入 Documents 工程。与旧会话不同，本次受支持的 `require_escalated` 请求被自动批准，已实际验证工程写入、OAuth/Vertex/eBay DNS、证书校验和 HTTPS，并使用现有 ADC 成功取得令牌和模型响应。无需用户逐项排查环境或寻找界面菜单。本轮没有修改全局配置或声称默认沙箱策略已经解除。

环境证据：`test/output/codex-acceptance/environment.json`。旧会话 `sandbox_approval=false`、`request_permissions=false` 的拒绝保留为历史证据，不适用于本轮已成功执行的提升请求。

## 已执行结果

- 共享 unittest：374 项，373 通过，photo4 原始 OCR 1 项按用户要求跳过。包含 6 项真实 PostgreSQL 并发、幂等、租约与 SQLite 迁移测试，均通过。
- API：6 项通过；App：8 项通过。合计 387 项通过、1 项跳过、最终无失败。PostgreSQL 与定向测试已包含在共享计数中，不重复累计。
- 真实 Docker 镜像构建及 TCP 验收：SQLite/PostgreSQL 两种后端通过。独立 API、双 worker、等待不空转、自然 92%→87% 更新、事件重放、worker 重启自动消费、真实 Tesseract OCR、原图 SHA256/HTTP 读取、购买或放弃、API 重启完整 trace 恢复均通过。本轮容器、卷、网络已清理。
- 真实 HTTP 购买面板 AppTest：发送、87% 回复、自动重评、关闭、重开、读取审计及界面无异常通过。
- 本地 `scripts/agent_demo.py` 完整 OCR 生命周期通过，模型调用与预算为零。

首次共享测试缺少 jsonschema，已按 App lock 补齐；PostgreSQL 固定附加依赖也已安装到忽略的 `test/output/` 目录，未改动复用的虚拟环境。新增场景复现了关闭任务后人工响应重放返回 422 的缺陷，已修复并复测；篡改同一事件仍返回 409，新提交仍被拒绝。容器验收器的动态端口刷新问题也已修复，首次失败日志继续保留。

可复用验收器为 `test/check_purchase_containers.py` 与 `test/check_purchase_ui.py`；容器验收需要从当前源代码构建的镜像，镜像应包含 PostgreSQL 附加依赖。原生依赖仍复用现有 API/App Python，并通过源码路径选择当前 checkout。

## 真实外部服务

GCP：`deepseek-ai/deepseek-v4.1-flash-maas`，`ac215-508614`，`global`，ADC。本次 agent 亲自执行的三次真实响应全部成功：输入 1189、输出 104，合计 1293 tokens。普通及卖家注入场景均由真实模型规划，verifier、候选动作、87% 更新、GET/等待零额外调用、最终 declined、审计和重启恢复通过。注入文本已作为实际卖家回复进入模型输入并由审计确认。原始结果含响应 JSON、request ID、usage 和完整 trace，保存为 `test/output/gcp-codex-integration.json`，并归档到 [本次 GCP 证据](evidence/gcp-codex-integration.json)。用户原先的 `test/output/gcp-real-integration.json` 和 `docs/evidence/gcp-live-integration.json` 已逐字节保留并核验 SHA256。

eBay：Production 配置有效，但 `EBAY_CLIENT_ID`、`EBAY_CLIENT_SECRET` 都为空；只读验收返回 `blocked/ebay_not_configured`，没有取得真实商品。报告为 `test/output/ebay-codex-integration.json`。

GCS：`.env` 未配置 `IBB_GCS_BUCKET`。已分别使用现有 LLM 服务账号和现有 gcloud 用户，检查 `.dvc/config` 的归档 bucket `ac215-507917-artifacts`：metadata 请求均为 403，对象 create/get/list/delete 权限均未获授予。因此没有进行真实原图写入、generation、哈希及云端恢复验收；本地/GCS HTTP fixture 通过不代替这一项。需要确定运行 bucket 并提供对验收前缀具有适当对象权限的既有身份。

账单：模型请求项目和 quota project 均为 `ac215-508614`；Cloud Billing 查询返回 403/SERVICE_DISABLED。实际教育 credit 抵扣仍无账单证据，不能从 API 成功推定。没有启用 API、创建云资源或变更 IAM。

模型调用只使用合成商品与卖家回复，限定最多三次；没有额外重试。服务账号私钥保持原位置，OAuth 令牌只存在内存中。
