# services/realita-live

SenseNova-Realita 实时渲染服务：在 LightX2V 镜像中常驻模型，供 OAC 的 `RealitaProcessor` 按块驱动。用法、实测和限制见 [Realita 实时体验模式](../../docs/realita-live.md)。

| 路径 | 内容 |
| --- | --- |
| `realita_live/engine.py` | 依赖 LightX2V `20701d4` 内部接口：常驻 DiT、共享注意力工作区的 KV 缓存、动作提示词编码缓存（内存 + `REALITA_CACHE_DIR/motions`）、可选把视频 VAE 放到第二张卡（`REALITA_VAE_DEVICE`），按块输入音频与动作 |
| `realita_live/server.py` | asyncio TCP 服务，同一时间一个会话；动作按块数保持后回到基础提示词 |
| `realita_live/wire.py` | 消息帧：4 字节长度 + JSON 头 + 负载；OAC 侧实现在 `da_bridge/realita_client.py` |
| `realita_live/library.json` | 全局提示词、基础动作和预设动作（结构化提示词格式，含中文标签和语音关键词） |
| `realita_live/health.py` | 容器健康检查（`ping` 返回 ready） |

协议（127.0.0.1，`start` 需带 `REALITA_TOKEN`）：

| 请求 | 应答 |
| --- | --- |
| `ping` | `pong {ready, busy, error}` |
| `hello` | `hello {ready, fps, frames_per_chunk, max_pixels, motions[{id,label,keywords,chunks}]}` |
| `start {token, width, height, seed, max_seconds}` + 画布大小的 PNG | `ready {next_audio_samples, num_chunks, open_ms}` |
| `chunk {index, motion?}` + float32 16 kHz 单声道 PCM（恰好 `next_audio_samples` 个） | `frames {index, first_frame, count, width, height, next_audio_samples, motion, step_ms, ended}` + RGB24 帧 |
| `stop` | `stopped` |

`chunk i` 返回的是第 `i-1` 块的 17 帧：VAE 解码一块需要下一块的前两个潜帧。

测试（不需要 GPU，用 OAC venv 的 numpy）：

```bash
third_party/OpenAvatarChat/.venv/bin/python -m pytest services/realita-live/tests -q -p no:cacheprovider
```
