# Realita 实时体验模式

相册「整图渲染」通话可以改用 [SenseNova-Realita](https://github.com/OpenSenseNova/SenseNova-Realita) 实时生成整张画面，并支持用按钮或语音让数字人做预设动作（抬手、眨眼等）。这是体验模式：需要整张 GPU0，期间本地 vLLM 停用，LLM 改走 Codex。默认部署仍是 Ditto。

所有数字均为 2026-12-18 在本机（2 × RTX 5090，31 GB 内存，驱动 595.112.07）实测，LightX2V 锁定 `20701d4`，FP8 权重。

## 架构

```text
桌面端 ──WebRTC──▶ OAC（GPU1）：VAD → ASR → LLM 桥 → TTS → RealitaProcessor ──TCP 127.0.0.1:8390──▶ realita-live
   │                                                           ▲  16 kHz 音频块 + 动作 id       DiT（GPU0，常驻）
   └──控制 WS──▶ 编排器：avatar.motion / 语音关键词 ──内部 HTTP──┘  ◀── 17 帧 RGB（24 fps）     视频 VAE（GPU1）
```

- **realita-live 服务**（[`services/realita-live`](../services/realita-live/)）：在 LightX2V 镜像里常驻模型，同时只服务一个会话。它复用 LightX2V 的调度器、KV 缓存和流式 VAE 解码器，但按块输入音频和动作：每块 17 帧（24 fps，0.708 s），音频按 0.708 s 切块送入，动作提示词在块边界切换。视频 VAE 放在 GPU1，与 DiT 的 clean KV 计算重叠。
- **OAC 侧**（[`realita_processor.py`](../services/avatar-adapter/oac_handlers/da_bridge/realita_processor.py)）：把 TTS 音频拼成块（空闲时补静音），把 24 fps 画面映射到 WebRTC 的 25 fps（每秒重复一帧），每帧配同一时间轴位置的 40 ms 原始 TTS 音频，所以口型和声音同步。
- **动作指令**：编排器收到客户端 `avatar.motion`，或在用户话语中识别到关键词（“把手抬起来”“眨眨眼”），就调用 OAC 内部接口；OAC 在下一个发送的块上带上动作 id。动作提示词保持该动作的块数（约 2.8–4.2 s）后自动回到基础提示词。协议见 [protocol.md](architecture/protocol.md)。

## 启用与恢复

前置：已按 [Realita 双模型原型](benchmarks/ditto-realita-poc.md)准备好 Realita 目录（LightX2V 检出与 FP8 权重，目录下有 `LightX2V/`、`base/`、`fp8/`、`compact-original/`、`runtime-extras/`、`verified-adaln-cache/`），并在 `deploy/.env` 写入一次 `DA_REALITA_ROOT=/absolute/path/to/realita-poc`。之后一行命令切换：

```bash
./simple_run.py model realita   # 切到 Realita
./simple_run.py model ditto     # 恢复 Ditto + 本地 vLLM
./simple_run.py model           # 查看当前模型
```

`model` 会改写 `deploy/.env` 中的 `DA_WHOLE_SCENE_RENDERER`，重建 `oac` 和编排器，停掉另一模式占用 GPU 的服务，然后等待全部就绪。有活动会话时会拒绝执行，加 `--force` 才继续。`--dry-run` 只打印将执行的操作。

- **LLM 自动回退**：Realita 需要整张 `DA_REALITA_GPU`。本地 vLLM 在同一张卡上时（`COMPOSE_PROFILES` 含 `local-llm` 且 `DA_LLM_GPU` 相同），`scripts/compose_up.sh` 在本次运行中不启动 vLLM。原来指向本地 vLLM 的 `DA_LLM_PROVIDER=openai` 改用 `DA_REALITA_LLM_PROVIDER`（默认 `codex`）。`deploy/.env` 中的 vLLM 配置保持不变，切回 `ditto` 后自动恢复。云端 OpenAI 兼容 LLM，或放在其他 GPU 上的 vLLM，都不受影响。
- **耗时**：切到 Realita 约 95 s（加载 21 s，用 2:3 画布预热 69 s）。首次启动还要编码动作提示词，每条约 17 s，之后有磁盘缓存。切回 Ditto 约 155 s，主要是 vLLM 加载。之前开始的通话先显示原图并正常对话，Realita 就绪后自动切到实时画面。
- `compose_up.sh` 会检查 Realita 权重是否齐全，并自动加上 `realita` profile。

其他可选变量：`DA_REALITA_GPU`（默认 0）、`DA_REALITA_VAE_GPU`（默认 1）、`DA_REALITA_PORT`（8390）、`DA_REALITA_PIXELS`（每帧像素预算，默认 221184，即 2:3 照片用 384×576）、`DA_REALITA_CACHE`（默认 `~/.cache/da-realita`，存放编译缓存和动作提示词编码）。服务与 OAC 共用 `DA_INTERNAL_LLM_KEY` 作为连接令牌，只监听 127.0.0.1。

## 客户端体验

1. 相册选择照片，渲染方式选「整图渲染」。
2. 通话左上角出现动作按钮（服务就绪时才有）。点按钮，或直接说“把手抬起来”“眨眨眼”“点点头”等。语音指令会让 LLM 简短回应，例如“好呀，我眨眼啦”。
3. 同一会话两次动作至少间隔 1.5 s；前面带“别/不要/不用”的说法不会触发。

预设动作与关键词在 [`library.json`](../services/realita-live/realita_live/library.json) 中维护（结构化提示词格式，见[提示词对照](benchmarks/model-survey-2026-12.md#realita-提示词对照为什么会画成现代女性)）。修改后重启 `realita` 容器，新提示词会重新编码一次（每条约 17 s，之后有磁盘缓存）。

## 实测

| 项 | 结果 |
| --- | --- |
| 每块生成耗时（实时预算 708 ms） | 384×576：589–594 ms（连续 100 块 0 块超时）；352×640：630–638 ms |
| 对比：VAE 不拆到 GPU1 | 384×576 单卡 694 ms（只有 2% 余量，不可用）；352×512 单卡 605 ms |
| 阶段（384×576，单卡测得） | 4 步去噪 440 ms，clean KV 108 ms，VAE 解码 134 ms；拆分后解码在 GPU1 上与 clean KV 重叠，只剩约 25 ms 等待 |
| 显存 | GPU0 约 23 GB（空闲）、峰值约 27 GB；GPU1 增加约 3.3 GB（与 OAC 合计约 9.7 GB） |
| 内存 | realita 容器约 3.6 GB；26 GB 文本编码器经页缓存读取，容器上限 22 GB |
| 新照片首次准备 | 约 32 s（编码照片和全局提示词），期间显示原图、语音正常。同一张照片再次通话 0.3 s |
| 新画布比例的首个会话 | 前 9–10 块在编译，画面会停顿约 1 s（本次 352×640：24 次停帧，均在开头）。2:3 画布已在启动时预热 |
| 回复开口延迟 | 第一段 TTS 音频到画面开口 1.4–2.1 s（等待当前块、生成本块、VAE 需要下一块的前两帧） |
| 动作生效 | 按钮到手开始抬起 2.3 s（经 WebRTC 录制测得）；语音指令在 LLM 请求时下发 |
| 打断 | 声音在 0.2 s 内停止；已在途的说话帧不显示，画面停住约 2 s 后继续 |
| 口型 | 引擎直出（含首尾静音）LSE-C 5.85、AV 偏移 0；经 WebRTC 录制的纯说话片段 LSE-C 5.65、偏移 −2 帧（含 aiortc 接收端音视频缓冲差，见 `rtc_bench.py`） |
| 动作跟随 | 抬手、眨眼经端到端通话验证（蒙娜丽莎与写实照片各一次）。此前离线：抬手 3/3、眨眼 2/2，点头不可见。挥手、微笑、摇头、向左/右看、歪头、手放胸口未验证 |

端到端测试流程：会话创建 → `layout=whole_scene` 上传照片 → WebRTC 通话 → 文本回合 → 空闲时按钮动作 → “请你眨眨眼。” → 长回复中打断。LLM 为 Codex，首 token 1.6–11 s，比本地 vLLM 慢，是体验模式下回复慢的主要原因。

## 限制

- 一张 GPU0 只能跑一路 Realita，也不能和 vLLM 共存；`DA_MAX_SESSIONS` 应保持 1。
- 单次会话最长 15 分钟（`realita_max_seconds`），之后画面退回原图，语音不受影响。服务异常时同样退回原图。
- 动作按 0.708 s 的块生效，不能精确到帧；同一时间只保持一个动作。目前只有预设动作，自定义文字动作需要临时编码（约 17 s，会卡住画面），未开放。
- 通用提示词不描述照片内容。蒙娜丽莎这类画作的脸仍会略偏现代化；可在 `library.json` 中按需调整，暂不支持按照片单独配置。
- VAE 与 OAC 共用 GPU1；Ditto 在此模式下不加载。
- 首次使用某张照片需要约 32 s 准备，客户端目前没有提示进度。

## 许可

Realita 推理代码（LightX2V）为 Apache-2.0，权重受 [MiniMax H3 Community License Agreement](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) 约束，包括适用地区、分发条件，以及禁止用输出改进其他模型等条款。体验和演示前按条款核对；照片须为自有或已获授权的肖像。详见 [licenses.md](licenses.md)。
