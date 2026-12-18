# Ditto 与 SenseNova-Realita 双模型试用

照片通话沿用 OpenAvatarChat 的整图渲染，人物由 Ditto 随对话音频驱动。Realita 在通话之外生成带身体动作的短片。桌面端可以在两轮对话之间静音播放短片，随后恢复同一通话画面。

## 在桌面端试用

1. 选择一张已授权的正脸人物照片，开启「可对话角色」，并在确认框选用「整图渲染」。
2. 选择一段本地动作 MP4，建议用同一照片生成，采用 H.264 编码，时长至多 10 秒，大小至多 50 MiB，最长边至多 1920 像素。手头没有 Realita 成片时，可以用自备短片先试播放流程。
3. 开始通话，待数字人说完后点击「播放动作片段」。片段静音播放，结束或开始新一轮对话时恢复实时画面。片段只在当前客户端和当前通话使用，下一次通话需重新选择。

建议先试一个简单动作，例如张开手掌示意看向一侧。观察镜头切换时人物发型、服装、光照和构图是否跳变，以及新一轮回复开始时是否直接恢复实时画面。使用同一张参考照片能方便对照，人物外观仍可能有差异。

## 在隔离环境生成第一段 Realita 短片

使用 LightX2V 的单张 RTX 5090 FP8 预设和 `refa2v` 任务。该任务用现成的音轨驱动人物，便于使用自备录音或已授权的 TTS 音频。预设会把 DiT 和文本编码器按块卸载至 CPU，运行前应留出系统内存和空闲的 32 GB 显卡。现有服务使用两张显卡时，需先安排独立机器或测试时段。

| 组件 | 固定版本 | 资源 |
| --- | --- | --- |
| LightX2V | [`20701d4`](https://github.com/ModelTC/LightX2V/tree/20701d4ad68fcb884fe42f37deda70b8bdf33215) | 包含[单卡 RefA2V 预设](https://github.com/ModelTC/LightX2V/blob/20701d4ad68fcb884fe42f37deda70b8bdf33215/configs/minimax_h3_causal/5090/refa2v_fp8_1gpu.json) |
| Realita V1.0 基础文件 | [`c251b63`](https://huggingface.co/sensenova/SenseNova-Realita-V1.0/tree/c251b63131951406d0febb6c307eba453ef234eb) | 约 144.1 GB |
| Realita V1.0 FP8 | [`6c0af49`](https://huggingface.co/lightx2v/SenseNova-Realita-V1.0-FP8/tree/6c0af490d88369c89b195d3439b808a0121e83da) | 约 63.1 GB |

两份模型文件合计约 207 GB（十进制），另需为下载缓存、CUDA 扩展和容器镜像预留空间。按[上游单卡指南](https://github.com/ModelTC/LightX2V/tree/20701d4ad68fcb884fe42f37deda70b8bdf33215/scripts/minimax_h3_causal)准备完整基础目录，AdaLN 缓存构建还会读取基础版 DiT 权重。

### 准备文件和环境

确认下载和 GPU 测试窗口后，在有足够磁盘空间的 Linux 机器上执行。把 `realita_root` 改成专用绝对路径，将桌面通话用的同一张授权照片保存为该目录下的 `avatar.png`，另备一段至少 3.75 秒的 `drive.wav`。在宿主机准备 `git`、`hf` 和 `ffmpeg`。

```bash
realita_root=/path/to/realita-poc
mkdir -p "$realita_root"
git clone --no-checkout https://github.com/ModelTC/LightX2V.git "$realita_root/LightX2V"
git -C "$realita_root/LightX2V" checkout --detach 20701d4ad68fcb884fe42f37deda70b8bdf33215

hf download sensenova/SenseNova-Realita-V1.0 \
  --revision c251b63131951406d0febb6c307eba453ef234eb \
  --local-dir "$realita_root/base"
hf download lightx2v/SenseNova-Realita-V1.0-FP8 \
  --revision 6c0af490d88369c89b195d3439b808a0121e83da \
  --local-dir "$realita_root/fp8"
```

用 [LightX2V 的 Linux 环境指南](https://lightx2v-en.readthedocs.io/en/latest/getting_started/quickstart.html#docker-environment-recommended)配置支持 Blackwell `sm_120` 的 Python、PyTorch 和 CUDA 环境，以及预设所需的 SageAttention 2、FP8 算子。以下是上游 RTX 5090 CUDA 13.0 镜像的固定候选版本，本项目尚未用该镜像做 Realita 推理实测。也可以在已准备好的独立 LightX2V 环境运行下一节的命令，按环境修改 `realita_work` 和 `CUDA_VISIBLE_DEVICES`。记录实际使用的镜像 digest 或 Python、PyTorch、CUDA 和内核版本。

```bash
realita_gpu=1  # 改成测试时段内分配的物理卡号
realita_image=lightx2v/lightx2v@sha256:fdfebaded08f8d68f1ea86e19d3f8804206479a82076ef12dba414f58a452761
docker pull "$realita_image"
docker run --rm -it --gpus "\"device=${realita_gpu}\"" --shm-size 2g \
  --network none --mount "type=bind,source=${realita_root},target=/work" \
  --workdir /work/LightX2V --entrypoint /bin/bash "$realita_image"
```

### 在 LightX2V 环境内运行

以下命令从固定版本的 LightX2V 仓库根目录执行。容器只看到一张卡，内部索引为 `0`。生成 90 帧（3.75 秒）横屏短片，尺寸参数按高、宽传入。帧数遵循上游的 `17*n+5` 约束。

```bash
realita_work=/work
export CUDA_VISIBLE_DEVICES=0
export DTYPE=BF16 SENSITIVE_LAYER_DTYPE=BF16
export PROFILING_DEBUG_LEVEL=0 TOKENIZERS_PARALLELISM=false
export PYTORCH_ALLOC_CONF=expandable_segments:True
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"

python -m lightx2v.infer --help
python - "$realita_work" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1]).resolve()
preset = Path("configs/minimax_h3_causal/5090/refa2v_fp8_1gpu.json")
config = json.loads(preset.read_text(encoding="utf-8"))
for key, filename in {
    "dit_quantized_ckpt": "realita_dit_fp8.safetensors",
    "text_encoder_quantized_ckpt": "realita_text_encoder_fp8.safetensors",
    "video_vae_quantized_ckpt": "realita_video_vae_fp8.safetensors",
}.items():
    config[key] = str((root / "fp8" / filename).resolve(strict=True))
config["adaln_cache_dir"] = str(root / "adaln-cache")
(root / "refa2v.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
PY

python tools/cache_minimax_h3_adaln/cache_minimax_h3_adaln.py \
  --model_cls minimax_h3_causal --task refa2v \
  --model_path "$realita_work/base" --config_json "$realita_work/refa2v.json"

python -m lightx2v.infer \
  --model_cls minimax_h3_causal --task refa2v \
  --model_path "$realita_work/base" --config_json "$realita_work/refa2v.json" \
  --prompt 'A locked camera frames the person in the reference image in a waist-up shot. Preserve their appearance, clothes and lighting.' \
  --motions '[{"frame":0,"text":"The person lifts an open palm briefly and lowers it to rest."}]' \
  --image_path "$realita_work/avatar.png" --audio_path "$realita_work/drive.wav" \
  --seed 42 --num_frames 90 --size 544 960 \
  --save_result_path "$realita_work/realita-raw.mp4"
```

在宿主机导出桌面用的无声 H.264 MP4。原始输出适合单独检查口型和声音同步。

上面的 `--prompt` / `--motions` 是最简示例。实测中，自由句子式提示词常导致烧录乱码字幕，人脸也会变成现代样貌。正式生成片段时，请按官方训练格式编写结构化全局提示词与动作句，模板见 [data/realita-prompts/](data/realita-prompts/)，对照结果见[模型调研的提示词对照](model-survey-2026-12.md#realita-提示词对照为什么会画成现代女性)。

```bash
ffmpeg -nostdin -n -i "$realita_root/realita-raw.mp4" \
  -map 0:v:0 -an -c:v libx264 -pix_fmt yuv420p -movflags +faststart \
  "$realita_root/realita-action.mp4"
```

## 许可与素材

- Ditto 的整图模式、依赖和模型许可见 [ADR-0010](../decisions/0010-flashhead-photo-avatar-ditto.md)。
- Realita 的推理代码使用 Apache 2.0，权重受 [MiniMax H3 Community License Agreement](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) 约束。协议规定了适用地区和分发条件，并限制用生成结果改进其他模型。部署或共享前按条款核对适用范围。 [Realita 模型卡](https://huggingface.co/sensenova/SenseNova-Realita-V1.0#%EF%B8%8F-license-and-citation)
- 授权范围独立于代码和权重许可，试用应使用自有或已获许可的照片、音轨和动作成片。官方演示可在[项目页](https://www.sensenova.ai/realita)查看。

## 性能与验证记录

Realita 官方公开数据来自 LightX2V 的离线稳态基准。`RefA2V` 在 544p 使用 4 张 RTX 5090 时为 27.35 fps，在 768p 使用 8 张时为 24.78 fps。官方项目页也列出另一种任务 `RefA2VA` 在 544p 下的单卡和双卡数据，分别为 6.96 fps 和 13.63 fps。两组数据均不含桌面通话的端到端延迟。 [官方仓库基准](https://github.com/OpenSenseNova/SenseNova-Realita#-inference-with-lightx2v) · [官方项目页](https://www.sensenova.ai/realita#inference)

2026-12-17 在本机独占单卡实测，DiT 常驻显存：512×768 稳态为 14.2 fps，384×640 约 23–24 fps（实时临界），288×512 为 33 fps。用自由句子提示词时多数结果带乱码字幕，改用官方结构化提示词格式后消失。详见[模型调研的独占测试](model-survey-2026-12.md#sensenova-realita-独占单卡实时测试)。

首次运行时记录 LightX2V 版本、GPU、分辨率、帧数、冷启动与缓存耗时、生成耗时、峰值显存与系统内存。桌面端另记录播放是否抢占对话、片段是否静音，以及播放结束或遇到新一轮对话时能否恢复实时画面。

### 2026-12-15 本机试用

| 验证项 | 结果 |
| --- | --- |
| Ditto 真实推理 | Ubuntu 上用 RTX 5090 GPU1、驱动 595.112.07、Ditto `c3e47eee` 和仓库锁定的 PyTorch 权重。输入公版《蒙娜丽莎》和实验室合成语音，输出 500×744、25 FPS、420 帧、16.8 秒，带可解码的 AAC 音轨。 |
| Ditto 资源 | 复用本地 `da-oac:flashhead-dev` 镜像（ID `sha256:ea5fad8ecde17a574a03c9d7a08f60f0f80a9becca1140de262bb1dcfb0943a7`），在无网络、4 CPU、8 GiB 容器内顺序执行已有的流式算法回放。渲染循环 20.33 秒，PyTorch 峰值显存 1287 MiB。计时不含模型加载与编码，不能当作在线首帧时延或吞吐。 |
| 客户端 | `npm run typecheck -w apps/desktop`、`npm run test -w apps/desktop`（131 个测试）和 `npm run build -w apps/desktop` 通过。 |
| 切换 | 在无头 Electron 45 中运行实际相册组件，输入含音频轨的 2 秒合成 MP4 与合成实时媒体流。确认片段静音、对话媒体元素和流持续挂载、手动返回和自然结束均恢复画面、新轮次和接收音轨出声均提前停止片段、无效 MP4 被拒绝。 |

本次没有执行真实 Realita 生成、连接部署服务的桌面端到端联测或 Windows/macOS 真机试用。

### 已部署 Ditto 的桌面联测预演

Ubuntu 24.04.3 上使用 Electron 45.4.1 正常入口、相册中的同一张《蒙娜丽莎》、已部署的编排器和 OpenAvatarChat。OAC 日志确认使用 Ditto 人像处理器，WebRTC 视频为 500×744。动作侧使用 2 秒合成测试片。

- 选片、静音播放、自然结束后恢复画面均通过。回到对话时保留原来的双轨 WebRTC 流。
- 播放期间从桌面端发送文字，约 22 ms 后恢复 Ditto 画面，约 2.60 秒后在客户端收到回复音频。时延是本机单次观测。音频通过接收端分析，未测量扬声器输出。
- Realita 使用相同的固定版本。基于官方原始 DiT 完整分片构建 AdaLN 时，单卡 FP8 路径只需原始 DiT、Qwen 视觉分片、音频 VAE 和配置。可以跳过其他 13 个原始 Qwen 文本分片和 3 个原始视频 VAE 分片，这样需校验的权重约 133.25 GB。
- 本次试用进一步从官方固定版本提取 AdaLN 所需的 106 个原始精度张量，按 14 个 Safetensors 分片保存，数据量约 26.14 GB。专用清单记录源分片和张量字节范围，并校验提取结果的 SHA-256。完整 FP8 权重另按发行方的 SHA-256 校验。采用这条路径，实验所需模型数据约 93.12 GB。
- 这台机器有约 31 GiB 主机内存。试用配置使用可分页的内存映射加载 FP8 Transformer 块和文本权重，关闭会额外复制权重的 QKV 融合以及编译预热。该配置以运行短片验证为目标，吞吐需要单独测量。

### 同一幅《蒙娜丽莎》的 Realita 实测

使用 LightX2V `20701d4`、固定 Realita FP8 权重、Python 3.12.3、PyTorch 2.11.0、CUDA 13.0 和单张 RTX 5090（GPU1，驱动 595.112.07）。通过 `RefA2V` 往公版《蒙娜丽莎》输入 3.75 秒合成语音，并提示人物抬手示意。镜像需要补装 `pillow-heif==1.1.1`，FlashInfer 缓存设为独立可写目录。SageAttention 和 SGL FP8 均在该卡上跑过实际算例。原始精度的 AdaLN 缓存包含 50 个模块，在线服务停机前已构建完成。

| 指标 | 本机单次观测 |
| --- | --- |
| 成片 | 512×768、24 FPS、90 帧、3.75 秒。原片带驱动语音；桌面试用版为无音轨 H.264 MP4。 |
| 耗时 | 149 秒，包括 Realita 进程启动、模型加载和输出；已预构建 AdaLN，不含下载、缓存构建和静音转码。 |
| 峰值显存 | 14,010 MiB，使用 `nvidia-smi` 每秒采样。 |
| 画面 | 保留了画作构图和背景风格，出现了明显的抬手、放手和表情变化；片尾又抬了一次手。 |

本机复现入口为 `~/da-lab/realita-poc/run_trial.sh`，实验输出位于 `~/da-lab/realita-poc/trial.wTssz6Ua`，包括参考配置、生成日志、显存采样、权重清单和媒体验证结果。该次生成是离线处理，149 秒不能视为桌面通话的时延。

### 真实 Realita 成片与 Ditto 的完整桌面切换

在同一台 Ubuntu 主机上，恢复原 OAC 和 vLLM 容器，等待编排器、OAC 和 vLLM 均通过健康检查。Electron 45.4.1 运行于 Xvfb，使用正常桌面入口连接已部署的后端。OAC 日志确认使用人像 Ditto 处理器，实时视频 500×744。客户端以本地 Blob 静音加载本次 Realita 的 512×768 成片。

- 自然播完后恢复 Ditto 画面。重新播放动作并从对话面板发出一条文字消息时，在片段约 0.34 秒处提前恢复 Ditto。发送操作与恢复画面之间约 **286 ms**，约 **1.48 秒**后在接收端 WebRTC 音轨检测到回复声音。
- 两次切换都保留同一个视频元素和包含音轨、视频轨的 WebRTC 流。会话已结束并释放片段。数值来自本机的一次文字输入测量。未测试实际扬声器、麦克风、跨机网络或 Windows/macOS。
- 桌面结果在实验目录的 `desktop/result.json`，切换录像在 `desktop/switch.mp4`。录像已解码验证，包含视频和原实时对话音轨。Realita 画面会有更明显的手部和表情变化，切换时亮度和构图略有变化。
