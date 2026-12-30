# ADR-0003：视觉帧按需请求、授权门控、不持久化

- 状态：已采纳（mock VLM 下验证流程，真实 VLM 未验证）

## 决策

- 客户端不持续上传视频。编排器在判断问题需要视觉时发送 `vision.frame_request`，客户端在本地缩放压缩后回传单帧。
- 仅当 `consent.camera_upload=true` 时请求/接受帧；授权单调（旧的“允许”不能覆盖新的“拒绝”），撤销时立即丢弃缓存帧与等待中的请求。
- 帧仅在内存缓存 `frame_cache_ttl_s`（默认 3 s），按 `max_frames_per_minute`、`max_frame_bytes`、`frame_max_width` 限制；日志脱敏 `data_b64`。
- 发往 OAC 的视频轨默认是黑色占位轨（fastrtc 需要视频轨才回传数字人视频），真实摄像头画面不进入 OAC。

- 2026-12-30 增加第二个来源：来电者在 Webex 里共享的屏幕（协议 1.13，`source: shared_screen`）。沿用按需单帧，但授权独立（`consent.shared_screen`，默认关闭），不缓存，最宽 1600 px，且只交给对话所用的同一个模型（`DA_VLM_PROVIDER=llm`）。细节见[协议](../architecture/protocol.md)。

## 后果

- 隐私面小、带宽低；首音会增加一次“请求帧 + VLM”时延（mock 下 vision_lookup p50 约 22 ms，真实 VLM 需另测）。
- 需要客户端在 `timeout_ms` 内响应，否则编排器按无视觉继续回答。
