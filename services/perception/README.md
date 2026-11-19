# services/perception（预留，未实现）

PoC 中人体姿态/手势/面部关键点全部在桌面端本地运行（`packages/perception-client`，MediaPipe），物体/场景理解由编排器按需调用云 VLM（见 [ADR-0003](../../docs/decisions/0003-on-demand-vision-frames.md)）。

本目录保留给以后可能需要的服务端视觉适配，例如：

- 客户端算力不足时在 GPU1 上运行姿态估计；
- 本地 VLM（如 Qwen2.5-VL 经 vLLM）替代云 VLM；
- 多帧/视频片段级理解。

启用前需先做基准测试，并确认上传原始画面符合用户授权与数据保留策略。
