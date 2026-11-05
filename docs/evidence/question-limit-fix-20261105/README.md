# G01 修复验收记录（2026-11-05）

零模型费用、不联网、不发卖家消息。对应 [KNOWN_ISSUES G01](../../KNOWN_ISSUES.md#g01-同时缺失超过三个硬条件时兜底追问失败) 与 [交接说明](../../HANDOFF.md)。

## 策略（项目负责人 2026-11-05 决定）

- 取消每条卖家问题绑定条件数的上限：`Question.check_ids` 不再限制。
- 正文精简并限长：最终发给卖家的消息（含问候）≤ 300 字符（`SELLER_MESSAGE_LIMIT`，也是 `Question.question` 的契约上限）；控制器兜底按 200 字符的正文预算装条件，模型被提示保持在 200 字符内。措辞改为紧凑条件列表，例如 `Hi, Please confirm for the exact unit you'd ship: battery health ≥ 90% (Battery Health screenshot), storage ≥ 256 GB, carrier unlocked, activation lock disabled. Current screenshots or records would help. Thanks.`（212 字符）。电池补充句也缩短且不重复。
- 追问只在缺少关键信息时提出：仅“买家硬条件（required）、适用、未拒绝、尚无 MET/UNMET 支持证据”的 check 可以问卖家。模型提出的追问被裁剪到这些 check；全部不符合时整条撤回并记录 `seller_question_withheld`。
- 控制器兜底：按正文预算把缺证据的硬条件装进一条消息，装不下的按需求顺序进入下一条（每回合最多 3 条、每个 case 最多 3 条待处理）；仍放不下的记录为 `deferred_check_ids`，不丢失；能合并且不超 300 字符的草稿合并成一条；发送仍需逐次明确授权。
- 已发出未回复且签名未变的问题不再重问。

## 修复前后同一脚本

| 文件 | 来源 | 结果 |
| --- | --- | --- |
| [reviewer-handoff-20261103/known-question-limit.json](../reviewer-handoff-20261103/known-question-limit.json) | 交接时原始复现（4 个缺口） | `KNOWN_FAILURE_REPRODUCED`：两个候选均 NEEDS_REVIEW / schema_array_limit / 0 条追问 |
| [before.json](before.json) | 本次在修复前代码树上重跑新版验收脚本（1/3/4/9/20 缺口） | 4/9/20 个缺口仍 schema_array_limit；1/3 个缺口本来就能通过 |
| [acceptance.json](acceptance.json) | 修复后 | `FIXED_ACCEPTANCE_PASSED`：1/3/4 缺口一条 150/186/212 字符草稿覆盖全部；9 缺口合并为一条 297 字符；20 缺口三条（212/202/202）问 16 项、4 项延后；无错误 |

脚本：

```sh
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/reproduce_question_limit.py --output docs/evidence/question-limit-fix-20261105/acceptance.json
```

每个候选逐项检查：无 schema 错误且状态 WAITING；1–3 条未发送草稿且待处理任务不超过 3；草稿按需求顺序覆盖（≤4 个缺口时覆盖全部）；每条最终消息 ≤ 300 字符；草稿需逐次明确授权发送；正文保留阈值（battery health ≥ 90% / storage ≥ 256 GB）；延后项完整记录且结果中全部仍为 UNKNOWN；不标 SUITABLE。

## 回归

`test/test_goal_question_limit.py`（10 项）：

| 用例 | 覆盖 |
| --- | --- |
| 契约限正文不限条件数 | `Question` 接受 20 个 check_ids，schema 无 maxItems；正文 maxLength 300 |
| 紧凑措辞 | `compact_condition` 保留阈值与单位；20 个条件按预算分 3 条、剩余延后、原因含 `message_length_budget` |
| key check 判定 | required / 适用 / 未拒绝 / 无支持证据才算关键信息 |
| 每种缺口数的端到端 | 1/3/4/9/20：两个 fixture 候选均 WAITING，每条草稿 ≤ 300 字符，≤4 缺口一条覆盖全部，其余记录延后，结果 UNKNOWN |
| 重复回合 | 20 缺口无输入变化再跑一轮：三条草稿不变、无重复，延后项以 `pending_task_limit` 记录 |
| 模型非必要追问 | planner 连带问外观划痕（material）时只保留硬条件，划痕被裁剪并记录 |
| 全部有证据时不问 | 唯一硬条件有同机 observation 后不生成任何卖家草稿 |
| 已有答案 | 容量 256GB 有同机 observation 后不再重问，其余三项照问 |
| 已发送 | 通过 outbox 发出未回复后，无关证据更新不会重新生成同一追问；handler 对子集提问返回 `already_awaiting_same_evidence` |
| 拒绝材料 | `declined_attributes` 中的条件不进入草稿 |

`test_goal_question_memory` 的合并 fixture 改为买家硬条件（合并只扩展到 required check）。

## 全量回归

安装 `tesseract`（brew，含 eng）与 PostgreSQL 17（brew，`pg_ctl` 本地启动，`createdb ibb_test`），设置 `IBB_TEST_POSTGRES_URL=postgresql://<user>@localhost:5432/ibb_test`，基于 `origin/agent-scratch` b3020e5（同事已让 fixture 测试不再读取本机忽略文件）：

| 套件 | 结果 |
| --- | --- |
| `unittest discover -s test`（含 PostgreSQL 临时 schema 与 OCR） | 1,149 项：1,148 通过、0 失败/错误、1 跳过（原始 photo4 未恢复） |
| `services/app/tests` | 34 通过 |
| `services/api/tests` | 6 通过 |
| `scripts/export_schemas.py --check` | 18 份 schema 同步 |
| `git diff --check` | 通过 |

历史对照：在同事修复测试可移植性之前（ab192d0），同一环境为 1,143 项、4 错误（读取不在 Git 中的本机账本与泛化冻结结果）、1 跳过；未安装 tesseract / PostgreSQL 时为 46 失败、7 错误、81 跳过，且与干净 worktree 名单逐项一致，均为环境原因。

## 边界

- fixture planner / fixture listing 证明的是追问策略与一条草稿覆盖；真实卖家回复、附件与账号发送仍属 G02 / G10。
- 策略只作用于 purchase goal 的调查记录（`purchase_goal_id`），旧 `main:app` 跟踪流程不变。
- `Question` 契约改为不限条件数、正文 ≤ 300 字符，`scripts/export_schemas.py` 已重新导出并通过 `--check`；未新增模型调用或额度。
- 300 字符上限只作用于 purchase goal 的卖家消息；旧 `main:app` 流程的 `polish_seller_message` 仍用 2000 上限。
