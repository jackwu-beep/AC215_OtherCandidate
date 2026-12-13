# 缓存与费用拆分

真实小额对照已完成：优化后重复请求返回 9216 cached tokens / 9233 输入 tokens，命中率 99.82%。[逐请求对照与原始日志](evidence/eval10-cache-probe-20261116T221539Z/README.md)。以下离线分析和此前费用拆分保留为历史记录。

2026-11-16 的屏幕声明修复重跑新增 13 次 DeepSeek 请求：按未缓存单价估算 $0.0468867，失败调用保留 $0.0182472，占额增量 $0.0651339。此前已有 $0.0434562，因此累计预算占额为 $0.1085901。这个数是共用预算账本的累计占额。

本次缓存优化没有新增 DeepSeek 调用，也没有重算、清空历史账本。页面将“累计已结算”改为“已知用量估算”，缓存折扣与未知预留的含义更明确。

## 当前路由

项目使用 Vertex 的 `deepseek-v4.1-flash-maas`。Google 文档说明该模型的按量请求默认启用隐式上下文缓存，命中输入有 90% 折扣，最小请求长度为 4096 tokens。固定内容应在前，同前缀请求应在较短时间内发送。缓存由服务端管理，无需额外付费预热或另存 KV 张量。

来源：[Google 的 MaaS 缓存说明](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/maas/use-open-models#context-caching)、[DeepSeek 前缀缓存说明](https://api-docs.deepseek.com/guides/kv_cache/)。

## 已实现

- 规则和完整 JSON schema 使用固定顺序、紧凑序列化。字符串原文、比较条件、字段与数组顺序保留。
- 模型角色、买家要求和能力配置放在用户状态前部；频繁变化的工作记忆、计数和历史动作放在后部。候选、图片与证据的作用域继续参与请求身份计算。
- 保留 DeepSeek 命中/未命中计数、OpenAI 兼容的 `prompt_tokens_details.cached_tokens` 和 Google 的 `cachedContentTokenCount`；归一后写入日志和新预算记录。
- 未返回计数时记录 unreported；明确的 0 才记录为已测得的缓存未命中。矛盾或越界计数记为 invalid。
- $10 预算仍按全部输入未命中来预留和记账，缓存统计不释放硬预算。

## 离线测量

重放上次保存的全部 13 个真实请求，JSON 状态解析后逐字段相等，总输入从 555874 bytes 降至 533322 bytes，减少 4.06%。这测量的是输入体积，实际 token 降幅和缓存折扣要由后续 provider usage 确认。

原始 12 次有效回复合计输入 139861 tokens、输出 4107 tokens；按未缓存价计，输入为 $0.0419583，占已知用量估算约 89.5%。这些回复中的 `prompt_tokens_details` 都是 null，未观测到命中计数。

按同一份原始用量计算情景值：

| 输入命中率 | 三个任务的已知用量费用估算 |
| --- | --- |
| 0% | $0.04689 |
| 50% | $0.02801 |
| 80% | $0.01668 |

这些是价格情景计算，不是本次实测节省额。失败调用的 $0.0182472 预留仍保留。

```sh
python scripts/eval10.py cache-report
python scripts/eval10.py cache-report --packet-directory docs/evidence/eval10-screen-claim-20261116
```

该命令只读已有请求，不访问模型。[离线报告](evidence/eval10-cache-20261116/summary.json)保留逐请求体积、同角色公共前缀长度、原始 usage、费用拆分和预算不变检查。
