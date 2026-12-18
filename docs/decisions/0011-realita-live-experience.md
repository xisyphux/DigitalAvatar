# ADR-0011：Realita 实时体验模式作为独立 GPU 服务接入整图通话

- 状态：已采纳（体验模式，默认关闭）。单路、本机 WebRTC、两张照片验证；Mac/Windows 真机、长时间运行和多数预设动作未验证。

## 背景

- 用户希望在真实客户端中体验 SenseNova-Realita 的整图实时效果，并能在对话中让数字人做动作（抬手、眨眼）。
- 独占单卡实测：384×640 每 0.708 s 块需要 0.71–0.745 s，只能勉强实时；结构化提示词可去掉烧录字幕，动作提示词可在块边界切换（[模型调研](../benchmarks/model-survey-2026-12.md#sensenova-realita-独占单卡实时测试)）。
- Realita 常驻需要约 23–27 GB 显存，不能与 vLLM（GPU0，约 29 GB）或 OAC（GPU1）共用一张卡。LightX2V 的请求接口要求整段音频，不能边说边生成。

## 决策

- **独立服务** `services/realita-live`：在 LightX2V 镜像中运行，代码和权重从 `DA_REALITA_ROOT` 挂载，Compose profile `realita`。服务复用 LightX2V（锁定 `20701d4`）的调度器、KV 缓存和流式 VAE，自己按块推进：每块接收 16 kHz 音频和可选动作 id，返回上一块的 17 帧 RGB。
- **GPU 布局**：DiT 常驻 GPU0；视频 VAE 放 GPU1，在线程里与 DiT 的 clean KV 计算重叠。384×576 每块 0.59 s，单卡为 0.69 s。
- **一行切换**：`./simple_run.py model ditto|flashhead|realita` 只改 `DA_WHOLE_SCENE_RENDERER`。`compose_up.sh` 据此推导本次运行：Realita 与本地 vLLM 同卡时，vLLM 不启动，指向本地 vLLM 的 LLM 改用 `DA_REALITA_LLM_PROVIDER`（默认 Codex），并先停掉另一模式的 GPU 服务。`deploy/.env` 的 LLM 配置不被改写，切回即恢复。
- **OAC 接入**：`DA_WHOLE_SCENE_RENDERER=realita` 时，整图照片放入固定比例画布（减少编译形状），`RealitaProcessor` 按块送 TTS 音频，把 24 fps 画面映射到 25 fps，每帧配同一时间轴位置的音频。服务不可用、加载中或会话超时时，显示原图并保留语音。
- **传输**：OAC 与服务之间用回环 TCP，4 字节长度 + JSON 头 + 二进制负载，`start` 校验共享的内部令牌。每块约 11 MB RGB，回环开销可忽略，不引入额外依赖。
- **动作指令**：协议 1.1 新增 `avatar.motion` / `avatar.motion_state`。预设动作、中文标签和关键词由服务的 `library.json` 统一维护，经 OAC 暂存应答传给编排器；编排器只把 `{id, label}` 转给客户端，用关键词识别语音指令，并在 LLM 提示中说明动作正在进行。

## 后果

- 体验模式下回复开口比 Ditto 晚（第一段 TTS 音频到开口 1.4–2.1 s），动作约 2 s 后生效；新照片首次准备约 32 s。
- 与 LightX2V 内部接口耦合：升级 LightX2V 需复核 `engine.py`（启动时校验 commit）。
- 同一时间只有一路 Realita 会话；GPU1 增加约 3.3 GB。
- 权重受 MiniMax H3 社区许可约束，见 [licenses.md](../licenses.md)。

## 备选方案

- **LightX2V 自带 HTTP 服务**：按整段请求生成，不能流式输入音频，也不能中途切换动作。
- **OAC 进程内加载**：OAC 在 GPU1，显存不够，且 Python/CUDA 依赖与 OAC 镜像冲突。
- **序列并行双卡**：GPU1 只有 PCIe 4.0 x4、无 P2P，SP2 比单卡更慢（8.1 fps）。
- **降分辨率单卡**：352×512 每块 0.605 s 可行，但画质较 384×576 下降；拆分 VAE 后不需要降分辨率。
