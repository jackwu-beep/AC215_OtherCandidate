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

## 全量回归

安装 `tesseract`（brew，含 eng）与 PostgreSQL 17（brew，`pg_ctl` 本地启动，`createdb ibb_test`），设置 `IBB_TEST_POSTGRES_URL=postgresql://<user>@localhost:5432/ibb_test` 后：

| 套件 | 结果 |
| --- | --- |
| `unittest discover -s test`（含 PostgreSQL 临时 schema 与 OCR） | 1,143 项：1,138 通过、4 错误、1 跳过 |
| `services/app/tests` | 34 通过 |
| `services/api/tests` | 6 通过 |
| `scripts/export_schemas.py --check` | 18 份 schema 同步 |
| `git diff --check` | 通过 |

4 个错误与 1 个跳过都来自只存在于上一台机器、不在 Git 中的本地文件：`test_goal_memory_five` 两项读取 `test/output/super-agent-v2/live/provider-budget.sqlite3` 账本，`test_generalization_retest` 两项读取 `test/output/deepseek-generalization-20261028/g01.json` 冻结结果，跳过项是原始 photo4。按交接要求不创建空账本、不用替代图片，所以这 5 项在新机器上保持原样。新增的 8 项全部通过。

未安装 tesseract / PostgreSQL 时同一套件为 46 失败、7 错误、81 跳过，且与干净的 `origin/agent-scratch` worktree 名单逐项一致，均为环境原因。

## 边界

- fixture planner / fixture listing 证明的是“有界追问分发”；真实卖家回复、附件与账号发送仍属 G02 / G10。
- 20 个缺口一轮只问 9 个，其余在待处理任务有空位的后续回合继续；这是既有上限的产品决定，不是遗漏，延后清单在 `decision_reconciliation` 中可审计。
- 本次未变更任何契约 schema（`scripts/export_schemas.py --check` 通过），未新增模型调用或额度。
