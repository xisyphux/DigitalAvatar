# @da/desktop

DigitalAvatar 的 Windows/macOS 桌面客户端：Electron 45 外壳 + Vite/React/TypeScript 渲染进程，界面参考 iPhone 相机。选型原因见 [ADR-0008](../../docs/decisions/0008-electron-desktop-shell.md)。

> 状态：PoC。已在 Ubuntu + Xvfb（SwiftShader 软件 GL、Chromium 假摄像头/麦克风）下对接真实后端（编排器 + Codex LLM + OAC LiteAvatar）跑通端到端流程。**macOS / Windows 真机、真实摄像头、安装包与 CI 打包均未验证。**

## 界面

| 区域 | 内容 |
| --- | --- |
| 左侧边栏 | 可收起为图标栏（状态保存在本机）。从上到下：新对话、搜索对话；工具：对话记录、技能（显示已启用数量）、相册；已保存的对话（按置顶 / 今天 / 昨天 / 前 7 天 / 前 30 天 / 月份 / 年份分组）；底部「设置」显示当前服务器地址。全屏展示照片时隐藏 |
| 中央取景框 | 数字人视频（WebRTC）；未开始时显示占位提示 |
| 顶栏 | 左：状态胶囊（点击展开诊断面板）；中：通话计时 + “画面上传”标记；右：摄像头/麦克风隐私指示点 |
| 模式条 | `语音`（不开摄像头）/ `手势`（本机 MediaPipe，画面不出本机）/ `视觉`（服务端请求时上传单帧给 VLM）。首次切到“视觉”会弹出授权确认，拒绝则保持原模式 |
| 底部 | 左：麦克风开关（摄像头开启时显示本地预览，可镜像，角标为麦克风状态）；中：快门键（开始 / 结束会话）；右：打断按钮 |
| 叠加层 | 实时字幕、性能 HUD（首 token / 总时长 / 中位数 / RTT / 口型同步 / 抖动缓冲，见[性能 HUD](#性能-hud)）、手势提示、错误提示 |
| 搜索对话 | 紧挨侧边栏弹出的浮动面板：未输入时按日期列出全部对话，输入后按标题和内容搜索并高亮匹配片段，回车打开第一个结果 |
| 对话记录 | 紧挨侧边栏弹出的浮动面板（技能、相册、设置同样如此），标题为当前对话名称；显示该对话已保存的内容和本次通话的实时记录。底部文本框可直接给数字人发文字（不依赖麦克风） |
| 设置 | 服务器地址与访问令牌、记住令牌、麦克风、显示选项（字幕 / HUD / 镜像）、对话数据（删除全部对话）、诊断、版本信息 |

快捷键：`←` / `→` 切换模式，`空格` 打断，`Esc` 关闭弹窗 / 面板，`⌘/Ctrl+K` 搜索对话，`⌘/Ctrl+Shift+S` 收起 / 展开侧边栏，`⌘/Ctrl+Shift+O` 新对话。

### 对话保存（侧边栏）

逻辑与 ChatGPT 的聊天记录一致：

- 「新对话」不带任何上下文。第一句对话出现后，它自动出现在侧边栏，标题取第一句用户发言（最多 24 字），可以重命名。
- 一个对话可以跨多次通话：通话中把已说完的用户发言和数字人回复（不含系统提示）逐条存进当前对话；通话结束时，被打断的回复也按已播出的文字保存。
- 在侧边栏点选一个对话会打开它的对话记录。**再按快门开始通话，即接着这个对话聊**：客户端把该对话最近的内容（最多约 16000 字、200 条）随 `POST /v1/sessions` 的 `history` 发给编排器，编排器把其中最新的 `DA_HISTORY_CONTEXT_CHARS`（默认 6000 字）放在每轮 LLM 请求的实时对话之前（协议 1.3，见[协议文档](../../docs/architecture/protocol.md)）。
- 每个对话的「…」菜单：重命名（也可双击标题）、置顶 / 取消置顶、删除（需确认）。「搜索对话」与其他入口一样打开侧边栏旁的面板，按标题和内容搜索。
- 通话中不能切换或新建对话，也不能删除正在录入的对话。

对话只保存在本机：渲染进程的 IndexedDB（Electron 位于 `userData` 目录），不会上传到任何云端；只有选中对话再开始通话时，其最近内容才会作为上下文发送给你配置的编排器。设置 →「对话」可删除全部对话。

### 电子相册

打开侧边栏的相册可导入本地 JPEG、PNG 或 WebP，选择当前照片，并设置轮播间隔。默认每 5 分钟切换一张。相册保存于当前客户端的 IndexedDB，可在空闲时全屏展示，打开相册或通话时暂停轮播。

给授权照片打开「可对话角色」，然后从展示页发起会话。相册和通话都按原宽高比完整显示画面，等比放大或缩小，直到画面的宽或高贴住窗口边缘。

确认会话后，客户端将整张照片重新编码为 JPEG，长边最多 2048 像素。如果超过 5 MiB，会降至最多 1024 像素后再编码。上传内容只保留在本次会话的服务端内存中。

照片通话默认使用「整图渲染」。服务端把照片等比放进模型画布，用 FlashHead Lite 生成整幅画面。客户端移除模型补边并按原宽高比显示视频。旧版相册照片也采用此默认值。相册还提供服务端默认角色入口。 [FlashHead Lite 部署说明](../../docs/deployment.md#flashhead-lite可选)

也可在确认框或照片卡片选择「画作口型」，选择按照片保存。此模式由回复音频驱动嘴部开合和眨眼，使用相册原图显示其余部分。选定后可在照片卡片添加「人脸位置提示」。如果服务器未提供可用的画作动画区域，继续显示原画和播放语音。

「画作口型」可按照片选用「分层头肩动作」，默认关闭。识别通过后，人物头发、披纱和嘴眼随头肩微动，背景保持静止。客户端根据回复开头的肯定、否定或澄清语句，在实际播放时做一次点头、轻摇头或侧倾。普通陈述继续使用口型，没有头肩动作。分层素材不可用或客户端缺少可用的 WebGL 时，通话仍使用普通画作口型。

确认框的「声音」可按照片选择音色、语速和音高，点「试听」会请求服务端用所选声音读一句固定示例。默认「自动」：人物照片使用服务端默认音色，识别为动物的照片使用更活泼的音色。选择在开始通话时与渲染方式一起保存到本机相册，不影响没有照片的默认角色。服务端尚未更新时试听会提示升级，通话仍使用默认声音。

通话中点击左上角状态可查看麦克风采集状态和本次相册通话实际使用的渲染方式。显示「未采集到麦克风」时，检查系统麦克风权限，也可通过对话记录发送文字测试数字人回复。

选择「整图渲染」时，可为本次通话选一个预先生成的 Realita 动作片段。通话空档点「播放动作片段」，开始回复时自动切回对话画面。片段静音并在本机播放。格式要求和生成流程见[双模型原型](../../docs/benchmarks/ditto-realita-poc.md)。

服务端开启 [Realita 实时体验模式](../../docs/realita-live.md) 后，整图通话左上角显示动作按钮（抬手、眨眼等），由服务端实时生成，约 2 秒后生效。也可以直接说“把手抬起来”“眨眨眼”。按钮列表来自服务端，服务未就绪时不显示。

### 技能库

技能的保存方式与 Codex 相同：每个技能是一个文件夹，里面是采用 Agent Skills 格式的 `SKILL.md`（开头 `---` 之间写 `name` 和 `description`，下面写正文）。

- 位置：Electron 为 `<userData>/skills/<name>/SKILL.md`（macOS 即 `~/Library/Application Support/<应用名>/skills/`），文件夹名就是 `name`。技能面板的文件夹按钮可在访达 / 资源管理器中打开它；手工放进去的技能文件夹在下次打开技能面板时出现，默认启用。浏览器开发版（`npm run dev`）保存在 `localStorage`。
- 哪些技能被关闭记录在 `<userData>/skills-config.json`（类似 Codex 的 `[[skills.config]] enabled = false`），每个技能单独开关，最多同时启用 8 个。
- 编辑采用显式保存：「新建技能」「导入 SKILL.md…」或点已有技能进入编辑，点「保存」时才校验并写盘；格式错误或 `name` 与其他技能重名时不能保存。修改 `name` 等于重命名文件夹，文件夹里的其他文件会保留。草稿在关闭面板后仍保留，直到保存或「放弃更改」。「删除」会删除整个技能文件夹（需确认）。
- 启用的技能（按名称排序）在每次通话时通过 `skill.sync` 发给编排器，大模型根据 `description` 判断何时使用。
- 首次启动时，旧版本保存的单个技能（`localStorage` 的 `da.desktop.skills`）会迁移进技能库；没有旧技能则放入 `present-ppt` 模板。之后清空技能库不会再自动添加。

### PPT 讲解（技能）

1. 点侧边栏的「技能」，打开 `present-ppt`（或新建一个技能）进入编辑。
2. 正文里写上 PPT 的完整路径即可，例如 `PPT 文件位置：/Users/me/Downloads/汇报.pptx`。也可以点「插入 PPT 文件…」选择文件，面板会自动填入路径。支持 `~/`、Windows 路径和 `file://` 链接，只支持 `.pptx`。正文中的其他要求（例如“附录不讲”“每页不超过 4 句”）会交给大模型。点「保存」。
3. 开始对话后，点「开始讲解」，或直接说“讲解一下这份 PPT”。大模型会调用工具打开文件：客户端读取本地文件并上传给编排器，然后逐页讲解。
4. 讲解时，左侧显示当前页（页码、状态、上一页 / 暂停或继续 / 下一页 / 结束），数字人移到右侧，字幕显示在数字人下方。键盘 PageUp / PageDown 翻页。讲解中直接提问会暂停讲解，说“继续”接着讲。
5. 要限定时长，直接说“请用5分钟介绍这个PPT”（也可以写在技能正文里）。大模型按时长挑选要讲的页，编排器控制每页讲多少；页面标题栏显示剩余时间，讲完后显示“用时 / 限时”。提问、回答和暂停不计时。讲解中说“剩下的用两分钟讲完”可以重设剩余时间。

技能文档只保存在本机，关闭的技能不会发送。客户端只读取**已启用技能里写明的** `.pptx` 路径，即使服务端或大模型要求其他路径也会拒绝。Electron 主进程只读取绝对路径下的常规 `.pptx` 文件，上限 200 MiB。浏览器版（`npm run dev`）不能读取本地文件。

#### Webex 会议提问与自动续讲

在 Mac 上准备 BlackHole 2ch 和 BlackHole 16ch 两个设备。在「设置 → Webex 会议音频」启用该模式。如未列出设备，先点「授权并刷新音频设备」。开始数字人对话前，分别选择两条音频路径。

| 音频方向 | Webex App → 设置 → 音频 | DigitalAvatar → 设置 → Webex 会议音频 |
| --- | --- | --- |
| 参会者提问 | 扬声器选 BlackHole 2ch | Webex 提问输入选 BlackHole 2ch |
| 数字人回复 | 麦克风选 BlackHole 16ch | 数字人回答输出选 BlackHole 16ch |

共享桌面时关闭 Webex 的「包含电脑声音」，保持 Webex 麦克风开启。数字人口播和有声音轨的 PPT 插播都通过选定的回答输出送回会议。要在 Mac 上监听参会者，可以在「音频 MIDI 设置」中把耳机和 BlackHole 2ch 组成多输出设备，并将它设为 Webex 扬声器。客户端会在会话内锁定这组设备。设备断开时结束或阻止该路由，避免把会议音频意外切回系统默认设备。设备 ID 只保存在本机。

此模式需要支持协议 1.8 的编排器与更新后的 OpenAvatarChat 适配器。语音提问打断 PPT 后，编排器等待这次回答的音频正常结束，再自动续讲。被打断的页从该页重讲，已讲完的页进入下一页。手动暂停、跳页或结束时取消待续讲。答复取消或播放失败时，可以点「继续」手动恢复。

#### AKOOL Live Camera 官网演示

1. 在桌面版导入 [AKOOL 示例技能](examples/present-akool-live-camera/SKILL.md)，或在现有 PPT 技能正文中添加一行 `PPT 网页：4 akool-live-camera 自动讲解`。将示例中空白的「PPT 文件位置」填为自己的本机 .pptx 完整路径。按示例讲解第 3–5 页时，请选用至少五页的演示稿。
2. 确认桌面端所在的电脑已安装 Google Chrome。启用技能并开始会话，说「请用 AKOOL 官网 Skill 依次讲解第 3、4、5 页」，或说「只打开并自动浏览 AKOOL 官网」。进入第 4 页时，桌面端在专用 Chrome 窗口打开 [AKOOL Live Camera 官网](https://main.akool.com/live-camera)，数字人继续播报。讲到各功能时，网页自动滚动并高亮对应区域。播完后关闭演示窗口，将 DigitalAvatar 切回前台，并继续讲解范围内的下一页。
3. 暂停、结束或跳离网页页时恢复 PPT。缺少 Chrome、官网打开失败或读取失败时，改用幻灯片正文和备注继续讲解。

演示窗口用独立的临时 Chrome 配置，固定请求 AKOOL 的英文产品页。数字人的讲解语言由会话决定。Chrome 安装在非常规路径时，可在启动桌面端前设置 `DA_PRESENTATION_CHROME_PATH` 为 Chrome 可执行文件的绝对路径。在 Webex 中共享显示两个窗口的屏幕，让观众看到 PPT 与 Chrome 的切换。

复用时可导入 [网页自动浏览 Skill 模板](examples/browse-website/SKILL.md)，填入本机 PPT 完整路径和 `PPT 网页：<页码> <站点 ID> 自动讲解`。页码从 1 开始。当前登记的站点 ID 为 `akool-live-camera`。桌面端从专用 Chrome 窗口读取公开产品段落，向编排器发送少量纯文本。网页自动讲解需要支持协议 1.7 的桌面客户端和编排器。简式指令 `PPT 网页：4 akool-live-camera` 只展示网页，讲稿来自幻灯片正文和备注。

#### 讲解时预览案例官网

在启用的本地 Skill 中填入对应的 PPT 完整路径，再为需要展示官网的页面填写预览顺序。第 6、7 页的配置如下。

```text
PPT 预览：6 qualcomm-ces sunfeast livex-ai coca-cola
PPT 预览：7 heybondio hand-talk w3c-sign-languages
```

每页填写一条指令，站点使用已登记的 ID。讲解开始后先显示 PPT，然后用专用 Chrome 窗口预览各站，最后切回 PPT。暂停、翻页或开始播放该页的本地 MP4 时会关闭预览。站点加载较慢时继续讲解。预览指令保留在客户端，讲稿由幻灯片正文和备注提供。

#### PPT 本地 MP4 插播

在一个已启用的技能正文里填入本机 PPT 路径，再为每个需要插播的页码添加一行视频路径。例如：

```text
PPT 文件位置：~/Documents/汇报.pptx
PPT 视频：2 ~/Documents/功能演示.mp4
PPT 视频：3 有声 ~/Documents/对话演示.mp4
```

页码从 1 开始，视频使用绝对路径或 `~/`。一个技能只绑定一份 PPT，同一页只绑定一个视频。桌面端在该页讲解结束后插播视频，默认静音。在页码和路径之间加上 `有声` 即可播放视频音轨。如果系统阻止有声自动播放，可以在播放等待时间内点击「播放有声视频」。播放结束或失败后继续翻页。在同一页同时配置官网和视频时，讲解期间展示官网，讲完后插播视频。暂停、翻页或结束讲解会停止当前视频。

该功能需要支持本地视频插播的桌面客户端与编排器。建议使用 H.264 编码的 MP4，文件大小上限为 512 MiB，每段视频的播放等待上限为 180 秒，在限时讲解中也受剩余时间约束。视频文件及路径保存在本机。编排器只接收对应页码和播放状态。

### 性能 HUD

在设置中打开 HUD，会话进行时才会显示和采样。

| 行 | 含义 |
| --- | --- |
| 相册渲染 | 本次连接实际使用的整图渲染、画作口型、画作口型 · 头肩动作或仅语音 |
| 首 token · 总计 | 当前或上一轮的首 token 时延与整轮时长（编排器 `assistant.turn` 事件） |
| 中位数 · RTT | 最近几轮首 token 的中位数；控制通道的往返时延 |
| 轨道估计 ±N ms (n=) · 未校准 · 播放时间估计差 | 视频口型相对独立音轨采样的相关性估计，正值表示画面晚于该采样；不是扬声器实测。“播放时间估计差”取自 `estimatedPlayoutTimestamp`（视频 − 音频），同样不能直接用来判断实际音画同步 |
| 缓冲 音/视 · 关键帧 · 丢帧 | getStats 中音频、视频的抖动缓冲时延，以及已解码关键帧数和丢帧数 |
| 视频 · 解码 · 冻结 | WebRTC 接收端报告的分辨率、帧率、累计解码帧数和冻结次数 |

“轨道估计”的方法（[src/lib/avSync.ts](src/lib/avSync.ts)）：

- 视频：用 `requestVideoFrameCallback` 截取嘴部区域，按帧的预计显示时间记录它与闭嘴参考图的差异。默认嘴部框适配 890×1920 的 LiteAvatar 示例形象。FlashHead 的方形画面显示“—”，WebRTC 缓冲诊断仍可用。
- 音频：用独立 AudioContext 分支采样接收音轨的音量包络。它不经过播放器的实际音频输出路径，不能用这个 AudioContext 的输出时延校正扬声器时间。
- 每 2 s 对最近 8 s 的两条序列做一次互相关，HUD 显示最近 5 次结果的中位数。
- 有效语音占比不足 20%、相关系数低于 0.3、或者采样存在超过 160 ms 的缺口时，显示“—”并清除旧估计。视频静止/停止更新不能被显示成“同步”。

这个值未经过声学/屏幕标定，**0 ms 不等于实际同步，也不能用它设置固定音频补偿**。发生声音先到时，记录“缓冲 音/视”、丢帧/关键帧数、音频设备（内置/有线/蓝牙）以及一次实际播放素材。不要将私密对话或摄像头画面用于复现。

Mac 集成浏览器的三轮预录语音复测与独立 Electron 客户端尚未覆盖的项目，见[语音多轮报告](../../docs/benchmarks/voice-multiturn.md#5-mac-播放链路复核)。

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

- 渲染进程开启 `contextIsolation`、`sandbox`，关闭 `nodeIntegration`，只通过 preload 暴露 `window.daDesktop`：平台信息、令牌存取、技能库读写（主进程只接受符合 `^[a-z0-9][a-z0-9-]{0,63}$` 的技能名，路径固定在 `<userData>/skills/` 下，单个 `SKILL.md` ≤ 64 KiB，不覆盖其他技能），以及为 PPT 讲解读取 `.pptx` 文件（路径须写在已启用的技能里，由主进程再校验扩展名、文件类型和大小）。
- 页面从自定义协议 `app://desktop` 加载（安全上下文），并附带严格 CSP 响应头：
  - `script-src 'self' 'wasm-unsafe-eval'`；
  - `connect-src` 允许任意 http(s)/ws(s)，因为编排器地址由用户填写。
- 协议处理器拒绝路径穿越。
- 禁止跳转到外部页面和 `window.open`。
- 权限：只向本应用源授予摄像头/麦克风（macOS 上先走系统 TCC 授权）。Webex 音频模式的扬声器选择仅允许受信任的主框架。设备授权本身不开始采集。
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
- `DA_CORS_ORIGINS` 中包含 `app://desktop`（默认已包含）。用 `npm run electron:dev` 时页面源是 `http://127.0.0.1:1420`，需追加 `http://127.0.0.1:1420,http://localhost:1420` 并重启编排器；`npm run build && npm start` 使用 `app://desktop`，不需要追加。

Mac 上的最短步骤（需要 Node ≥ 22.12、git 和 Python 3.9+，macOS 自带的 `python3` 即可）：

```bash
git clone git@github.com:xisyphux/DigitalAvatar.git && cd DigitalAvatar
./simple_run.py client --server http://<服务器局域网 IP>:8100
```

以后只需 `./simple_run.py client`（服务器地址已记在 `apps/desktop/.env.local`），加 `--pull` 先拉取最新代码。Windows 上用 `python simple_run.py client …`。这条命令会：

- 检查 Node 版本；首次运行或 `package-lock.json` 更新后执行 `npm ci`；
- 访问服务器的 `/readyz`，并检查编排器是否允许开发模式来源 `http://127.0.0.1:1420`。不允许时给出提示，可加 `--app` 改用打包方式（`npm run build` 后 `npm start`，来源为 `app://desktop`）；
- 启动 `npm run electron:dev -w apps/desktop`，`--` 之后的参数原样传给 Electron。

`--server` 只设置首次启动的默认地址。客户端「设置」里保存过的地址优先，需要在设置里修改。

启动后在“设置”里填写访问令牌，即服务器 `deploy/.env` 中 `DA_CLIENT_ACCESS_TOKENS` 的其中一个值；然后按快门键开始会话。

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
- PPT 讲解的端到端脚本见 [`e2e/ppt-presenter`](e2e/ppt-presenter/run.sh)，需要已构建的应用、Xvfb 和运行中的服务栈，结果见 [PPT 讲解实测](../../docs/benchmarks/ppt-presenter.md)。设 `DA_E2E_REQUEST="请用5分钟介绍这个PPT" DA_E2E_SCENARIO=timed` 时改为发送这句话，并让讲解跑完，用于测量时长控制。
- 用同一脚本设置 `DA_E2E_SCENARIO=webpage` 可验收 AKOOL 官网自动出现、暂停时还原 PPT、继续时重开官网及自动进入下一页。设置 `DA_E2E_SCENARIO=webpage-fallback` 会模拟官网 DNS 失败并验证讲解仍然翻页。运行时将本机 PPT 路径作为第二个参数传入，演示稿至少包含五页。
- 设置 `DA_E2E_SCENARIO=webpage-through` 会通过客户端导入 AKOOL 示例 Skill，验收第 3–5 页无人工干预地讲完，并检查各官网段落的滚动和播报、关闭官网以及第 5 页续讲。
- 设置 `DA_E2E_SCENARIO=video-through` 会将两段自备本地 MP4 绑定到第 1、2 页，检查自然播放结束后继续讲解第 3 页。通过 `DA_E2E_VIDEO_FIRST`、`DA_E2E_VIDEO_SECOND` 提供两个视频文件，本机 PPT 路径仍作为脚本第二个参数传入，演示稿至少包含三页。
- `SessionController` 与 React 组件没有单元测试，靠端到端脚本覆盖；纯逻辑模块（`src/lib`、`electron/` 中的安全与令牌逻辑）有单元测试。
- 原 Tauri 外壳已删除，如需对比可从提交 `57a0ff5` 恢复。
