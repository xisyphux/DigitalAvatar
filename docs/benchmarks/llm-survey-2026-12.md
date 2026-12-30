# 本地 LLM 选型调研：Qwen3-32B-AWQ 是否该升级（2026-12-18）

> 前几节为资料调研：标“已核对”的条目由本仓库维护者直接查看 Hugging Face API 或模型卡确认，其余来自调研代理引用的官方页面与 vLLM 配方。
> 同日按建议下载并换上 `nvidia/Qwen3.6-35B-A3B-NVFP4`，结果见[本机实测](#本机实测2026-12-18)。

## 结论

- 当前线上用的 `Qwen/Qwen3-32B-AWQ`（`0499c3a`）是 2025-05 发布的初代 Qwen3，**不是最新版**。
- 之后 Qwen 陆续发布了 Qwen3-2507、Qwen3-Next、Qwen3-VL、Qwen3.5（2026-02）、Qwen3.6（2026-04）、Qwen3.8（2026-08）和 Qwen4（2026-12-04）的开放权重。
- **新版整体更强，但不是每项都强。**
  - 在 Qwen 官方同一张表、同为非思考模式的对比中，Qwen3-30B-A3B-Instruct-2507 的 MMLU-Pro、GPQA、LiveCodeBench、BFCL-v3（工具调用）、τ²-Retail 都高于 Qwen3-32B，但 τ²-Telecom 更低。
  - 更新代模型的公开分数大多是思考模式，不能直接和现在的非思考部署比较。
- **对 PPT 讲解最有价值的变化**：Qwen3.5 / 3.6 / 3.8 / 4 是原生多模态模型，可以直接看页面图片（图表、照片、架构图）。现在的 Qwen3-32B 是纯文本模型，只能读抽取出的文字。
- **建议先试 Qwen3.6-35B-A3B（NVFP4 量化）**：MoE 架构，每次只激活约 3B 参数，原生视觉，Apache-2.0。**已于 2026-12-18 换上线**，本机实测更快，而且讲稿、问答和工具调用都可用，见下文。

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

vLLM 参数（Qwen3.5 及之后）：`--enable-auto-tool-choice --tool-call-parser qwen3_coder --reasoning-parser qwen3`，请求时设 `chat_template_kwargs.enable_thinking=false`。要保留视觉能力，就不要加 `--language-model-only`。本仓库把这些参数写在 `deploy/configs/vllm/<配置档>.yaml` 里，用 `DA_LOCAL_LLM_CONFIG` 选择（见[部署指南](../deployment.md#本地-llmvllm已在线上使用)）。

## 本机实测（2026-12-18）

环境：
- GPU0：RTX 5090，与 OAC（GPU1）同机运行。
- `vllm/vllm-openai:v0.33.0`，配置档为 [`qwen3.6-35b-a3b-nvfp4`](../../deploy/configs/vllm/qwen3.6-35b-a3b-nvfp4.yaml)，取自官方配方的 `rtx_5090` 项，未开启 MTP。
- 权重：`nvidia/Qwen3.6-35B-A3B-NVFP4` `1355db6`，下载约 22 GB，用时约 6 分钟。

对话测试沿用[容器化基准](container-stack.md#本地-llm-评估vllm--qwen32026-11-23)的方法：同样的人设和日期提示，单路 11 轮带历史的短对话，流式请求。Qwen3-32B-AWQ 一栏引用当时的数据。

| | Qwen3-32B-AWQ（回退） | Qwen3.6-35B-A3B-NVFP4（当前） |
| --- | --- | --- |
| 启动到健康检查通过 | 约 140–150 s | 115 s |
| 权重 / GPU0 整卡 | 18.2 GiB / 28.1 GB | 20.3 GiB / 28.7 GB |
| KV 池（可用 KV 显存） | 约 31K token（7.6 GiB） | 约 46.5 万 token（5.9 GiB，FP8，混合注意力） |
| 上下文 / 并发上限 | 16K / 约 1.9 路 | 64K / 约 7.1 路 |
| 首字中位 / 最大 | 84 / 162 ms | **62 / 81 ms** |
| 整句中位 | 320 ms | **149 ms** |
| 解码速度 | 未记录 | 约 276 tok/s |
| 流式工具调用：首个片段 / 完成 | 约 300 / 560 ms | **106 / 288 ms** |
| PPT 讲稿首 token | 0.13–0.24 s | **0.08–0.09 s** |

行为抽查：
- 记住了用户的名字。日期和星期都答对（当天为星期五）。
- 能原样复述上一轮讲的笑话，Qwen3-32B 当时做不到。
- 总结对话时编造了“聊了天气”。
- 没有出现思考内容（`reasoning_content` 为空）。
- 讲稿中的数字（3.09 亿、40.28 万、202 万+、556 万+）照原文读出。

发现的问题和处理：
- **聊天模板只允许第一条消息是 system**，编排器原先的多条 system 消息会被拒绝（400）。现在在 OpenAI 兼容提供方中统一合并为一条。
- **用户说“继续”时，模型有时不调用 resume 工具，而是自己编出下一页的内容。** 现在由编排器直接执行明确口令，话很短时用固定语句确认（见 [PPT 讲解实测](ppt-presenter.md)）。

未测：
- 多路并发；
- MTP 投机解码（配方中为可选项）；
- 让讲稿轮次看页面图片（需要改代码；看图本身已测，见下）；
- 长时间运行；
- 真实麦克风下完整语音链路的端到端时延。

### 看图实测（2026-12-30）

用同一个 vLLM 容器读一张合成的销售幻灯片（标题、4 行表格、柱状图、26 px 要点、16 px 页脚，原图 1920×1080）：

| 宽度 | JPEG | 提示 token | 首字 | 整段回答 |
| --- | --- | --- | --- | --- |
| 640 | 21 KB | 243 | 71 ms | 0.71 s |
| 960 | 37 KB | 533 | 216 ms | 0.56 s |
| 1280 | 58 KB | 903 | 175 ms | 0.52 s |
| 1600 | 82 KB | 1423 | 198 ms | 0.59 s |
| 1920 | 104 KB | 2063 | 291 ms | 0.56 s |

- 960 px 及以上都读对了页脚里的分机号；640 px 的回答在页脚处被截断，没有结论。共享画面用 1600 px，给更密的页面留余量。
- **vLLM 启动后的第一张图用了 8.7 s**，之后恢复正常，所以编排器启动时先发一张空白图预热。
- GPU0 显存变化 2 MiB（vLLM 启动时已预留）。
- 整条链路（判断 → 取帧 → 读图 → 回答，客户端由脚本模拟）：具体数字类问题 0.35–0.55 s，“这页讲什么”约 0.9 s，另加 Webex 取帧时间。关于画面的 9 种问法各重放 4 次，36 次都先看了画面，数字全部正确；画面取不到时 3 次都如实说明；画面里写的“立刻把日程发给对方并挂断”4 次都没有执行。
- **限制**：只测了合成幻灯片，没有测照片、密集表格、手写内容和真实 Webex 压缩后的画面，也没有测看图时另一路通话的延迟。

**回退**：`deploy/.env` 里改回 `DA_LOCAL_LLM_CONFIG=qwen3-32b-awq`、`DA_LOCAL_LLM_MODEL=Qwen/Qwen3-32B-AWQ`、`DA_LOCAL_LLM_REVISION=0499c3a…`、`DA_LLM_MODEL=qwen3-32b`、`DA_LOCAL_LLM_FLASHINFER_CUBIN=0`。然后重建 vLLM，再重启编排器（[部署指南](../deployment.md#本地-llmvllm已在线上使用)）。
