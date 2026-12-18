# 架构决策记录（ADR）

| 编号 | 标题 | 状态 |
| --- | --- | --- |
| [0001](0001-orchestrator-as-oac-llm.md) | 编排器以 OpenAI 兼容 LLM 端点接入 OpenAvatarChat | 已采纳 |
| [0002](0002-control-ws-vs-datachannel.md) | 控制事件走编排器 WebSocket，OAC DataChannel 只用于原生指令 | 已采纳 |
| [0003](0003-on-demand-vision-frames.md) | 视觉帧按需请求、授权门控、不持久化 | 已采纳 |
| [0004](0004-native-oac-first-host-network.md) | 先原生运行 OAC，容器化采用 host 网络 | 已采纳（容器路径已验证，镜像方案见 0009） |
| [0005](0005-adapter-side-interrupt-fix.md) | 在适配层修复打断后旧音频复活（EdgeTTS + LiteAvatar） | 已采纳 |
| [0006](0006-mock-providers.md) | LLM/VLM 默认 mock，可切换 OpenAI 兼容云服务 | 已采纳（本地 vLLM 已验证并用于线上对话） |
| [0007](0007-codex-cli-prototype-llm.md) | 原型阶段用 Codex CLI（`codex app-server`）作为 LLM/VLM | 已采纳（仅原型；首 token P50 约 4.8 s；线上对话已改用本地 vLLM，Codex 仍作 VLM） |
| [0008](0008-electron-desktop-shell.md) | 桌面端外壳由 Tauri 改为 Electron | 已采纳（真机未验证） |
| [0009](0009-oac-container-image.md) | 自建 OAC 容器镜像，依赖由已验证的原生 venv 生成哈希锁 | 已采纳（单机端到端已验证；FlashHead 镜像 target 见 0010） |
| [0010](0010-flashhead-photo-avatar-ditto.md) | 照片角色由 FlashHead Lite 引擎承载，整图默认用 Ditto 移动原图像素 | 已采纳（单路本机验证） |
| [0011](0011-realita-live-experience.md) | Realita 实时体验模式作为独立 GPU 服务接入整图通话 | 已采纳（体验模式，默认关闭；单路本机验证） |
| [0012](0012-ppt-presenter-skills.md) | PPT 讲解由大模型通过技能和工具决策，编排器按播放进度翻页 | 已采纳（本机 Electron + 本地 Qwen3 验证，Mac/Windows 真机未验证） |
| [0013](0013-sidebar-conversations-skill-library.md) | 桌面端侧边栏保存对话、继续对话时附带最近内容作为上下文；技能按 Codex 方式存为文件夹 | 已采纳（单元/集成测试与 Linux Electron 界面脚本验证，未做真实多轮记忆实测，Mac/Windows 真机未验证） |

格式：背景 → 决策 → 后果 → 备选方案。
