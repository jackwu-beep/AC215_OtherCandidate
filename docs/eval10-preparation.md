# 10 美元评测准备

本阶段交付预算锁、60 个冻结任务、图片槽位和本地检查页面。正式评测保持关闭。时间到达后也不会自动调用模型。

## 使用

在项目 API 环境运行：

```sh
python scripts/eval10.py prepare
python scripts/eval10.py validate
python scripts/eval10.py status
uv run --project services/app --locked python -m streamlit run scripts/review_eval.py --server.address 127.0.0.1 --server.port 8507
```

检查页面：`http://127.0.0.1:8507`。页面只读数据与预算、接收图片、保存检查意见，不会调用模型或发送消息。

`python scripts/eval10.py smoke` 只预览配置。用户明确授权的少量真实检查使用 `python scripts/eval10.py smoke --run`；整个预算账本最多允许 3 次 smoke 请求，合计占额最多 $0.03。重复执行脚本不增加此额度。

## 预算

- 硬上限 $10，自动停止线 $8，覆盖所有接入该评测的 JsonModel 角色、数据生成、卖家、重试。
- 唯一计费路由为项目现用 Vertex `deepseek-ai/deepseek-v4.1-flash-maas`，输入 $0.30/M、输出 $1.20/M；缓存按全价计算。
- 每次请求按完整 UTF-8 序列化输入字节、额外 4096+256×消息数的模板上界、最大输出预留。输入上限 160000 字节，最大输出 4096 tokens。
- 已结算费用、未知结果保留额、在途预留额一并进入停止条件。超时或缺失 usage 的请求保留全额；不会按零消费重试。
- SQLite 事务串行预留，进程重启不清账。worktree 共用原 Git 仓库 `.cache/eval10/campaign.sqlite3`，不是每个分支新建额度。
- prepare 在当前工作目录绑定该共用账本，旧的真实 JsonModel 调用入口也默认受锁；离线和 HTTP fixture 不会产生费用。账本缺失时不允许重新初始化已绑定 campaign。
- 默认首次初始化后十小时才具备时间条件；正式开关仍关闭。本次没有安排定时运行。
- 发生报价／usage 超出预留的异常时停止整个 campaign，保留原始记账。

当前生产每日配额仍独立生效。正式批量运行前需要独立评测配置与限流；本次没有提高生产配额。

## 数据与结果

`data/eval10/v1/dataset.json`：开发 D001–D010，正式 T001–T040，边界 E001–E010。正式集八种情况各五例，每例三个候选。`manifest.json` 固定整个数据集哈希。

所有 task 同时保存公开输入、隐藏世界、卖家事件、预期答案、参考动作；被测模型仅获得 `public`。同一图片的重复使用保留 asset ID。此数据是受控合成场景，不标记为真实 eBay 样本或独立设备统计样本。

边界覆盖：所有卖家不补图、逾期补图、电量混淆、不可读图、商品售出、可见裂痕、其他设备图片、重复图片消息、预算边界和确认循环。

检查意见与图片存于共用 campaign 数据库，不改冻结任务。图片改换后确认状态自动回到待检查。文件格式限 PNG/JPEG，4 MiB、2000 万像素；保存原始字节及 SHA-256。

结果表区分 smoke 与正式运行。连接测试只覆盖真实 JSON 调用、公开任务决策、一次真实 purchase-goal 规划，以及结果入库；不计算正式任务成功率，也不运行市场搜索、后续调查或其他付费角色。

当前图片处理仍需补齐卖家附件进入 goals、OCR／视觉结果的证据升级与完整评测运行器。图片槽位全部待用户提供，本次没有使用旧 demo 图充当新图片。

## 图片准备

[逐图生成目标、检查表和可复制提示词](eval10-images.md)
