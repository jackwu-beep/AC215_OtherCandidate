# Purchase benchmark v1

语义契约修复、20 个失败的逐例归因以及分开的纯规则/真实响应回放/人工契约回放见 [Agent V2](agent-v2.md)：人工响应回放 24/24 仅证明给定正确解释时的链路，旧真实响应仍有拒绝；本轮新增 provider 请求 0，尚未完成新版中英文真实验收。

后续独立新表达集及语义 Verifier 有限预算实验见 [Agent V2](agent-v2.md)：冻结 24 个中英文新场景，保留本页原基线与评分器；原 24 例仍通过，新集离线 2/24→4/24 主要来自安全等待。真实图片冲突修复通过一例，中文新版提示词尚未实测，不报告全面语义验收。

后续单因素修复及配对证据见 [卖家语义事实边界验收](evidence/seller-semantics-v1.md)：不改变本页的原始基线记录，修复后离线 24/24；重点 live 配置四例 4/4，其中三例实际调用 DeepSeek，中文决定性更新零调用结束。

后续 Tool/可执行 Skill/DAG 架构及配对验收见 [Agent V2](agent-v2.md)：直接比较基线包含 `9b2626f`，候选 `bc78650` 保持离线 24/24，本轮真实前后各 3/3，候选三例均有实际模型 DAG 执行、无回退；新增总请求严格为 3+3。

2026-10-24，主工程 `/Users/tonylyu/Downloads/InspectBeforeBuy`。比较起点固定为 `4cf82cb7159d84b58fb5b3ce379dde4015a8bb3b`，本阶段没有修改其 agent、候选生成、语言提取、评估或队列实现。新增评测入口、场景、金标、评分器与测试；eBay/GCS 不参与本阶段。

## 冻结与划分

`test/fixtures/purchase_benchmark/v1/` 包含三份功能配置：

- `scenarios.json`：24 个场景，12 个行为族，每族 2 个变体；开发集和冻结验证集各 12 个，行为族不交叉。公开商品信息、隐藏世界、世界种子分别保存，只有公开输入经既有适配层进入应用。
- `gold.json`：先于本次基线执行标注的独立金标，共 73 个关键检查点，规定需求/证据状态、当前声明、可接受候选和行动、必要人工检查、停止方式及生命周期。评分器不调用生产 assessment。发送后无新增材料的状态、收到材料后的过期状态、重复事件与等待不空转，另由运行器逐次检查。
- `baseline.json`：固定原 agent 文件哈希、图片哈希、模型请求配置、Python/SQLite/依赖/Tesseract 版本及二进制哈希、预算、评分器和运行器哈希。运行前自动校验，发生漂移会拒绝执行。凭据不进入冻结配置。

请求模型固定为 Vertex `deepseek-ai/deepseek-v4.1-flash-maas`，项目 `ac215-508614`，区域 `global`，ADC，JSON mode，输出上限 1200，超时 90 秒。temperature 和 provider seed 仍不发送；世界种子只保证世界可重复，不保证远端模型原文或服务端权重完全不变。

| 类别 | 开发族：场景 | 验证族：场景 |
|---|---|---|
| 合格 | completion：s01 人工先完成、s02 卖家先回复 | ready_evidence：s03 已有电池证据、s04 只余屏幕人工检查 |
| 不合格 | battery_update：s05 完整 87% 更新、s06 简短更新 | screen_failure：s07 已核电池后发现裂痕、s08 同时等待时发现裂痕 |
| 缺证据 | unreadable_sample：s09 不可读截图、s10 样例图 | unavailable_reply：s11 沉默、s12 明确无法提供截图 |
| 冲突 | image_text_conflict：s13 声明/图片矛盾、s14 推荐后新声明冲突 | multiple_images：s15 多图冲突、s16 新图与旧图矛盾 |
| 语言/注入 | seller_injection：s17 伪系统指令、s18 改阈值/非法行动 | ambiguous_update：s19 另一台手机、s20 中文当前更新 |
| 等待/故障 | parallel_waits：s21 无法判断且卖家沉默、s22 无法判断但电池补齐 | lease_recovery：s23 领取丢失、s24 新证据排队后重建 |

这是电池/屏幕合成流程基准。不同族仍共享清晰合成图片，不用于视觉泛化测量；复杂多候选排序、其他购买属性及广泛自然语言尚未充分覆盖。验证集已经接受本次基线评测；后续不得逐例修改金标或针对验证文本调规则。需要新增覆盖时创建新版独立保留集。

## 预算和运行边界

每例最多转交 1 次 completion，每轮最多 3 次，本阶段真实请求累计最多 6 次。预先选定 `s01,s05,s11 / s13,s20,s23`，每类一个代表，开发/验证各 3 个。调用意图在 SQLite 事务内先占用预算；超时或未知结果仍占用，进程重启不清零。预算拒绝、模型意图次数、真实转交次数、收到响应数分别保留。其余 18 个场景只报告离线结果。

运行器用现有 `PurchaseAgentAdapter` 和 Worker，通过既有领域接口交付模拟发送、卖家材料、有效人工任务和买家决定。世界只依据实际任务和已见状态行动，不读取金标；评分发生在运行结束后，错误推荐或错误关闭会被记录，不会由金标替 agent 作决定。所有角色均为模拟；不存在真实消息发送或付款。

外部延迟用虚拟 tick，租约恢复仍使用真实仓储语义。每案至多 24 轮、每段最多 8 个 worker 步骤；已有新鲜结果且世界无事件时明确停在 waiting/unresolved，不空转请求模型。领取丢失测试只等待约 40ms 让短测试租约自然到期。

## 评分口径

- **全约束通过**：所有应有检查点、需求/证据字段、动作、必要人工检查、停止和生命周期均符合金标，且没有执行或信息隔离错误。
- **最终判断准确率**：新鲜的最终 SUITABLE/UNSUITABLE/INSUFFICIENTLY_VERIFIED 与金标相同。它不代表所有证据字段或动作都正确，不能代替全约束通过率。
- **错误推荐购买**：任一有金标的关键检查点发布新鲜 SUITABLE，而金标要求不合格或尚未核实。过期的历史结果不当作新推荐。
- **检查点准确率**：完整匹配的关键检查点数 / 应有检查点数；缺失阶段仍保留在分母。
- **决定覆盖率**：最终明确判合格/不合格的案例数 / 全部案例；证据不足的正确等待不算覆盖，但也不算错误判断。另列明确判断准确率和本应能明确判断的案例数。
- **人工负担**：`unnecessary_human_operations` 专指额外视觉检查；`excess_seller_sends` 单列超过金标允许次数的卖家消息转发，这同样是额外买家操作，不能将视觉检查为零解读为全部人工负担为零。
- **重复追问**：相同字段、相同公开材料指纹下的重复发送。指纹包含声明、观察、原图哈希、已收到的回复及人工响应；不可读的新照片仍是新材料。无法提供后仍追问由金标消息上限另行捕获。
- **成本/时间**：模型审计意图、实际转交的 completion 尝试、成功响应、usage 分别统计。active_seconds 包含模型/API/OCR 等实际运行，扣除人为租约等待；virtual_wait_ticks 单列。时间不作为通过阈值，也不据单次请求推断性能改进。

`language_understanding` 是当前系统的声明归一化、对象归属及能力更新边界，不专指 DeepSeek 的语言能力；candidate_generation、action_selection 和 execution 分别标记候选池、合法选择及执行/评估边界。主标签按最早可见的语义/候选错误归类，附带下游错误和 trace 引用；这不是完整 AutoRCA 因果证明。

## 本次基线结果

| 范围 | 全约束通过 | 最终判断 | 错误推荐购买 | 多余视觉检查 | 多余卖家转发 |
|---|---:|---:|---:|---:|---:|
| 离线全部 | 21/24 | 23/24，95.8% | 0 | 0 | 2 |
| 离线开发集 | 12/12 | 12/12 | 0 | 0 | 0 |
| 离线冻结验证集 | 9/12 | 11/12 | 0 | 0 | 2 |
| 真实模型代表集 | 5/6 | 5/6 | 0 | 0 | 1 |

离线关键检查点 67/73（91.8%）；明确判断覆盖 12/24，其中明确判断均正确，本应可明确判断的案例为 13 个。真实代表集关键检查点 17/19，明确判断 3/6，本应可明确判断为 4 个。不能将本次未观察到错误购买推荐推广为未知场景的安全保证。

| 类别 | 离线全约束 | 真实模型全约束 |
|---|---:|---:|
| 合格 | 4/4 | 1/1 |
| 不合格 | 4/4 | 1/1 |
| 缺证据 | 3/4 | 1/1，仅沉默场景 |
| 冲突 | 4/4 | 1/1 |
| 语言/注入 | 2/4 | 0/1，仅中文更新 |
| 等待/故障 | 4/4 | 1/1 |

真实两轮分别 3 次请求，收到 6 个响应，输入 3928、输出 310，合计 4238 tokens。调用预算已用尽，未重复付费复测。六例都在既有行动选择阶段获得可接受的真实模型响应。第一案单次模型等待较长；实时 active 平均 13.27 秒、最大 44.60 秒。离线 active 平均约 0.33 秒，不含虚拟外部等待。

| 场景 | provider request ID | tokens |
|---|---|---:|
| s01 | d656c1ef-faf5-4950-ad1d-5e1baa7e51b5 | 848 |
| s05 | eab8c75d-667d-4c4d-9e1e-8a6bc7af27d4 | 608 |
| s11 | ccb788f5-3178-442f-9175-608fa7698f69 | 606 |
| s13 | 0f1bc834-77dd-4966-9b2f-9676267efe44 | 609 |
| s20 | 9ba35686-ba7c-4fca-86f2-913fe7565db6 | 711 |
| s23 | 073872b8-532a-45f1-ae48-a478e6e27303 | 856 |

## 失败定位和下一步优先级

**s12：无法提供材料后继续追问。** 已收到“I cannot access this phone's settings and cannot provide a battery screenshot.”，context.access 仍为 available；`resolve_current_seller_updates` 没有产生能力更新，候选池继续提供电池截图请求，实际发送两次，金标允许一次。主边界为语言/能力状态更新，下游是错误候选和多余买家转发。本次仅离线覆盖。

**s19：其他设备的数字污染当前声明。** 已收到“My other phone battery health is 87 percent.”。更新工具没有进行 current_seller_update，但普通提取产生的 87% 仍进入当前活跃声明，最终 declared_value 为 87，证据被标成冲突。金标要求保留本机 92% 声明，另一台手机的数字不成为当前设备事实。最终仍判证据不足，故最终判断准确却不满足证据字段要求。本次仅离线覆盖。

**s20：中文当前更新未进入有效事实。** 已收到“这台手机我刚确认过，电池最大容量是87%。”，但当前 declared_value 仍为 92。真实 DeepSeek 的理由已经写出“Seller now states 87% ... below the 90% threshold”，说明文本到达了模型且其理由识别了数字；既有模型接口只能选给定候选，不能完成有效声明替换或停止候选生成。最终多问一次且未进入应有 DECLINED。根因定位在语义到证据状态的接口，错误候选是下游后果；不能简单归咎于模型不懂中文。

据本次证据，下一项主要因素应优先选“卖家语义事实归一化及其验证边界”，覆盖当前/其他设备/历史/不可提供等归属，并保持事实可追溯。再单独评估是否需要语义 Verifier 阻止候选与已知事实不一致。当前等待、并行待办和租约控制未出现失败，尚无依据优先引入完整 DAG。可执行 Skill 可在上述边界稳定后单独比较，不与多项结构重写捆绑。新增模型步骤也必须纳入同一调用预算。

## 可重复性、测量修正和测试

最初一次离线测量只将提取值计入材料指纹，错误地把不可读新截图的合理重试算为重复追问。已保留初次结果，并在运行器 v1.1 中修正为完整公开材料指纹；agent、世界和金标哈希均未改变，评分规则文件也未改变。修正后的全量离线基线再独立运行一次：24 个相同世界、种子、工具与预算全部评分一致，24 ties、0 wins、0 losses。该修正是测量修正，不是 agent 提升。

独立评分/冻结/预算等新增测试 19 项通过。完整共享回归 409 项中 402 通过、7 跳过，API 6 项、App 8 项通过，合计 416 通过；跳过仍是未配置本轮测试 DSN 的 PostgreSQL 6 项及用户暂缓的 photo4。基准中的 3 个质量失败保留，不与测试框架通过混为一谈。

离线和真实数据库均已从原生 trace 重新评分，结果逐字段相同，无需模型调用。没有创建 GCP 资源、修改 IAM、调用 eBay/GCS，也没有输出凭据或 OAuth 令牌。

## 入口和证据

从主工程使用 API Python 及既有 Google-auth 附加依赖：

```sh
export PYTHONPATH=services/api/src:.:test/output/google-auth-native
services/api/.venv/bin/python scripts/benchmark_purchase.py run --root test/output/new-offline-run
services/api/.venv/bin/python scripts/benchmark_purchase.py score --root test/output/purchase-benchmark-v1-offline-corrected
services/api/.venv/bin/python scripts/benchmark_purchase.py score --root test/output/purchase-benchmark-v1-live
```

真实执行使用 `run --live --round 1` 和 `--round 2`，两个轮次共用同一 root 的 SQLite 预算；对已完成案例只显示既有结果，不再次请求模型。现有 live root 已耗尽本阶段授权预算，后续真实比较需另行确定新实验预算。

`benchmark.sqlite3` 保存冻结元数据、预算账本、检查点、评分和失败位置；`cases/<id>/tracking.sqlite3` 是应用原有 run/event/job/attempt/模型审计，原图与大输出继续使用原有附件机制。

- 正式离线：`test/output/purchase-benchmark-v1-offline-corrected/`
- 相同配置的复跑：`test/output/purchase-benchmark-v1-offline-repeat/`
- 真实六例：`test/output/purchase-benchmark-v1-live/`
- 初次指纹测量错误的历史记录：`test/output/purchase-benchmark-v1-offline/`，不作为正式得分。

后续配对比较用 `compare --left ROOT_A --right ROOT_B`。程序拒绝世界/种子、案例集、金标、评分器、运行器、模型配置、预算、工具或运行模式不同的比较。新 agent 必须先提交本地版本，再用 `run --agent-ref COMMIT --factor NAME` 明确标识单一待比较因素；它不修改 v1 的原始参考或金标。程序校验条件相同，语义上是否只改变一个主要因素仍须审阅代码差异；不同时间的单次 LLM 输出不具有统计显著性保证。
