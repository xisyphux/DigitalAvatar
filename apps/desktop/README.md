# @da/desktop

DigitalAvatar 的 Windows/macOS 桌面客户端：Vite + React + TypeScript 前端，外壳为 Tauri v2。

> 状态：PoC。单元测试覆盖 `src/lib` 中的纯逻辑；真实摄像头/MediaPipe、与 OpenAvatarChat 的 WebRTC 链路以及 Tauri 打包尚未在本仓库环境中验证。

## 功能

- **设置**：orchestrator 地址与客户端访问令牌由用户在界面中填写；令牌默认只保存在内存，勾选“在本机记住令牌”才写入 localStorage。代码与配置中不包含任何令牌。
- **会话**：`POST /v1/sessions` 创建会话，结束时 `DELETE /v1/sessions/{id}`。
- **控制通道**（`src/lib/controlChannel.ts`）：WebSocket `ws_url?token=...`；`session.hello`/`session.welcome`、断线续传（`resume_from_server_seq` + 未确认事件重发）、心跳、指数退避重连、按 `SessionLimits` 对感知事件限流/合并。
- **数字人音视频**（`src/lib/webrtc.ts`）：非 trickle WebRTC，向 `avatar.offer_url` 提交 offer；麦克风音轨 + 视频轨。默认（`send_camera_video=false`）发送 64×64 黑色占位视频轨而**不是**摄像头画面——OpenAvatarChat/fastrtc 仅在客户端发送视频轨时才回传数字人视频。重连时使用 `{session_id}-{随机后缀}` 作为新的 `webrtc_id`。
- **数据通道**（`src/lib/oacChannel.ts`）：`SendHumanText`、`Interrupt`，解析 `EchoHumanText`/`EchoAvatarText`/`ChatSignal`，忽略 fastrtc 日志消息。
- **动作触发**：收到 `avatar.trigger` 且未过期时，把触发令牌作为文本发给数字人；转写面板隐藏令牌回显，改为显示系统提示（如“检测到挥手”）。
- **打断**：同时发送 `control.interrupt`（WebSocket）和 OAC `Interrupt`（数据通道）。
- **授权**：摄像头上传（供 VLM）与麦克风开关通过 `consent.update` 同步。摄像头预览只在本地显示；仅当收到 `vision.frame_request` 且已授权上传时才抓取单帧 JPEG，并按 `frame_max_width`、`max_frame_bytes` 压缩。
- **本地感知**：`@da/perception-client`（MediaPipe Tasks Vision）在本地摄像头画面上识别手势/姿态/在场人数，以 `perception.*` 事件上报；该功能需要摄像头权限，但与上传授权无关，原始画面不会因此上传。
- 转写面板、连接状态、延迟（`assistant.turn` 各阶段）和文本输入框（无语音时测试用）。

## 开发

在仓库根目录：

```bash
npm ci
npm test            # 所有 workspace 的 vitest
npm run typecheck
npm run build       # 含本应用的 vite build（不运行 tauri build）
```

在本目录：

```bash
cp .env.example .env.local   # 可选：默认 orchestrator 地址、MediaPipe 模型 URL 前缀
npm run dev                  # http://localhost:1420（浏览器调试）
npm run tauri dev            # 需要 Rust 工具链
npm run tauri build          # 生成安装包（未签名）
```

- `predev`/`prebuild` 会把 `@mediapipe/tasks-vision` 的 wasm 文件复制到 `public/mediapipe/wasm/`（已被 git 忽略），运行时不依赖 CDN 加载 wasm。
- MediaPipe 模型（`.task`）默认从 Google 官方存储地址下载；内网/离线部署时设置 `VITE_MEDIAPIPE_MODEL_BASE` 指向自建镜像。
- 图标由 `app-icon.png` 生成：`npm run tauri icon app-icon.png`（输出到 `src-tauri/icons/`，已删除移动端图标）。

## Tauri 配置要点

- `src-tauri/tauri.conf.json`：CSP 允许 `https:`/`wss:` 以及本机 `localhost`/`127.0.0.1` 的 http/ws（开发用 orchestrator）。若生产环境使用非 TLS 的远程地址，需要相应修改 `connect-src`。
- `src-tauri/Info.plist`：摄像头/麦克风用途说明（中英文）；`src-tauri/Entitlements.plist`：hardened runtime 下的摄像头/麦克风权限。
- `capabilities/default.json` 仅启用 `core:default`，前端不使用任何 Tauri 插件或文件系统权限。
- CI：`.github/workflows/desktop.yml` 在 ubuntu 上跑测试/类型检查/构建，并在 windows-latest、macos-latest 上用 `tauri-apps/tauri-action` 构建未签名安装包。

## 已知限制

- 本仓库环境没有 Rust 工具链，Tauri 外壳未编译验证，也未提交 `Cargo.lock`。
- macOS WKWebView 中 `getUserMedia` 的行为依赖系统版本与权限提示，需要在真机验证。
- 手势/姿态检测阈值为启发式取值，需要用真实数据调参。
- `SessionController` 与 UI 胶水代码没有单元测试，只覆盖了其依赖的纯模块。
