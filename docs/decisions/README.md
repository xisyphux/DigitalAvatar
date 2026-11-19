# 架构决策记录（ADR）

| 编号 | 标题 | 状态 |
| --- | --- | --- |
| [0001](0001-orchestrator-as-oac-llm.md) | 编排器以 OpenAI 兼容 LLM 端点接入 OpenAvatarChat | 已采纳 |
| [0002](0002-control-ws-vs-datachannel.md) | 控制事件走编排器 WebSocket，OAC DataChannel 只用于原生指令 | 已采纳 |
| [0003](0003-on-demand-vision-frames.md) | 视觉帧按需请求、授权门控、不持久化 | 已采纳 |
| [0004](0004-native-oac-first-host-network.md) | 先原生运行 OAC，容器化采用 host 网络 | 已采纳（容器路径未验证） |
| [0005](0005-adapter-side-interrupt-fix.md) | 在适配层修复打断后旧音频复活（EdgeTTS + LiteAvatar） | 已采纳 |
| [0006](0006-mock-providers.md) | LLM/VLM 默认 mock，可切换 OpenAI 兼容云服务 | 已采纳 |

格式：背景 → 决策 → 后果 → 备选方案。
