# Vertex DeepSeek接入与验收

应用支持`LLM_PROVIDER=vertex`，模型与项目均从配置读取，API key可留空。Google短期OAuth令牌仅缓存在进程内；调用trace记录模型、usage、request ID和结果，省略令牌与凭据。

## 本机配置

```dotenv
LLM_PROVIDER=vertex
LLM_MODEL=deepseek-ai/deepseek-v4.1-flash-maas
LLM_AUTH_MODE=adc
LLM_GOOGLE_PROJECT=ac215-508614
LLM_GOOGLE_REGION=global
GOOGLE_APPLICATION_CREDENTIALS=/absolute/path/to/existing-service-account.json
LLM_BASE_URL=
LLM_API_KEY=
LLM_TIMEOUT_SECONDS=90
LLM_JSON_MODE=1
```

LLM和eBay适配器直接读取项目根目录`.env`，可通过`IBB_ENV_FILE`指定另一份配置；进程环境中的值（包括空值和offline覆盖）优先。`GOOGLE_CLOUD_PROJECT`、`GOOGLE_CLOUD_LOCATION`可作为项目与区域的别名，凭据相对路径按.env所在目录解析。

`adc`模式支持已有服务账号JSON和authorized-user ADC。服务账号使用固定版本google-auth签署OAuth断言，令牌端点限制为Google官方域名，密钥文件保持在现有位置。API镜像安装了完整固定版本附加依赖`services/api/requirements-google-auth.txt`，原有uv.lock保持不变。本机在API环境同步后安装一次：

```sh
uv pip install --python services/api/.venv/bin/python --no-deps -r services/api/requirements-google-auth.txt
```

已有CLI登录也可使用`LLM_AUTH_MODE=gcloud`，设置`LLM_GOOGLE_ACCOUNT`和可选的`LLM_GCLOUD_COMMAND`；SDK处理CLI令牌刷新。

全局请求地址自动生成为：

`https://aiplatform.googleapis.com/v1/projects/ac215-508614/locations/global/endpoints/openapi/chat/completions`

请求附带`X-Goog-User-Project`，使用`max_tokens`和JSON对象响应格式。OAuth只发往配置项目/region所对应的Google端点，拒绝自定义第三方host、重定向和路径不匹配。切回OpenAI/DeepSeek官方API时将`LLM_AUTH_MODE`设为`api_key`。

Cloud Run/GKE使用`LLM_AUTH_MODE=metadata`，通过工作负载身份取得令牌。本机Docker使用`LLM_AUTH_MODE=adc`与只读挂载的ADC文件；可复用`config/compose.gcs-adc.yaml`覆盖文件。容器中的gcloud模式需要自行提供SDK，当前API镜像使用metadata/adc。

## 有界真实验收

当前机器可直接双击`scripts/verify_gcp.command`，或在本机Terminal运行它。该入口已准备好API运行环境路径和固定版本OAuth依赖，读取现有.env，最多调用模型3次，结果保存为`test/output/gcp-real-integration.json`。使用`--preview`只展示配置。

真实验收先检查DNS，再取OAuth令牌、调用模型和验证agent流程。只有完整通过才设置`cloud_integration_passed=true`；本地回归结果独立记录。报告明确列出收到的模型响应数，执行环境无法解析域名时返回`blocked/live_check_dns_unavailable`。

```sh
# 默认只预览配置，无模型调用。
uv run --project services/api --locked --inexact python scripts/check_llm_live.py

# 最多3次模型调用，只发送合成商品和回复，使用临时本地数据库。
uv run --project services/api --locked --inexact python scripts/check_llm_live.py --run
```

`--inexact`保留已安装的附加依赖；也可直接用API环境的Python执行测试脚本。

验收包括JSON最小调用、真实购买worker规划、候选动作校验、卖家提示注入场景、GET零调用、87%更新自动重评、关闭任务和完整审计。模型fallback会使真实验收失败。每个场景最多一次规划，后续等待与确定不满足条件时不会增加模型调用。报告保存为`test/output/llm-live.json`，包含逐次状态与usage。

本机Terminal真实验收已通过，助手已读取保存的原始报告：3次DeepSeek调用全部成功，包含JSON最小调用及普通/卖家提示注入两个购买场景。两个场景均由真实模型规划，候选动作通过校验，GET不触发模型，87%更新自动重评为UNSUITABLE，买家declined后关闭，模型调用与审计均已核验。输入1129、输出110，合计1239 tokens；保存了3个provider request ID。原始结果见[gcp-live-integration.json](evidence/gcp-live-integration.json)，此次核验未重复发起付费调用。

测试执行位置为本机agent，模型位于GCP Vertex；商品与卖家回复为合成测试数据。当前项目和`X-Goog-User-Project`均为`ac215-508614`，实际教育credit抵扣仍须以Cloud Billing账单为准。

此前工作会话内的执行环境无法解析域名，联网执行权限请求也被策略拒绝。本机Terminal执行同一份验收代码已获得真实Google响应；历史失败保存在综合报告的`previous_workspace_attempt`，与当前成功结果分开记录。

## eBay Production只读验收

在同一份.env填写`EBAY_CLIENT_ID`（Production App ID）、`EBAY_CLIENT_SECRET`（Production Cert ID），保持`EBAY_ENVIRONMENT=production`和`EBAY_MARKETPLACE_ID=EBAY_US`。执行：

```sh
python scripts/check_ebay_live.py --run
```

测试依次获取application OAuth、搜索一个当前商品，并通过真实应用的`POST /ebay/previews`读取详情。仅创建临时预览，不创建tracker或发出购买操作。可用`--listing-url`指定商品，报告位于`test/output/ebay-live.json`。本次找到的.env中这两项仍为空，报告状态为`blocked / ebay_not_configured`；本会话也无法解析`api.ebay.com`。

本地OAuth、端点限制、SDK账号选择/缓存刷新及验收器回放使用HTTP fixture验证，不能替代真实模型行为评测。

最新回归：358项共享测试和6项API测试通过，另7项原有测试跳过。新增8项.env/服务账号/eBay测试包括真实的临时RSA签名校验、OAuth协议和应用商品预览；Google-auth测试使用固定版本2.47.0及配套纯Python依赖。真实联调状态见[验收记录](evidence/external-integrations-verification.json)。

实现参考：[Google MaaS调用](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/maas/call-open-model-apis)、[Google鉴权](https://docs.cloud.google.com/gemini-enterprise-agent-platform/machine-learning/authentication)、[模型说明](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/maas/deepseek/deepseek-v41-flash)。

## 2026-10-23 本次 agent 独立验收

本次已通过受支持的提升命令亲自取得三次真实 DeepSeek 响应；默认沙箱仍受限，原 Work 拒绝不是本轮有效权限。当前完整结果见[本次验收](evidence/codex-acceptance-2026-10-23.json)与[原始模型证据](evidence/gcp-codex-integration.json)。报告新增实际响应 JSON、完整 trace、重启恢复及等待零调用核验，并确认卖家注入实际进入模型输入。先前 Terminal 报告未覆盖或重写。eBay 凭据仍缺失，教育 credit 尚无账单证据。
