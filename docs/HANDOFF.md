# Agent Scratch 交接说明

这是给下一位开发同事的开始入口。当前分支 **`agent-scratch`**，本次推送不合并 `milestone3`。GitHub规范仓库为 `https://github.com/jackwu-beep/AC215_OtherCandidate`；本机origin里的 `InspectBeforeBuy.git` 是重定向到同一仓库的旧别名。克隆命令显式使用本地目录名 `InspectBeforeBuy`，与运行说明一致。先按本文跑通一条零费用流程，再接 [已知问题 G01–G17](KNOWN_ISSUES.md)（G01 已于 2026-11-05 修复，验收命令见下文）。不要先换agent框架、做收费系统或批量跑付费模型。

2026-11-06更新：`agent-scratch`先同步至`milestone3`的`cd608ba`，再修复本地试跑费用误拦截。成功请求用返回usage估算并释放多余预留，失败/未知用量保留预留，原账本与次数不重置。浏览器实际点击调查，复现费用阻塞，修复后同一相机候选新增一次原生planner调用并生成未发送的快门数追问，进入WAITING；不是购买推荐通过。累计本账本17次、估算$0.1372389，不是项目总账单；仍按原28次/$0.50上限。42项相关测试及App全35项通过（有重叠，未重跑全仓）。[验证记录](evidence/dive-deeper-20261106/verification.json)与[部署限制说明](purchase-goals-deployment.md#allowances-and-deployment-readiness)已补齐。该旧相机goal仍有自身3个累计调查名额及40次详情读取限制；不代表所有候选已深查，也没有完成线上可续额度/自动恢复策略。Cloud Run入口不使用本地试跑费用封装，云端真实验收仍未完成。

## 现在交付的到底是什么

一个可本地运行、已经接真实eBay的购买调查原型。用户创建长期goal；worker从共享池领取短任务；候选先展示，再读取详情、检查规格、整理缺口、推进调查，结果回写原看板。用户可以编辑条件、比较、拒绝并给理由、补证、更正和打开真实listing。

**不是**已经验证所有品类、能自动看懂每张图、能自动联系卖家并成交的成品。当前真实手机目标的五个可用匹配候选均完成首轮调查，容量256GB满足；电池没有同机证据，所以仍在等材料。这个等待符合原门槛，不能为显示“Ready”而把未知改成通过。

这次root README已经重写；历史计划/报告仍保留原始数字和失败，当前结论以本交接及最新日期的证据为准。

## 同事从哪里开始

| 顺序 | 工作包 | 建议负责人 | 做到什么算完成 |
| --- | --- | --- | --- |
| 0 | 克隆本分支、跑README的零provider demo、读一条goal trace | 接手开发者 | 创建→候选→调查/缺口→比较→编辑/拒绝→查看listing的点击链跑完，清楚哪些数据是fixture |
| 1 | ~~修G01：四个缺失条件的兜底追问超上限~~ 已完成（2026-11-05） | Backend/agent | 取消每条问题的条件数上限，正文精简且最终消息≤300字符，缺证据的硬条件按正文预算装进一条或数条草稿；追问只在买家硬条件缺关键证据时提出，模型的非必要追问被撤回；验收脚本退出0、状态FIXED_ACCEPTANCE_PASSED；`test.test_goal_question_limit` 覆盖1/3/4/9/20缺口、已回答、已发送、拒绝、非必要追问与重复执行；不重问已知规格、不丢硬条件、不增预算 |
| 2 | 做G09旧目标迁移＋G02真实补证闭环 | Backend + UX | 明确保留用户要求截图的旧goal，安全迁移旧默认；一个真实候选拿到对应材料后能重评并在UI显示，旧推荐立即失效 |
| 3 | 建有真实正例的冻结质量集并验收G03/G04 | Eval + 产品负责人 | 有独立标签/证据、冻结资源、Recall/Precision/nDCG/价值差距及每次漏推原因；未达标不改标签迎合 |
| 4 | 完成G07交互回归、G06云端、G10真实账号 | UX + Infra/Backend | 移动端/可达性通过，浏览器关闭仍推进，真实用户隔离、队列/恢复和日志有证据；发送逐次授权 |
| 独立推进 | G14课程Vision训练、预测服务、ML pipeline与展示 | Vision + Infra | 对照课程正式要求提交运行ID、模型hash、部署URL/镜像digest、pipeline及监控证据 |

第一项已零模型费用完成，不依赖云账号。不要把额外买几次token当作G01、真实标签或云权限的替代方案。

## 当前结构与主要代码入口

```text
Streamlit看板
  -> goals_app / GoalService：身份、版本、HTTP交互
  -> GoalRepository：goal / candidate / job / budget / receipts
  -> GoalWorker：PLAN -> SEARCH -> DETAIL -> RANK -> INVESTIGATE
       DETAIL：原始eBay快照 + listing_assessment
       INVESTIGATE：candidate planner -> source tools -> review -> eligibility
  -> GoalWorkspace：三角色共享、owner/goal/candidate作用域工作记忆
  -> watchdog / tick：等待、截止、租约、无进展和额度
  -> UI每5秒读取：候选、结果、比较、证据、未发送草稿
```

| 要改什么 | 入口 |
| --- | --- |
| 查询/条件输入与可选预算 | `goal_input.py`, `goal_conditions.py`, `goal_specification.py`, `contracts/conditions.py` |
| 精确型号、配件、容量/变体与listing声明 | `goal_scope.py`, `goal_listing_assessment.py`, `goal_candidates.py`, `ebay.py` |
| 调度、排除/优先级、额度 | `purchase_goal_worker.py`, `goal_review.py`, `goal_allocation.py`, `goal_value.py` |
| Planner/reviewer、工具、证据与追问 | `investigator.py`, `investigation_prompts.py`, `investigation_reconciliation.py`, `investigation_questions.py` |
| goal工作记忆与经验 | `goal_working_memory.py`, `goal_memory.py`, `purchase_goal_store.py` |
| HTTP、对比、证据上传与跳转 | `goals_app.py`, `purchase_goal_service.py`, `goal_comparison.py`, `goal_evidence_intake.py`, `goal_handoff.py` |
| 看板、详情、条件和视觉层 | `services/app/src/inspectbeforebuy_app/views/goals.py`, `goal_board.py`, `goal_filters.py`, `goal_design.py` |
| 云端触发、账号、监控、恢复 | [部署说明](purchase-goals-deployment.md)、[持久化](runtime-durability.md)、[监控](observability.md) |

未写路径前缀的API文件都在 `services/api/src/inspectbeforebuy_api/`。旧 `main:app` 与新 `goals_entry:app` 是不同入口。当前没有引入LangGraph/LangChain；三角色也不是为每个用户永久启动三个进程。换框架不是目前最短的修复路线。

## 已经完成的检查

2026-11-05换机补验：此前的1,135项结果来自保留历史文件的本机，不代表干净克隆可直接复现。同事报告的四项错误已在干净Git克隆中重现，原因是fixture读取真实预算账本、复测读取忽略目录的历史g01。模拟记忆流程现已与真实账本隔离；六份历史报告及g01截断返回已原样归档到 [共享基线](evidence/generalization-baseline-20261028/README.md)，保留历史失败。最初的 [无数据库换机检查](evidence/test-portability-20261105/verification.json) 跳过了80项PostgreSQL用例；现已在新克隆＋独立真实PostgreSQL中补齐，最新 [完整共享回归](evidence/postgres-regression-20261105/verification.json) 为1,139运行、1,138通过、仅photo4跳过。测试通过不关闭G01或其他产品缺口。

| 层级 | 最近结果 | 能说明什么 / 不能说明什么 |
| --- | --- | --- |
| 上一轮本机全量共享回归 | 1,135运行，1,134通过，1项photo4原始图片缺失而跳过；含临时PostgreSQL | 契约、故障/并发/隔离、记忆、预算、证据和界面机制；不证明换机可复现或真实市场推荐质量 |
| 2026-11-05完整换机共享回归 | 1,139运行，1,138通过，仅photo4跳过，0错误/失败；80项PostgreSQL全部通过 | 新克隆＋临时原生PostgreSQL 15.15，无本机忽略数据；复用已准备的Python环境，schema清理完毕、测试实例已停止 |
| 同日先前无PG换机检查 | 1,139运行，1,058通过，81跳过，0错误/失败；其中80项需PostgreSQL、1项缺photo4 | 历史记录保留；不再作为完整数据库验收结论 |
| App/API独立套件 | App34通过；API6通过 | 服务/呈现回归；不代替真实用户测试 |
| 契约与差异 | 18份schema同步；diff空白检查通过 | 生成契约同步 |
| 真实eBay手机目标 | 当前五件可用匹配候选，容量MET，缺电池证据则追问≥90%和截图；问题绑定＋正文均不问已知容量 | 真实listing接入与原生模型首轮；没有真实购买正例或成交 |
| 本轮原生模型 | 新增6次，usage估算$0.0599028；之后整理草稿复用旧返回，新增0次 | 不是6次都证明一件商品最终可以买；包含后续确定排除的错误变体 |
| 两位评审旧池复核 | 同一40条冻结快照，四件79%/16GB/64GB失败均排除；当前首批不再是原随机/Wi-Fi-only组合 | 该复算输入已经提供全部详情，不是默认预算端到端或新盲测 |
| 受控购买正例/撤回 | 已有93→87→94更正、涨价撤回、owner/goal隔离、worker/容器恢复 | 数据/观察是受控输入；真实模型、fixture、回放和容器测试范围分别保留 |
| 新交接边界复现 | G01原复现：四缺口→NEEDS_REVIEW/schema_array_limit/无追问；2026-11-05修复后同一脚本1/3/4/9/20缺口均WAITING＋不超过300字符的未发送草稿（1–4缺口一条覆盖全部，20缺口三条问16项、4项延后），退出0 | 修复只证明fixture下的追问策略与精简草稿；真实卖家回复仍属G02/G10 |

最新记录：[自动调查验收](evidence/automatic-listing-v1-20261103/verification.json)、[页面截图及说明](evidence/automatic-listing-v1-20261103/验收说明.md)、[旧真实/受控工作流](evidence/workflow-completion-v1-20261103/verification.json)、[两位评审原件与复核](evidence/reviewer-handoff-20261103/README.md)。新交接检查的命令、计数和哈希见同目录 `prepush-checks.json`。

旧评审报告不重写为新结论。原生返回回放通过不叫新原生调用成功，worker对象替换不叫跨进程故障接管，加速时钟不叫实际72小时运行。

## 零费用验证命令

以下从仓库根目录运行，POSIX/macOS/Linux，Python3.11。先 `uv sync --locked --project services/api` 和 `uv sync --locked --project services/app`。跨服务测试需要把App锁定依赖安装到**可丢弃的API测试环境**，以及认证/数据库可选依赖；这不更改生产服务锁文件：

```sh
ibb_test_deps="$(mktemp /tmp/ibb-app-test-deps.XXXXXX)"
uv export --project services/app --locked --no-dev --no-hashes --no-emit-project \
  --format requirements.txt --output-file "$ibb_test_deps"
uv pip install --python services/api/.venv/bin/python -r "$ibb_test_deps" \
  -r services/api/requirements-google-auth.txt \
  -r services/api/requirements-postgres.txt -r services/api/requirements-iap.txt
rm "$ibb_test_deps"
```

完整OCR回归还需要主机有 `tesseract`/英文语言数据。不要直接在别的服务运行环境中混装测试依赖；每个服务的正常启动仍使用自己的uv.lock。

```sh
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest test.test_automatic_listing_assessment \
  test.test_goal_shopping_controls test.test_live_candidate_flow \
  test.test_goal_question_memory test.test_goal_review -v
```

```sh
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s test -v
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s services/app/tests -v
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest discover -s services/api/tests -v
PYTHONPATH=services/api/src:. services/api/.venv/bin/python scripts/export_schemas.py --check
git diff --check
```

完整交接验收必须设置 `IBB_TEST_POSTGRES_URL` 指向**独立测试库**；没有现成实例时按 [PostgreSQL测试说明](postgres-tests.md) 启动临时本机库。测试会建立/移除随机schema，不可指向真实业务库。不配置DSN的快速运行仍允许skip，但不能当作完整数据库验收。恢复历史photo4可先运行 `python3 scripts/original_photo4.py check`，按提示安装原始字节，不接受替代图片。Vision/RAG与Docker完整资产链另见 [测试指南](../test/README.md) 和 [setup](setup.md)。

干净克隆不需要从另一台机器复制历史预算SQLite来运行单元测试。以下两组必须直接运行；fixture不读取/创建真实campaign账本，复测mock使用临时账本和已提交的历史基线：

```sh
PYTHONPATH=services/api/src:services/app/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python -m unittest test.test_goal_memory_five test.test_generalization_retest -v
```

真实付费campaign的账本仍必须通过下述运行数据交接恢复，不能把测试临时账本或Git中的历史报告当成新额度。

同一旧评审池的零费用复核：

```sh
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/check_handoff_snapshot.py
```

G01验收（修复前退出1并报 KNOWN_FAILURE_REPRODUCED；修复后退出0并报 FIXED_ACCEPTANCE_PASSED，详见KNOWN_ISSUES）：

```sh
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/reproduce_question_limit.py
```

这些命令只使用本地fixture/冻结快照，不申请模型额度、不发卖家消息。不要把带 `live` 的其他历史脚本当作零费用脚本直接批量运行。

## 本机现状与同事换机

当前保留本机UI **http://127.0.0.1:18594**、API **http://127.0.0.1:18094**。目标 `pg_a5411426100b3177ee7f7ad065f5c6f8` 的要求修订为5，仍是精确256GB、电池≥90%。本机使用项目负责人指定的共享测试身份；同事换机请重新生成自己的私有token，或由负责人通过安全渠道交付协作配置。

| 本机路径（相对仓库根） | 内容 | Git clone是否包含 |
| --- | --- | --- |
| `test/output/shortlist-ui-v2/ready-runtime/tracking.sqlite3` | 当前共享目标、候选、事件和case | 否 |
| `test/output/workflow-completion-v1/budget/live_allowances.sqlite3` | 当前guarded原生调用/费用预留账本 | 否 |
| `test/output/automatic-listing-v1/freeze.json`、`online-verification.json` | 最新冻结条件与完整逐候选结果 | 否；已提交摘要/截图 |
| `test/output/automatic-listing-v1/before.sqlite3` | 本次目标修复前备份 | 否 |
| `.env`、`.env.collab-test`、`secrets/` | provider/eBay/账号配置 | 否，不能通过公开仓库交接 |
| `docs/evidence/reviewer-handoff-20261103/` | 两位评审原件、旧40条池和有限离线复核 | 是 |
| `docs/evidence/generalization-baseline-20261028/` | 六份历史泛化失败报告、g01原始截断返回及SHA256 | 是；不包含真实预算账本 |

**Git不携带原运行数据库、余额、账号和图片上传。** 同事不能通过复制URL/共享token获得另一个后端的数据。要接续本机任务，应先停相应worker/写入、使用一致性数据库备份并连同artifacts和原预算账本安全转移，再校验数量/哈希/owner作用域后恢复；云切换按正式迁移流程。不要把SQLite原文件在运行中随便拷走，不要创建空预算账本来逃过旧计数，也不要运行新worker同时修改原库做“测试”。

本机服务仍受已设的调用与费用上限限制；它们不是云端常驻服务。临时PostgreSQL验收实例已停止，UI/API继续保留。

另有一项更早已有的本机 `data/manifests/rag_index_v2.json` vector hash改动，属于平台重建的本地数据状态，本轮未混入源码提交、未回退；其SHA256保持 `78aa61092af94ac0e40fd7769c875834594b4980f3dc5cc17f981428b58ad437`。同事按自己的平台构建数据，不应把这个未提交状态当已推送的模型artifact。

## 费用、授权与恢复边界

- 最新guarded账本：累计14次，总上限28次；新增本轮6次。保守费用预留$0.4239162，上限$0.50；**剩14次不等于一定还能调用14次**，金额保护可能先触发。累计预留不是实际账单。
- 这份交接不是给同事重新启动无限付费测试的授权。需要付费复验时，冻结具体目标、源证据、原生/回放标识、上限、原账本和失效条件；失败/超时计入，不自动重试UNKNOWN结果。项目负责人先前允许小额自动测试不代表新建云数据库、训练作业或发卖家消息也已获准。
- 默认每个goal限40次详情读取、8个累计调查、2并发、24次模型调用；已等待/拒绝不退还名额。要变更必须走版本化途径，不能修改数据库清零。
- `scripts/reconcile_listing_drafts.py` 是停worker后使用的草稿修复工具，会写入case和audit、读取旧模型返回；不是普通只读检测器，也不是G09通用迁移工具。用前备份，操作后验证正文与绑定，再恢复worker。
- `scripts/check_automatic_listing_live.py` 只读取指定本机API，但依赖那台机器的冻结条件、账本与实际goal；它不是克隆即能跑的公共商品池验收。

## 原0–6计划的当前核对

| 原范围 | 当前交接判断 |
| --- | --- |
| 0 冻结/评测口径 | 工具与历史冻结有；独立真实正例和完整30/15目标数据未齐（G03/G16） |
| 1 有界推进 | 执行/恢复/预算实现且有测试；四缺口兜底Bug已修（G01）；超额度产品说明待做（G05） |
| 2 搜索/比较/资源分配 | 真实搜索、变体、表格和规则分配有；真实排序价值和完整泛化未验（G04/G08） |
| 3 输入/记忆/语音 | 可编辑范围条件与goal记忆有；旧策略迁移、真实转录未完成（G09/G12） |
| 4 watchdog/监督 | 共享持久化调度、无模型空转、故障与容器恢复有；真实云端长期运行未验（G06/G15） |
| 5 UI/沟通/部署 | 桌面主流程有；实机补证、移动交互、新goal账号和云部署未齐（G02/G06/G07/G10） |
| 6 最终真实验收 | 有受控原生和有限真实listing流程；不等于真实市场Recall/Precision/全部品类完成（G03/G04） |

## 不要改坏的产品决定

1. “值得调查”和“证据足以推荐购买”分开。缺失不等于失败；未知不能变成通过。
2. 标题/选定规格已清楚写256GB时不重复索要容量证明，除非有冲突、未选变体或用户明确要求更强证据。用户现场检查不是eBay默认路径。
3. Wi-Fi-only、缺SIM卡托和磨损先做显著披露及人工选择；有明确理由后才更新当前goal记忆。空/无意义文本只拒绝当前商品，不生成偏好。
4. B/C有可补的高影响证据时先查，A可保留；不要让用户逐个分配credits，不要为了展示候选擅自放宽预算/容量/电池。
5. 高影响细节用简洁比较、图片、状态和证据来源展示，避免输出大段分析代替决策界面。
6. 点击跳转只是访问日志；购买归因/收费按原约定以后再做。不要为“闭环”自动购买或冒充用户已成交。

## 开始下次工作前的最小确认

核对分支与最新提交 → 用隔离目录跑fixture → 跑G01验收脚本确认退出0 → 选一个工作包并冻结验收 → 改一个可审核的小范围 → 跑对应零费用回归 → 如涉及真实模型/卖家/云资源，分别确认场景和权限 → 记录证据再合并。完整未完成项以 [KNOWN_ISSUES.md](KNOWN_ISSUES.md) 为准。
