# 本地 LLM 选型调研：Qwen3-32B-AWQ 是否该升级（2026-12-18）

> 资料调研，**未下载任何模型，也未实测**。标“已核对”的条目由本仓库维护者直接查看 Hugging Face API 或模型卡确认；其余来自调研代理引用的官方页面与 vLLM 配方，启用前需复核。

## 结论

- 当前线上用的 `Qwen/Qwen3-32B-AWQ`（`0499c3a`）是 2025-05 发布的初代 Qwen3，**不是最新版**。
- 之后 Qwen 陆续发布了 Qwen3-2507、Qwen3-Next、Qwen3-VL、Qwen3.5（2026-02）、Qwen3.6（2026-04）、Qwen3.8（2026-08）和 Qwen4（2026-12-04）的开放权重。
- **新版整体更强，但不是每项都强。**
  - 在 Qwen 官方同一张表、同为非思考模式的对比中，Qwen3-30B-A3B-Instruct-2507 的 MMLU-Pro、GPQA、LiveCodeBench、BFCL-v3（工具调用）、τ²-Retail 都高于 Qwen3-32B，但 τ²-Telecom 更低。
  - 更新代模型的公开分数大多是思考模式，不能直接和现在的非思考部署比较。
- **对 PPT 讲解最有价值的变化**：Qwen3.5 / 3.6 / 3.8 / 4 是原生多模态模型，可以直接看页面图片（图表、照片、架构图）。现在的 Qwen3-32B 是纯文本模型，只能读抽取出的文字。
- **建议先试 Qwen3.6-35B-A3B（NVFP4 量化）**：MoE 架构，每次只激活约 3B 参数，原生视觉，Apache-2.0。下载约 22 GB，需要你确认后再下载，并在本机实测首 token、工具调用成功率、中文讲稿和显存。

## 新版本一览

| 发布 | 模型 | 模态 | 许可 | 核对 |
| --- | --- | --- | --- | --- |
| 2025-05 | **Qwen3-32B-AWQ（当前）** | 纯文本 | Apache-2.0 | 已核对（HF 创建于 2025-05-01） |
| 2025-07～08 | Qwen3-2507：4B、30B-A3B、235B-A22B，Instruct 和 Thinking 分开 | 纯文本 | Apache-2.0 | 对比数据已核对，见下 |
| 2025-09 | Qwen3-Next-80B-A3B | 纯文本 | Apache-2.0 | 模型卡已核对 |
| 2025-09～10 | Qwen3-VL：2B–32B dense、30B-A3B、235B-A22B | 图文视频 | Apache-2.0 | 调研代理 |
| 2026-02～03 | Qwen3.5：0.8B–27B dense、35B-A3B、122B-A10B、397B-A17B | 原生视觉 | Apache-2.0 | 已核对 35B-A3B（2026-02-24）及其官方 GPTQ-Int4（2026-03-03） |
| 2026-04 | Qwen3.6：27B dense、35B-A3B | 原生视觉 | Apache-2.0 | 已核对 35B-A3B（2026-04-15）、27B 及其 FP8（2026-04-21） |
| 2026-08 | Qwen3.8-27B（另有更大的 2.4T-A95B、Flash-Next，许可不同） | 27B 原生视觉 | 27B 为 Apache-2.0 | 已核对 27B（2026-08-05） |
| 2026-12-04 | Qwen4-35B-A3B | 图文视频，1M 上下文 | Apache-2.0 | 已核对（2026-12-03 创建） |

## 能力对比（Qwen 官方同表，非思考模式，已核对）

来源：[Qwen3-Next-80B-A3B-Instruct 模型卡](https://huggingface.co/Qwen/Qwen3-Next-80B-A3B-Instruct#performance)。

| 指标 | Qwen3-32B（当前） | Qwen3-30B-A3B-Instruct-2507 | Qwen3-Next-80B-A3B-Instruct |
| --- | ---: | ---: | ---: |
| MMLU-Pro | 71.9 | 78.4 | 80.6 |
| GPQA | 54.6 | 70.4 | 72.9 |
| LiveCodeBench v6 | 29.1 | 43.2 | 56.6 |
| BFCL-v3（工具调用） | 63.0 | 65.1 | 70.3 |
| τ²-Retail | 48.8 | 57.0 | 57.3 |
| τ²-Telecom | **24.6** | 12.3 | 13.2 |

## 单张 32 GB RTX 5090 能放下的候选

以下均为调研代理引用的数据，未实测。文件大小不等于运行时显存，KV 缓存、视觉编码器和 CUDA graph 还要额外占用。

| 候选 | 权重文件 | 说明 |
| --- | ---: | --- |
| `nvidia/Qwen3.6-35B-A3B-NVFP4` | 约 21.8 GiB | **首选试测**。据引用的 vLLM 官方配方，已在单张 5090 上验证（最低 vLLM 0.28，本机 0.33 可作起点）。量化由 NVIDIA 完成，不是 Qwen 官方 |
| Qwen3.8-27B 的 NVFP4 版（Inferact / NVIDIA） | 20–25 GiB | 质量对照。dense 模型推理更慢；Inferact 版的配方要求 `--enforce-eager` |
| `Qwen/Qwen3.5-35B-A3B-GPTQ-Int4` | 约 22.7 GiB | Qwen 官方量化。有报告称 5090 上 GPTQ MoE 内核偏慢 |
| Qwen3.6 / 3.8 的 27B FP8 | 约 28.8 GiB | 在 `gpu-memory-utilization=0.9` 下几乎放不下 |
| Qwen4-35B-A3B | 官方 FP8 约 56 GiB | 单卡放不下，且需要专用 vLLM 镜像 |

vLLM 参数（Qwen3.5 及之后）：`--enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser qwen3`，请求时设 `chat_template_kwargs.enable_thinking=false`。要保留视觉能力，就不要加 `--language-model-only`。本仓库可用 `DA_LOCAL_LLM_TOOL_PARSER=qwen3_coder` 和 `DA_LOCAL_LLM_MODEL` 切换。

## 升级前要做的事（需要你确认后再做）

1. 下载候选权重到 `DA_HF_CACHE`。约 22 GB，下载期间不影响线上服务。
2. 换上新模型后，用 [`ppt_presenter_probe.py`](../../services/orchestrator/bench/ppt_presenter_probe.py) 和现有语音基准对比：首 token、工具调用成功率、讲稿中数字是否正确、显存峰值、并发。
3. 若新模型的视觉能力可用，再给讲稿轮次加上页面图片，替代现在“只读文字”的方式。这一步需要改代码。
