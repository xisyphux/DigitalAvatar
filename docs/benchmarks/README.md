# 基准测试

只记录实测结果；未测项明确标注“未测”。原始输出位于 `raw/`（被 git 忽略），提交的整理数据位于 [data/](data/)。

| 报告 | 内容 | 日期 |
| --- | --- | --- |
| [P0 环境与 GPU 冒烟](p0-environment.md) | 驱动/CUDA/torch/ORT、sm_120 支持、fp16 矩阵乘吞吐 | 2026-11-19 |
| [P1 LiteAvatar 基线](p1-liteavatar-baseline.md) | 端到端首音、打断、口型帧率、显存；打断修复前后对比 | 2026-11-19 |
| [Codex CLI LLM 时延](codex-llm-smoke.md) | 已登录 Codex 的首 token / 整轮时延；桌面端端到端单次样本 | 2026-11-20 |
| [容器化服务栈](container-stack.md) | 镜像大小与构建时间、容器内 sm_120 检查；mock / Codex 端到端复测并与原生对比。另含：<br>- FlashHead Lite 单图形象与相册照片；<br>- 整图渲染对照：FlashHead / Ditto / EchoMimicV2·V3；<br>- 动物照片路由（LivePortrait）；<br>- 语音回复延迟优化；<br>- 本地 vLLM + Qwen3 评估；<br>- 通话画面清晰度与色彩；<br>- 语音漏捕捉与首会话卡顿排查 | 2026-11-20 – 11-23 |
| [端到端时延分析](latency-analysis.md) | 用户实测日志拆解；Codex 线程复用与服务端 ICE 修复前后对比 | 2026-11-20 |
| [语音多轮对话](voice-multiturn.md) | 只响应第一句的根因；Edge TTS 长连接池实测；音画对齐测量与 bench 修正；修复前后对比；空 ASR 结果导致收音关闭的修复 | 2026-11-20 |

复现：

```bash
third_party/OpenAvatarChat/.venv/bin/python scripts/gpu_smoke.py            # P0
set -a && source deploy/configs/generated/dev.env && set +a                  # P1（需先启动编排器与 OAC）
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --rounds 10 --interrupt-rounds 10 --out docs/benchmarks/raw/p1.json
# 容器栈：先 scripts/compose_up.sh --build，再用 deploy/.env 中的令牌运行同一脚本
set -a && source deploy/.env && set +a
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --rounds 3 --interrupt-rounds 3 --out docs/benchmarks/raw/rtc_container_mock.json
```
