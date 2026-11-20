# ADR-0008：桌面端外壳由 Tauri 改为 Electron

- 状态：已采纳（Linux + Xvfb 下端到端验证；macOS / Windows 真机未验证）

## 背景

P4 原计划使用 Tauri v2 + React。实践中遇到两个问题：

- 本仓库开发环境（Ubuntu 服务器）没有 Rust 工具链，Tauri 外壳从未编译验证。
- Tauri 在 macOS 上使用系统 WKWebView，在 Windows 上使用 WebView2。本项目的核心能力全部依赖浏览器内核，包括 `getUserMedia`、WebRTC（与 fastrtc/aiortc 互通）和 MediaPipe 的 WebGL2 / WASM。WKWebView 与 Chromium 在这些能力上的行为差异，只能在真机上逐项排查。

开发者希望继续用 React + TypeScript，并要求界面参考 iPhone 相机。

## 决策

- 外壳改用 **Electron 45**（`electron/`，主进程与 preload 均为 TypeScript），渲染进程沿用原有的 Vite + React 代码，界面重写为相机风格。
- 打包使用 **electron-builder 26**：macOS 产出 dmg，Windows 产出 NSIS 安装程序；`appId` 保持 `com.digitalavatar.desktop`。
- 安全基线：
  - `contextIsolation`、`sandbox`、无 `nodeIntegration`；
  - 页面从自定义安全协议 `app://desktop` 加载，带 CSP 响应头，并拒绝路径穿越；
  - 禁止外部跳转与 `window.open`；
  - 只向本应用源授予摄像头/麦克风权限；
  - preload 只暴露平台信息与令牌存取。
- 访问令牌用 `safeStorage`（钥匙串 / DPAPI）加密保存；系统钥匙串不可用时只保存在内存中，绝不明文落盘。
- 编排器默认 CORS 源去掉 Tauri 的 `tauri://localhost`、`http(s)://tauri.localhost`，新增 `app://desktop`；开发用的 `http://localhost:1420`、`http://127.0.0.1:1420` 保留。
- 删除 `src-tauri/`，原实现可从提交 `57a0ff5` 恢复。

## 后果

- 三个平台使用同一个 Chromium 内核，WebRTC / MediaPipe / 媒体权限行为与 Linux 上的端到端测试一致。在本机 Xvfb 环境中已验证（详见 `apps/desktop/README.md`）：
  - 数字人视频播放；
  - 本地 MediaPipe（在 CSP 下运行）；
  - 经 Codex 的文字对话与打断；
  - 视觉授权与撤销；
  - 设备释放。
- 端到端测试发现并修复了 Chromium 相关问题：
  - 新版 Chromium 的 `scrollIntoView()` 返回 Promise。表达式体的 `useEffect` 会把它当作 cleanup 返回，React 随后调用它而崩溃，整个界面被卸载、会话被结束。现已把所有 effect 改为块体。
  - 没有 WebGL2 时 MediaPipe GPU delegate 创建失败。现已增加 CPU 回退，感知循环出错时会上报，不再静默失效。
- 代价：
  - 安装包更大：Linux 解包目录实测 274 MB，其中应用 asar 30 MB，其余为 Electron 运行时；dmg / nsis 压缩后的体积未测。Tauri 通常只有几 MB。
  - 内存占用更高。
  - 需要跟进 Electron 安全更新（约每 8 周一个大版本）。
- macOS 正式分发仍需 Developer ID 签名与公证，Windows 需要代码签名证书。CI 目前只产出 ad-hoc 签名 / 未签名的测试包。

## 备选方案

- **继续使用 Tauri**：体积小、内存低。但需要 Rust 工具链，WKWebView 下的 WebRTC / MediaPipe 兼容性也要在真机上单独验证。等核心链路稳定后，如果对体积敏感可以重新评估。
- **纯浏览器（PWA）**：无需安装。但无法使用系统钥匙串，摄像头权限与窗口行为受浏览器限制，也无法提供桌面级权限说明（如 macOS `Info.plist` 用途文案）。
