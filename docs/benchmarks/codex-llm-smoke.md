# Codex CLI 作为 LLM：时延冒烟与端到端样本

- 日期：2026-11-20
- 目的：验证 [ADR-0007](../decisions/0007-codex-cli-prototype-llm.md) 的 Codex 后端在已登录账号下可用，并给出真实时延。
- 环境：
  - Ubuntu 服务器，`codex-cli 0.171.0`，经 `codex app-server`（stdio JSON-RPC）调用；
  - Codex 默认模型，`DA_CODEX_EFFORT=low`；
  - ChatGPT 订阅登录，服务器直连 OpenAI，网络 RTT 未单独测量。
- 整理数据：[data/codex-llm-smoke.json](data/codex-llm-smoke.json)

## 1. 单独测 LLM（不启动 OAC）

```bash
uv run python scripts/codex_llm_smoke.py --rounds 5 --out docs/benchmarks/raw/codex_smoke.json
```

| 指标 | 结果（5 轮，5/5 成功） |
| --- | --- |
| app-server 启动 + 登录检查 | 1814 ms |
| 首个文本增量 P50 / P95 | 4798 ms / 6997 ms（均值 5200 ms） |
| 整轮完成 P50 / P95 | 5555 ms / 7437 ms |
| 回复长度 | 29–45 个汉字，均为简短口语化中文 |

样本只有 5 轮，P95 实际等于最大值，只能说明量级。

## 2. 桌面端端到端样本（单次）

测试环境：Electron 客户端运行在同一台服务器的 Xvfb 中，使用假摄像头/麦克风。链路为编排器（`DA_LLM_PROVIDER=codex`）+ OAC LiteAvatar（GPU0）+ Edge TTS，客户端通过 `127.0.0.1` 连接，测试脚本不在仓库内。

| 指标 | 结果 | 说明 |
| --- | --- | --- |
| 点击开始 → 数字人视频开始播放 | 6670 ms（另一次运行为约 6.4 s） | 包含会话创建、WebRTC 协商与 OAC 启动延迟，与 LLM 无关 |
| 发送文字 → 客户端出现第一段回复文本 | 5295 ms | 客户端计时 |
| 同一轮的编排器 `assistant.turn` | 首 token 4.7 s，总计 5.2 s | 界面 HUD 读数 |
| 打断长回复 | 成功，OAC 日志可见 TTS / 播放流被取消 | 打断时延未测，见 [P1 基线](p1-liteavatar-baseline.md) |

## 结论与限制

- **可用**：已登录的 Codex 能流式返回简短中文回复，并能跑通文字对话与打断。
- **慢**：首 token 约 5 s，远高于 README 中“语音首响应约 1–2 s”的目标。主要开销在 Codex 代理框架本身，包括基础指令和推理。可以用于验证功能链路，不适合评估最终交互体验。
- **未测**：
  - 语音输入（VAD + ASR）+ Codex 的首音时延；
  - `DA_VLM_PROVIDER=codex` 的视觉问答；
  - 不同 `DA_CODEX_MODEL` / `DA_CODEX_EFFORT` 组合的对比；
  - 持续负载与速率限制。
- 每次测试都消耗个人订阅额度，不要用于压测。
