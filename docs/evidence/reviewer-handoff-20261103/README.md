# Independent reviewer evaluation

本目录保存两位独立agent的评审原件、冻结候选和当时的代码核对结果，用于复现推荐质量评测。原始标签、来源与哈希未修改；历史结果不代表当前代码或真实市场的验收结论。

## 阅读顺序

1. 若将作为新的盲评者，先只看 `market/` 中的候选来源及空模板；在保存自己的独立标签前不要看下面既有标签或系统输出。已看过结果的人不能被追溯称为未见过结果的盲评者。
2. [reviewer-agent-01 总结](reviewer-agent-01/评审总结.md)、[reviewer-agent-02 总结](reviewer-agent-02/评审总结.md)。每个子目录均含原四份CSV/Markdown材料。
3. [当时的维护者核对](maintainer-audit/审计核对与修改建议.md)，说明四个硬失败错留、调查分配、版本/状态、单价披露及证据范围问题。
4. [当前代码对旧快照的有限复算](current-code-recheck.json)。四个确定失败已被排除，首轮分配也与旧结果不同；输入已经含全部40条详情，**不能当作默认预算端到端通过或真实推荐质量通过**。
5. [历史问题复现](known-question-limit.json)：当时四个硬条件缺证据时，兜底超出问题绑定上限。保留其原始KNOWN_FAILURE_REPRODUCED结果；该缺陷已在后续版本修复，不能把旧失败覆盖为通过。

## 评审结论与边界

- 两位均为agent评审，不是两位人工；其具体模型/档位没有可独立验证的运行元数据，保留原自述。
- 同一40条池均为0 PASS、9 FAIL、31 UNKNOWN；值得调查29/28，缺SIM卡托的调查价值有分歧。
- 不能由这40条直接算购买推荐Recall/Precision；没有核实的购买正例，UNKNOWN不是PASS，空推荐不是完美precision。
- 旧材料中两件商品的单价$209.99/$212.50没有完整披露，需新版本补材料并裁决，不能覆盖原盲标。
- 第三位Gemini的完整结果不在本仓库。已有局部CSV不等于完成模型输出审核；独立性和材料读取顺序需要单独记录。

## 数据与复现

`market/cases.json` 及其引用的40份快照来自原开发pilot。它们是2026-11-02捕获的历史eBay数据，不是实时库存；保留原有单位/来源/时间和强证据要求，不为了新代码方便而重写旧条件。

`source-hashes.json` 覆盖复制的原评审、维护者材料与market输入；派生的本README和当前代码复算不冒充原冻结材料。`.gitattributes` 对这些原件禁用换行转换；仅原评审文件豁免空白规范检查，以保留CSV的CRLF/BOM及原始字节哈希，不规范化改写评审原件。

```sh
PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/check_handoff_snapshot.py

PYTHONPATH=services/api/src:. IBB_ENV_FILE=/dev/null LLM_PROVIDER=offline \
services/api/.venv/bin/python scripts/reproduce_question_limit.py
```

第二条在原缺陷版本预期退出1，修复后的版本预期退出0。两个脚本都不联网、不调用付费模型、不发消息。当前验收边界见 [evaluation scope](../../system-limitations.md)。
