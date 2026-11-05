# G01 修复验收记录（2026-11-05）

零模型费用、不联网、不发卖家消息。对应 [KNOWN_ISSUES G01](../../KNOWN_ISSUES.md#g01-同时缺失超过三个硬条件时兜底追问失败) 与 [交接说明](../../HANDOFF.md)。

## 修复前后同一脚本

| 文件 | 来源 | 结果 |
| --- | --- | --- |
| [reviewer-handoff-20261103/known-question-limit.json](../reviewer-handoff-20261103/known-question-limit.json) | 交接时原始复现（4 个缺口） | `KNOWN_FAILURE_REPRODUCED`：两个候选均 NEEDS_REVIEW / schema_array_limit / 0 条追问 |
| [before.json](before.json) | 本次在修复前代码树上重跑新版验收脚本（1/3/4/9/20 缺口） | 4/9/20 个缺口仍 schema_array_limit；1/3 个缺口本来就能通过 |
| [acceptance.json](acceptance.json) | 修复后 | `FIXED_ACCEPTANCE_PASSED`：五种缺口数两个候选均 WAITING、一条未发送草稿、无错误 |

脚本：

```sh
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/reproduce_question_limit.py --output docs/evidence/question-limit-fix-20261105/acceptance.json
```

每个候选逐项检查：无 schema 错误且状态 WAITING；只有一条未发送草稿且待处理任务不超过 3；草稿 check 顺序等于需求顺序的前 min(n, 9) 个；草稿需逐次明确授权发送；正文保留阈值（90 / 256）；放不下的缺口写入 `deferred_check_ids` 且结果中全部仍为 UNKNOWN；不标 SUITABLE。

## 回归

`test/test_goal_question_limit.py`（8 项）：

| 用例 | 覆盖 |
| --- | --- |
| 契约常量一致 | `Question.check_ids` 上限 = 3，`PlannerDecision.actions` 上限 = 3 |
| 分批辅助函数 | 1/3/4/9/20 缺口的分批、延后与原因；待处理上限与回合上限各自生效 |
| 每种缺口数的端到端 | 两个 fixture 候选均 WAITING，一条合并草稿，延后记录，结果 UNKNOWN |
| 后续回合推进 | 20 个缺口：9 → 15 → 20 逐轮追加到同一条控制器草稿；第四轮无变化、无重复 |
| 待处理上限 | planner 同时提出 2 条人工核查时，追问被回合上限限制；下一轮待处理已满则记录 `pending_task_limit`、无错误 |
| 已有答案 | 容量 256GB 有同机 observation 后不再重问，其余三项照问 |
| 已发送批次 | 通过 outbox 发出未回复后，无关证据更新不会重新生成同一批追问；handler 对子集提问返回 `already_awaiting_same_evidence` |
| 拒绝材料 | `declined_attributes` 中的条件不进入批次 |

全量零费用回归结果见下节；命令与交接说明一致。

## 全量回归（本机，SQLite，无 PostgreSQL DSN，无 tesseract）

| 套件 | 修复后 | 修复前（同一机器、`origin/agent-scratch` 干净 worktree） |
| --- | --- | --- |
| `unittest discover -s test` | 1,143 项：46 失败、7 错误、81 跳过 | 1,135 项：46 失败、7 错误、81 跳过 |
| `services/app/tests` | 34 通过 | 未重跑 |
| `services/api/tests` | 6 通过 | 未重跑 |
| `scripts/export_schemas.py --check` | 18 份 schema 同步 | 未重跑 |
| `git diff --check` | 通过 | 未重跑 |

修复前后失败/错误的用例名单逐项一致（`comm` 比对为空），全部是本机环境导致的既有失败/跳过（缺少 `tesseract` 使 OCR 读数停在 UNKNOWN；`test/output` 下的本机运行数据库与原始 photo4 不在 Git 中，出现 `unable to open database file`；无 PostgreSQL DSN），不是本次改动引入；新增的 8 项全部通过。交接记录的 1,135/1,134 结果是在有 tesseract 与临时 PostgreSQL 的机器上得到的，本机数字不能替代它。

## 边界

- fixture planner / fixture listing 证明的是“有界追问分发”；真实卖家回复、附件与账号发送仍属 G02 / G10。
- 20 个缺口一轮只问 9 个，其余在待处理任务有空位的后续回合继续；这是既有上限的产品决定，不是遗漏，延后清单在 `decision_reconciliation` 中可审计。
- 本次未变更任何契约 schema（`scripts/export_schemas.py --check` 通过），未新增模型调用或额度。
