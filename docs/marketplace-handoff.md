# 真实候选、证据与 eBay 查看闭环

当前完成的闭环是：真实候选 → 检查证据和限制 → 查看同一件 eBay 商品 → 保存查看时的决策上下文。用户可以直接在 eBay 决策；不要求返回填写购买记录。打开页面不代表成交，不关闭目标，也不产生新的模型调查。

## 商品与证据

卡片显示原 listing 图片、商品价、运费是否已知、抓取时间、容量与电池证据来源，以及 Wi-Fi only 等高影响限制。卖家文字、店铺保底、具体交付设备的观察证据保持分开。Unknown 不升级成达标；图片来自 listing，不暗示做过设备检查。完整卖家说明和调查/补证流程默认折叠。

候选的 `marketplace_url` 由服务端校验，只接受匹配当前 eBay item/variant 的官方 HTTPS 链接。保留确切变体，去掉原链接里的跟踪参数。纯模拟候选没有真实链接时按钮禁用，不把虚构 ID 拼成商品 URL。真实抓取的重放候选显式标记 `captured_marketplace`，保留原抓取时间。

本次展示四件重新读取的真实商品：Motorola Edge 2022、Samsung S10e、Huawei P30、Wi-Fi only Moto G。抓取使用 5 次 eBay HTTP 请求（1 次 OAuth + 4 次详情，上限 6）；没有发卖家消息或设备检查。它们都没有获得证明满足 90% 电池的同机证据，因此留在待补证候选，不能把本次导航验收称为四件均可购买。

## 跳转与日志

| 环节 | 行为与保存内容 |
| --- | --- |
| 准备入口 | 带 owner 认证的 POST，为当前展示的要求版本、候选版本、case revision、listing hash 建立绑定；冲突返回 409，刷新后重建 |
| 冻结上下文 | 保存预算范围、要求、商品/卖家、来源、抓取时间、listing 事实、调查版本、输入 fingerprint、review snapshot、结论、证据和用户反馈 |
| 点击入口 | 浏览器访问短效 `/outbound`，服务端先持久化事件，再 302 跳到绑定的官方商品/变体 |
| 活动记录 | 第一次为 OUTBOUND_CLICK，同入口再访问为 OUTBOUND_REPEAT；分别统计已打开入口和重定向次数 |
| 后续变化 | 原上下文不覆盖；事件标记准备后要求、候选或调查是否变化。商品身份改变时阻止跳转，不悄悄替换目标 |
| 目标记忆 | 最近五次重定向可被同目标 worker 读取；显式标记不属于设备证据，购买结果仍为 UNKNOWN |

准备入口为 LINK_PREPARED，不计点击。HEAD 和声明为 prefetch 的请求不计点击。过期、篡改、目标改变有不同结果；日志包含请求关联 ID。这里“点击”准确指服务端处理了入口 GET，额外记录浏览器导航请求头；它不是无法伪造的真人行为或 eBay 已完成加载的证明。本次另有实际浏览器打开目标商品的核对。

随机令牌有效 15 分钟，只授予查看这一条外部 listing 的能力。数据库仅存令牌 SHA256；业务日志、receipt 和活动下载不存原令牌。响应设置 no-store、no-referrer 和 noindex/nofollow。现有 owner 认证仍保护所有准备、历史和 receipt 接口；不能用入口令牌读取目标数据。运营代理也应避免记录 `/outbound` 的查询参数。

API：

- `POST /v1/goals/{goal}/candidates/{candidate}/handoff`，可提交展示版本绑定；UI 始终提交
- `GET /outbound?token=…` / `HEAD /outbound?token=…`
- `GET /v1/goals/{goal}/navigation?before={cursor}`，按 owner/goal 分页
- `GET /v1/goals/{goal}/handoffs/{hash}`，读取不可变决策上下文
- `/trace` 同时包含当前导航历史页

新增 handoffs 和 navigation_events 两张持久化表，包含在 SQLite → PostgreSQL 迁移/核对中。活动页默认突出真实查看，准备记录折叠；支持较早记录和当前页下载。

## UI 与运行

界面继续使用现有 Streamlit，改为照片卡片、紧凑证据、显著的 View on eBay 主按钮及折叠详情。创建目标放侧栏，搜索设置放候选下方，内部预算和审计不占主决策区域。设计参考与取舍见 [UI 参考](ui-references.md)。

`API_URL` 是 Streamlit 服务端访问 API 的地址；`GOALS_PUBLIC_API_URL` 是浏览器能够访问的入口地址。Docker 本地 goals compose 已设为 `http://127.0.0.1:18090`，避免向浏览器发送 `http://api:8000`。自定义端口/域名需同步设置。原生演示使用 API 18092、UI 18592。

云端 IAM 私有 API 不能直接作为匿名浏览器入口。正式部署需要让已有受保护入口转发该路由，或另设仅验证此短效能力的公开跳转服务；本轮未扩大 API/IAM 权限，也没有宣称云端导航验收完成。容器打包保留相同主题。

## 本轮验收

- 共享套件 1,044 项：1,043 通过，1 个缺少历史原图的已知跳过；使用真实本地 PostgreSQL，覆盖 owner 隔离、版本绑定、变体、令牌过期、预取、重复查看、receipt 不变性、分页和迁移
- API 6/6；app 27/27
- 本地实际浏览器点击 Motorola Edge，打开 `https://www.ebay.com/itm/960123040052`，标题与候选对应；活动记录有浏览器导航标记、关联请求和绑定证据，目标仍 OPEN，购买仍 UNKNOWN
- 四件商品均有真实来源链接；没有给它们植入先前模拟 93% 电池观察。顺带修复了保留备选尚未调查时错误显示“额度耗尽”的状态
- 新增付费模型调用 0；30/30、1/1、5/5 三份既有账本保持耗尽状态，没有重置

证据目录：[marketplace-handoff-v1-20261102](evidence/marketplace-handoff-v1-20261102/http-browser-report.json)。包含测试报告、真实来源快照/请求回执和界面截图。历史原生模型报告保持原冻结范围。本轮通过证明导航和日志闭环成立，不代表真实候选池 Recall/Precision、电池检查、成交归因或云端多日运行验收完成。
