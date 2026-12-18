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

## 主板与 PCIe 拓扑（2026-12-17）

数据来源：只读的 `/sys/class/dmi/id`、`lspci -tv`、`/sys/bus/pci/devices/*/max_link_*`、NVML，以及 ASUS 官方[规格页](https://www.asus.com/motherboards-components/motherboards/prime/prime-z790-p-wifi/techspec/)和用户手册 E20425 第 1-2、1-7、1-8 页。BIOS 插槽表由用户用 `sudo dmidecode -t slot` 提供：PCIEx16(G5) 对应 `00:01.0`，状态为 In Use，支持拆分；PCIEX16(G4)_3 对应 `00:1d.0`，In Use；PCIEX16(G4)_1、PCIEX16(G4)_2 为 Unavailable；PCIEX1(G3) 对应 `00:1c.0`，Available。M.2_1 对应 `00:06.0`，M.2_2 对应 `00:1a.0`（空），M.2_3 对应 `00:1d.4`。

| 项 | 值 |
| --- | --- |
| 主板 | ASUS PRIME Z790-P WIFI（ATX，BIOS 1805） |
| CPU | Intel Core i9-14900KF。CPU 直连通道为 Gen5 x16（显卡插槽）和 Gen4 x4（M.2_1） |
| 显卡 | 两张同型号 ASUS RTX 5090，子系统 ID `1043:89E3`。BIOS 默认加速 2580 MHz，与 ROG Astral RTX 5090 OC 一致（风冷版 3.8 槽、76 mm；水冷 LC 版约 2.5 槽），具体型号需看实物确认 |

扩展插槽（手册布局图，自上而下；间距以 20.32 mm 的标准槽位计）：

| 物理位置 | 插槽 | 电气连接 | 来源 | 本机 |
| ---: | --- | --- | --- | --- |
| +0 | PCIEX16 | **PCIe 5.0 x16**（BIOS 可拆分为 x8+x8） | CPU，根端口 `00:01.0` | GPU0，Gen5 x16 |
| +1 | PCIEX16(G4)_1 | PCIe 4.0 x4（x16 外形） | 芯片组 | 被 GPU0 散热器覆盖 |
| +3 | PCIEX16(G4)_2 | PCIe 4.0 x4（x16 外形） | 芯片组 | 手册推荐的第二张显卡位置；BIOS 显示 Unavailable |
| +4 | PCIEX1(G3) | PCIe 3.0 x1 | 芯片组，`00:1c.0` | 空 |
| +5 | PCIEX16(G4)_3 | PCIe 4.0 x4（x16 外形） | 芯片组，`00:1d.0` | **GPU1** |

- **只有一条 Gen5 x16 插槽**，主板上不存在两条相邻的 Gen5 x16 插槽。手册的双显卡推荐配置就是 PCIe 5.0 x16 加 PCIe 4.0 x16_2（x4）。所以第二张卡无论插哪里都只有 Gen4 x4，与显卡体积无关。
- **体积会再限制一层**：紧挨 Gen5 槽的 G4_1 只隔 1 个槽位，任何 RTX 5090 都会把它挡住。G4_2 距离 3 个槽位（约 61 mm），3.8 槽的风冷 Astral（76 mm）也会挡住它。BIOS 插槽表证实 GPU1 实际插在最下面的 G4_3。
- **GPU1 实测**：挂在芯片组根端口 `00:1d.0`（Gen4 x4），主机到显卡带宽 7.2 GB/s（GPU0 为 25.5 GB/s）。两张卡之间不支持 P2P，互拷 6.7 GB/s。芯片组与 CPU 之间只有一条 DMI 4.0 x8 链路，GPU1 与 Samsung NVMe（`00:1d.4`）、2.5G 网卡和 USB 共用这条带宽。
- **可选方案**：
  - **保持现状，两张卡各跑独立任务**：例如 vLLM 用 GPU0，OAC 用 GPU1。模型常驻显存时，x4 链路对单卡推理影响很小。需要从内存搬运权重（块卸载）的任务应放在 GPU0。
  - **同一模型用两张卡时按组件拆分**：主干放在 GPU0，VAE、编码器等放 GPU1，两卡之间只传少量 latent 和画面。实测 Realita 用这种方式比单卡快 1.16–1.26 倍，比序列并行（SP2）快 1.5 倍；SP2 受 NCCL 经主机中转约 3.7 GB/s 的限制，比单卡还慢（[双卡用法对比](model-survey-2026-12.md#双卡用法序列并行与组件拆分)）。
  - **CPU 槽拆分为 x8+x8**：BIOS 支持（手册以 Hyper M.2 卡为例），配合 PCIe 5.0 x8/x8 拆分转接卡和竖装支架，两张卡可各得 Gen5 x8（约 32 GB/s）。但 ASUS 没有验证过这种接法用于显卡，Gen5 转接件对信号质量要求高，机箱也要能装下，属于高风险改装，未测试。
  - **更换平台**：需要两条 CPU 直连 x16 插槽、且间距能放下两张 3–4 槽显卡的主板。一般是 Threadripper、Xeon W 等工作站或服务器平台，或者使用转接线竖装。

## 未测

vLLM / TensorRT-LLM 在 sm_120 上的运行；MuseTalk、FlashHead 等重型数字人模型；双卡同时负载。
