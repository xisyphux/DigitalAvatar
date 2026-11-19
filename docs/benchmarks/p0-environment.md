# P0：环境与 GPU 冒烟

- 日期：2026-11-19；原始数据：[data/p0-gpu-smoke.json](data/p0-gpu-smoke.json)
- 命令：`third_party/OpenAvatarChat/.venv/bin/python scripts/gpu_smoke.py`

## 环境

| 项 | 值 |
| --- | --- |
| OS / 内核 | Ubuntu 24.04.3 LTS / 6.8.0-124-generic |
| GPU | 2 × NVIDIA GeForce RTX 5090（32607 MiB，算力 12.0 / sm_120） |
| 驱动 | 595.99.02 |
| 内存 | 31 GB |
| PyTorch | 2.8.0+cu128（CUDA 12.8，cuDNN 9.10.2，arch list 含 sm_120） |
| ONNX Runtime GPU | 1.20.2（TensorRT / CUDA / CPU EP 可用） |
| Docker | 带 NVIDIA runtime（编排器镜像已构建；OAC 镜像未构建） |

## 结果

| GPU | fp16 matmul（TFLOPS） | cuDNN 卷积 |
| --- | --- | --- |
| 0 | 231.9（测试时 OAC 常驻约 5 GB，本卡空闲时曾测得 235.2） | 通过 |
| 1 | 238.1（此前一次 238.6） | 通过 |

结论：sm_120 在 torch 2.8 cu128 + ORT 1.20.2 下可用，满足 LiteAvatar 路线。该数字仅为大矩阵乘吞吐，不代表任何模型的推理性能。

## 未测

vLLM / TensorRT-LLM 在 sm_120 上的运行；MuseTalk、FlashHead 等重型数字人模型；双卡同时负载。
