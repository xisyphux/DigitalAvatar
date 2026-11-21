# DigitalAvatar 交接给 Claude

记录于 2026-11-21。当前工作目录为 `/home/ubuntu/Project/DigitalAvatar`。先读 [AGENTS.md](AGENTS.md) 和 [README.md](README.md)。

## 接手时最重要的事

1. 最新「整图渲染」已经在 Ubuntu 容器部署，并在 Linux Electron 通过真实 WebRTC 验证。接手时仓库的 `main` 与本地 `origin/main` 均停在 `6969c16`（分层画作渲染）。整图功能还在这份工作区的 26 个已修改文件里，未提交。优先让 Claude 打开**同一工作区**。如果在 Mac 或另一个克隆接手，要先同步这些变更，仅拉取这个提交会缺少整图功能。
2. 用户最新要求以**整张原图直接进模型、整幅生成视频出画**为准，取代了此前的按脸优先取景和局部覆盖。现在保留原始构图和长宽比，画面沿窗口的一轴贴边，另一轴多出的空间留空。模型画布与原图比例不同时，自动取容纳整张图的最大等比尺寸，居中补边，播放时排除补边。
3. 下一项优先验证是新版 **macOS Electron 真机**。在同一照片上看左上角实际模式、说话时整个画面的表现和麦克风/音频链路。已有服务器处于就绪状态，先复现和查日志，再决定是否改代码或部署。

## 项目和当前行为

- Windows/macOS Electron 客户端管理相册、设备权限和播放。相册照片及轮播设置保存在本地，照片通话经确认才上传所选原图的编码副本。FastAPI 编排器负责会话、权限、LLM 路由及信令。OpenAvatarChat（OAC）承载 ASR/TTS 和渲染，实时音视频走 WebRTC。
- 相册内标记为「可对话角色」的照片默认选择「整图渲染」。旧图片的画作设置仍可在主动选择「画作口型」后使用。该选项可额外开启「分层头肩动作」，仅在识别条件满足时启用。明确肯定、否定、澄清分别触发点头、轻摇头、侧倾，实际播放音频后触发一次，打断会停止动作。普通叙述只动口型。
- 当前 FlashHead Lite 配置使用 `512×512`。竖图 `500×745` 的有效内容为 `344×512`，横图 `900×500` 为 `512×284`。整图生成会重绘身体与背景像素，样片可见背景细节变化。矩形推理离线可运行，部分面部纹理更完整，示例的口型开合幅度变小、背景帧间变化略增，当前部署仍使用方形配置。
- 画作口型把音频驱动的嘴眼动画叠到原图上。分层选项自动估计人物、头发、披纱前景和固定背景补边。五张画实测三张通过，两张侧身像因双肩投影过近回退普通画作口型。低对比度边缘对 JPEG 转码敏感。

## 代码入口

| 位置 | 内容 |
| --- | --- |
| [客户端说明](apps/desktop/README.md#电子相册) | 相册导入、选图、轮播、模式选择与连接诊断 |
| [App.tsx](apps/desktop/src/ui/App.tsx)、[album.ts](apps/desktop/src/lib/album.ts) | 旧照片默认整图，按照片保存新的显式选择，诊断显示实际模式 |
| [api.ts](apps/desktop/src/lib/api.ts)、[sessionController.ts](apps/desktop/src/lib/sessionController.ts) | 上传完整照片，整图会话请求 `PUT /v1/sessions/{id}/avatar/portrait?layout=whole_scene` |
| [Session API](services/orchestrator/da_orchestrator/api.py)、[signaling.py](services/avatar-adapter/da_avatar_adapter/signaling.py) | 暂存本次照片，按 offer 校验并转发整图映射，重连重新对应当前会话 |
| [session_portraits.py](services/avatar-adapter/oac_handlers/da_bridge/session_portraits.py)、[flashhead_portrait_framing.py](services/avatar-adapter/oac_handlers/da_bridge/flashhead_portrait_framing.py) | 校正 EXIF、读取运行时画布宽高、等比容纳及边缘延展，以精确画布尺寸的 PNG 传给上游，整图路径跳过人脸检测与取景 |
| [webrtc.ts](apps/desktop/src/lib/webrtc.ts)、[portraitCrop.ts](apps/desktop/src/lib/portraitCrop.ts)、[AlbumPhotoStage.tsx](apps/desktop/src/ui/AlbumPhotoStage.tsx) | 解析明确的 `portrait_renderer: "whole_scene"` 和只含 `crop`、`source` 的映射，按 `source` 去补边，从首个可播放帧连续显示整幅视频 |
| [painting_portrait.py](services/avatar-adapter/oac_handlers/da_bridge/painting_portrait.py)、[painting_layers.py](services/avatar-adapter/oac_handlers/da_bridge/painting_layers.py)、[paintingCompositor.ts](apps/desktop/src/lib/paintingCompositor.ts)、[portraitMotion.ts](apps/desktop/src/lib/portraitMotion.ts) | 显式画作模式的关键点、抠图、合成及语义动作 |
| [协议](docs/architecture/protocol.md)、[部署](docs/deployment.md)、[基准](docs/benchmarks/container-stack.md#flashhead-lite-整图出画与比例对照) | 字段、运行命令、样本、尺寸和实测限制 |

旧桌面客户端仍可能发送 `layout=scene`，那条路径会复核人脸并用局部覆层。新版整图必须收到明确的整图映射和确认。遇到旧服务端或无效映射时，通过报错或诊断定位版本问题。

## 部署与可复现环境

- 交接时 `/readyz` 返回 `ok`，引擎 HTTP 200，会话 `0/1`。容器 `digital-avatar-oac-1`（`da-oac:flashhead-dev`）和 `digital-avatar-orchestrator-1`（`da-orchestrator:dev-codex`）均健康。
- 主机有两张 RTX 5090，驱动 `595.99.02`。实际容器绑定主机 GPU1，隔离推理对照用 GPU0。基准使用 CUDA 12.8 和 Torch 2.8.0+cu128。仓库测试虚拟环境为 Python 3.12.3，上游 OAC 测试虚拟环境为 Python 3.11.15，Node 为 22.23.5。
- 上游 OpenAvatarChat 当前为 `8b7b3b4`，以 [上游锁文件](third_party/LOCK.json) 为准。依赖由 [uv.lock](uv.lock)、[package-lock.json](package-lock.json) 和 [FlashHead 容器锁文件](deploy/docker/oac/requirements.flashhead.lock.txt) 固定。
- 配置键查 [deploy/.env.example](deploy/.env.example)。实际环境中的令牌、API 密钥和访问地址从本机配置读取并在交接时脱敏。播报音色、语速、音高及逗号断句可用 `DA_TTS_VOICE`、`DA_TTS_RATE`、`DA_TTS_PITCH`、`DA_TTS_SPLIT_ON_COMMAS` 调整。

只读检查命令

```bash
git status --short --branch
git log -5 --oneline
./simple_run.py status --json
./simple_run.py logs oac --since 10m -n 120
./simple_run.py logs orchestrator --since 10m -n 120
```

整图路径在 OAC 日志中会出现 `layout=whole_scene` 和 `FlashHead whole scene input=... canvas=... content=...`。如确实需要发布后续服务端变更，先检查活动会话，再按部署文档构建并重建 OAC 与编排器。避免中断用户通话，保留工作区和当前部署。

## 已验证的范围

交接时重新执行并通过

```bash
npm test
npm run typecheck
.venv/bin/pytest -q
third_party/OpenAvatarChat/.venv/bin/python -m pytest services/avatar-adapter/oac_tests -q -p no:cacheprovider
git diff --check
```

前端工作区共 213 项，项目 Python 215 项，OAC 111 项。Python 仅报依赖弃用提示。上一轮另通过了桌面打包前构建、Ruff 和项目文档中的 mypy。Linux Electron/Xvfb 使用隔离 OAC、真实 WebRTC、模拟 LLM 和真实 Edge TTS，验证横图、竖图、语音播放时整幅视频持续可见。部署后实测《蒙娜丽莎》收到明确整图应答、512×512 视频、25 FPS 空闲帧率，测试会话已清理。**新版 macOS 真机、跨机真实麦克风和弱网仍待验证。**

可按 [容器基准](docs/benchmarks/container-stack.md) 和 [WebRTC 脚本](services/avatar-adapter/bench/rtc_bench.py) 重测。图像对照样片位于本机 `/home/ubuntu/.codex/visualizations/2026/11/21/whole-scene/whole-image-aspect-comparison.mp4`。左为原画，中为当前方形画布，右为实验矩形画布。同主机的临时记录可查 `/tmp/da-whole-scene-e2e/smoke-speech.log` 和 `/tmp/da-whole-scene-e2e/production-mona.log`。

## 建议接手顺序

1. 在 Ubuntu 确认工作区改动和健康状态，在 Mac 同步最新代码。已安装依赖时可从仓库根目录执行 `npm run build -w apps/desktop && npm start -w apps/desktop`。初次运行先 `npm ci`。按 [远程连接说明](apps/desktop/README.md#连接远程服务器macwindows--ubuntu) 配置 Mac 可达的编排器地址。
2. 用《蒙娜丽莎》和一张横图复测。在左上角确认「整图渲染」。分别检查安静和回复播放时的画面，使用文本发一轮，再用真实麦克风发一轮。记录构图是否完整、口型是否可见、背景变化和是否有音频。若出现异常，记录时间、HUD 和对应日志。
3. 若 Mac 仍出现局部叠加，先查请求路径和客户端构建版本。若显示「Failed to fetch」，先检查 Mac 能否访问编排器、`DA_PUBLIC_BASE_URL` 是否返回 Mac 可达地址和 CORS 是否允许实际 Electron 页面源。若画面正常而说话无响应，先区分客户端的真实麦克风采集、ASR 与 TTS/WebRTC 回传，使用同一通话的文本回复帮助定位。
