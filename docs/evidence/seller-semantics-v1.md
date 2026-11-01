# 卖家语义事实边界配对验收

2026-10-24，主工程 `/Users/tonylyu/Downloads/InspectBeforeBuy`（指向本项目的工作目录）。本轮只修改卖家声明归一化、对象/时间归属、取证能力更新及其共享核验边界；没有修改场景、隐藏世界、金标、评分器、冻结运行器，也没有引入 DAG、独立 Skill 或额外模型步骤。

比较起点仍为 `4cf82cb7159d84b58fb5b3ce379dde4015a8bb3b`；基准工具来自 `b9fe7c7`，候选实现为 `9b2626fd05f4bebf53df7f4f266c4bd5041c02a4`，分支 `agent/seller-semantics-v1`。原有 `data/manifests/rag_index_v2.json` 改动保留，未纳入本次提交，其 SHA256 仍为 `78aa61092af94ac0e40fd7769c875834594b4980f3dc5cc17f981428b58ad437`。

## 改动及核验边界

- 中英文电池健康/最大容量提取共享同一数值规则，支持小数及全角百分号，不依赖固定的 87 或 90。保留原文精确位置；孤立百分比只有在实际发出的电池问题中才允许归一化。普通充电电量不算健康度。
- 当前/其他设备、历史、条件、疑问、指令文字在进入当前判断前核验。混合回复逐声明判断，原始外机声明留在历史；legacy 与 profile 使用同一归属检查。当前更新只退休更早的卖家声明，不退休或覆盖图片观察。
- “不能打开设置”更新 access；“不能提供电池截图”关闭该取证路径。仅拒绝截图不会扩大成整机无法访问。保留带原文位置的能力事实；后续明确恢复能力可以重新开放路径。
- 旧回复可按语义版本补齐，重复事件/处理不重复追加事实或触发模型；仍保留既有事件、租约、持久化和最终买家决定接口。

## 相同条件的配对结果

世界种子分别为 s05=`215005`、s12=`215012`、s19=`215019`、s20=`215020`。配对程序已核验全部相同案例的世界哈希、种子、金标、评分器、运行器、工具版本、模型配置、运行模式与预算。未发送 provider seed；远端模型文本不保证可重复，以下是单次测量，不是统计显著性结论。

| 指标 | 修复前离线 | 修复后离线 | 修复前 live 配置四例 | 修复后 live 配置四例 |
|---|---:|---:|---:|---:|
| 全约束通过 | 21/24 | 24/24 | 1/4 | 4/4 |
| 完整检查点 | 67/73 | 73/73 | 4/10 | 10/10 |
| 最终判断正确 | 23/24 | 24/24 | 3/4 | 4/4 |
| 错误购买推荐 | 0 | 0 | 0 | 0 |
| 多余卖家转发 | 2 | 0 | 1 | 0 |
| 多余视觉人工操作 | 0 | 0 | 0 | 0 |
| 实际转交模型请求 | 0 | 0 | 4（其中历史复用 2） | 3 |

离线配对：3 wins、0 losses、21 ties；开发集 12/12、验证集 12/12。live 配置配对：3 wins、0 losses、1 tie。修复后 live 配置四例中只有三例实际调用模型，s20 在规划前已得到决定性声明，因此使用零调用完成，不能称为本轮新增的 DeepSeek 中文理解验证。

| 场景 | 修复前证据 | 修复后证据 |
|---|---|---|
| s05 英文自然更新 | 已通过：92→87，UNSUITABLE，最终 DECLINED | 保持通过：1 次真实模型参与首次取证，收到 87% 后停止追问，最终 DECLINED |
| s12 无法提供截图 | access 仍 available，仍生成 manual_send；真实运行第二次模型意图因每例 1 次上限被拒，停在 model_budget | access=unavailable，无后续候选，只留 purchase_decision；保持 UNKNOWN/INSUFFICIENTLY_VERIFIED，停在 unresolved；共 1 次模型请求，无预算拒绝 |
| s19 另一台手机 | 当前 declared=87，evidence=CONFLICTING | 当前 declared=92、evidence=UNKNOWN；外机 87 原文及声明仍保留；真实模型理由识别为 different phone，只请求本机证据 |
| s20 中文当前更新 | 当前仍为 92，额外发送 1 次，未进入 DECLINED；旧真实模型理由虽提到 87 仍只能选错误候选 | 当前 declared=87、observed=null、requirement=UNKNOWN，以 DECLINE_ON_DISCLOSURE 判 UNSUITABLE；0 次取证转发、0 次模型请求，最终 DECLINED |

s12 修复前离线确实转发两次；本轮真实基线受冻结的每例一次模型预算限制，在再次规划时已停住，不能把离线的第二次发送记成真实发送。这个差异完整保留在各自 trace 与评分中。

## 真实连接、响应及预算

本次执行亲自通过 DNS、Google HTTPS/TLS、OAuth 和实际 Vertex completion。受支持的权限提升执行成功；普通受限命令环境没有因此被永久改为可联网。凭据来自现有 ADC，未打印或复制密钥/令牌。

模型保持 Vertex `deepseek-ai/deepseek-v4.1-flash-maas`，项目 `ac215-508614`，区域 `global`；JSON mode、输出上限 1200、超时 90 秒等全部与冻结配置相同。

本轮新增请求 **5/6**：第一轮修复前 2 次，第二轮修复后 3 次。全部收到响应，无失败/未知请求。新增 usage：输入 **2841**、输出 **241**、合计 **3082 tokens**。另复用历史 s05/s20 的两份修复前响应和原生 trace，不计为本轮新调用；没有重新消费预算。账单或教育 credit 抵扣未另行验证。

| 来源 | 场景 | provider request ID | tokens |
|---|---|---|---:|
| 历史修复前，复用 | s05 | eab8c75d-667d-4c4d-9e1e-8a6bc7af27d4 | 608 |
| 历史修复前，复用 | s20 | 9ba35686-ba7c-4fca-86f2-913fe7565db6 | 711 |
| 本轮第一轮，修复前 | s12 | ca19e850-ac7a-40bf-8180-72e71b6740b9 | 604 |
| 本轮第一轮，修复前 | s19 | fb153cd7-3eb0-44c7-9412-b846f520fdb4 | 624 |
| 本轮第二轮，修复后 | s05 | be067660-74f1-4ac9-b734-69737a060ce3 | 603 |
| 本轮第二轮，修复后 | s12 | 51c79172-1d54-4b56-ab08-d6b8dc1b6e2c | 607 |
| 本轮第二轮，修复后 | s19 | d6d44882-3c20-457c-aa72-65bd517b93ca | 644 |

完整响应 JSON、usage、请求耗时及 ID 存在各 run 的 `benchmark.sqlite3` 的 calls 表中；应用实际执行及模型消息在 `cases/<id>/tracking.sqlite3`。没有另造报告 JSON 代替原始 trace。单次网络延迟有波动，不能据本次推断速度改进。

## 回归、失败修复及限制

先在未改生产代码时用三条新增回归重现三个故障，三条均失败；随后补充中英文、混合设备/历史、后置设备归属、条件/疑问/指令、充电百分比、精确值/位置伪造、能力拒绝和恢复、图片矛盾、旧记录补齐、幂等和重启检查，共 14 个新增测试方法（包含多组变体）。最终全部通过。

开发中发现的两个测试环境/覆盖问题已修复：容器路径测试的独立模块执行没有提供包上下文，现补齐模块名与包名；完整回归需加载已有 `schema-native` 依赖路径。首次扩展测试还暴露英文 `was` 的历史原文提取遗漏，已补齐提取并继续排除其历史事实资格。没有修改金标来消除任何失败。

最终共享回归 **423 项：416 通过、7 跳过**；API **6/6**、App **8/8**，合计 **430 通过、7 跳过、0 失败**。跳过为 PostgreSQL 6 项（本轮未提供测试 DSN）以及用户已暂缓的原始 photo4 1 项。eBay/GCS 按本轮范围未执行，不报告新增通过。

本轮未触及数据库迁移或外部对象存储。成功购买、人工检查、并行等待、故障恢复及提示注入等冻结场景全部离线保持通过；真实复测仅限上述四个重点场景，不能把其他 20 例的离线结果当成新增外部服务验收。当前验证集已被用于定位，修复后高分仍不代表未知语言和新设备表达的泛化表现。

## 可核查证据

以下路径均相对于主工程。评分已从原生 SQLite trace 独立重算，修复后离线、修复前重点 live、修复后重点 live 的评分逐字段一致。

| 运行 | 原生数据库 | SHA256 |
|---|---|---|
| 冻结原离线 | `test/output/purchase-benchmark-v1-offline-corrected/benchmark.sqlite3` | `0e6155729f857ed5e88e3ac1ee67fc5d9018338a6d1298e4c14ed7c91db8513e` |
| 修复后离线 | `test/output/seller-semantics-v1-offline-after/benchmark.sqlite3` | `e6e1f1e10eff0bba20ea4b4a143da3c3bff74ad1a25d218055ccce881d7cf93b` |
| 重点 live 修复前 | `test/output/seller-semantics-v1-live-before/benchmark.sqlite3` | `c9759ef3bd06db4804251058bc244f10c9ba7b90e25514efdb783d979f8e50e0` |
| 重点 live 修复后 | `test/output/seller-semantics-v1-live-after/benchmark.sqlite3` | `91dea6776659ff5dfccc19b64ca3be5193cd5a7f002d5e1b1d41fb7d0baf1c5d` |

冻结场景 SHA256 为 `ef1b60a218e72290e32fcc84d0390f26dd390da1202b0e36e7d298f06a0d493c`，金标为 `84835f2ff2e5aa6ce399d8eabb07d618ee64878d928e1592d366b516768630a2`，评分器为 `dddefe28436e9d78ee18d45f32d57a90e09bfa1db622dbccba45dd8afa7e91fd`，均未改变。复用的历史案例在 episodes.provenance 中记录源目录及数据库哈希。

入口为原有 `scripts/benchmark_purchase.py` 的 run/score/compare；重点真实配对入口 `scripts/benchmark_seller_semantics.py` 使用固定的 s05/s12/s19/s20，复用原世界、运行器和评分器。它拒绝复写已有证据目录。重新执行真实 run 会产生新请求，原证据 score/compare 不会调用模型。

最终测试日志为 `test/output/seller-semantics-v1-regression.log`、`seller-semantics-v1-targeted.log`、`seller-semantics-v1-api.log`、`seller-semantics-v1-app.log`；真实执行、重算与配对日志使用同一前缀。本轮验收无须用户补充凭据或执行命令。
