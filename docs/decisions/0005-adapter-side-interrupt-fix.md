# ADR-0005：在适配层修复打断后旧音频复活（EdgeTTS + LiteAvatar）

- 状态：已采纳（P1 实测：复活音频每轮 1860–2000 ms → 最终 10/10 轮 0 ms，见 [P1 基准](../benchmarks/p1-liteavatar-baseline.md)）

## 背景

P1 基准发现：打断后约 0.2 s 内静音，但约 1.1 s 后旧回复又播放约 2 s。OAC 日志显示 InterruptHandler 取消了当前 `AVATAR_AUDIO` 与播放流，但上游 EdgeTTS 处理器仍会把已排队/正在合成的句子 `submit_data`，从而新建音频流，LiteAvatar 照常播放。AGENTS.md 要求“打断必须取消或抑制过期的 LLM/TTS/Avatar 输出”。

## 决策

新增 `da_bridge/tts_handler_edgetts_interruptible.py`（继承上游 `HandlerTTS`），在模板中替换 `Edge_TTS.module`：

- 订阅 `STREAM_CANCEL` 信号；被取消的若是音频流，则把当前喂给它的 `AVATAR_TEXT` 流标记为丢弃；若是文本流，直接标记。
- 丢弃流的剩余文本缓冲被清空，后续分片忽略，正在合成的句子合成完成后不提交。
- 新一轮回复使用新的文本流，不受影响。信号在独立线程派发，状态用锁保护。

仅修 TTS 后，5 轮中仍有 1 轮复活约 580 ms。日志显示：打断前一刻已提交给 LiteAvatar 的音频仍在多进程队列/工作线程中，子进程处理完一次 INTERRUPT 后约 34 ms 又重新进入说话状态。因此再新增 `da_bridge/avatar_handler_liteavatar_interruptible.py`（继承上游 `HandlerTts2Face`），替换 `LiteAvatar.module`：

- 收到 `CLIENT_PLAYBACK` 取消时记录被取消的音频流 key，之后到达的该流输入直接丢弃。
- 在 0.08 / 0.25 / 0.6 s 追加幂等的 `context.interrupt()`，清掉竞态中漏网的音频；用代次计数器保护，期间若开始新一轮回复则不再追加，避免误切新回复。
- OAC 以模块所在目录设置 `handler_root`，LiteAvatar 据此定位 `algo/liteavatar`；包装类把 `handler_root` 固定为上游目录。

## 后果

- 修复不改上游源码；但 TTS 包装复制了上游 `handle` 的分句/合成逻辑（约 40 行），升级上游时需对比 `tts_handler_edgetts.py` 与 `avatar_handler_liteavatar.py`（模板漂移测试会断言被包装模块的上游路径不变；`services/avatar-adapter/oac_tests` 用 OAC venv 测试两个包装的行为）。
- 追加打断最多在 0.6 s 内生效；若用户在打断后 0.6 s 内发起新一轮，代次保护会停止追加，此时旧音频残余的防护退化为仅“丢弃已取消流”。
- 实测（共 18 轮打断）仅 1 轮出现 80 ms 残余；客户端仍可选择在打断后本地静音直到新一轮开始作为兜底。
- 其他 TTS / 数字人引擎（CosyVoice、MuseTalk 等）需要同样处理，切换前必须用 `rtc_bench.py --interrupt-rounds` 复测。
