# services/avatar-adapter

OpenAvatarChat（OAC）适配层：不修改上游源码，通过配置模板与 `handler_search_path` 注入自有处理器。

| 路径 | 内容 |
| --- | --- |
| `da_avatar_adapter/` | `da-avatar-adapter` CLI：`render-config` 渲染 OAC 配置，`health` 探测 OAC；信令代理辅助 |
| `templates/oac_liteavatar_edgetts.yaml` | LiteAvatar + Edge TTS 路线模板 |
| `oac_handlers/da_bridge/llm_handler_orchestrator_bridge.py` | OAC 的 LLM 处理器，转发到编排器 `/llm/v1`（[ADR-0001](../../docs/decisions/0001-orchestrator-as-oac-llm.md)） |
| `oac_handlers/da_bridge/asr_handler_sensevoice_empty_signal.py` | SenseVoice 识别结果为空时通知 VAD，避免空 ASR 让收音永久关闭 |
| `oac_handlers/da_bridge/vad_handler_silero_asr_recovery.py` | 只对匹配的空 ASR 音频流恢复 VAD；数字人仍在播放时继续保持收音关闭 |
| `oac_handlers/da_bridge/tts_handler_edgetts_interruptible.py` | 打断后丢弃旧文本流的 Edge TTS（[ADR-0005](../../docs/decisions/0005-adapter-side-interrupt-fix.md)）；识别 `is_last_data` 结束标记；并行合成、按序输出（[语音多轮](../../docs/benchmarks/voice-multiturn.md)） |
| `oac_handlers/da_bridge/edge_tts_pool.py` | Edge TTS websocket 长连接池：预热、`speech.config` 保活、失效重试；`Edge_TTS.persistent_connections: false` 可关闭 |
| `oac_handlers/da_bridge/avatar_handler_liteavatar_interruptible.py` | 打断后追加幂等打断、丢弃已取消音频流的 LiteAvatar（ADR-0005） |
| `oac_handlers/da_bridge/avatar_handler_flashhead.py` | FlashHead Lite 的单图形象，保持每帧音画样本对应并抑制打断后的旧音频流 |
| `oac_handlers/da_bridge/client_handler_rtc_server_ice.py` | 为服务端 aiortc peer 显式指定 ICE 服务器的 RtcClient，避免不可达 STUN 带来的 5 s 信令等待（[时延分析](../../docs/benchmarks/latency-analysis.md)）；H.264 码率滞回，避免编码器频繁重建（`video_bitrate_hysteresis`） |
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
