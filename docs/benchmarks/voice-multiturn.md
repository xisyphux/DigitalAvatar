# 语音多轮对话：只响应第一句、首音慢、声音先于画面

- 日期：2026-11-20；整理数据：[data/voice-multiturn.json](data/voice-multiturn.json)
- 起因：用户在 Mac 客户端复测时反馈三个问题：
  1. 响应仍然慢；
  2. 数字人的声音比画面先到；
  3. 只有第一次说话有回复，之后再说话都没有反应。
- 栈：`scripts/compose_up.sh` 启动的 `da-orchestrator:dev-codex`（Codex，`DA_CODEX_EFFORT=low`）+ `da-oac:dev`（LiteAvatar 跑在 GPU0；Edge TTS；SenseVoice；Silero VAD）。
- 复测客户端是本机运行的 `rtc_bench.py --voice-rounds 3`：麦克风轨道播放预录的语音，因此会经过 VAD 和 ASR。

## 1. 只有第一句有回复

**根因：** 上游 Edge TTS 只把旧的 `avatar_text_end` 元数据当作“一段回复结束”的标记。但锁定版本的 `openai_compatible` LLM 处理器用 `finish_stream`（`is_last_data`）来结束文本流，从不设置这个元数据。因此 TTS 永远不会发出最后一个音频包，接下来发生连锁反应：

1. LiteAvatar 一直停在 SPEAKING 状态；
2. `CLIENT_PLAYBACK` 流始终没有结束；
3. Silero VAD 是半双工的，只有收到播放结束信号才会重新开启。

于是从第二句起，麦克风输入全部被忽略。

**修复：** 改动在 [tts_handler_edgetts_interruptible.py](../../services/avatar-adapter/oac_handlers/da_bridge/tts_handler_edgetts_interruptible.py)。

- 两种结束标记（`is_last_data` 或 `avatar_text_end`）都识别。
- 即使最后一句合成失败或为空，也一定发出带 `finish_stream` 的结束包。
- 复核并行合成时补充了两项回归修复：取消的慢请求不再阻塞输出队列中的新回复；会话销毁后，未完成的合成结果和结束包都不能继续提交。两个测试在修复前均失败，修复后通过。

## 2. 首音慢

修复前，用户 Mac 会话的服务端日志与本机语音复测给出的拆解如下：

| 环节 | 耗时 | 说明 |
| --- | --- | --- |
| VAD 结束事件 → ASR / LLM 输入 | 0.1–0.3 s | 不含 VAD 尾音等待；`end_delay` 5000 个采样，约 0.31 s |
| VAD 把一句话切成两段时，旧请求阻塞新请求 | 最多约 2.56 s | 上游 LLM 处理器只有在收到下一个流块时才检查取消，所以新请求要等旧请求出第一个 token 才能发出 |
| Codex 首个文本增量 | 1.9–2.5 s（复用线程或备用线程）；编排器重启后的首轮 4.8 s | 详见[时延分析](latency-analysis.md) |
| Edge TTS 首句 | 1.05–2.2 s | 每一句都要新建一次 websocket |

### 2.1 修复

1. **SSE 心跳**（[llm_proxy.py](../../services/orchestrator/da_orchestrator/llm_proxy.py)）：编排器在等待 LLM 时，每 0.25 s 发送一个空增量，让 OAC 能及时发现请求已被新请求取代。
2. **TTS 并行合成、严格按序输出**：后续句子与当前句子并行合成，播放顺序保持不变。
3. **Edge TTS 长连接池**：[edge_tts_pool.py](../../services/avatar-adapter/oac_handlers/da_bridge/edge_tts_pool.py)，配置项 `Edge_TTS.persistent_connections`，默认 `True`。
   - 有会话时预热 1 条连接。
   - 空闲连接每 8 s 发送一次 `speech.config` 保活，超过 15 s 未使用或存活超过 300 s 的连接会被丢弃。
   - 复用的连接若发送失败，换一条新连接重试一次；新连接失败则直接报错，回退由上层处理。
   - 池请求被取消时丢弃连接；TTS 文本流被打断时，输出队列立即跳过旧结果。已在工作线程中发出的同步合成仍可能继续至完成或超时，不等同于网络请求立即取消。
   - OAC 加载 TTS 时预合成一句，提前付掉首次 MP3 解码约 0.5 s 的初始化开销。

### 2.2 Edge TTS 实测（OAC 容器内，真实 Edge 服务）

| 场景 | 结果 |
| --- | --- |
| 新建 websocket | 395–993 ms |
| 已建好的连接：首个音频块 / 整句 | 114–194 ms / 213–394 ms |
| 同一连接连续请求 | 6 次全部成功，包括中间空闲 5 s 的那次 |
| 空闲后可否复用（不保活） | 20 s 后可以；32 s、45 s 后不行 |
| WebSocket ping（aiohttp `heartbeat=10`）能否保活 | 不能 |
| 每 10 s 重发 `speech.config` 能否保活 | 能，70 s 后仍可用 |
| 已失效连接的表现 | `ws.closed` 仍为 `False`，发送时才报 `Cannot write to closing transport` |
| 连接池 vs `edge_tts.Communicate`，4 句 | 275–346 ms vs 783–1486 ms，解码出的音频时长一致 |
| 连接池：空闲 25 s 后再请求 | 417 ms，没有新建连接 |

## 3. 声音先于画面

- **视频卡顿：** 修复前，接收端的 REMB 码率估计只要有小幅波动，aiortc 就会重建 H.264 编码器。约 100 s 内重建 27 次，每次都要等一个关键帧，画面卡住，而声音照常播放。
  - 修复：[client_handler_rtc_server_ice.py](../../services/avatar-adapter/oac_handlers/da_bridge/client_handler_rtc_server_ice.py) 为码率变化加了滞回，配置项 `RtcClient.video_bitrate_hysteresis`，默认 `True`。
    - 降码率：新码率不高于当前的 70%，且距上次调整 ≥ 2 s，才生效。
    - 升码率：新码率不低于当前的 150%，且距上次调整 ≥ 8 s，才生效。
  - 修复后，每次会话只在开头创建 2 次编码器。
- **不能据此宣布 Mac 音画已同步：**
  - fastrtc 的音频轨与视频轨独立调度，空闲时也发送静音帧；这不保证同一媒体内容在客户端同时呈现。
  - 下表 −20 到 +40 ms 是服务器回环的包络相关性估计，不是扬声器和屏幕的实测。固定缓冲补偿没有经过端到端标定，不能拿这个估计直接与人的可察觉阈值比较。
  - 浏览器会使用 RTCP SR 做同步，但发送端的时间映射、接收端缓冲、解码、显示与音频输出设备仍可能引入偏差。码率滞回减少了编码器重建，不足以证明原 Mac 客户端的声音超前已经消失。
  - 未在缺乏播放端证据时盲目给所有会话增加固定音频延迟。
- **bench 的补偿假设：** aiortc 1.16 接收端的预取和帧重组行为用于近似估计。
  - 音频要攒满 4 个包才输出，约 80 ms。
  - 视频要等下一帧的第一个包到达才输出当前帧，25 fps 下约 40 ms。
  - 原估计只包含音频的 80 ms；现在使用 `RECEIVER_SKEW_MS = 80 − 40`。实际调度、解码、丢包等并不总符合这一固定值。
  - `raw/` 中已有的 JSON 是按旧口径记录的。本文表格已减去 40 ms。
- **Mac 端辅助诊断：** 桌面端 HUD 新增两行，见 [apps/desktop/README.md](../../apps/desktop/README.md#性能-hud)。
  - **“轨道估计 ±N ms · 未校准”**：用 `requestVideoFrameCallback` 测嘴部区域，与独立 WebAudio 分支的远端音轨包络做相关性估计。这个分支并非 `<video>` 的扬声器播放链路，因此不能声称测到了用户实际听见的声音。
  - **“缓冲 音/视”**：来自 getStats 的抖动缓冲时延，同一行还显示关键帧数与丢帧数。
  - 修复了诊断误报：视频已经停止更新时，不再把最后一个口型样本延伸到整个窗口并显示“0 ms”；无有效语音或完整采样时清除旧读数；相关系数按实际重叠区间归一化。
  - 最终需用原 Electron 客户端实际播放或同时录到屏幕和扬声器的素材确认，不能仅以 HUD 为验收标准。

## 4. 修复前后（本机 `rtc_bench.py`，语音输入，真实 Codex）

| 指标 | 修复前 | 结束标记 + 心跳 + 码率滞回 | 再加 TTS 连接池 |
| --- | --- | --- | --- |
| 有回复的轮次 | 1 / 2 | 3 / 3 | 3 / 3 |
| 说完 → 首段音频（ms） | 6420 | 6821 / 4679 / 4001 | 3962 / 3048 / 2995 |
| 编排器首 token（ms） | 3945 | 4810\* / 1951 / 2345 | 3048 / 1901 / 2522 |
| Edge TTS 首句合成（ms） | 未统计 | 1050–2200 | 294 / 693 / 360 |
| H.264 编码器创建次数 | 约 100 s 内 27 次 | 2 | 2 |
| 口型互相关滞后（ms，正值 = 画面晚） | — | 0 / −20 / 0 | +20 / +40 / +20 |

\* 编排器重启后的第一轮还没有备用线程，属于冷启动。

- 加入连接池后，复用线程的两轮从说完到首音约 3.0 s。其中 Codex 首 token 占 1.9–2.5 s，是剩下的主要开销。
- 每组只有 2–3 轮，只能说明量级。
- “说完”指预录片段结束的时刻，包含 VAD 尾音等待；首音测量点在 aiortc 抖动缓冲之后，含约 80 ms 的预取。

## 5. Mac 播放链路复核

本次实际使用 Mac 上的 VS Code 集成浏览器运行仓库中的 React 页面，而不是服务器上的 aiortc 回环。环境为 Chromium 150 / Electron 43.8.9，**不是用户独立运行的 Electron 45 客户端**。

- 使用已有 Edge TTS 合成的两段中文 WAV，通过 `MediaStreamAudioDestinationNode` 注入麦克风轨；没有访问物理摄像头或麦克风，也没有上传摄像头画面。
- 临时 Vite 同源代理仅转发信令/控制，WebRTC 媒体经局域网直连。测试页面为 HTTP，测试脚本补充了 `crypto.randomUUID` 并替换媒体采集接口；正式客户端的安全上下文与权限路径未覆盖。
- **3 轮语音均收到 ASR、回复及 `CLIENT_PLAYBACK` 结束事件**，没有使用文字输入绕过 VAD。第二、三轮录音结束 → 远端音轨首音为 **2610 / 3120 ms**。第一轮采样器附加得太晚，首音值作废，不纳入统计。
- 页面视频为 890×1920，采样期间 25 FPS，`framesDropped=0`、`freezeCount=0`。
- 旧版 HUD 的估计在 **−80 到 +120 ms** 间变化，且静音后仍显示旧结果。它既不能证明音画对齐，也不应被用来自动设置音频延迟。
- 另用一轮测试尝试从 `createMediaElementSource(video)` 读取实际播放器音频；在该浏览器的 WebRTC `srcObject` 路径中读取到的都是零，不能用于扬声器测量。没有把这轮实验混入上面的三轮统计。
- 修正后的估计器另在同一 Mac 浏览器用静音合成流验证：人为设置视频晚 160 ms，测得 160 ms（相关系数约 0.926–0.968）；随后静音时清除了旧读数。这只验证采样/估计算法，不是物理音画标定。
- 测试会话已删除，临时代理与采样器在验证结束后关闭。数据见 [data/voice-multiturn.json](data/voice-multiturn.json)。

**结论：多轮语音已在 Mac 浏览器的软件链路复测；原独立 Electron 客户端的物理音画同步仍未验收，不能写成“三个问题全部解决”。**

## 6. 限制

- VAD 是半双工的：数字人说话时不检测用户语音，因此不能用语音打断，只能点击或用手势打断。
- 编排器重启后的第一轮仍是 Codex 冷启动（约 4.8 s）。要消除它，需要在 warmup 时就拿到 OAC 的 persona，才能预建备用线程。
- Edge TTS 是公网服务，耗时会波动；连接池对新建连接时的网络抖动无能为力。并行合成的第 2、3 句仍可能新建连接，但它们不在首音的关键路径上。
- Mac 集成浏览器的播放、缓冲已采样；原独立客户端、真实麦克风、扬声器/蓝牙输出和显示设备的最终音画同步仍需现场复测。HUD 仅供排查，不是验收仪器。

## 7. 最终构建验证

- `uv run pytest -q -p no:cacheprovider`：97 通过；`uv run ruff check .` 和 README 中的 `uv run mypy ...` 命令通过（23 个源文件）。
- `third_party/OpenAvatarChat/.venv/bin/python -m pytest services/avatar-adapter/oac_tests -q -p no:cacheprovider`：22 通过，包括取消慢合成和销毁会话的回归测试。
- `npm test -w apps/desktop`：81 通过；`npm run typecheck -w apps/desktop`、`npm run build -w apps/desktop` 通过。
- `scripts/compose_up.sh --build oac`：部署最终 TTS 队列修复；未重启 Codex 编排器。两个容器 healthy，`/readyz` 返回就绪且测试结束后 `sessions=0`。
- 最终容器再测两轮真实语音：2/2 回复，首音 **7428 / 2590 ms**，首 token **6476 / 2139 ms**；会话删除成功。新会话第一轮仍慢，不能只报告约 3 s 的较快轮次。信令 122 ms、连接首帧 857 ms；原始数据为 git 忽略的 `raw/voice_final_repair.json`。

## 8. 空 ASR 结果让 VAD 永久关闭：修复、部署问题与实测

**根因（与第 1 节独立的第二个原因）：** 用户 Mac 测试的服务端日志显示，后面的语音进入了 VAD 和 SenseVoice，但 ASR 只返回标签、没有文字（如 `<|en|><|EMO_UNKNOWN|><|Speech|><|woitn|>`）。上游处理器遇到空文本直接返回，于是没有 LLM、TTS 和播放流。半双工 VAD 在一句话结束时已关闭 `input_enabled`，只等播放结束信号来重新开启；这个信号永远不会来，之后整个会话不再收音。

**修复（`a9ee54b`）：** [asr_handler_sensevoice_empty_signal.py](../../services/avatar-adapter/oac_handlers/da_bridge/asr_handler_sensevoice_empty_signal.py) 去掉 `<|…|>` 标签后文本为空时发出 `asr_empty_result` 信号；[vad_handler_silero_asr_recovery.py](../../services/avatar-adapter/oac_handlers/da_bridge/vad_handler_silero_asr_recovery.py) 只在信号对应当前音频流、且没有进行中的 `CLIENT_PLAYBACK` 时恢复收音。

**部署时发现的缺陷（已修复）：**

- 该提交之后，线上运行的 OAC 镜像仍是修复前构建的，不含这两个处理器，修复并未真正上线。
- 用 `./simple_run.py restart --build oac` 部署后，OAC 在 `load_handlers` 阶段无声退出（退出码 0、日志无 Error），被 `restart: unless-stopped` 反复拉起，服务中断了数十秒。
- 原因：OAC 把 `handler.handler_root` 设为“定义该类的模块所在目录”。VAD 子类位于 `da_bridge/`，上游 `load()` 因此到 `da_bridge/silero_vad/…` 找 `silero_vad.onnx`，onnxruntime 抛 `NO_SUCHFILE`。子类现在把 `handler_root` 固定到上游目录（`avatar_handler_liteavatar_interruptible.py` 早已这样处理）。
- 新增回归测试 `test_vad_adapter_still_loads_the_upstream_silero_model_after_oac_registration`：模拟 OAC 注册后真正调用 `load()`。去掉固定后该测试复现 `NO_SUCHFILE`，恢复后通过。原有单测没有调用 `load()`，所以没有发现。
- 修复后重新部署，两个容器 healthy、`/readyz` 就绪；日志确认 `SileroVad`、`SenseVoice`、`Edge_TTS`、`LLMOrchestratorBridge`、`LiteAvatar` 均已加载。

**实测（本机 `rtc_bench.py`，真实 Codex，修复后的镜像）：** 同一会话 4 轮语音：正常 → 无词元音 → 正常 → 正常。

| 轮次 | 输入 | ASR 文本 | 结果 |
| --- | --- | --- | --- |
| 0 | `q1.wav` | 你好你好今天天气怎么样 | 有回复；说完 → 首音 3332 ms |
| 1 | 无词元音（见下） | （空） | 无回复（预期），bench 记为“超时” |
| 2 | `q2.wav` | 请给我讲一个简短的笑话 | **有回复**；2712 ms |
| 3 | `q1.wav` | 你好你好今天天气怎么样 | **有回复**；2973 ms |

第 1 轮时的 OAC 日志：

```text
Start of human speech
End of human speech, entering POST_END monitoring
[{'key': 'rand_key_…', 'text': '<|nospeech|><|EMO_UNKNOWN|><|Event_UNK|><|woitn|>'}]
SenseVoice returned no text; notifying VAD
VAD input re-enabled after empty ASR result for stream_3364837_2
```

随后第 2、3 轮各出现新的 `Start of human speech` 并得到回复；会话删除成功。`failed_turns=1` 就是第 1 轮，属于预期。

- **没有做修复前的对照。** 在旧镜像上重放同一素材需要再次回退并重启服务，为避免再次中断服务没有做。因此这里只能说明“恢复路径在线上生效，空识别之后的两轮被正常处理”，不是前后对比；修复前的行为依据是用户 Mac 会话的日志。
- **触发素材要同时满足两点：** VAD 打开，SenseVoice 又不返回文字。先后试过的构造里，这些**没有**触发（ASR 非空，不计为验证）：时间反转的 `q1`（被识别成日语乱码 `はい難しね…`）；/e/ 140 Hz 的元音（经 Opus 后被识别成 `<|ko|>…예`，离线 16 kHz 直测时为空，说明直测不能代表线上路径）。
- 截取真实语音的 0.2–0.7 s 片段不可靠：198 个候选里只有 1 个同时满足，且对增益、噪声、低通任一扰动都会翻转。
- 无词合成元音更稳：Silero 判为语音，而 SenseVoice 没有词可解。用 aiortc 的 Opus 编解码 + PyAV 16 kHz 重采样模拟线上路径，320 个参数组合里有 31 个在两种前后填充下都打开 VAD 且返回空文本；/i/ 在 160–250 Hz、1.6 s 形成连续的通过区。选用其中心 `/i/ 200 Hz、1.6 s、峰值 0.5`，由 [gen_wordless_clip.py](../../services/avatar-adapter/bench/gen_wordless_clip.py) 生成（确定性输出，与实测所用文件 SHA-256 一致，前缀 `bd6b2206`）。筛选在 CPU 上离线进行，未占用服务 GPU。
- 部署后另跑过一轮 4 段语音（含时间反转片段）：4/4 有回复，仅说明新处理器没有破坏常规多轮路径；因为反转语音被识别成了乱码而非空文本，那次没有触发空识别路径。

**限制：**

- 素材是合成元音，经 aiortc 麦克风轨送入；不是真人麦克风，也不是 Electron 客户端。只有一次运行（一个会话、一次空识别）。
- 默认参数之外的元音/频率没有实测；SenseVoice 或 Silero 版本变化后结果可能变化，需要重新核对日志。
- “空识别发生时数字人仍在播放”这一分支按设计继续保持关闭、等播放结束，只有单测覆盖，没有线上实测。
- 建议在真实 Mac 客户端复测“正常一句 → 沉默或杂音 → 再一句”，同时用 `./simple_run.py logs -f oac` 观察 `VAD input re-enabled after empty ASR result`。

## 复现

```bash
set -a && source deploy/.env && set +a
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --rounds 0 --interrupt-rounds 0 --voice-rounds 3 \
  --speech-wav q1.wav --speech-wav q2.wav --speech-wav q1.wav \
  --no-trigger --no-vision --timeout 25 --out docs/benchmarks/raw/voice_pool.json
docker logs --since <开始时间> digital-avatar-oac-1 2>&1 | grep -E "synthesized|edge tts connected|speech end|H.264 encoder created"
```

`q1.wav` / `q2.wav` 是 48 kHz 单声道 16 bit 的中文提问录音（约 2.6–2.8 s），由使用者自备，不随仓库提交。每轮会消耗一次 Codex 配额。

空 ASR 恢复（第 8 节）：先生成无词元音，再夹在两段正常语音之间播放，用服务日志确认。空识别那一轮会等满 `--timeout` 后记为超时，这是预期。

```bash
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/gen_wordless_clip.py wordless.wav
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --rounds 0 --interrupt-rounds 0 --voice-rounds 4 \
  --speech-wav q1.wav --speech-wav wordless.wav --speech-wav q2.wav --speech-wav q1.wav \
  --no-trigger --no-vision --timeout 12 --out docs/benchmarks/raw/voice_empty_asr_recovery.json
./simple_run.py logs -n 20000 --since 10m oac | grep -E "no text|re-enabled|Start of human speech"
```
