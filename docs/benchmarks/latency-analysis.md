# 端到端时延分析：Codex 线程复用与 WebRTC 服务端 ICE

- 日期：2026-11-20；整理数据：[data/latency-analysis.json](data/latency-analysis.json)
- 起因：用户在 Mac 客户端实测（语音输入）时，说完话后要等 5–8 s 才听到回复，连接也慢。
- 栈：`scripts/compose_up.sh` 启动的 `da-orchestrator:dev-codex`（`codex-cli 0.171.0`，`DA_CODEX_EFFORT=low`）+ `da-oac:dev`（LiteAvatar，GPU0；Edge TTS）。复测客户端为本机 `rtc_bench.py`（127.0.0.1，经数据通道发文字，不经过 VAD/ASR）。

## 1. 用户实测日志拆解（修复前，服务端时间戳）

| 轮次 | 输入 | ASR | LLM 首 token | TTS 首段音频 | 说完 → 首段音频 |
| --- | --- | --- | --- | --- | --- |
| 1 | 语音 | 0.22 s | 6.68 s | 0.87 s | ≈7.8 s |
| 2 | 手势触发 | — | 4.18 s | 1.19 s | — |
| 3 | 语音 | 0.068 s | 3.91 s | 0.98 s | ≈5.0 s |
| 4 | 手势触发 | — | 5.48 s | — | — |

- 编排器 `da_turn_first_token_ms` P50 / P95 为 5472 / 6673 ms。Codex 一旦开始输出，整段短回复约 70 ms 就能流完，所以慢在出第一个 token 之前。
- 每次建立连接，`/webrtc/offer` 都要约 5.1 s。
- VAD（silero，`end_delay` 5000 个采样，16 kHz 下约 0.31 s）和 ASR 都只占很小一部分。
- **结论**：时延主要来自 LLM 首 token（3.9–6.7 s），其次是 TTS 首音（约 0.9–1.2 s）。连接慢则是另一个独立问题（5.1 s）。

## 2. 根因

### 2.1 Codex 每个线程的固定开销（约 2.3 s）

在编排器容器内直接调用 `codex app-server` 的 JSON-RPC，从 `turn/start` 起计时：

| 场景 | 首个文本增量 |
| --- | --- |
| 每轮新建线程（原实现） | 3771 ms |
| 提前约 3 s 预建好的线程 | 2037–2543 ms |
| 同一线程的后续轮次 | 1579–1722 ms |
| 同一线程空闲 45 s 后 | 1847 ms |

- `thread/start` 会触发一次预热请求（`input_token_count=2`，约 1.8 s，异步）。另外，线程的第一轮还要多花约 0.45 s。
- 原实现每轮都新建线程（`ephemeral`），所以每轮都要承担这约 2.3 s，之后才轮到模型自身约 1.6 s 的首 token。
- 换模型或覆盖 `baseInstructions` 都没有带来稳定收益。`low` 已是最低推理档位，账号也没有可选的 service tier。

### 2.2 服务端 WebRTC 等待不可达的 STUN（约 5 s）

- 上游 `ClientHandlerRtc.setup_rtc_ui` 创建 fastrtc `Stream` 时没有传 `server_rtc_configuration`。
- 因此 aiortc 在服务端使用默认的 `stun.l.google.com:19302`。本服务器访问不到它，aioice 要等满 5 s 的收集超时才返回 answer。

## 3. 修复

1. **Codex 线程复用 + 预建**（[codex.py](../../services/orchestrator/da_orchestrator/providers/codex.py)）
   - 同一编排器会话的下一轮沿用上一轮的 Codex 线程，只发送新的一轮输入。
   - 复用前要校验 persona，以及上一轮回复与 OAC 历史中的回复一致（去掉标点后比较）；不一致、被打断或出错时，改用新线程重放完整历史。
   - 始终预建一个备用线程，新会话的第一轮直接使用它。
   - 实时感知上下文从开发者指令移到每轮输入中，让线程的指令保持不变。
   - 匹配只按会话 id 进行，不会把内容匹配到其他会话。
   - 开关：`DA_CODEX_REUSE_THREADS` / `DA_CODEX_PRESTART_THREADS` / `DA_CODEX_THREAD_IDLE_S`（默认 true / true / 600）。
2. **服务端 ICE 显式配置**（[client_handler_rtc_server_ice.py](../../services/avatar-adapter/oac_handlers/da_bridge/client_handler_rtc_server_ice.py)）
   - 在上游 RtcClient 之上加一个 `server_ice_servers` 配置。默认 `[]`，即服务端只用 host 候选；配置了 `DA_OAC_TURN_CONFIG_JSON` 时，同一组 TURN 也交给服务端 peer。
   - 未修改上游源码。

## 4. 修复前后（同一构建，本机 `rtc_bench.py`）

### 4.1 连接（`--rounds 0`，不消耗 LLM）

| 指标 | 修复前（n=2） | 修复后（n=3） |
| --- | --- | --- |
| 信令（offer POST → answer） | 5131 / 5132 ms | 117 / 133 / 128 ms |
| offer → 首帧视频 | 5805 / 5814 ms | 12617\* / 836 / 834 ms |

\* 容器刚启动后的第一个会话：它要等 LiteAvatar 首次推理预热完成（日志为 30 帧 25.4 s），与 ICE 无关。

### 4.2 Codex 对话（真实 Codex，文字输入，每轮一句短问候）

| 场景 | 编排器首 token（ms） | 首段音频（ms） |
| --- | --- | --- |
| 关闭复用与预建（相当于原实现），4 轮 | 4485 / 3933 / 4571 / 4944 | 5875 / 5729 / 5953 / 6374 |
| 开启，会话 A（重启后尚无备用线程），4 轮 | 4636 / **1568 / 1672 / 1884** | 6766 / **2801 / 3128 / 3286** |
| 开启，会话 B（首轮使用备用线程），2 轮 | **2326** / **1563** | **3852** / **3130** |

- 复用线程的轮次，首 token 从约 3.9–4.9 s 降到约 1.6–1.9 s，首音从约 5.7–6.4 s 降到约 2.8–3.3 s。
- 新会话的首轮使用备用线程，首 token 为 2.3 s。
- 只有编排器重启后的第一轮还是冷启动（4.6 s）。
- 文字出现 → 首段音频约 1.2–1.9 s，这段是 Edge TTS（日志中约 0.9–1.2 s）加上 LiteAvatar 与 RTC 的耗时，是现在第二大的开销。
- 最终构建（加入取消安全的线程获取）重启后又冒烟了 2 轮：首 token 4188（冷启动）/ 1873 ms，首音 7263 / 3955 ms。这一次文字 → 首音为 2.0–2.9 s，说明 Edge TTS 等公网服务的波动明显。
- 每组只有 2–4 轮，只能说明量级，不能当作 P95。

## 5. 限制

- 复测走的是本机文字输入，不含 VAD 尾音等待（约 0.31 s）和 ASR（0.07–0.22 s），也不含 Mac 端的网络、抖动缓冲与渲染。Mac 端的实际时延未测。
- 线程保存在 app-server 内存中（`ephemeral`）。稳态下最多有 1 个备用线程和 16 个空闲会话线程，空闲 600 s 后释放；会话关闭时不会主动释放，靠 TTL 和 LRU 回收。
- 备用线程长时间（例如数小时）空闲后，其首 token 时延未测。
- Codex app-server 接口仍是 experimental，升级 `codex-cli` 后需要复测。
- 跨 NAT 访问时，服务端只有 host 候选，必须配置 TURN（`--profile turn` + `DA_OAC_TURN_CONFIG_JSON`）。

## 6. 进一步优化方向（未实施）

| 方向 | 预期 | 代价 |
| --- | --- | --- |
| LLM 改用 OpenAI 兼容 API（DashScope 等）或 GPU1 上的本地 vLLM | 首 token 通常可到数百 ms，具体需实测 | 需要 API Key，或下载模型并占用 GPU1 |
| 本地 TTS（如 CosyVoice）或更早切出第一个短句 | 首音再省数百 ms，需实测（Edge TTS 已改为长连接，见[语音多轮对话](voice-multiturn.md)） | 下载模型、占用显存 |
| 将 OAC 的 persona 传给编排器，在 warmup 时预建备用线程 | 消除重启后首轮的冷启动 | 两处配置要保持一致 |
| Mac 客户端埋点（说完 → 首帧口型） | 补齐客户端时延数据（口型同步与抖动缓冲已加入 HUD，见[语音多轮对话](voice-multiturn.md)） | 无 |

## 复现

```bash
set -a && source deploy/.env && set +a
# 连接（不消耗 LLM 配额）
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --rounds 0 --interrupt-rounds 0 --no-trigger --no-vision --warmup-s 0 --out docs/benchmarks/raw/after_1.json
# Codex 对话（每轮消耗一次 ChatGPT 配额）
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --rounds 4 --interrupt-rounds 0 --no-trigger --no-vision --out docs/benchmarks/raw/codex_new_A.json
```

对照组：通过临时的 compose override 给编排器设置 `DA_CODEX_REUSE_THREADS=false`、`DA_CODEX_PRESTART_THREADS=false` 后重跑。

---

# Webex 通话的开口时延（2026-12-25）

## 1. 实测拆解（真实通话，Tyrion Qu 来电，16 轮）

对方说完到数字人开口（Ditto 首个说话帧）中位数 **3.04 s**，p90 3.39 s，最大 3.78 s。服务端时间戳拆解如下：

| 阶段 | 中位数 | 说明 |
| --- | --- | --- |
| 判停等待 | 1.41 s | VAD `end_delay` 0.8 s + 合并观察窗口 0.6 s。为避免回答半句话（A1），每一轮都等满 |
| 语音识别 | 0.15–0.3 s | 与观察窗口重叠，不单独计时 |
| LLM 首字 | ~0.12 s | vLLM Qwen3.6 |
| Edge TTS 首段音频 | 0.9 s（p90 1.86 s，最大 3.9 s） | 见第 2 节 |
| Ditto 开口 | 0.73 s | 收到首段音频到第一个说话帧，渲染器自身的启动延迟 |

## 2. 原因与修复

- **Edge TTS 走 IPv6 很慢**：`speech.platform.bing.com` 解析时 IPv6 在前，从 GPU 服务器走 IPv6 的 TLS 握手要 2.6–2.7 s，走 IPv4 只要 0.14 s。这通 3.5 分钟的电话新建了 29 个连接，每个约 2.85 s。连接池改为默认走 IPv4（`DA_EDGE_TTS_IP_FAMILY`），新建连接降到约 0.4 s。答复的几句话并行合成，加上首句的对冲请求，原来 2 个预热连接不够，改为 4 个。
- **判停等待**：新增“话说完了没有”的判断。语音识别出这段话后，由编排器用同一个 LLM 只生成一个 token，按 logprob 估计“已说完”的概率（`POST /llm/v1/turn-complete`，约 55–110 ms）。概率 ≥ 0.85 时立即提交，并结束观察窗口；否则照旧等待。`end_delay` 改为 0.6 s、观察窗口改为 0.8 s，所以说一半停顿时仍能容忍 1.4 s。
  - 离线评测：30 个典型半句（“嗯，看起来。”“我想约一下。”“Can you tell me what.” 等）最高 0.75；完整的问题、请求为 0.82–1.0；真实通话中得分低的几轮，本身就是被截断或识别错乱的话。
  - smoke（真服务器）：4 个带 0.8–1.0 s 停顿的句子，前半句得分 0.16–0.78，均合并为一整句、只回答一次；完整句子全部提前确认。
  - 也评估了音频判停模型 Smart Turn v3.2（OAC 自带集成）。官方中文准确率 85.8%，而 macOS `say` 合成的半句结尾都是降调，模型把“请介绍一下数字人的”判为 0.96，无法用合成语音验证，所以没有启用。

## 3. 修复后（smoke，真服务器，6 轮）

| 指标 | 修复前（真实通话） | 修复后 |
| --- | --- | --- |
| 说完 → 确认这一轮 | 1.41 s | 0.93 s（p90 1.01） |
| 说完 → 数字人开口 | 3.04 s（p90 3.39） | 2.66 s（p90 2.84） |

## 4. 剩下的大头（未实施）

- **OAC 进程内的 Edge TTS**：同一通电话中，另起一个进程请求 Edge，首段音频稳定在 120–170 ms；OAC 进程里的同类请求却是 0.5–2.4 s。说明慢在进程内部：Ditto 合成、VAD、WebRTC 等线程争用 GIL 和 CPU。把 Edge TTS 的网络收发和 MP3 解码移到独立进程，预计每轮可再省约 0.4 s。
- **Ditto 开口**：中位数 0.66–0.73 s，是渲染器需要一段音频上下文才开始做口型。要降低，需要调整 Ditto 的预缓冲和运动窗口。
