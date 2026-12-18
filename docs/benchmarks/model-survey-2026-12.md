# 低延迟写实数字人模型调研与本机对比（2026-12）

2026-12-17 记录。目标是找出 GitHub 和 Hugging Face 上适合「语音对话 + 低延迟写实音视频输出」的开源模型，核对仓库已测范围，并在单张 RTX 5090 上统一对比可落地的候选。调研结论只引用一手来源（仓库 README、模型卡、论文页）。本机数据来自离线流式模拟，**不是**端到端 WebRTC 时延。整理数据见 [data/model-survey-2026-12.json](data/model-survey-2026-12.json)。

## 结论

- 单卡实时、单张照片即可驱动、并能接入现有链路的方案，仍以 **FlashHead Lite** 和 **Ditto** 为主，两者都已上线。
- **MuseTalk 1.5** 已内置于 OAC，但仓库此前未评估，本轮首次实测。它约 100 FPS、PyTorch 峰值 2.8 GB，适合用一段真人模板视频做形象。缺点是头部动作完全来自模板视频，单张照片时头部静止。另外 OAC 集成按 1 秒切片送入音频。
- 2026 年新出的轻量模型里，**IMTalker** 三次运行的 LSE-C 为 7.26–7.99，与 FlashHead Lite（7.49）同属本轮最高。它的渲染只需 14 ms/帧，但发布的代码是离线推理。**Avatar Forcing**（CVPR 2026）支持倾听反应，速度约 120 FPS，但权重仅限非商用，长段落里头部姿态会漂移。**AVTR-1** 专为实时对话设计，HF 权重需要登录同意条款，本轮未能下载。
- **FlashHead Pro** 在当前锁定版本、单张 5090 上只有 14–15 FPS，达不到实时。上游声称的 30.6 FPS 依赖较新提交中的 FP8 有损加速。
- **流式视频扩散（DiT）类**的实时数据大多来自 4–8 张 H800/H100 或 4 张 5090。单张 5090 上已公开的最好数据是 SoulX-LiveAct 的 6 FPS。本机停掉全部线上服务后，独占单卡实测了 **SenseNova-Realita**，DiT 全部驻留显存，测的是稳态：
  - 512×768：14.2 FPS，比实时慢 1.69 倍。
  - 384×640：22.8–23.9 FPS，正好在实时临界点。
  - 288×512：33.3 FPS，能实时，但人脸只有约 100 像素宽，身份明显漂移。
  - 官方的 544×960 放不进单卡。
  - **双卡的正确用法是按组件拆分，不是序列并行**：DiT 留在 GPU0，视频 VAE 放到 GPU1 异步解码。这样 384×640 达到 27.8 FPS，能稳定实时；544×960 能放进 GPU0，达到 12.2 FPS。官方的双卡序列并行（SP2）在本机只有 8.0 FPS，比单卡还慢。详见[双卡用法对比](#双卡用法序列并行与组件拆分)。
  - 用早期的自由句子提示词时，多数结果**烧录了乱码中文字幕**，人脸也被画成现代样貌。改用官方训练时的结构化提示词格式后，同一输入下字幕消失，人脸更接近原图，口型不受影响。详见[独占单卡实时测试](#sensenova-realita-独占单卡实时测试)和[提示词对照](#realita-提示词对照为什么会画成现代女性)。
  - 按组件拆分的方案已接入真实通话，作为可选的[Realita 实时体验模式](../realita-live.md)：384×576 经 WebRTC 端到端实测每块 0.59 s，支持按钮和语音触发预设动作。
- **3D 高斯 / NeRF 类**要么需要每人 1–1.5 小时训练（GaussianTalker、SyncTalk++ 等），要么在浏览器端渲染（LAM）。它们与当前服务端 WebRTC 视频链路的形态不同。

## 1. 仓库已测范围与本轮新增

| 模型 | 类型 | 本轮之前的仓库状态 | 本轮 |
| --- | --- | --- | --- |
| LiteAvatar | 预制形象，CPU | 线上默认（[P1](p1-liteavatar-baseline.md)） | 未重测（不支持单张照片输入） |
| FlashHead Lite | 单图，DiT 蒸馏 | 线上（[容器基准](container-stack.md#flashhead-lite-单图形象)） | 同一输入复测 |
| Ditto | 单图，运动扩散 + 形变 | 线上整图渲染（[ADR-0010](../decisions/0010-flashhead-photo-avatar-ditto.md)） | 同一输入复测 |
| LivePortrait 动物网络 | 单图，形变 | 线上动物照片 | — |
| EchoMimicV2 / V3、Wav2Lip | 离线对照 | 已证实不适合实时 | — |
| SenseNova-Realita | 流式 DiT，离线成片 | [双模型原型](ditto-realita-poc.md) | **同一输入生成，加入对比** |
| **MuseTalk 1.5** | 模板视频，嘴部重绘 | OAC 内置，未评估 | **新测** |
| **FlashHead Pro** | 单图，DiT 蒸馏 | 未测 | **新测** |
| **IMTalker** | 单图，运动流匹配 + 渲染器 | 未知 | **新测** |
| **Avatar Forcing（KAIST）** | 单图，运动扩散强制 + 形变解码 | 未知 | **新测** |
| AVTR-1、QuickTalk、Kling AvatarForcing、GAIR LiveTalk、LAM 等 | 见第 2 节 | 未知 | 未测，原因见第 2 节 |

仓库之前覆盖了 FlashHead、Ditto、LiteAvatar 这三条可实时的路线，但没有覆盖 MuseTalk、2025–2026 年新出的轻量流式模型、流式 DiT 的实时版本，以及 3D 高斯类方案。

## 2. 调研候选

「5090」一列表示在单张 RTX 5090 上的情况。「官方」指作者自己公布的数字，硬件各不相同，不能直接横比。

### 2.1 单卡实时的 2D 方案

| 模型 | 输入 | 官方速度 | 流式 | 代码 / 权重许可 | 5090 情况 |
| --- | --- | --- | --- | --- | --- |
| [SoulX-FlashHead](https://github.com/Soul-AILab/SoulX-FlashHead) Lite（上游 `8ca0f75`，2026-12） | 单图 | 512²，4090 上 96 FPS | 24 帧分块；OAC 已接入 | Apache；Lite VAE 为 OpenRAIL-M | 本机 94 FPS，线上在用 |
| FlashHead Pro | 单图 | 5090 上 20.2 FPS，FP8 有损加速后 30.6 FPS | 同上 | Apache | 本机锁定版本 14–15 FPS |
| [Ditto](https://github.com/antgroup/ditto-talkinghead) | 单图 | 在线实时（TensorRT） | 有在线模式；[社区 WebRTC 封装](https://github.com/stone-shi-org/avatar-service)支持 `/stop` 打断 | Apache；InsightFace 辅助模型仅限非商用 | 线上在用 |
| [MuseTalk 1.5](https://github.com/TMElyralab/MuseTalk) | 模板视频 | 256² 嘴部，V100 上 >30 FPS | 官方脚本读整段音频；OAC 与 LiveTalking 已接入 | MIT；[FAQ](https://github.com/TMElyralab/MuseTalk/blob/69963839c0cdb66f63a6530c98a329dc3015138b/README.md#L547-L563)说明 1.5 权重商用需 HDTF 数据方确认 | 本机约 100 FPS |
| [IMTalker](https://github.com/bigai-nlco/IMTalker) | 单图 | 512²，4090 上 42 FPS | 发布代码为离线推理 | 代码 Apache；HF 卡标 MIT | 本机 68 FPS |
| [Avatar Forcing](https://github.com/TaekyungKi/AvatarForcing)（KAIST，CVPR 2026） | 单图 + 用户音视频 | 512²，交互延迟约 500 ms | 块因果 + KV cache；发布代码为离线推理；[tinygrad 移植](https://github.com/johnrobinsn/avatarforcing-tinygrad)在 5090 上 83 ms/10 帧块 | CC BY-NC 4.0 | 本机 120 FPS |
| [AVTR-1](https://github.com/avaturn-live/avtr-1)（avaturn） | 单图 + 说/听双路音频 | 25 FPS，5 帧块在 L40 上 84 ms、4060 Ti 上 166 ms | 自带交互式流式 demo 和 WebRTC；需构建 TensorRT 引擎 | 模型为社区条款；渲染器和 streamer 非商用 | 未测：HF 权重需登录同意 |
| [QuickTalk / OpenTalking](https://github.com/datascale-ai/opentalking/blob/8c739a5a6f114daf71aeace832a668c3ad60f536/docs/en/avatar_models/quicktalk.md) | 模板 | 540×900，4090 上 46.9 FPS，首帧 1.06 s，显存 1.8 GB | 框架自带 | 框架 Apache；权重为 other，另含 InsightFace | 未测 |
| [LiteAvatar](https://github.com/HumanAIGC/lite-avatar) | 预制形象 | CPU 30 FPS | OAC 已接入 | 需核验形象授权 | 线上默认 |
| [Ultralight-Digital-Human](https://github.com/anliyuan/Ultralight-Digital-Human) / [FeatherTalk](https://github.com/anliyuan/FeatherTalk) | 需每人 3–5 分钟视频训练 | 2080 上 <10 ms/帧 | 示例输出 20 FPS；有 690 ms 窗口 | 需逐项核验 | 未测 |
| [DH_live mini 2](https://github.com/kleinlee/DH_live) | 模板 | 移动端 / 浏览器推理 | 面向客户端 | MIT；形象另需授权 | 未测（客户端渲染） |

以下方案只支持离线推理，或没有可用的实时代码：[LatentSync 1.6](https://github.com/bytedance/LatentSync)（推理至少需要 18 GB，扩散 20–50 步）、[FLOAT](https://github.com/deepbrainai-research/float)、[KDTalker](https://github.com/chaolongy/KDTalker)、[JoyVASA](https://github.com/jdh-algo/JoyVASA)（三者均为整段文件推理，前两者非商用），以及 OmniSync（未发布检查点）。

### 2.2 流式视频扩散（DiT）

| 模型 | 官方速度与硬件 | 单张 5090 | 许可 | 状态 |
| --- | --- | --- | --- | --- |
| [GAIR LiveTalk 1.3B](https://github.com/GAIR-NLP/LiveTalk) | 24.82 FPS，首帧 0.33 s（GPU 未说明）；输出 512²、16 FPS | 约需 20 GB，速度未知 | README 写 Apache，`LICENSE.md` 写 CC BY-NC-SA，两者冲突 | 未测：超出本机测试显存上限 |
| [Kling AvatarForcing 1.3B](https://github.com/KlingAIResearch/AvatarForcing) | 34 ms/帧（GPU 未说明），832×480、25 FPS | 未验证 | 代码 Apache；权重未声明 | 未测：检查点 19 GB，加 Wan 底座和 T5，超出本机可用内存 |
| [SoulX-LiveAct](https://github.com/Soul-AILab/SoulX-LiveAct) | 2×H100 上 20 FPS；**1×5090 上 6 FPS** | 可运行，非实时 | 权重 Apache | 未测 |
| [Kyutai AURA](https://github.com/kyutai-labs/aura) 1.3B / 5B | 1×H100：576p 下 20.7 FPS；720p 下 9.7 FPS | 未验证 | 非商用 | 未测 |
| [SenseNova-Realita](https://github.com/OpenSenseNova/SenseNova-Realita) | 4×5090 上 27.35 FPS（544p）；官方项目页列出单卡 6.96 FPS、双卡 13.63 FPS（544×960） | 本机独占实测：512×768 为 14.2 FPS，384×640 处于实时临界 | 权重受 MiniMax H3 社区协议约束，排除美、欧、英、韩 | 已实测 |
| [LiveAvatar](https://github.com/Alibaba-Quark/LiveAvatar) | 5×H800 上 45 FPS | 需 48 GB（FP8），无 32 GB 方案 | Apache | — |
| [SoulX-FlashTalk 14B](https://github.com/Soul-AILab/SoulX-FlashTalk) | 8×H800 上 32 FPS，启动 0.87 s | 卸载后仍需约 40 GB | Apache | — |
| [Hallo-Live](https://github.com/fudan-generative-vision/Hallo-Live) | 2×H200 上 20.38 FPS | 未验证；由文本而非 TTS 音频驱动 | MIT | — |

InfiniteTalk、LongCat-Video-Avatar 1.6、OmniAvatar、StableAvatar、HunyuanVideo-Avatar、Wan2.2-S2V、FantasyTalking、EchoMimicV3 都是离线长视频方案，没有公开的实时数据。MirrorMe、X-Streamer、TalkingMachines、InfinityHuman 只有论文，代码或权重未发布。

### 2.3 3D、高斯与 NeRF

| 方案 | 每人准备 | 渲染位置 | 说明 |
| --- | --- | --- | --- |
| [LAM](https://github.com/aigc3d/LAM) + LAM_Audio2Expression | 无需训练；单图重建约 1.4 s | 客户端 WebGL | OAC 已内置；GitHub 写 CC BY-NC，HF 卡写 CC BY/Apache，权重许可冲突 |
| [GaussianTalker](https://github.com/cvlab-kaist/GaussianTalker)、[TalkingGaussian](https://github.com/Fictionarry/TalkingGaussian)、[ER-NeRF](https://github.com/Fictionarry/ER-NeRF)、[SyncTalk](https://github.com/ZiqiaoPeng/SyncTalk)（++）、[GeneFace++](https://github.com/yerfor/GeneFacePlusPlus) | 每人 1–5 分钟视频，训练约 1–1.5 h | 服务端 GPU | 头部写实，可达约 100 FPS；多数仅限研究或非商用 |
| [NVIDIA Audio2Face-3D](https://github.com/NVIDIA/Audio2Face-3D) | 无 | 需另配 rig 和渲染器 | 只输出面部动画；SDK 为 MIT，权重为 NVIDIA Open Model |

### 2.4 实时数字人框架

- [OpenAvatarChat](https://github.com/HumanAIGC-Engineering/OpenAvatarChat)：锁定的 `8b7b3b4`（2026-07-31）之后上游没有新提交。数字人引擎为 LiteAvatar、LAM、MuseTalk、FlashHead 和空处理器。
- [LiveTalking](https://github.com/lipku/LiveTalking)：当前代码只注册了 MuseTalk、Wav2Lip、Ultralight 三个引擎；README 列出的 ER-NeRF 未接入。
- [OpenTalking](https://github.com/datascale-ai/opentalking)（QuickTalk）、[AvatarVoice](https://github.com/johnrobinsn/AvatarVoice)（Avatar Forcing，带 WebRTC 和打断）、Fay、VideoChat：未深入验证。

## 3. 本机对比测试

### 方法

- **硬件与环境**：物理 GPU1（RTX 5090，驱动 595.112.07）。该卡同时运行空闲的线上 OAC（约 11.5 GB）。每次启动前确认线上会话数为 0。测试容器复用 `da-oac:flashhead-dev`（Torch 2.8.0+cu128），配置为无网络、内存上限 14 GiB、PyTorch 显存比例上限 0.45。
- **输入**：写实半身照 `demo_woman_1024.jpg`（577×1024，即 EchoMimicV3 示例照），以及 14.4 秒 Edge TTS 中文语音（16 kHz）。MuseTalk 另测一次自带样例视频 `yongen.mp4`，这段样例是 CG 角色而不是真人。
- **速度**：每个模型先预热一次再计时。
  - 「首块所需音频」：模型或集成在出第一批帧之前必须收到的音频长度。
  - 「首块计算」：拿到这些音频后生成第一批帧的耗时。
  - 「吞吐」：整段帧数除以计算墙钟时间，不含加载。
  - 只发布离线代码的模型，按阶段拆分计时。
- **画质**：
  - SyncNet v2 的 LSE-C / LSE-D，裁剪方式与以往报告相同。
  - 脸部清晰度：脸框缩放到 256² 后的拉普拉斯方差。只能在取景相同的模型之间比较：原图贴回类的脸约 190 px，被放大；512 裁剪类的脸约 270–290 px，被缩小。
  - 脸部帧间平均差、嘴部开合分位数（内唇距 / 眼距），以及嘴部开合与音量的相关系数。

### 速度与资源

| 模型（版本） | 输出 | 首块所需音频 | 首块计算 | 吞吐 | 计算 / 音频时长 | PyTorch 峰值 |
| --- | --- | ---: | --- | ---: | ---: | ---: |
| MuseTalk 1.5，照片模板 | 576×1024 原图贴回 | 1000 ms（OAC 切片） | 51 ms（5 帧批） | 103 FPS | 0.24 | 2.8 GB |
| MuseTalk 1.5，样例视频 | 704×1216 | 1000 ms | 53 ms | 96 FPS | 0.26 | 2.8 GB |
| FlashHead Lite（线上） | 512² | 960 ms（24 帧） | 252 ms | 94 FPS | 0.27 | 5.1 GB |
| FlashHead Pro | 512² | 1120 ms（28 帧） | 1897 ms | **14.4 FPS** | 1.74 | 6.2 GB |
| FlashHead Pro，DiT 编译 | 512² | 1120 ms | 1791 ms | **15.2 FPS** | 1.64 | 6.2 GB |
| Ditto（线上路径原型） | 576×1024 原图 | 1000 ms | 运动 80 ms/10 帧 + 渲染 19.6 ms/帧 + 合成 21.6 ms/帧 | 19.7 FPS（单线程顺序） | 1.21 | 1.3 GB |
| IMTalker（nfe 10） | 512² | 2000 ms（50 帧块，离线代码） | 整段运动 139 ms；渲染 14.4 ms/帧 | 68 FPS | 0.37 | 2.8 GB |
| Avatar Forcing（nfe 10，只说话） | 512² | 首块 2000 ms，之后每块 400 ms | 运动约 60 ms/10 帧块；解码 2.8 ms/帧 | 120 FPS | 0.21 | 8.4 GB |
| SenseNova-Realita（FP8，4 步） | 512×896，24 FPS | 整段音频（离线） | DiT 1731 s / 345 帧 | 0.2 FPS | 120 | 整卡增量约 16 GB |

- MuseTalk 的 1 秒来自 OAC 处理器按 1 秒切片。模型本身每帧只需前后 2 帧的 Whisper 特征，缩短切片可以降低首块延迟，本轮未测。
- Ditto 的数字来自单线程原型。线上把合成放在独立线程，[WebRTC 实测](container-stack.md#ditto-整图出画与蒙娜丽莎三方对照)说话期间为 25 FPS。
- Avatar Forcing 整段离线推理时，整卡显存增量达到 19.7 GB（所有帧都留在显存中）。改为流式后峰值为 3.8 GB，见后文接入评估。
- Realita 这次没有停线上服务，容器内存上限 15 GB。34 GB 的 FP8 DiT 无法常驻页缓存，只能反复从 NVMe 读取（约 2.6 GB/s），每个 DiT 分块约 70 s。作为对照，12 月 15 日的试用停了线上服务、内存上限 25 GB、画布 768×512，每块约 19 s。
- FlashHead Pro 编译版需要容器里有 C 编译器。现有镜像没有，本轮另建了只供实验用的镜像 `da-lab:flashhead-cc`。编译后输出与未编译版的指标一致，未见 OAC 注释中提到的步幅错误；但只快了约 6%。

### 口型与画质

| 模型 | LSE-C ↑ | LSE-D ↓ | 音画偏移（帧） | 脸部清晰度 | 脸部帧间差 | 嘴开度 P10 / P50 / P90 | 嘴-音量相关 |
| --- | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| MuseTalk 1.5，照片 | 6.15 | 8.85 | −1 | 73 | 0.58 | 0.020 / 0.047 / 0.077 | 0.08 |
| MuseTalk 1.5，样例视频 | 6.18 | 9.44 | −2 | 281（CG 角色） | 1.36 | 0.017 / 0.023 / 0.032 | 0.21 |
| FlashHead Lite | 7.49 | 8.40 | −1 | 63 | 2.60 | 0.020 / 0.086 / 0.137 | 0.07 |
| FlashHead Pro | 6.76 | 9.01 | −1 | 87 | 3.86 | 0.026 / 0.097 / 0.149 | 0.07 |
| Ditto（语音段） | 5.45 | 9.13 | 0 | 52 | 2.87 | 0.090 / 0.154 / 0.207 | 0.24 |
| IMTalker（三次运行） | 7.99 / 7.72 / 7.26 | 7.67 / 7.64 / 7.85 | −1 / −2 / −3 | 71 / 70 / 71 | 4.02 / 3.20 / 2.62 | 0.014 / 0.064 / 0.141（第一次） | 0.21 / 0.30 / 0.29 |
| Avatar Forcing | 6.05 | 8.78 | −3 | 44 | 4.14 | 0.012 / 0.058 / 0.152 | 0.25 |
| SenseNova-Realita | 7.40 | 8.17 | 0 | 38（半身取景） | 4.34 | 0.019 / 0.075 / 0.159 | 0.18 |

IMTalker 每次运行的采样结果都不同，三次 LSE-C 的极差为 0.73。Avatar Forcing 也采用随机采样，只测了一次，因此相差 0.7 以内的单次数值不足以区分优劣。FlashHead 的采样固定了种子，Lite 的重复运行输出逐字节相同。

### 目视观察

并排对比视频为全长 14.4 秒、带同一段语音，共 8 格：原图和 7 路模型输出（MuseTalk 的 CG 样例视频格已换成 Realita）。每格下方标注吞吐、LSE-C 和状态。文件保存在被 git 忽略的 `docs/benchmarks/raw/model-survey-2026-12/`：

- `compare_face.webm` / `.mp4`：脸部对齐裁剪，用于比较口型和身份。
- `compare_native.webm` / `.mp4`：各模型原始取景，用于比较 512² 裁剪与整图输出。
- `compare.html`：可同时播放两段视频，支持 0.5× 和 0.25× 慢放，并附指标表。
- `survey_sheet.jpg`：五个时刻的逐帧对照图。

VS Code 内置视频预览只能播放 H.264 / VP8 视频和 WAV / MP3 / Vorbis / FLAC 音频，见[官方文档](https://code.visualstudio.com/api/extension-guides/webview#supported-media-formats)，不支持 VP9、Opus 和 AAC。解码在本地 VS Code 应用内完成，与是否通过 SSH 连接无关。因此两种文件都按这个限制编码：

- `.mp4`：H.264 + MP3，索引前置，已补偿 MP3 编码延迟。VS Code 和系统播放器都可以打开。
- `.webm`：VP8 + Vorbis。

两者的音轨与原始语音的偏移都是 0 ms。

- **MuseTalk**：单张照片时头部完全静止，只有嘴部变化，牙齿略糊。使用样例视频（CG 角色）时，头部动作来自模板视频。
- **FlashHead Lite / Pro**：身份稳定，有轻微头动。Pro 的张嘴幅度更大，牙齿更清楚。
- **Ditto**：保留整张原图，表情最丰富。按线上配置的「开心 + 中性」情绪，多数时间带笑露齿，所以嘴开度的 P10 偏高。
- **IMTalker**：有自然的眨眼和侧头，身份稳定。
- **Avatar Forcing**：头部和视线动作最大。8–12 秒处出现低头、垂眼，姿态漂移，脸型略有变化。
- **SenseNova-Realita**：
  - 画面由模型重新生成，参考图按 512×896 中心裁剪。半身构图、发型、服装和背景都与原图一致，表情和头动自然。
  - **整段视频都烧录了乱码中文字幕**，例如「米好」「我不赐恼」，位于胸前，见 `realita_strip.jpg`。
  - 该管线经过指导蒸馏（`enable_cfg: false`），负向提示词会被忽略。在自由句子里写明不要字幕没有用，改用官方结构化提示词格式后字幕消失，见[提示词对照](#realita-提示词对照为什么会画成现代女性)。桌面端的动作片段也用 Realita 生成，应使用结构化格式。

### 限制

- 只测了一张写实照片和一段中文 TTS 语音。除 IMTalker 跑了三次、FlashHead Lite 跑了两次外，其余均为单次运行。没有覆盖侧脸、多人、戴眼镜和长时间运行。
- 这是离线流式模拟，不含 TTS、WebRTC 编码与传输、打断和客户端播放。IMTalker 和 Avatar Forcing 只有离线代码，「首块所需音频」按它们的分块结构推算，没有实现流式接口。
- 测试卡与线上空闲 OAC 共享，绝对耗时可能比独占时略高。FlashHead Lite 的分块耗时为 252 ms，此前独占 GPU0 时为 200 ms。
- SyncNet 指标对头动、取景和表情风格敏感。数值只作同输入下的相对参考，不能替代主观评测。

### 其他发现

- 线上 OAC 日志中有 wav2vec2「`pos_conv_embed` … newly initialized」警告，这是**误报**。PyTorch 的 `weight_norm` 参数化在加载时会把 `weight_g/weight_v` 自动转换为新键名。本轮比对加载后的权重与检查点重建值，差值为 0；强制改用旧版 weight_norm 后，FlashHead 输出逐字节相同。不需要修复。
- 三个线上或候选引擎的首块音频门槛都在 1 秒左右：MuseTalk 1 秒切片、FlashHead Lite 0.96 秒、Ditto 1.0 秒。这是除了 LLM 和 TTS 之外，首音时延的主要固定成本之一。

### Avatar Forcing 流式接入评估

发布的推理代码是离线的：wav2vec2 先对整段音频做双向编码，再逐块生成，最后统一解码，没有逐块输入音频、逐块输出帧的接口。生成器本身是块因果的：每个 10 帧块只用到本块结束为止的音频和前 2 帧上下文，并且带 KV cache。因此本轮写了流式原型 `bench_af_stream.py`，只改变调用方式，不改模型权重。

**原型做法**：
- 音频按 400 ms 一块送入，wav2vec2 只编码一个滚动窗口：2 s 历史，再加可选的前瞻。
- 每块生成 10 帧并立即解码。
- 会话开头用 2 s 静音生成 50 帧首块，对应数字人空闲时的状态。
- 对照组用发布的离线采样器处理同一段剪辑。每组跑两次，比较语音段的 359 帧。

| 方式 | LSE-C（两次） | 平均 | 每 10 帧块计算 P50 / P95 |
| --- | --- | ---: | --- |
| 离线（整段编码） | 6.54 / 6.36 | 6.45 | — |
| 流式，无前瞻 | 5.73 / 5.63 | 5.68 | 64–65 / 66–67 ms |
| 流式，前瞻 80 ms | 5.97 / 5.86 | 5.92 | 65–66 / 67–68 ms |
| 流式，前瞻 200 ms | 6.31 / 5.78 | 6.05 | 65–66 / 67 ms |

**资源**：
- 50 帧首块耗时 184 ms。
- 权重 1.1 GB。用户画面只编码一帧后重复使用时，流式峰值为 3.8 GB（PyTorch 已分配；缓存保留 5.2 GB）；一次编码 50 帧时为 7.8 GB。
- 所有离线和流式运行的音画偏移都是 −3 帧，属于模型自身特性，接入时可以把音频延后约 120 ms 补偿。

**结论**：
- 技术上可以接入。每 400 ms 音频只需约 66 ms 计算。加上 200 ms 前瞻，出第一块需要 0.6 s 音频，而 FlashHead Lite 需要 0.96 s、Ditto 需要 1.0 s。
- 流式比离线的 LSE-C 低 0.4–0.8，但仍高于同一照片上 Ditto 的 5.45。

**接入时需要解决的问题**：
- RoPE 位置表只预计算了 1024 帧（约 41 秒）。空闲时也在持续生成，所以需要定期重排 KV cache 位置，或者扩展位置表。
- 输出是 512² 人脸裁剪，整图模式需要贴回原图。
- 长时间运行的姿态会漂移。
- 采样是随机的。

**许可**：代码和权重都是 CC BY-NC 4.0，只能用于非商用的研究或演示。

### SenseNova-Realita 独占单卡实时测试

2026-12-17 停掉全部线上服务（OAC、编排器、vLLM），每次只运行一个 Realita 容器，测试完已恢复。
- **环境**：LightX2V `20701d4`，Realita V1.0 FP8，4 步采样，镜像 `lightx2v@sha256:fdfebade`（Torch 2.11 + CUDA 13.0），开启 `torch.compile`。
- **输入**：与前文相同，345 帧（21 个 17 帧分块），每 100 ms 采样一次 GPU 状态。
- **实时标准**：输出 24 FPS 时，每个 17 帧分块的生成时间必须不超过 0.708 s。

**让单卡发挥最大算力的做法**：
- FP8 DiT 文件 34.0 GB，其中 13.0 GB 是 AdaLN 投影。开启 AdaLN 缓存后这部分不再加载，剩余约 21 GB，可以整块常驻 32 GB 显卡，不必像官方单卡预设那样逐块从内存搬运。
- 常驻模式下，上游的 KV cache 为 50 个 block 各分配一个注意力工作区，544×960 时会 OOM。实验封装 `infer_resident.py` 改用块卸载模式下的共享工作区布局，不改上游代码。

**单卡稳态结果**（第 12 块起；前 10 块仍在 KV 历史填满、`torch.compile` 逐块重编译的阶段，每块慢 50–80%）：

| 画布 | 每块耗时 | 等效 FPS | 相对实时 | 峰值显存 | LSE-C | 脸宽 |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| 544×960（官方单卡 544p 档） | 放不下，见下 | — | 官方块卸载 2.443 s，6.96 FPS | — | — | — |
| 512×768 | 1.198 s | 14.2 | 慢 1.69 倍 | 32.1 GB | 7.11 | 178 px |
| 384×640 | 0.711 s（GPU1）/ 0.745 s（GPU0） | 23.9 / 22.8 | 临界，无余量 | 29.4 GB | 6.93 | 134 px |
| 288×512 | 0.510 s | 33.3 | 余量 1.39 倍 | 27.7 GB | 6.60 | 103 px |

- **计算瓶颈**：稳态时 GPU 利用率 100%，功耗在 600 W 上限，属于纯算力瓶颈，不受 PCIe 影响。
- **544×960 放不下**：权重加 KV 历史和 VAE 超过 32 GB。把 VAE 卸载到 CPU 后仍在第 3 块 OOM。
- **首块延迟**：首块 7.7 s，包含编译预热，常驻服务可提前预热。之后约 9 块（6 秒多视频）明显变慢：512×768 为 1.9–2.3 s，384×640 为 1.4–1.8 s，288×512 为 1.2–1.6 s。所以每段对话开头这几秒，即使最低分辨率也跟不上实时。
- **降分辨率的代价**：口型和身份都变差，288×512 的人脸明显变成另一个人，见 `realita_res_strip.jpg`。
- **字幕问题**：这一组测试用的都是自由句子提示词。同一种子下，512×768 这次没有字幕，384×640 和 288×512 每个采样帧都有。在句子里加「Clean frame with no subtitles, no captions and no on-screen text」后，384×640 仍然每帧都有（`realita_nosub_strip.jpg`）。后续的[提示词对照](#realita-提示词对照为什么会画成现代女性)发现，改用官方结构化格式后字幕消失。

**双卡（本机）**：按官方多卡预设，用 Ulysses 序列并行（SP2），两张卡各放一份完整 DiT。544×960 的稳态为 2.09 s/块（8.1 FPS），低于官方双卡的 1.247 s，GPU 功耗只有约 355 W，说明在等通信。原因是本机的 PCIe 拓扑：

| 卡 | 链路 | 实测 pinned H2D |
| --- | --- | ---: |
| GPU0 | Gen5 x16 | 25.5 GB/s |
| GPU1 | **Gen4 x4** | 7.2 GB/s |
| GPU0 → GPU1 | 不支持 P2P，经主机桥（PHB） | 6.7 GB/s |

GPU1 插在芯片组的 x4 插槽，所有跨卡并行（以及块卸载等依赖主机到显卡带宽的模式）都会被它拖慢。这块主板只有一条 CPU 直连的 PCIe 5.0 x16 插槽，**换插槽解决不了问题**，原因和可选方案见 [P0 环境的主板与 PCIe 拓扑](p0-environment.md#主板与-pcie-拓扑2026-12-17)。不改硬件时，第二张卡应该按组件拆分来用，见下一节。

**结论**：
- 在 RTX 5090 上，Realita 单卡只有降到约 384×640 才接近 24 FPS，此时已没有余量。
- 稳定实时需要降到 288×512，但画质和身份明显下降，而且每段开头约 6 秒的预热阶段也达不到实时。
- 512×768 及以上需要多卡；官方 544p 实时需要 4 张卡互联。
- 本机用序列并行时，两张卡反而比一张慢。改为按组件拆分后，384×640 能稳定实时，见下一节。

### 双卡用法：序列并行与组件拆分

2026-12-17 再次停掉线上服务，分别测了两种双卡用法，测试结束后已恢复服务。环境与上一节相同。分阶段计时由实验封装 `infer_resident.py` 的 `DA_STAGE_TIMING=1` 记录：每段前后调用 `cuda.synchronize`，取第 12 块之后的中位数。

**单卡的时间都花在哪**（512×768，GPU0）：每块 1259 ms。其中 4 步去噪 795 ms（63%），视频 VAE 解码 266 ms（21%），KV 提交（相当于第 5 次 DiT 前向）和其他开销 198 ms（16%）。

**序列并行（SP2）为什么慢**：
- 每层要对 q/k/v 和注意力输出各做一次 FP8 all-to-all，每块要跑 50 层 × 5 次前向，全部在关键路径上，不能和计算重叠。
- GeForce 卡之间没有 P2P，NCCL 走 SHM 经主机内存中转（NCCL 2.28.9）。实测 23 MB 消息的跨卡速度只有 3.7 GB/s，约为 x4 链路原始带宽的一半。按每层约 4 ms 估算，每块光通信就约 1 s。
- 调 NCCL 参数后，微基准最多快约 10%（`NCCL_PROTO=Simple` 加 8 个通道，4.08 GB/s；`NCCL_SHM_USE_CUDA_MEMCPY=1`，3.90 GB/s），但端到端没有变化：2.129 s/块，默认参数为 2.094 s/块。
- 按单个 rank 拆分，SP2 的 4 步去噪需要 1.56 s，比单卡做完整去噪的 1.11 s（见下表 544×960）还慢。就算通信与计算完全重叠，理论上也只能快到约 0.8 s/4 步；要做到这一点，需要在算子层面拆分重叠，工程量大。

**组件拆分**：
- DiT 留在 GPU0，视频 VAE 放到 GPU1。去噪结果在 GPU0 上复制一份后交给后台线程：后台线程经主机把 latent（每块约 0.5 MB）搬到 GPU1 解码，同时 GPU0 继续做 KV 提交和下一块。
- 两卡之间只传 latent 和解码后的画面，x4 链路不构成瓶颈。
- 实现是 `infer_resident.py` 的 `DA_AUX_DEVICE` / `DA_ASYNC_DECODE`，没有改上游代码。GPU1 上的 VAE 不开 `torch.compile`：两个线程同时编译时会触发 torch.fx 的全局追踪标志并报错。VAE 用 eager 模式，也能被 GPU0 的计算时间完全掩盖。

| 画布 | 方式 | 每块耗时 | 稳态 FPS | 相对实时 | GPU0 峰值显存 |
| --- | --- | ---: | ---: | --- | ---: |
| 512×768 | 单卡（同样开分阶段计时） | 1.259 s | 13.5 | 慢 1.78 倍 | 32.1 GB |
| 512×768 | **组件拆分** | **0.997 s** | **17.0** | 慢 1.41 倍 | 30.1 GB |
| 384×640 | 单卡 | 0.711–0.745 s | 22.8–23.9 | 临界 | 29.4 GB |
| 384×640 | **组件拆分** | **0.612 s** | **27.8** | **余量 1.16 倍** | 27.3 GB |
| 544×960 | 单卡 | 放不下 | — | — | — |
| 544×960 | 序列并行 SP2 | 2.09–2.13 s | 8.0–8.1 | 慢 2.95 倍 | 29.9 GB |
| 544×960 | **组件拆分** | **1.395 s** | **12.2** | 慢 1.97 倍 | 32.0 GB（接近上限） |

- **画质不变**：512×768 同种子的 LSE-C / LSE-D 为 7.19 / 8.22（单卡）和 7.16 / 8.25（拆分），音画偏移都是 0。
- **GPU1 很空闲**：VAE 只占约 3.7 GB。可以把 Qwen3-VL 文本编码器（FP8 约 26 GB）也常驻到 GPU1，这样任意自由文本的动作指令都不必每次从主机内存逐块加载（上文测得每次切换卡顿 4–17 s），本轮未测。
- **每段开头仍慢**：第 2–10 块仍然慢，拆分后 384×640 为 1.3–1.7 s/块，512×768 为 1.7–2.0 s/块，首块约 11–12 s（单卡约 7.7 s，GPU1 上的 VAE 首次执行有额外开销）。这一阶段音频 KV 历史还在增长（`audio_latest_chunk_num` 为 9），形状每块都变。要解决它，需要在服务进程里预热编译图，或固定 KV 形状，本轮未测。
- **复现**：`AUX_GPU=1 ASYNC_DECODE=1 VAE_COMPILE=0 GPU=0 MODE=resident ./realita_bench.sh`，加 `STAGES=1` 可输出分阶段计时；`python3 stage_report.py out/realita-runs/<name>`。

### 《蒙娜丽莎》对比

输入为前文使用的 500×745《蒙娜丽莎》（SHA-256 `12f3a161…`），与同一段 14.4 秒语音。Realita 使用独占单卡常驻模式；其余模型使用与写实照片相同的脚本，在空闲的 GPU1 上运行。

| 模型 | LSE-C ↑ | LSE-D ↓ | 音画偏移 | 嘴开度 P90 | 观察 |
| --- | ---: | ---: | ---: | ---: | --- |
| IMTalker | 8.88 | 6.95 | −2 | 0.133 | 口型最好；脸部被重绘得更平滑，保留画作风格 |
| Ditto（线上整图） | 7.66 | 7.77 | 0 | 0.088 | 原图笔触和背景保留最好，与此前报告的 7.72 一致 |
| Realita 512×768 | 7.20 | 8.25 | 0 | — | 自由句子提示词。构图、风景背景和油画质感都保留，但脸被重画成现代年轻女性、露齿笑，并烧录字幕 |
| FlashHead Lite | 7.14 | 8.97 | −2 | 0.092 | 512² 人脸裁剪，身份稳定 |
| Realita 384×640 | 7.01 | 8.34 | 0 | — | 同上，脸更软，有字幕。改用结构化提示词后的结果见下一节 |
| FlashHead Pro | 7.00 | 8.96 | −3 | 0.104 | 5 秒左右出现闭眼、表情怪异 |
| Avatar Forcing | 5.71 | 9.13 | −1 | 0.061 | 头部动作大，脸部偏糊 |
| MuseTalk 1.5 | 4.29 | 10.80 | −2 | 0.017 | 嘴几乎不动，嘴部有偏粉的贴片感 |

两段 9 格并排视频为 `compare_mona_face` 和 `compare_mona_native`，每段都有 `.mp4` 和 `.webm`，保存在 `docs/benchmarks/raw/model-survey-2026-12/`。Realita 两种分辨率的逐帧抽样见 `realita_mona_strip.jpg`。

对画作类输入，Ditto 仍然最适合线上「保留原图」的需求。Realita 和 IMTalker 口型更强，但都会改变画中人物的样貌。

### Realita 提示词对照：为什么会画成现代女性

**原因**：

- **模型机制**：Realita 是生成式视频 DiT，每一帧都重新生成。官方训练格式里明确写着参考图是「shot-planning reference … not a literal video frame」，即构图和身份的参考，而不是要逐像素保留的画面。Ditto 则直接移动原图像素。所以样貌在 Realita 里只是软约束。
- **训练先验**：训练数据以真人口播短视频为主，很多带烧录字幕。约束不够强时，输出会被拉回这种先验：现代年轻人、露齿说话、加字幕。用年轻女声驱动可能也起作用，本轮没有单独验证。
- **前面用错了提示词格式**：之前用的是一段自由描述的句子。官方训练格式是结构化的：
  - 全局提示词有固定小节：`subject_definitions`（定义 `<Picture 1>`、`<Subject 1>`、`<Audio 1>`）、`summary`、`retention_analysis`（逐项写 `fully_preserved - facial identity…`）、`detailed_description`、`overall_soundscape`、`non_diegetic_music`。
  - 每个动作段写「`<Subject 1> (S1) speaks in the voice of the reused source speech…`」。
  - 格式取自 [lightx2v_examples/refa2v](https://github.com/ModelTC/lightx2v_examples/tree/main/refa2v) 和官方 [examples.json](https://github.com/OpenSenseNova/SenseNova-Realita/blob/main/examples/examples.json)。
- **动作句里的表情措辞**：原来写的是「a gentle smile」，模型会理解成露齿笑。

**对照实验**：
- 设置：独占 GPU1，384×640，345 帧，同一段语音。512×768 配结构化提示词时单卡显存不够，即使卸载 VAE 也在第 7 块 OOM。
- 结构化提示词：全局部分描述画作风格并要求保留身份和画风；动作句写「faint closed-lip smile … small, restrained mouth movements」。提示词文件在 [data/realita-prompts/](data/realita-prompts/)。
- 各项指标：
  - 「相似度」是生成脸与原图脸的 DINOv2-small 特征余弦，衡量外观和画风，不是人脸识别分数。
  - 「露齿帧」是嘴内区域明显比嘴唇更亮、更不饱和的帧占比。
  - 「嘴宽」是嘴角距离除以眼距，原画为 0.542。
  - 字幕按每 1.2 秒抽 1 帧、共 12 帧目测计数。

| 输入 | 提示词 | 种子 | 字幕帧 | 相似度 P50 | 露齿帧 | 嘴宽 P90 | LSE-C | 每块耗时 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 蒙娜丽莎 | 自由句子 | 42 | 12/12 | 0.786 | 15.8% | 0.690 | 7.01 | 0.714 s |
| 蒙娜丽莎 | 自由句子 | 7 | 12/12 | 0.802 | 14.2% | 0.680 | 6.94 | 0.713 s |
| 蒙娜丽莎 | 结构化 | 42 | 0/12 | 0.820 | 3.3% | 0.641 | 6.94 | 0.741 s |
| 蒙娜丽莎 | 结构化 | 7 | 0/12 | 0.843 | 3.3% | 0.652 | 6.80 | 0.737 s |
| 蒙娜丽莎 | 结构化 + 逐字稿 `<d>[Chinese] …</d>` | 42 | 0/12 | 0.827 | 4.2% | 0.648 | 6.81 | 0.734 s |
| 蒙娜丽莎 | 结构化全局 + 原自由动作句 | 42 | 0/12 | 0.802 | 12.5% | 0.663 | 6.91 | 0.729 s |
| 写实照片 | 自由句子 | 42 | 12/12 | 0.847 | 28.3% | 0.690 | 6.93 | 0.711 s |
| 写实照片 | 结构化 | 42 | 0/12 | 0.843 | 30.8% | 0.690 | 6.98 | 0.736 s |

同一幅画的参考值：Ditto 相似度 0.964，FlashHead Lite 0.940，IMTalker 0.934，Realita 512×768（自由句子）0.875。

**结论**：
- **字幕**：只要全局提示词改用结构化格式，两幅输入、两个种子下字幕全部消失。是否带逐字稿、动作句怎么写都没有影响。在自由句子里写「不要字幕」无效。
- **露齿笑**：由动作句控制。写「closed-lip smile / restrained mouth movements」时露齿帧降到 3–4%；结构化全局配原来的「gentle smile」仍有 12.5%。
- **样貌**：结构化提示词让相似度提高约 0.03–0.04，脸上的现代妆感明显减弱，但仍远低于 Ditto。分辨率影响更大：512×768 配自由句子已有 0.875。Realita 会重绘人脸，这一点无法用提示词完全消除。
- **口型**：LSE-C 基本不变（6.80–6.94，对照组 6.94–7.01）。嘴开度 P90 从 0.13 降到约 0.09。
- **代价**：结构化提示词约增加 500 个前缀 token。每块从 0.713 s 增加到约 0.74 s，离实时更远；显存约增加 0.9 GB。

**可调参数**：
- **有效的**：
  - 全局提示词（结构化格式，写清画风与保留项）。
  - 动作句（表情措辞；每 17 帧可以换一次）。
  - 种子：同设置下相似度差约 0.02。
  - 分辨率：越高越像原图，但单卡放不下更高的。
- **没有的**：没有参考强度或身份权重参数。模型经过指导蒸馏，没有 CFG 系数，负向提示词会被忽略。4 步采样和 flow shift 固定在蒸馏和 AdaLN 缓存里；改动要重建缓存，并且偏离蒸馏分布，本轮没测。`ar_config` 中的 `sink_ref_condition` 默认已开启。`reference_image_resize_mode` 只影响参考图的裁剪方式；蒙娜丽莎的比例已与画布一致，本轮没测。
- **更重的办法**：LightX2V 支持 LoRA（`lora_configs`），理论上可以用画作类数据微调来加强画风保持，需要训练数据，也要先核对 MiniMax H3 社区协议。

视频 `compare_realita_prompt_face` / `compare_realita_prompt_native`（每段都有 `.mp4` 和 `.webm`）并排展示 6 种提示词变体和 Ditto 对照。逐帧抽样见 `realita_prompt_strip.jpg`、`realita_ablation_strip.jpg` 和 `subtitle_check.jpg`。

### Realita 对话中的动作指令测试

这一节验证：对话中用户说「把手抬起来」「眨眨眼」时，模型能否按指令做出动作。

**设置**：
- 独占 GPU0（PCIe x16），384×640，345 帧，同一段语音，使用结构化全局提示词。
- 用动作句模拟三条指令（[data/realita-prompts/mona_commands.json](data/realita-prompts/mona_commands.json)）：
  1. 抬起右手打招呼；
  2. 放下手，慢慢眨两次眼；
  3. 点两下头。
- 动作提示只能在 17 帧分块的边界切换。请求的帧号 100 / 185 / 270 实际在 102 / 187 / 272 帧生效，即 4.25 / 7.79 / 11.33 s。
- 对照组用同一提示词和种子，但不加指令。
- 抬手用 MediaPipe Pose 的手腕高度判断；眨眼和点头用 FaceMesh 指标，并逐帧目视核对。

**动作响应**：

| 指令 | 结果 |
| --- | --- |
| 抬起右手 | 3 次运行全部执行（种子 42、7，以及预编码版）。手腕在分块生效后 0.21–0.25 s 开始抬起，窗口内 62–94% 的帧保持举手；下一条指令到来后放下。对照组始终没有抬手 |
| 眨两次眼 | 2 个种子都执行：生效后 0.2–0.6 s 第一次闭眼，约 9.4–9.6 s 第二次；对照组只在约 9.6 s 有一次自然眨眼 |
| 点两下头 | 2 个种子都看不出与对照组有区别，指令没有被执行 |

**切换代价（单卡）**：
- 每条新指令都要先经过 Qwen3-VL 文本编码器。在单卡上它的 26 GB FP8 权重按块从主机内存加载，导致切换所在的分块卡住：
  - 种子 42：17.5 / 11.0 / 6.7 s；种子 7：17.0 / 5.1 / 4.4 s；正常分块约 0.74 s。
  - 其中文本编码本身占 16.6 / 10.2 / 5.9 s。前几次更慢，是因为权重还没进页缓存。
- 实验封装 `infer_resident.py` 加了 `DA_PRECODE_MOTIONS=1`：生成开始前把所有指令句预先编码并缓存。之后三次切换的分块耗时为 0.775 / 0.800 / 0.795 s，只比平常多约 0.05 s。
  - 预编码是一次性开销：冷启动时 3 条指令共 20.8 s，服务启动时做一次即可。
  - 与不预编码相比，输出不是逐字节一致（逐帧平均像素差 3.5/255），但动作表现相同。

**对实时对话的意义**：
- Realita 可以按文字指令完成**抬手**这类明显的肢体动作和**眨眼**，响应发生在指令生效后的第一个分块内。**点头**这类细微头部动作不可靠。
- 一条口头指令从说出到画面响应，需要依次经过：VAD 判停（约 0.6 s）→ ASR → 由 LLM 或关键词把指令映射成动作句 → 等到下一个分块边界（0–0.71 s）→ 生成该分块（约 0.74 s）→ 播放缓冲。保守估计在 1.5–3 s 量级，端到端时延未测。
- 单卡上必须使用**预先编码好的固定动作库**。任意的自由文本指令每次都要几秒到十几秒的编码，会让画面停顿。
- Realita 目前没有接入 OAC，指令到动作句的映射也还没实现。单卡实时只在 384×640 左右勉强可行（见上文）。

**线上 Ditto 的能力边界**：
- Ditto 只移动人脸和头部的关键点，身体和手是原图像素，**不能抬手**。
- 上游支持逐帧指定头部姿态（`delta_pitch` / `delta_yaw` / `delta_roll`）、表情偏移（`delta_exp`）和眨眼序列。点头、摇头、转头、眨眼可以用程序精确驱动，但当前 `da_bridge` 还没有接这些控制。
- 桌面端「画作口型」模式已有根据回复文本触发点头、摇头、侧倾的逻辑（`portraitMotion.ts`），可以扩展到用户指令。

视频 `realita_commands.mp4` / `.webm` 并排播放对照组和两个种子的指令运行，画面上方显示当前指令。曲线图见 `commands_analysis.png`，眨眼和点头窗口的人脸序列见 `cmd_blink_seq.jpg` 和 `cmd_nod_seq.jpg`。

## 4. 建议

1. **短期仍以 FlashHead Lite + Ditto 为主**。本轮没有发现同样单卡实时、单图驱动、许可更宽松并且画质明显更好的替代方案。
2. **MuseTalk 1.5 作为「真人模板视频」形象的候选**。OAC 已有完整的流式处理器，只需初始化子模块并下载约 4.2 GB 权重。下一步是用 WebRTC 测首音、打断和音画同步，并试着把 1 秒切片缩短到 0.2–0.4 秒。商用前先确认 HDTF 授权。
3. **IMTalker 值得做流式封装**。在本轮输入下它的口型与 FlashHead Lite 相当，渲染更快，许可也相对宽松。工作量在于把 50 帧离线分块改成短块，并给音频编码加窗。
4. **AVTR-1 和 Avatar Forcing 只作研究对照**。两者都有倾听反应，延迟低，但渲染器或权重是非商用许可。AVTR-1 需要先用 HF 账号同意条款，并在 `sm_120` 上构建 TensorRT 引擎。Avatar Forcing 已验证可以流式生成（见上文接入评估），可以作为非商用的实验引擎，按 Ditto 的方式接入 `da_bridge`。
5. **FlashHead Pro** 要等上游 FP8 加速路径验证后再考虑，需要升级子模块并引入额外的 FP8 算子依赖。**Realita** 不适合在当前单卡链路上做实时数字人：实时需要降到 288–384 宽的低分辨率。可以继续用它离线生成动作片段，但要用官方结构化提示词格式（模板见 [data/realita-prompts/](data/realita-prompts/)），否则容易出现字幕和现代化的脸。其他**流式 DiT**（Kling AvatarForcing、GAIR LiveTalk）同样需要独占一整张卡。当前主板（ASUS PRIME Z790-P WIFI）只有一条 CPU 直连的 Gen5 x16 插槽，第二张卡只能走芯片组 Gen4 x4，所以本机不适合做序列并行、张量并行这类每层都要通信的多卡推理。要让一个模型同时用上两张卡，应按组件拆分（大模型主干在 GPU0，VAE、文本编码器等放 GPU1）。Realita 按这种方式在 384×640 达到稳定实时（27.8 FPS）。

## 复现

实验目录为测试主机的 `~/da-lab/survey/`，不入库。`run_gpu1.sh` 在线上有活动会话时会拒绝启动。模型下载约 14 GB（MuseTalk、IMTalker、FlashHead Pro），Avatar Forcing 权重另需约 0.8 GB（从 Google Drive 下载）。

```bash
cd ~/da-lab/survey
./run_gpu1.sh bench_musetalk.py photo 5          # 另一个模板：yongen
./run_gpu1.sh bench_flashhead.py crop lite       # Pro：crop pro；编译：--image da-lab:flashhead-cc ... crop pro model
LAB_ENTRY=/opt/oac/.venv/bin/python ./run_gpu1.sh /lab/ditto_stream.py /survey/out/ditto_stream_photo.mp4 \
  '{"source": "/lab/inputs/demo_woman_1024.jpg", "lead_silence_s": 0}'
./run_gpu1.sh bench_imtalker.py 10 2
./run_gpu1.sh bench_avatarforcing.py 10
./run_gpu1.sh bench_af_stream.py                 # Avatar Forcing 流式原型与离线对照
./run_gpu1.sh af_stream_mem.py                   # 流式显存和首块耗时
./run_gpu1.sh eval_video.py <run_name>           # 输出 out/<run_name>.eval.json
./run_gpu1.sh compose_sheet.py                   # 逐帧对照图
./run_gpu1.sh compose_compare.py                 # 8 格并排视频：out/compare_{face,native}.{mp4,webm}
./run_realita.sh                                 # Realita 成片：不停线上服务，出现会话时自动中止
./run_gpu1.sh realita_prep.py /survey/out/realita.<id>   # 对齐到 25 fps 时间轴，并记录耗时
# 独占测试（先 ./simple_run.py stop，结束后 ./simple_run.py start）：
NAME=res_384x640 MODE=resident SIZE_H=640 SIZE_W=384 FRAMES=345 GPU=1 GPU_SAMPLE_MS=100 ./realita_bench.sh
NAME=sp2_544x960 MODE=resident SP=2 SIZE_H=960 SIZE_W=544 FRAMES=345 GPU_SAMPLE_MS=100 ./realita_bench.sh
python3 realita_timing.py out/realita-runs/<name>; python3 realita_busy.py out/realita-runs/<name>
# 换输入图：SURVEY_PHOTO=/lab/inputs/monalisa.jpg SURVEY_TAG=_mona ./run_gpu1.sh bench_<model>.py ...
SURVEY_PHOTO=/lab/inputs/monalisa.jpg ./run_gpu1.sh compose_compare.py mona   # 蒙娜丽莎 9 格视频
# Realita 提示词对照（独占 GPU；模板复制到 ~/da-lab/survey/prompts/）：
NAME=m384_struct_s42 MODE=resident SIZE_H=640 SIZE_W=384 FRAMES=345 SEED=42 GPU=1 IMAGE=$HOME/da-lab/inputs/monalisa.jpg \
  PROMPT="$(cat prompts/mona_global.txt)" MOTION="$(cat prompts/mona_motion.txt)" ./realita_bench.sh
./run_gpu1.sh realita_prep.py /survey/out/realita-runs/m384_struct_s42 realita_m384_struct_s42
./run_gpu1.sh eval_face_fidelity.py /lab/inputs/monalisa.jpg realita_m384_struct_s42   # 相似度、嘴宽、露齿帧、字幕抽帧
SURVEY_PHOTO=/lab/inputs/monalisa.jpg ./run_gpu1.sh compose_compare.py prompt # 提示词对照 8 格视频
# 动作指令（独占 GPU0）：MOTIONS_JSON 指定动作列表，PRECODE=1 启用预编码
NAME=mona_cmd_pre_s42 PRECODE=1 MODE=resident SIZE_H=640 SIZE_W=384 FRAMES=345 SEED=42 GPU=0 IMAGE=$HOME/da-lab/inputs/monalisa.jpg \
  PROMPT="$(cat prompts/mona_global.txt)" MOTIONS_JSON=$PWD/prompts/mona_commands.json ./realita_bench.sh
./run_gpu1.sh analyze_commands.py /survey/out/commands_analysis.json mona_cmd_s42 mona_cmd_s7 mona_cmd_pre_s42 m384_struct_s42
./run_gpu1.sh cmd_video.py                       # 指令演示视频 out/realita_commands.{mp4,webm}
```

版本、权重修订、输入哈希和全部原始指标见 [data/model-survey-2026-12.json](data/model-survey-2026-12.json)。
