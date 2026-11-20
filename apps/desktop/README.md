# @da/desktop

DigitalAvatar 的 Windows/macOS 桌面客户端：Electron 45 外壳 + Vite/React/TypeScript 渲染进程，界面参考 iPhone 相机。选型原因见 [ADR-0008](../../docs/decisions/0008-electron-desktop-shell.md)。

> 状态：PoC。已在 Ubuntu + Xvfb（SwiftShader 软件 GL、Chromium 假摄像头/麦克风）下对接真实后端（编排器 + Codex LLM + OAC LiteAvatar）跑通端到端流程。**macOS / Windows 真机、真实摄像头、安装包与 CI 打包均未验证。**

## 界面

| 区域 | 内容 |
| --- | --- |
| 中央取景框 | 数字人视频（WebRTC）；未开始时显示占位提示 |
| 顶栏 | 左：状态胶囊（点击展开诊断面板）；中：通话计时 + “画面上传”标记；右：摄像头/麦克风隐私指示点、麦克风开关、对话记录、设置 |
| 模式条 | `语音`（不开摄像头）/ `手势`（本机 MediaPipe，画面不出本机）/ `视觉`（服务端请求时上传单帧给 VLM）。首次切到“视觉”会弹出授权确认，拒绝则保持原模式 |
| 底部 | 左：本地摄像头缩略图（可镜像）；中：快门键（开始 / 结束会话）；右：打断按钮 |
| 叠加层 | 实时字幕、性能 HUD（首 token / 总时长 / 中位数 / RTT）、手势提示、错误提示 |
| 对话记录 | 右侧面板；底部文本框可直接给数字人发文字（不依赖麦克风） |
| 设置 | 服务器地址与访问令牌、记住令牌、麦克风、显示选项（字幕 / HUD / 镜像）、诊断、版本信息 |

快捷键：`←` / `→` 切换模式，`空格` 打断，`Esc` 关闭弹窗 / 面板。

## 功能与数据流

- **会话**：`POST /v1/sessions` 创建，结束时 `DELETE /v1/sessions/{id}`；窗口关闭前也会尝试结束会话。
- **控制通道**（`src/lib/controlChannel.ts`）：WebSocket `ws_url?token=<会话 JWT>`。实现了以下行为：
  - `session.hello` / `session.welcome` 握手；
  - 断线续传：`resume_from_server_seq`，并重发未确认事件；
  - 心跳与指数退避重连；
  - 按 `SessionLimits` 对感知事件限流、合并。
- **数字人音视频**（`src/lib/webrtc.ts`）：非 trickle WebRTC，经编排器代理提交 offer。
  - 默认发送 64×64 黑色占位视频轨，**而不是**摄像头画面。fastrtc 只有在客户端发送视频轨时才回传数字人视频。
  - 重连时使用新的 `webrtc_id`：`{session_id}-{随机后缀}`。
- **数据通道**（`src/lib/oacChannel.ts`）：发送 `SendHumanText` / `Interrupt`，解析 OAC 的回显与信号。
- **打断**：同时发送 `control.interrupt`（WS）和 OAC `Interrupt`（数据通道）。
- **本地感知**：使用 `@da/perception-client`（MediaPipe Tasks Vision）。
  - 优先使用 GPU delegate，失败时自动回退 CPU，诊断面板显示“运行中（GPU/CPU）”。
  - 感知循环出错时停止，并把错误显示在界面上，不会静默失效。
  - 原始画面不会因本地感知而上传。
- **按需视觉**：只有在“视觉”模式（已授权）下，且收到 `vision.frame_request` 时，才抓取单帧 JPEG，并按 `frame_max_width` / `max_frame_bytes` 压缩后上传。离开“视觉”模式即撤销上传授权（`consent.update`）。
- **摄像头生命周期**：
  - 只有“手势 / 视觉”模式且会话进行中才打开摄像头；
  - 切到“语音”或结束会话立即释放设备，隐私指示点随之熄灭。

## 安全设计（`electron/`）

- 渲染进程开启 `contextIsolation`、`sandbox`，关闭 `nodeIntegration`，只通过 preload 暴露 `window.daDesktop`：平台信息 + 令牌存取。
- 页面从自定义协议 `app://desktop` 加载（安全上下文），并附带严格 CSP 响应头：
  - `script-src 'self' 'wasm-unsafe-eval'`；
  - `connect-src` 允许任意 http(s)/ws(s)，因为编排器地址由用户填写。
- 协议处理器拒绝路径穿越。
- 禁止跳转到外部页面和 `window.open`。
- 权限：只向本应用源授予摄像头/麦克风（macOS 上先走系统 TCC 授权），其余权限与设备访问一律拒绝。
- **令牌**：默认只保存在内存。勾选“记住令牌”后：
  - 用 Electron `safeStorage` 加密（macOS 钥匙串 / Windows DPAPI），写入 `userData` 下权限为 0600 的文件。
  - 系统钥匙串不可用时（例如 Linux 没有 secret service）**不落盘**，界面会给出提示。
  - 代码与安装包中不含任何令牌或云服务密钥。

## 开发

在仓库根目录：

```bash
npm ci
npm test            # 所有 workspace 的 vitest（含 electron/ 主进程逻辑测试）
npm run typecheck   # 渲染进程 + 主进程 + 测试三套 tsconfig
npm run build       # vite build + 编译 electron/ 到 dist-electron/
```

在本目录：

```bash
cp .env.example .env.local   # 可选：默认编排器地址、MediaPipe 模型 URL 前缀
npm run electron:dev         # Vite 开发服务器（127.0.0.1:1420）+ Electron 窗口，支持 HMR
npm run dev                  # 只在浏览器里调试渲染进程（无令牌钥匙串，记住令牌时退回 localStorage）
npm run build && npm start   # 以打包后的方式（app://desktop）运行
npm run dist                 # 为当前系统打安装包，输出到 release/（未签名）
```

- `predev` / `prebuild` / `electron:dev` 会把 `@mediapipe/tasks-vision` 的 wasm 复制到 `public/mediapipe/wasm/`（被 git 忽略），并随应用打包，运行时不从 CDN 加载 wasm。
- MediaPipe 模型（`.task`）默认在运行时从 `storage.googleapis.com` 下载；内网 / 离线环境设置 `VITE_MEDIAPIPE_MODEL_BASE` 指向自建镜像。
- 无图形界面的 Linux 上可用 Xvfb 调试。没有 setuid 的 `chrome-sandbox` 时（例如免 sudo 安装，Ubuntu 24.04 又限制了非特权 user namespace），Electron 需要 `--no-sandbox` 才能启动；这只限于本地调试，**不要**写进发布配置。没有 GPU/WebGL 时需加 `--enable-unsafe-swiftshader`，否则 MediaPipe 无法运行。

### 连接远程服务器（Mac/Windows → Ubuntu）

编排器侧需要以下配置：

- `DA_HOST=0.0.0.0`（默认）。
- `DA_PUBLIC_BASE_URL=http://<服务器局域网 IP>:8100`。**必须改**，否则返回的 `ws_url` 仍指向 `127.0.0.1`，控制通道连不上。
- `DA_CORS_ORIGINS` 中包含 `app://desktop`（默认已包含）。

已在本机用 `app://desktop` 源访问局域网 IP（`http://10.x.x.x:8100`）实测：REST、CORS 与带令牌的控制 WebSocket 均正常。跨机器的 WebRTC 媒体（UDP）未测。

明文 http/ws 只适用于开发局域网，跨网络需要 TLS 与 TURN，见[部署指南](../../docs/deployment.md)。

## 打包与 CI

- 配置：`electron-builder.yml`。
  - macOS 产出 dmg：hardened runtime + `build/entitlements.mac.plist`，`Info.plist` 带中英文摄像头 / 麦克风用途说明。
  - Windows 产出 NSIS 安装程序（可选安装目录、按用户安装）。
- `appId` 沿用 `com.digitalavatar.desktop`。
- 图标位于 `build/`（`icon.icns` / `icon.ico` / `icon.png`）。
- 只打包 `dist/`、`dist-electron/` 与 `package.json`：所有依赖已由 Vite 打包，不带 `node_modules`，也不带 source map。
- CI（`.github/workflows/desktop.yml`）：
  - ubuntu 上跑测试、类型检查、构建；
  - windows-latest 产出 nsis；
  - macos-latest 产出 dmg：Apple Silicon，使用 ad-hoc 签名并关闭 hardened runtime，仅供测试。
- macOS 的 ad-hoc 签名包从网络下载后会被 Gatekeeper 拦截，测试时需在“系统设置 → 隐私与安全性”中放行，或执行 `xattr -dr com.apple.quarantine /Applications/DigitalAvatar.app`。
- 每次重新签名后，系统可能重新询问摄像头 / 麦克风权限。
- 正式分发需要 Developer ID 签名 + 公证（macOS），以及代码签名证书（Windows）。目前均未配置。

## 已知限制

- 端到端只在 Linux + Xvfb + SwiftShader + 假媒体设备下验证。以下均未测：
  - macOS / Windows 真机；
  - 真实摄像头与麦克风；
  - 系统权限弹窗；
  - 安装包安装与升级；
  - CI 中的打包作业。
- 手势 / 姿态阈值为启发式取值，需要用真实数据调参。
- `SessionController` 与 React 组件没有单元测试，靠端到端脚本覆盖；纯逻辑模块（`src/lib`、`electron/` 中的安全与令牌逻辑）有单元测试。
- 原 Tauri 外壳已删除，如需对比可从提交 `57a0ff5` 恢复。
