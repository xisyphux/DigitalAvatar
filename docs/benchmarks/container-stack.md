# 容器化服务栈：构建与端到端复测

- 日期：2026-11-20；整理数据：[data/container-stack.json](data/container-stack.json)
- 目的：验证 [ADR-0009](../decisions/0009-oac-container-image.md) 的镜像可在 RTX 5090 上运行，并与原生 [P1 基线](p1-liteavatar-baseline.md) 对比。
- 栈：`scripts/compose_up.sh` 启动的 `da-orchestrator` + `da-oac`（LiteAvatar，GPU0），`network_mode: host`。TTS 为 Edge TTS（公网），客户端是本机 `rtc_bench.py`（127.0.0.1，无 TURN）。

## 1. 镜像

| 镜像 | 大小 | 说明 |
| --- | --- | --- |
| `da-oac:dev` | 9.95 GB | `nvidia/cuda:12.8.0-base-ubuntu24.04` + Python 3.11.15 + 184 个带哈希锁定的包。主要体积：nvidia 4.3 GB、torch 1.7 GB、onnxruntime 0.79 GB、triton 0.55 GB |
| `da-orchestrator:dev` | 163 MB | `runtime` target，mock / OpenAI 兼容后端 |
| `da-orchestrator:dev-codex` | 607 MB | `codex` target，多含 `codex-cli 0.171.0`（musl 静态二进制） |

- 首次构建 OAC 镜像用时 3 分 01 秒，其中下载与准备 184 个包约 2 分钟。构建上下文 47.7 MB。依赖层缓存命中后，只改适配层代码时重建仅需数秒。
- 容器内检查：
  - torch 2.8.0+cu128，`cuda.is_available()` 为 True，算力 (12, 0)，cuDNN 91002，矩阵乘正常；
  - onnxruntime-gpu 1.20.2 用 `CUDAExecutionProvider` 加载 LiteAvatar `model_1.onnx`。
- 启动：模型与形象已在挂载目录中时，`initconfig` 约 15 s 后返回 200。首次启动需从 ModelScope 下载模型，容器内的这一耗时未测。

## 2. 端到端（mock LLM，3 轮对话 + 3 轮打断 + 手势 + 视觉）

| 指标 | 容器 P50 / P95 | 原生 P1 P50 / P95 | 备注 |
| --- | --- | --- | --- |
| first_audio（ms） | 2277 / 2398（n=3，最小 1537） | 1339 / 1700（n=10） | 见下文解读 |
| first_text（ms） | 90 / 459 | 70 / 98 | 459 ms 出现在会话第一轮 |
| 编排器首 token（ms，mock） | 30 / 31 | 30 / 31 | |
| interrupt_to_silence（ms） | 234 / 246（n=3） | 244 / 290 | |
| interrupt_ack（ms） | 1.0 / 1.4 | 1.5 / 3.8 | |
| speech_fps | 25.0 / 25.9 | 25.0 / 25.1 | |
| 视频帧间隔（ms，2253 帧） | 40.3 / 66.3 | 40.3 / 67.9 | 输出 890×1920 |

- 连接：创建会话 9.2 ms；信令 5149 ms；至首帧视频 6139 ms（原生为 5810 ms）。
- 打断：3 轮中 1 轮 `resumed` 为 80 ms，其余为 0。原生修复后的 18 轮中也出现过一次 80 ms 残余，属同一偶发现象。
- 手势：`perception.gesture` → 触发 1.9 ms；手势 → 首音 1568 ms。视觉问答（mock VLM，按需取帧）首音 2023 ms。
- 显存：GPU0 整卡占用 4867–5065 MiB，与原生相同；利用率均值 1.4%。GPU1 未被使用。
- 会话结束后已删除，无失败轮次。

## 3. 端到端（Codex LLM，单轮）

编排器换成 `da-orchestrator:dev-codex`，挂载宿主机 `~/.codex` 登录态。不测打断、手势和视觉，以节省账号额度。

| 指标 | 结果（n=1） |
| --- | --- |
| 编排器首 token | 6025 ms |
| first_text | 6081 ms |
| first_audio | 8164 ms |
| 至首帧视频 | 5813 ms |
| speech_fps | 25.0 |

回复为简短的中文自我介绍。首 token 与原生 Codex 冒烟测试（P50 4.8 s / P95 7.0 s，见[基准](codex-llm-smoke.md)）在同一量级，单个样本不足以比较容器与原生的差异。

## 4. 修复密钥日志泄露后的复测（mock，1 + 1 轮）

修复 `DA_INTERNAL_LLM_KEY` 被 OAC 写入日志的问题并轮换该密钥后，重建镜像再跑一次：first_audio 2346 ms，interrupt_to_silence 277 ms，`resumed` 为 0，无失败轮次。两个容器日志中命中的密钥数为 0。

## 解读与限制

- **功能**：容器内 GPU 推理、WebRTC 媒体、打断、手势触发、按需视觉、Codex 后端均已跑通，显存与帧率和原生一致。
- **first_audio 偏高**：容器的 P50 比原生高约 0.9 s，但只有 3 个样本，最小值 1537 ms 落在原生区间附近。编排器首 token（30 ms）与 first_text 和原生持平，差异出现在 Edge TTS 合成首句这一段，而 Edge TTS 是公网服务，时延波动大。目前**不能**把差异归因于容器。需要在同一时段做原生与容器各 10 轮以上的交替对比才能下结论（未做）。
- 打断 P95 246 ms 只有 3 个样本，不能证明稳定低于 300 ms。
- 本机回环；跨机器 WebRTC、TURN、多会话、长时间稳定性均未测。

## FlashHead Lite 单图形象

2026-11-20，在 Ubuntu 的 GPU1（RTX 5090，32 GB，`sm_120`）用官方 `girl.png`（512×512）验证。OAC `8b7b3b4`、SoulX `c2b0b0f`、Torch `2.8.0+cu128`、FlashAttention `2.8.3`。模型版本及 SHA-256 见 [第三方锁文件](../../third_party/LOCK.json)。隔离编排器用 mock LLM、SenseVoice 和真实 Edge TTS（晓晓、`+15%`、整句合成）。本机 WebRTC 客户端使用预录中文样本，摄像头轨为黑帧。

| 指标 | 上游原生 | FlashHead 容器与适配器 |
| --- | --- | --- |
| 普通文字转首音 | 1.47 s | 1.28 s，重新建会话后 1.08 s |
| 用户说完至首音（两轮） | 1.90 / 1.50 s | 1.63 / 2.09 s |
| 打断至静音（各一轮） | 160 ms | 373 ms |
| WebRTC 接收分辨率和帧率 | 512×512，25.0 FPS | 512×512，25.0 FPS |
| 24 帧推理耗时（中位数 / 最大） | 199.9 / 234.9 ms（39 个分块） | 200.2 / 286.0 ms（48 个分块） |
| GPU1 整卡显存峰值 | 7256 MiB | 7154 MiB |

每个分块有 960 ms 的画面内容。接收帧率包含待机画面，模型吞吐从实际语音推理日志单独统计。两次打断都没有在静音后恢复旧声音。原生上游日志出现一次已取消的播放流再次打开，加入适配器后容器日志中没有重复打开。容器会话释放后新建会话并正常回复。

复测使用本机 mock 编排器 `127.0.0.1:18100`，OAC `127.0.0.1:18282`。为该编排器设置 `DA_CLIENT_ACCESS_TOKENS` 后，从仓库根目录运行：

```bash
speech_wav=$(find third_party/OpenAvatarChat/src/handlers/avatar/liteavatar/algo/liteavatar/weights \
  -path '*/example/asr_example.wav' -print -quit)
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --orchestrator http://127.0.0.1:18100 --gpu 1 --rounds 1 --interrupt-rounds 1 \
  --interrupt-after-s 1 --no-trigger --no-vision --voice-rounds 2 --speech-wav "$speech_wav" \
  --mouth-box 212,297,332,378 --timeout 28 --out /tmp/flashhead-benchmark.json
```

容器测试样本量小。打断的单次容器结果超过 300 ms 目标。真实 LLM、跨机器 WebRTC、Mac 麦克风、实际扬声器与屏幕的音画同步，以及用户自定义照片的效果均待验证。

### 桌面相册与会话照片

在 Ubuntu 使用实际 Electron 和隔离的 GPU1 FlashHead 容器复测相册。客户端经文件选择器导入普通图和两张有不同色标的测试人物照。展示普通图、浏览相册和等待照片上传确认时，编排器会话数为 0。确认后，两次独立会话的 WebRTC 解码帧分别匹配所选照片的色标。下一次默认角色会话恢复服务端默认图。

另经同一会话照片接口，用 `rtc_bench.py` 播放预录中文给已选择照片的角色。SenseVoice 有转写，真实 Edge TTS 音频在说完后 **1.49 s** 到达，接收分辨率 512×512、25.0 FPS。单轮使用模拟 LLM。相册轮播和跨重启持久化分别在 Linux Electron 用可控计时器和实际 IndexedDB 验证。Mac 真机与实际麦克风待复测。

相册照片自动取景复测使用 Ubuntu 上的 GPU1（单张 RTX 5090）、Codex LLM 和 Edge TTS。在 `rtc_bench.py` 建会后、WebRTC 协商前调用 `PUT /v1/sessions/{session_id}/avatar/portrait`，部署前后各上传同一张 1024×800 的合成远景照，并用文本触发同一句回复。两次均完成上传、WebRTC 收流和会话清理。以 MediaPipe 在接收端的解码帧中估计脸宽与唇部开口。

| 指标 | 部署前 | 自动取景 |
| --- | ---: | ---: |
| 解码分辨率 | 512×512 | 512×512 |
| 静止帧人脸宽度 | 67 px | 217 px |
| 说话期间唇部开口 P90（各 23 帧） | 1.4 px | 17.8 px |
| 说话接收帧率 | 25.2 FPS | 25.0 FPS |
| 文本发送至首段有声帧 | 4.09 s | 3.65 s |

这次对照只有一张合成照片和一轮回复。口型指标来自接收端的解码帧，Mac 屏幕显示与麦克风仍需用相同照片复测。

为复现整图检测遗漏，另构造 1024×768 远景，人物脸部在旧通话画面中约占 30 px 宽。Ubuntu 上用隔离的单张 RTX 5090（GPU0）、模拟 LLM 和真实 Edge TTS，在初版自动取景与中心方图及局部重叠扫描之间做 WebRTC 对照。两轮上传同一照片并收到同一句回复。旧版保留整图，新版将源图裁为 120×120。

| 接收端指标 | 初版自动取景 | 增加局部扫描 |
| --- | ---: | ---: |
| 解码分辨率 | 512×512 | 512×512 |
| 静止帧人脸宽度 | 30 px | 205 px |
| 第一段语音前 3 秒唇部开口 P90（有效样本 23/25 帧） | 0.4 px | 17.9 px |
| 说话接收帧率 | 24.9 FPS | 25.0 FPS |

这次覆盖远景小脸的模型输入、渲染及 WebRTC 解码，单张合成照片的结果不代表所有照片或 Mac 屏幕实测。

### 相册原图与局部人脸动画

在 Ubuntu 隔离的单张 RTX 5090（GPU0）上，用模拟 LLM、真实 Edge TTS、FlashHead Lite 和实际 Linux Electron 验证局部叠加。导入 1024×768 合成远景，客户端在 DPR 1 保留 1024×768 的底图。OAC 从上传图定位人脸并选用 119×119 的输入区域，返回位置和 512×512 的局部视频。通话前、回复时和回复后的底图外框一致，原图边缘的截图取样逐像素一致。回复期间抓取了 26 张连续解码帧，使用 MediaPipe 在 512×512 局部视频中估计的唇部开口 P10/P50/P90 为 3.6/7.4/16.8 px。回复后隐藏视频层，恢复原图面部。

另在 Linux Electron 使用模拟媒体和 DPR 2，验证横竖照片按原比例完整显示、局部视频随窗口缩放对齐。发声前后的像素比对确认遮罩内出现局部视频，遮罩外样点保留原图。缺少位置时继续播放音轨。测试使用合成照片，Mac 客户端和真实照片仍需复测。

### 人脸复核后的整图渲染

在 Ubuntu 的隔离 RTX 5090（GPU0）上，用 Linux Electron、模拟 LLM、真实 Edge TTS 和 FlashHead Lite 验证整图模式。500×745 的竖图按原宽高比放大至舞台上下贴边。整图以 344×512 的有效内容进入 512×512 方形视频，客户端还原构图并融合头颈部动作。对合成照片和用户截图中的画作区域分别复测。语音前、语音中与语音后的背景、腹部采样点逐像素一致。

画作区域的首轮回复取样 85 帧，按 512 的统一分析坐标估计唇部开口。512 默认模式的 P10/P90 为 1.25/2.01 px。实验性的 768 方形居中与人脸对齐分别为 0.88/1.58 px 和 1.23/2.21 px。口型变化整体偏小。768 模式后续块推理约 437 ms/24 帧，512 约 205 ms/24 帧，因此继续使用 512。不同尺寸的试验只使用隔离配置。

用本地 MediaPipe 验证自动与手动提示均能找到可靠单脸。错误提示、空白、远景小脸和双人输入保留静态原图，不准备照片 GPU 条件。Mac 实机上的画质和用户原文件仍需复测。

### 蒙娜丽莎同图同音对照

输入固定为 [C2RMF《蒙娜丽莎》公开复制件](https://commons.wikimedia.org/wiki/File:Mona_Lisa,_by_Leonardo_da_Vinci,_from_C2RMF_retouched.jpg)的 500×745 版，SHA-256 为 `12f3a161df70534079eb582149d17862f83b86987232d9c944e81123499e4389`。语音用 `zh-CN-XiaoxiaoNeural` 以 −8% 语速读“妈妈，抱抱爸爸。哇，宝宝跑过来了。我们一起说，啊、哦、呜。”，补静音后为 9 秒、单声道 16 kHz PCM。WAV SHA-256 为 `bce1bffa54cb324b9217ce95fb0e1f52954656d680c0ff558358e5661023ff81`。对照各项解码出的 PCM 逐样本一致。FlashHead 使用已锁定 Lite 权重与 GPU0 RTX 5090，整图和近景条件使用同一语音处理器与种子设置。对照按 25 Hz 在原画坐标采样，各路 225 帧。

| 路线 | 有声帧唇开度 P50 | 有声帧唇开度 P95 | 原画高频纹理相关性 P50 |
| --- | ---: | ---: | ---: |
| FlashHead 整图合成 | 0.0115 | 0.0309 | 0.249 |
| FlashHead 近景合成 | 0.0577 | 0.1483 | 0.649 |
| 原画纹理形变 + 音频波形（原型） | 0.0214 | 0.0354 | 1.000 |
| 原画纹理形变 + TTS 词边界（离线） | 0.0192 | 0.0258 | 1.000 |
| Wav2Lip（离线研究对照） | 0.0276 | 0.1100 | 1.000 |
| 画作口型（实时实现） | 0.0288 | 0.0569 | 1.000 |

唇开度是内唇间距除以眼距。纹理相关性取额头和脸颊的高频亮度分量，比较同一坐标的原图，仅衡量这些区域的笔触。三处固定的躯干及背景样点逐像素一致，这些区域使用原图合成。用实时实现逐帧重放同一 WAV，全片仅嘴部和眼睑附近发生变化，单帧最多变化 2,459 像素（约 0.66%），音频分析加绘制耗时 P50/P95 为 1.67/1.93 ms，未计编码。近景模式的开合更大，额头和脸颊出现明显平滑。词边界版加入闭唇时序提示，继续作为离线对照。

也用同图同音运行了官方 [Wav2Lip 研究版](https://github.com/Rudrabha/Wav2Lip#non-commercial-open-source-version)的 SD-NOGAN 权重（SHA-256 `7ab9249147fd8d7884983567883222b7a86b6f94282354887825dfee7d608999`）。它生成更明显的嘴形，但局部对照可见嘴部发粉、变软。选用音频波形加原画纹理形变作为每张照片可开启的画作模式。口型随语音频带变化，不能保证逐音素精确对齐。单张油画的测试也不代表所有画作。

隔离 OAC 与 Linux Electron 的实际 WebRTC 测试启用了该画作模式。500×745 的原画自动等比贴边，接收到的 500×746 视频去掉底部 1 px 编码补边，抽查的腹部和背景像素与静音时一致。采样了第一段回复的 32 帧，打断后恢复原画，第二段回复重新出现动画。该通话使用模拟 LLM 和真实 Edge TTS。Mac 实机仍需复测。

进一步用同一张画验证局部叠加。嘴部与两处眼睑的矩形共覆盖原画约 1.8%，客户端只在这些矩形内融合 WebRTC 视频。在 Ubuntu 的 Electron 端对比通话前与实际回复期间的 PNG 截图，额头、躯干、背景的采样区域逐像素相同，嘴部的 10 次采样分别显示不同画面。全图比例、打断后恢复原画及下一轮回复重新播放动画也通过验证。

### 画作自动分层与低对比度边缘

在 Ubuntu 的 OAC 隔离 CPU 容器，用 MediaPipe 0.10.21 验证人脸和肩部，并调用 `da_bridge.painting_layers.prepare_painting_layers` 与 `encode_layer_atlas`。五幅公开画作均按原比例定向和缩放。除保留上一节的《蒙娜丽莎》JPEG，其余样本由以下公开图源用 Pillow LANCZOS 缩至长边至多 750 px，再存为 RGB PNG。自动分层使用原图和检测点，**本次五幅画均未手工修边**。

| 样本 | 输入尺寸 | 分层结果 | CPU 一次性准备耗时 | Base64 图层图集 |
| --- | ---: | --- | ---: | ---: |
| [达·芬奇《蒙娜丽莎》](https://commons.wikimedia.org/wiki/File:Mona_Lisa,_by_Leonardo_da_Vinci,_from_C2RMF_retouched.jpg) | 500×745 | 通过，带入左侧头发和披纱 | 1.06 s | 152,136 B |
| [委拉斯开兹《胡安·德·帕雷哈》](https://www.metmuseum.org/art/collection/search/437869) | 647×750 | 通过，暗色卷发跟随 | 1.11 s | 124,352 B |
| [达·芬奇《抱银貂的女子》](https://commons.wikimedia.org/wiki/File:The_Lady_with_an_Ermine.jpg) | 500×654 | 通过，黑色背景和暗边 | 0.57 s | 89,836 B |
| [维米尔《年轻女子习作》（Study of a Young Woman）](https://www.metmuseum.org/art/collection/search/437879) | 670×750 | 回退到画作口型 | 0.06 s | — |
| [伦勃朗《自画像》（1659）](https://www.nga.gov/artworks/79-self-portrait) | 586×750 | 回退到画作口型 | 0.07 s | — |

输入文件 SHA-256 按表顺序为上一节的 JPEG 哈希，以及 `8c0c8874cfd0c2080ddd7e809313e3a3eb965871de7a1b0c5f6f82fc6d4695aa`、`2e8f13d6a66d8a5a376725f7203b03ac3e3a25224d5dcd93023ce9ce01163354`、`7191e4af79ffab5344c04fb7d829ff669b25f9101e43f50c4888992d4f3e391f`、`757cb0f8846e54228fbcc611bb56a7eb0d139a47564544e7eeeab6fe631a8b62`。这两幅偏侧构图的人脸通过复核，双肩在画面上的间距仅为外眼角间距的 0.62 倍和 0.88 倍，低于 1.08 倍的分层门槛。

对三幅通过的画作分别离线合成 50 帧、25 FPS，左右施加约 ±2.3° 头部倾斜和小幅肩部动作。初版仅用邻近纹理延展时，在《蒙娜丽莎》披纱和《胡安·德·帕雷哈》卷发边缘出现亮块。将背景窄条补色改为一次性边缘延续并加回邻近笔触后，对照未见原有突兀亮块。编码前比对的 28,661,736 个前景覆盖之外的像素样本无变化，三幅画的背景和手部固定采样区域也无变化，动作没有露出准备范围以外的背景。这组同强度压力动作只用于检查抠图质量和背景稳定性，语言动作时序需通过桌面客户端通话验证。

将五幅画用 Pillow 以 JPEG 质量 88 转码后复测，三幅通过和两幅回退的结论一致，固定背景和手部的采样仍逐像素相同。压缩前后的头肩二值遮罩交并比依次为 0.998、0.874 和 0.994。帕雷哈的低对比度边缘对输入压缩较敏感，结论适用于这组画和小幅动作。
