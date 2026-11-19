# 基准测试

只记录实测结果；未测项明确标注“未测”。原始输出位于 `raw/`（被 git 忽略），提交的整理数据位于 [data/](data/)。

| 报告 | 内容 | 日期 |
| --- | --- | --- |
| [P0 环境与 GPU 冒烟](p0-environment.md) | 驱动/CUDA/torch/ORT、sm_120 支持、fp16 矩阵乘吞吐 | 2026-11-19 |
| [P1 LiteAvatar 基线](p1-liteavatar-baseline.md) | 端到端首音、打断、口型帧率、显存；打断修复前后对比 | 2026-11-19 |

复现：

```bash
third_party/OpenAvatarChat/.venv/bin/python scripts/gpu_smoke.py            # P0
set -a && source deploy/configs/generated/dev.env && set +a                  # P1（需先启动编排器与 OAC）
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py \
  --rounds 10 --interrupt-rounds 10 --out docs/benchmarks/raw/p1.json
```
