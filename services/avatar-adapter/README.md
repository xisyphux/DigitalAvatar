# services/avatar-adapter

OpenAvatarChat（OAC）适配层：不修改上游源码，通过配置模板与 `handler_search_path` 注入自有处理器。

| 路径 | 内容 |
| --- | --- |
| `da_avatar_adapter/` | `da-avatar-adapter` CLI：`render-config` 渲染 OAC 配置，`health` 探测 OAC；信令代理辅助 |
| `templates/oac_liteavatar_edgetts.yaml` | 唯一模板：默认 LiteAvatar + Edge TTS；`--avatar-engine flashhead-lite` 时渲染器把 LiteAvatar 换成 FlashHead |
| `oac_handlers/da_bridge/llm_handler_orchestrator_bridge.py` | OAC 的 LLM 处理器，转发到编排器 `/llm/v1`（[ADR-0001](../../docs/decisions/0001-orchestrator-as-oac-llm.md)） |
| `oac_handlers/da_bridge/asr_handler_sensevoice_empty_signal.py` | SenseVoice 识别结果为空时通知 VAD，避免空 ASR 让收音永久关闭；与第二遍识别不一致时请编排器选一个（`transcript_judge_url`） |
| `oac_handlers/da_bridge/vad_handler_silero_asr_recovery.py` | 只对匹配的空 ASR 音频流恢复 VAD；数字人仍在播放时继续保持收音关闭 |
| `oac_handlers/da_bridge/tts_handler_edgetts_interruptible.py` | 打断后丢弃旧文本流的 Edge TTS（[ADR-0005](../../docs/decisions/0005-adapter-side-interrupt-fix.md)）；识别 `is_last_data` 结束标记；并行合成、按序输出（[语音多轮](../../docs/benchmarks/voice-multiturn.md)） |
| `oac_handlers/da_bridge/spoken_text.py` | 回复文字送入 TTS 和对话历史前的清理：保留有意义的标点，时间与日期写成口语读法（`16:00` → `16点` / `4 PM`）。上游的过滤会把 `16:00` 变成 `1600` |
| `oac_handlers/da_bridge/edge_tts_pool.py` | Edge TTS websocket 长连接池：预热、`speech.config` 保活、失效重试；`Edge_TTS.persistent_connections: false` 可关闭 |
| `oac_handlers/da_bridge/avatar_handler_liteavatar_interruptible.py` | 打断后追加幂等打断、丢弃已取消音频流的 LiteAvatar（ADR-0005） |
| `oac_handlers/da_bridge/avatar_handler_flashhead.py` | FlashHead Lite 的单图形象，保持每帧音画样本对应并抑制打断后的旧音频流；按会话选择 Ditto / 动物 / 画作渲染（[ADR-0010](../../docs/decisions/0010-flashhead-photo-avatar-ditto.md)） |
| `oac_handlers/da_bridge/session_portraits.py`、`session_voices.py` | 编排器经 `/internal/v1/portraits/{webrtc_id}` 暂存的一次性会话照片与音色；`/internal/v1/tts/preview` 试听（仅回环 + 内部令牌） |
| `oac_handlers/da_bridge/flashhead_portrait_framing.py`、`portrait_subject.py` | 上传照片的自动取景、整图 / 场景映射，以及人 / 动物 / 回退的主体判定 |
| `oac_handlers/da_bridge/ditto_portrait.py`、`ditto_processor.py`、`ditto_animals.py` | Ditto 整图渲染（按光流移动原图像素）与 LivePortrait 动物网络，以固定帧率接入 FlashHead 回调 |
| `oac_handlers/da_bridge/painting_portrait.py`、`painting_processor.py`、`painting_layers.py` | 画作口型（CPU，局部嘴眼动画）与分层头肩动作的图层准备 |
| `oac_handlers/da_bridge/realita_portrait.py`、`realita_processor.py`、`realita_client.py` | Realita 实时体验模式：照片放入固定比例画布，按 0.708 s 块把 TTS 音频送给 `services/realita-live` 并把 24 fps 画面配音频输出到 25 fps；`/internal/v1/sessions/{webrtc_id}/motion` 接收动作指令（[说明](../../docs/realita-live.md)） |
| `oac_handlers/da_bridge/client_handler_rtc_server_ice.py` | 为服务端 aiortc peer 显式指定 ICE 服务器的 RtcClient，避免不可达 STUN 带来的 5 s 信令等待（[时延分析](../../docs/benchmarks/latency-analysis.md)）；H.264 码率滞回，避免编码器频繁重建（`video_bitrate_hysteresis`）；libx264 改用 veryfast / Constrained High 并标注 BT.709（`video_encoder_quality`，[画面清晰度与色彩](../../docs/benchmarks/container-stack.md#通话画面清晰度与色彩2026-11-23)） |
| `bench/rtc_bench.py` | 端到端基准客户端（[P1 报告](../../docs/benchmarks/p1-liteavatar-baseline.md)） |
| `bench/gen_wordless_clip.py` | 生成确定性的无词元音 WAV：Silero 判为语音但 SenseVoice 不返回文字，用来在线上复测空 ASR 恢复（[语音多轮 §8](../../docs/benchmarks/voice-multiturn.md)）。需要 OAC venv 的 numpy/scipy |
| `tests/` | 模板渲染与上游漂移测试（仓库 venv） |
| `oac_tests/` | `da_bridge` 处理器行为测试（需 OAC venv） |

Edge TTS 的音色、语速、音高和逗号断句可通过部署环境变量设置，也可以用 `render-config --voice zh-CN-XiaoxiaoNeural --rate=+15% --pitch=-10Hz --no-split-on-commas` 覆盖。语速和音高同时用于长连接池与普通合成连接。配置和生效方式见[部署指南](../../docs/deployment.md#4-关键环境变量deployenvexample)。

```bash
uv run pytest services/avatar-adapter/tests -q
third_party/OpenAvatarChat/.venv/bin/python -m pytest services/avatar-adapter/oac_tests -q -p no:cacheprovider
```

升级 OAC 版本时：更新 `third_party/LOCK.json`，运行两组测试，再用 `rtc_bench.py --interrupt-rounds 5` 复测打断。
