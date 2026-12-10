# ADR-0010：照片角色由 FlashHead Lite 引擎承载，整图默认用 Ditto 移动原图像素

- 状态：已采纳。仅在单路、本机 WebRTC 和有限样本上验证；Mac 真机、侧脸、多人照片与长时间运行尚未验证。

## 背景

- LiteAvatar 只能使用预制形象。桌面电子相册需要让用户选一张**已授权**的照片，直接作为本次通话的数字人。
- FlashHead Lite 可以从单张照片实时生成 512×512 的说话视频。在单张 RTX 5090 上，24 帧推理中位约 200 ms，整卡显存峰值 7154 MiB（[单图形象基准](../benchmarks/container-stack.md#flashhead-lite-单图形象)）。但整图模式会重绘整个画布。以《蒙娜丽莎》为例，原画高频纹理相关性 P50 只有 0.249，LSE-C 为 2.23，背景和笔触都会变化。
- 离线对照的其他方案不能直接用于实时对话（[Ditto 三方对照](../benchmarks/container-stack.md#ditto-整图出画与蒙娜丽莎三方对照)、[EchoMimicV3 对照](../benchmarks/container-stack.md#echomimicv3-对照2026-11-21)）：
  - EchoMimicV2 约 3.1 FPS，人物身份漂移。
  - EchoMimicV3 为 0.58–3.44 FPS，显存需要 20 GB 以上，这幅油画上的口型同步偏低。
  - Wav2Lip 研究版仅限非商业使用，嘴部发粉、变软。

## 决策

- **引擎**：新增 `DA_AVATAR_ENGINE=flashhead-lite`，通过 `da_bridge/avatar_handler_flashhead` 子类接入 OAC。
  - 编排器、SileroVAD、SenseVoice、Edge TTS 链路保持不变。
  - Compose 叠加 `deploy/docker-compose.flashhead.yml`，镜像使用 `oac.Dockerfile` 的 `flashhead` target。
  - 配置渲染强制单 GPU、单会话、25 FPS。
- **会话照片**：
  - 桌面端在首个 offer 之前调用 `PUT /v1/sessions/{id}/avatar/portrait`，同时上传照片与音色参数。
  - 编排器在转发 offer 前，把照片暂存到 OAC 的 `/internal/v1/portraits/{webrtc_id}`。该接口只接受回环地址和内部令牌；暂存的照片只能被领取一次，120 s 内未领取即过期。
  - 照片只保存在内存中（[控制协议 §4](../architecture/protocol.md#4-rest)）。
- **整图渲染默认用 Ditto**（Apache-2.0 代码），在 FlashHead 进程内运行：
  - Ditto 由音频预测头部运动，合成器按光流移动原照片的像素。
  - 只有原图没有的内容来自渲染，例如张嘴后露出的口腔、闭合的眼睑。
  - 实测 LSE-C 为 7.72，脸部清晰度 424（原画为 681），背景与原图差 1.45。单路流式的 PyTorch 峰值为 1.3 GB。
- **主体路由**：注册照片时依次判断：
  1. 判为人：交给 Ditto。
  2. 判为哺乳动物正脸：交给 LivePortrait 动物网络，使用同一套 Ditto 运动驱动。
  3. 其他照片：回退到 FlashHead 整图画布。

  `DA_WHOLE_SCENE_RENDERER=flashhead` 可整体关闭 Ditto。
- **画作口型**：基于 CPU，只驱动局部嘴眼动画，可附加分层头肩动作。作为每张照片可单独开启的模式保留。

## 后果

- 照片角色在通话中保留原图的构图、笔触和背景。代价是流式运动窗口会增加首音延迟，已在[语音回复延迟优化](../benchmarks/container-stack.md#语音回复延迟优化2026-11-22)中缩短。
- **显存**：FlashHead 与 Ditto 同进程合计约 10 GB；再加载动物模型后，空闲 OAC 约 10.8 GB。首次注册照片的冷启动约 25 s，已在 OAC 启动时预热。
- **许可风险**：
  - Ditto 随附的两个人脸模型、X-Pose 仅限非商业研究；
  - FlashHead 的 LTX VAE 为 Open-RAIL-M。

  商用前需要替换这些模型或取得授权，见[许可证清单](../licenses.md)。
- 新增 `scripts/oac_setup_flashhead.sh`、`scripts/oac_setup_ditto.sh`，以及 `third_party/LOCK.json` 中的 `FlashHeadLite`、`Ditto`、`LivePortraitAnimals` 锁定项。

## 备选方案

- **只用 FlashHead 整图重绘**：可以实时，但背景和笔触被重绘，口型偏弱。保留为回退路径。
- **EchoMimicV2 / V3**：速度只有实时的约 1/8–1/7，甚至更慢；显存需要 20 GB 以上，并且身份或画面会漂移。
- **Ditto 上游的整块贴回**：512 裁剪框整块贴回，会出现矩形窗口，脸部纹理偏软。
- **Wav2Lip**：研究版为非商业许可，嘴部质量不足，只作离线对照。
