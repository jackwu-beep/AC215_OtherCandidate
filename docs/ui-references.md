# UI 工具与开源参考

本轮检索后采用“先整理决策信息，再建立视觉体系”的方法，沿用现有 Streamlit，避免为照片、证据和外链按钮重写整套前端。以下项目用于参考，没有安装其 CLI、运行第三方脚本或宣称已接入 React 组件。

| 参考 | 本项目如何使用 |
| --- | --- |
| [Anthropic frontend-design skill](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md) | 明确产品场景、统一颜色/字重/留白，用真实内容检查页面。此次采用纸白与深绿、真实 listing 图、紧凑证据及清晰主操作 |
| [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) | 参考其设计系统和可用性检查思路，检查信息层级、焦点、风险可读性、响应式与减少动效偏好 |
| [shadcn/ui](https://github.com/shadcn-ui/ui) | 参考卡片、标签、按钮及详情折叠的层级；若后续用户量/交互复杂度推动 React 前端，可作为组件基础 |
| [Tremor](https://github.com/tremorlabs/tremor) | 参考信息看板中的紧凑状态与比较呈现。当前购买任务不需要大量图表，不为展示指标增加无用组件 |
| [Streamlit containers](https://docs.streamlit.io/develop/api-reference/layout/st.container) | 使用命名 container 和原生按钮、tabs、侧栏、expander、照片构建当前交互，CSS 只控制视觉 |

本次 CSS 和布局为项目内实现，未复制上述项目组件。主题配置同时用于原生运行与 app Docker 镜像。卖家内容先转义，不作为 HTML 执行。界面保留原有鉴权、反馈对话框、证据及消息授权边界。

设计原则：每张卡片先回答“是什么、多少钱、哪些要求已支持、缺什么、重大限制是什么、到哪里核对”；详细说明和审计折叠。准备链接、查看商品、购买成交是不同事件。不会用视觉绿色标签把缺证据的真实商品包装为已验证可买。

浏览器检查覆盖本机桌面实际布局和跳转，截图见 [候选看板](evidence/marketplace-handoff-v1-20261102/marketplace-board.png) 与 [活动页](evidence/marketplace-handoff-v1-20261102/activity.png)。包含窄屏 CSS 与系统减少动效规则，但本轮没有声称完成全部移动设备/读屏器矩阵验收。
