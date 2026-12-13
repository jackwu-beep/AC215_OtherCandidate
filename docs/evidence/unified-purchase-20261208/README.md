# 采购工作流合并证据（2026-12-08）

代码提交：`ffb142f`（共用回复命令与证据规则）、`c3ebe01`（同一事务提交 tracker 与调查更新）。基线：`012fda5`。本目录后续提交只保存证据。

## 什么时候会出问题

已有 tracker 通过 `/purchases/from-tracker` 进入通用调查后，旧接口又收到卖家回复。原实现先提交 tracker 更新，等待 worker 的 `sync_existing()` 才使调查结果失效。两次提交之间，读取调查仍会看到旧结果有效；进程重启或 worker 暂停会延长这个窗口。

`reproduce.py` 使用真实 HTTP 路由、Store 和调查仓库，以手工构造的“已有有效结果”作为前置状态。文本为“本机电池 87%”，需求为至少 90%；未进行付费模型调用。它测量结果新鲜度与队列状态，不把手工前置状态称为真实模型判断。

| 在回复 API 返回后、worker 尚未运行时 | 基线 | 合并后 |
| --- | --- | --- |
| HTTP | 202 | 202 |
| tracker revision | 2 | 2 |
| investigation revision | 1 | 2 |
| 调查结果仍标记有效 | true | false |
| 调查状态 | COMPLETE | QUEUED |
| 新回复进入调查证据 | 否 | 是 |
| 付费模型调用 | 0 | 0 |

原始值：[before.json](before.json)、[after.json](after.json)。

## 为什么改动可以解决

- `purchase_commands.record_seller_reply` 是 tracker 和 agent 回复 API 的共用命令：重放检查、revision 检查、图片处理、信息提取和保存只维护一份。tracker 的待回复请求、declined_fields、RAG guidance 与旧事件摘要规则保留；agent 的主动补充证据、确定性提取规则保留。
- `purchase_workflow.merge_evidence` 统一 Goals 的已有调查、候选 seed evidence 和通用调查的证据去重、身份冲突与 supersession 校验。
- `Store.update` 在 tracker 原事务内调用适配器。`InvestigationRepository.evidence(..., db=db)` 复用同一连接；历史、结果失效、research event 与新调查任务一起提交，队列出错则全部回滚。没有在事务内增加模型调用。
- 锁顺序固定为 tracker → research case，与迁移绑定时一致。适配器读取锁内最新 tracker，避免后台补偿使用旧快照。
- 旧 DAG 与 worker 补偿扫描继续保留。未迁移 tracker 仍走旧执行器；已迁移 tracker 由现有 claim 防护阻止旧执行器执行。扫描处理旧版本进程的写入，恢复保留 `RECOVERY_HOLD` 语义。

## 验证结果

| 测试集 | 收集 | 通过 | 跳过 | 全部服务源码行覆盖率 |
| --- | ---: | ---: | ---: | ---: |
| api | 1659 | 1512 | 147 | 89.36% |
| rag | 28 | 28 | 0 | 89.03% |
| vision | 85 | 85 | 0 | 76.51% |
| app | 57 | 57 | 0 | 无后端覆盖率门槛 |

API 的 146 项 PostgreSQL 测试因本地未配置隔离 DSN 跳过，另有 1 项历史原图缺失跳过；都未算作通过。新增 7 项行为测试各有 SQLite、PostgreSQL 版本，SQLite 7 项通过，PostgreSQL 7 项包含在上述跳过列表中。完整测试名称和原因见 [tests.json](tests.json)。

新增验证覆盖：立即失效/入队且无模型调用、重复事件与冲突、队列失败时跨历史回滚并可重试、直接证据与 tracker 适配结果一致、需求变化撤销旧任务、关闭后晚到回复、重启及启动后旧进程写入的补偿、过期执行不能发布旧结果。其中立即失效测试同时检查重放行为，合计 7 个测试方法。

旧接口对照以相同输入调用基线与修改后的 tracker/agent 路由，比较业务返回、逐次历史、请求及提取次数、重放和错误状态；完整比较结果一致。证据见 [adapter-parity.json](adapter-parity.json)。`compare_adapters.py` 可在各版本根目录运行，生成可比较的 JSON。

沿用完整 CI discovery 的 API 测试集，包含 `test_agent*`、`test_unified_purchase`、profile、tracker、image、Goals 契约测试。原有测试未删减、未放宽断言。前端、真实本地 RAG 模型与索引、真实 Vision checkpoint 测试也已运行。当地缓存资产只用于测试，未提交模型、数据、runtime 或生成索引变化。

## MS4/MS5 的 70% 要求

70% 指服务源码行覆盖率。测试文件不在分母内；本次没有通过删除测试或排除未导入模块提高数字。`.coveragerc`、RAG/Vision 配置、CI discovery、70% gate 和部署入口均保持原样。使用 `scripts/ci_coverage.py` 验证全部 API/RAG/Vision 源文件均进入分母；三个 receipt 均为 inventory_complete 和 threshold_passed。

本地 API、RAG、Vision 的覆盖率门槛已通过。完整 CI 验收尚未完成：沙箱禁止 PostgreSQL shared memory，提权请求被权限策略拒绝；Docker socket 也不可用。尚需 GitHub Actions 的隔离 PostgreSQL 回归和容器/浏览器 E2E 通过后才能宣称完成上线验收。

逐服务 receipt：[api-coverage.json](api-coverage.json)、[rag-coverage.json](rag-coverage.json)、[vision-coverage.json](vision-coverage.json)。完整行覆盖率明细保存在同目录 `*-coverage.md`；更细的 coverage.json / coverage-gaps.json 与 JUnit 位于被 Git 忽略的 `test/output/ci/` 和 `/tmp/ibb-workflow-evidence/`。

## 删除目标与收益

没有达到 50% 删除。API 生产源码从 22,209 行变为 22,252 行，净增 43 行；新增测试 166 行。收益是两个回复入口与三处证据合并规则共用实现，以及消除旧接口和通用调查分开提交的失效窗口。旧执行器仍提供真实功能；本次没有整包删除或强制迁移现有任务。

## 复现命令

在相应版本根目录，用已安装项目依赖的 Python 执行。`reproduce.py` 与 `compare_adapters.py` 需先保存到版本目录以外，再分别切换基线与本分支；两个版本都使用同一脚本。

```sh
IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline TRACKING_ROOT=/tmp/ibb-workflow-repro PYTHONPATH=services/api/src:services/app/src:. <api-python> /path/to/reproduce.py /tmp/repro.json
IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline TRACKING_ROOT=/tmp/ibb-workflow-parity PYTHONPATH=services/api/src:services/app/src:. <api-python> /path/to/compare_adapters.py /tmp/parity.json
IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline PYTHONPATH=services/api/src:services/app/src:. <api-python> -m unittest test.test_purchase_workflow test.test_unified_purchase test.test_purchase_agent test.test_agent_tools test.test_agent_dag test.test_goal_delivery_faults test.test_purchase_goal_worker
```

`suite_runner.py` 记录本地完整集结果与源码 SHA256，允许未配置 DSN 时由测试显式跳过 PostgreSQL；它没有接入或替换 CI。正式 API CI 继续强制 `IBB_TEST_POSTGRES_URL`，运行 `scripts/ci_tests.py api`、覆盖率发布和原有总 gate。报告中的 RAG/Vision 源码在测试与代码提交之间未改变，已逐文件核对 SHA256。
