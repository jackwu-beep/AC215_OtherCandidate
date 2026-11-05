# 两位评审原件与接手复核

本目录把此前只在忽略的 `test/output/goal-working-memory-v2/reviews/` 内的材料纳入交接，让同事克隆后即可阅读。评审原件、原冻结候选和维护者旧核对未修改。它们记录的是对应时间/版本，不能被当前代码的修复覆盖。

## 阅读顺序

1. 若将作为新的盲评者，先只看 `market/` 中的候选来源及空模板；在保存自己的独立标签前不要看下面既有标签或系统输出。已看过结果的人不能被追溯称为未见过结果的盲评者。
2. [reviewer-agent-01 总结](reviewer-agent-01/评审总结.md)、[reviewer-agent-02 总结](reviewer-agent-02/评审总结.md)。每个子目录均含原四份CSV/Markdown材料。
3. [当时的维护者核对](maintainer-audit/审计核对与修改建议.md)，说明四个硬失败错留、调查分配、版本/状态、单价披露及证据范围问题。
4. [当前代码对旧快照的有限复算](current-code-recheck.json)。四个确定失败已被排除，首轮分配也与旧结果不同；输入已经含全部40条详情，**不能当作默认预算端到端通过或真实推荐质量通过**。
5. [交接新复现的未修复问题](known-question-limit.json)：四个硬条件缺证据而模型没有问题时，兜底超出问题绑定上限。状态明确为KNOWN_FAILURE_REPRODUCED，不是通过项。

## 评审结论与边界

- 两位均为agent评审，不是两位人工；其具体模型/档位没有可独立验证的运行元数据，保留原自述。
- 同一40条池均为0 PASS、9 FAIL、31 UNKNOWN；值得调查29/28，缺SIM卡托的调查价值有分歧。
- 不能由这40条直接算购买推荐Recall/Precision；没有核实的购买正例，UNKNOWN不是PASS，空推荐不是完美precision。
- 旧材料中两件商品的单价$209.99/$212.50没有完整披露，需新版本补材料并裁决，不能覆盖原盲标。
- 第三位Gemini的完整结果没有在本仓库交接收到。已有局部CSV不等于完成模型输出审核；后续补齐时保留其原始独立性/读取顺序声明。

## 数据与复现

`market/cases.json` 及其引用的40份快照来自原开发pilot。它们是2026-11-02捕获的历史eBay数据，不是实时库存；保留原有单位/来源/时间和强证据要求，不为了新代码方便而重写旧条件。

`source-hashes.json` 覆盖复制的原评审、维护者材料与market输入；派生的本README和当前代码复算不冒充原冻结材料。`.gitattributes` 对这些原件禁用换行转换；仅原评审文件豁免空白规范检查，以保留CSV的CRLF/BOM及原始字节哈希，不规范化改写评审原件。

```sh
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/check_handoff_snapshot.py

PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/reproduce_question_limit.py
```

第二条修复前预期退出1。两个脚本都不联网、不调用付费模型、不发消息。下一步先修复G01，再补证/标签/裁决和有限资源下的质量评测；详见 [交接说明](../../HANDOFF.md) 与 [已知问题](../../KNOWN_ISSUES.md)。
