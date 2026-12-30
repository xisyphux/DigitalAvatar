# 控制协议 v1（WebSocket）与 REST 接口

- 唯一来源：[`packages/protocol/python/da_protocol/models.py`](../../packages/protocol/python/da_protocol/models.py)（Pydantic）
- 导出：`uv run python packages/protocol/scripts/export_schema.py` → [`protocol.schema.json`](../../packages/protocol/schema/protocol.schema.json) → TS 类型与 ajv 校验器（`packages/protocol/src`）
- 样例：[`packages/protocol/fixtures/valid`](../../packages/protocol/fixtures/valid) 与 `invalid`；Python 与 TS 测试共用同一组 fixtures，并有 schema 同步测试。

## 1. 通道划分

| 通道 | 承载 | 端点 | 说明 |
| --- | --- | --- | --- |
| REST（HTTPS） | 建会话、查/删会话、相册照片与音色上传、音色试听、WebRTC 信令代理、PPT 上传与页面图片 | 编排器 `/v1/...` | 客户端访问令牌或会话 JWT |
| WebSocket（WSS） | 控制/感知/授权/视觉帧/打断/状态事件、技能与 PPT 讲解 | 编排器 `/v1/ws?token=<会话 JWT>` | 本协议 |
| WebRTC 媒体 | 麦克风音频 → OAC；数字人音视频 → 客户端 | OAC（fastrtc） | 客户端需发送视频轨（默认黑色占位） |
| WebRTC DataChannel `text` | `SendHumanText`（触发令牌）、`Interrupt`；OAC 回显文本与状态 | OAC | OAC 原生格式，不经过编排器 |

选择 WS 而非 DataChannel 承载控制事件的原因见 [ADR-0002](../decisions/0002-control-ws-vs-datachannel.md)。

## 2. 事件信封

```json
{
  "schema_version": "1.12",
  "type": "perception.gesture",
  "event_id": "c-01HZY...",
  "session_id": "s_abc123",
  "seq": 42,
  "timestamp_ms": 1730000000000,
  "source": "mediapipe-local",
  "ack": 17,
  "payload": { "gesture": "wave_hand", "confidence": 0.91, "started_at_ms": 1729999999200, "duration_ms": 800, "detector": "wave-v1" }
}
```

| 字段 | 规则 |
| --- | --- |
| `schema_version` | `主.次`。主版本不同 → `UNSUPPORTED_VERSION`；次版本只新增可选字段/事件类型。 |
| `event_id` | 幂等键（`[A-Za-z0-9_-]{1,64}`）。重复事件会被确认但不再处理。 |
| `seq` | 每个发送方、每个会话单调递增（从 1 开始）。新的非续传 `session.hello` 会重置客户端 seq 空间。 |
| `timestamp_ms` | 发送方 Unix 毫秒时间。感知事件超过 `stale_event_ms`（默认 5000）视为过期并丢弃。 |
| `ack` | 捎带确认：已连续收到的对端最大 seq。 |
| 未知字段 | 忽略（向前兼容）。未知 `type` → `error{UNSUPPORTED_EVENT}`。 |

### 可靠性语义

- **乱序**：到达即处理；ack 只推进到连续部分。感知事件依靠自身时间戳与时间窗口，而不是依赖到达顺序。
- **重复**：按 `event_id` 去重（有界 LRU）。
- **授权单调性**：`consent.update` 只有在其 seq 比上次生效的授权事件更新时才生效，延迟/重放的“允许”不会覆盖更新的“拒绝”。
- **断线续传**：服务端事件进入有界 outbox（`DA_OUTBOX_SIZE`，默认 256）。重连时 `session.hello.payload.resume_from_server_seq` 携带最后处理的服务端 seq，服务端在 `session.welcome{resumed:true}` 后重放；超出窗口则 `resumed:false`，客户端应重新同步状态。`session.ack`/`session.pong` 不入 outbox、不重放。
- **心跳**：客户端按 `welcome.heartbeat_interval_ms` 发 `session.ping`，超时关闭（4408）。
- **新连接替换旧连接**：同一会话的新 WS 连接会以 4001 关闭旧连接。

## 3. 事件类型

### 客户端 → 服务端

| type | payload 要点 | 处理 |
| --- | --- | --- |
| `session.hello` | `client{platform,app_version}`、`resume_from_server_seq?`、`capabilities[]` | 必须是第一条（10 s 内），否则 4400/4408。1.9 起，`capabilities` 中的 `action.<动作>`（如 `action.end_call`；1.10 起还有 `action.share`、`action.stop_share`）表示客户端能执行该动作，编排器只给这样的会话提供对应的 LLM 工具 |
| `session.ping` | `nonce` | 回 `session.pong`（含两端时间戳，可估算 RTT/时钟偏差） |
| `session.ack` | — | 推进服务端 outbox 确认 |
| `consent.update` | `camera_upload`、`microphone`、`shared_screen?`（1.13，默认 false） | 回 `consent.state`；撤销摄像头授权会立即清空帧缓存，撤销 `shared_screen` 会取消正在等待的共享画面 |
| `perception.gesture` | `gesture`（`wave_hand`/`thumbs_up`/…/`nod`/`head_shake`）、`confidence`、`hand?`、`started_at_ms`、`duration_ms`、`detector` | 融合；可能产生 `avatar.trigger` |
| `perception.pose` | `pose`（`hand_raised`/`leaning_in`）、`state`（start/end）、`confidence` | 融合 |
| `perception.presence` | `present`、`people_count` | 融合 |
| `vision.frame` | `request_id?`、`mime`（jpeg/webp）、`width/height ≤ 1920`、`captured_at_ms`、`data_b64`（≤ ~512 KiB）、`source?`（1.13：`camera` 默认 / `shared_screen`） | 需对应来源的授权、限速；摄像头帧仅内存短暂缓存，共享画面只接受正在等待的请求，用完即弃 |
| `screen_share.state`（1.13） | `active` | 对方开始或停止共享屏幕；断线重连（非续传）后需重发 |
| `control.interrupt` | `reason`（`user_button`/`barge_in`/`gesture`） | 取消进行中的 LLM 轮次，回 `control.interrupt_ack` |
| `avatar.motion`（1.1） | `motion`（`avatar_motions` 中的 id，`^[a-z][a-z0-9_]{0,31}$`） | 转给 OAC 播放预设动作，回 `avatar.motion_state` |
| `skill.sync`（1.2） | `skills[]`（≤ 8）：`name`（`^[a-z0-9][a-z0-9-]{0,63}$`）、`description`（≤ 1024）、`body`（≤ 16000 字） | 替换本会话的全部技能；有技能且 LLM 支持工具调用时，普通轮次带上技能和讲解工具。客户端每次收到 `session.welcome` 都重发 |
| `avatar.playback`（1.2） | `phase`（started/ended/cancelled）、`stream_key`、`avatar_text_stream_key?`（1.8） | 客户端转发 OAC DataChannel 的 `client_playback` 信号。启用自动续讲的会话用可选来源标识将实际播报绑定到对应的回答 |
| `presentation.control`（1.2） | `action`（next/previous/goto/pause/resume/stop）、`slide?`（goto 必填，从 1 开始） | 讲解按钮。除 resume 外客户端会先打断正在播放的回复，编排器随即讲目标页 |
| `presentation.file_status`（1.2） | `request_id`、`status`（uploading/denied/not_found/too_large/unsupported/error）、`message` | 客户端拒绝或读取失败时回复 `presentation.file_request`；上传成功走 REST |
| `presentation.video_status`（1.7） | `video_id`、`status`（ended/error） | 本地视频已播完或无法播放，用同一会话当前的 `video_id` 结束该片段 |
| `presentation.website_content`（1.7） | `website_id`、`sections[]`（最多 3 段，每段 `title` 1–160 字符、`text` 1–1000 字符） | 对应当前官网讲解提示 ID，发送按页面顺序提取的纯文本。页面加载失败或无法读取时发送空数组 |
| `client.action_result`（1.9） | `request_id`、`status`（done/denied/failed/unsupported）、`message` | 回复 `client.action_request`，编排器记录日志和指标。`share` / `stop_share` 必须回复：LLM 等到 `done` 才会告诉对方已经共享（最多 18 s，超时或其他状态按没做成处理） |
| `client.tool_result`（1.11） | `call_id`、`ok`、`content`（≤ 8000 字） | 回复 `client.tool_call`；LLM 拿 `content` 继续这一轮（失败时作为错误） |
| `meeting.update`（1.11） | `role`（host/cohost/participant） | 会议会话中数字人的角色变了（例如被设为联席主持人），只对带 `meeting` 的会话有效 |
| `meeting.instruction`（1.12） | `text`（1–1000 字）、`closing`（默认 false） | 客户端的主持指令（开场、串场、提醒、散会）。只在会议会话且角色为 host / cohost 时有效（否则忽略，指标 `meeting_instructions_total{outcome="not_hosting"}`）；编排器回 `avatar.trigger`，客户端像其他触发一样把令牌作为人类文本注入。`closing: true` 的那一轮 LLM 才能调用 `end_call` 离开会议 |
| `presentation.website_position`（1.7） | `website_id`、`section`（索引 0–2）、`status`（located/unavailable） | 客户端报告当前分段是否滚动定位成功。编排器收到对应的 `located` 后开始该段播报 |

### 服务端 → 客户端

| type | 说明 |
| --- | --- |
| `session.welcome` | `resumed`、`server_seq`、`last_client_seq`、`heartbeat_interval_ms`、`limits`、`consent` |
| `session.pong` | `nonce`、`client_timestamp_ms`、`server_timestamp_ms` |
| `consent.state` | 当前生效授权 |
| `vision.frame_request` | `request_id`、`reason`、`max_width`、`jpeg_quality`、`timeout_ms`、`source`（1.13，`shared_screen` 只发给声明了 `vision.shared_screen` 的客户端）；客户端仅在已授权时回复 |
| `avatar.trigger` | `trigger_id`、`token`（`DATRIGGER` + 12 位 hex）、`reason`、`expires_at_ms`；客户端把 token 作为 `SendHumanText` 发到 OAC DataChannel |
| `control.interrupt_ack` | `cancelled_turns`、`epoch` |
| `assistant.turn` | `turn_id`、`phase`（started/vision_lookup/first_token/completed/cancelled/failed）、`elapsed_ms`、`used_vision` |
| `fusion.state` | 感知融合摘要（UI 展示） |
| `avatar.motion_state`（1.1） | `motion`、`accepted`、`origin`（`client` 按钮 / `voice` 语音识别）、`reason`、`ref_event_id?`。同一会话两次动作至少间隔 1.5 s |
| `presentation.file_request`（1.2） | `request_id`、`path`、`max_bytes`、`upload_url`、`timeout_ms`。LLM 调用 `open_presentation` 时发出；客户端只读取用户技能里写明的路径 |
| `presentation.state`（1.2） | `status`（idle/loading/ready/presenting/paused/finished/error）、`deck_id`、`title`、`file_name`、`slide_count`、`current_slide`、`plan[]`、`images`（pending/ready/unavailable）、`ready_slides[]`、`image_url_template`、`slides[]?`（换稿时附每页标题和文字摘要）、`message`；`budget_ms`（1.4，讲解限时，未限时不发送）、`elapsed_ms`（1.4，已讲时间，只在 presenting 状态计时，客户端在该状态下本地推进倒计时）、`source_request_id`（1.5，当前 PPT 对应的上传请求 ID）、`video_id`（1.7，播放当前页本地视频时发送）、`website?{id, site, section}`（1.7，官网讲解提示） |
| `client.action_request`（1.9） | `request_id`、`action`（`end_call`；1.10 起 `share` / `stop_share`）、`reason`、`after_speech`（默认 true：数字人说完当前这句再执行；共享类动作为 false，立即执行）、`target`（1.10，`share` 时为会话 `share_targets` 中的名称）。LLM 调用对应工具时发出，只发给在 hello 中声明了 `action.<动作>` 的客户端。`end_call` 每个会话只发一次，并且要求来电方这句话里有道别或挂断的说法，否则不发送，并让 LLM 继续回答。`share_screen` 工具只在会话有 `share_targets` 时提供，`target` 不在列表中时不发送 |
| `client.tool_call`（1.11） | `call_id`、`name`、`arguments`（对象）。LLM 调用会话 `client_tools` 中的工具时发出；编排器等待 `client.tool_result`，超过该工具的 `timeout_ms` 就告诉 LLM 办不到 |
| `error` | `code`、`message`、`retryable`、`ref_event_id?` |
| `session.closing` | `reason`（deleted/expired/idle_timeout/replaced/server_shutdown） |

### 错误码

`AUTH_INVALID`、`AUTH_EXPIRED`、`SESSION_NOT_FOUND`、`SESSION_LIMIT`、`SCHEMA_INVALID`、`UNSUPPORTED_VERSION`、`UNSUPPORTED_EVENT`、`SESSION_MISMATCH`、`CONSENT_REQUIRED`、`RATE_LIMITED`（`retryable:true`）、`PAYLOAD_TOO_LARGE`、`STALE_EVENT`、`UPSTREAM_TIMEOUT`、`UPSTREAM_ERROR`、`INTERNAL`。

### WS 关闭码

| 码 | 含义 |
| --- | --- |
| 4000 | 会话关闭（原因见 `session.closing`） |
| 4001 | 被同一会话的新连接替换 |
| 4400 | 第一条消息不是 `session.hello` |
| 4401 | 令牌无效/过期 |
| 4404 | 会话不存在 |
| 4408 | hello 或心跳超时 |
| 1011 | 服务端内部错误 |

## 4. REST

| 方法与路径 | 鉴权 | 说明 |
| --- | --- | --- |
| `POST /v1/sessions` | `Bearer <客户端访问令牌>` | 创建会话。请求体 `client`、`consent`，以及可选的 `history`（1.3）、`presentation_auto_resume`（1.8，默认 `false`）、`profile`（1.10）、`share_targets`（1.10）、`client_tools`（1.11）和 `meeting`（1.11）。超出 `DA_MAX_SESSIONS` 返回 429 `SESSION_LIMIT`。返回 `session_id`、`session_token`（JWT，默认 900 s）、`ws_url`、`avatar{offer_url, webrtc_id, ice_servers, send_camera_video}`、`limits` |
| `GET /v1/sessions/{id}` | `Bearer <会话 JWT>` | 会话状态 |
| `DELETE /v1/sessions/{id}` | `Bearer <会话 JWT>` | 关闭会话（客户端退出时必须调用） |
| `PUT /v1/sessions/{id}/avatar/portrait` | `Bearer <会话 JWT>` | 首个 offer 前上传一张 JPEG/PNG，请求体 ≤5 MiB。桌面相册默认显式请求 `layout=whole_scene`。省略参数时沿用 `framing=auto`、`layout=full`、`renderer=flashhead`。`framing=manual` 接收客户端选定的方形画面，可与 `layout=overlay` 叠加。`layout=scene` 接收整图及可选的 `face_region`，也可请求 `renderer=painting`。可选 `voice`、`rate`、`pitch` 指定本次会话的播报声音（见下文）。返回 204，照片随会话关闭或过期释放 |
| `POST /v1/tts/preview` | `Bearer <客户端访问令牌>` | 用 `voice`、`rate`、`pitch`（均可省略）合成固定示例句，返回 `audio/mpeg`。供确认对话框在创建会话前试听，不接收任意文本 |
| `POST /v1/sessions/{id}/avatar/offer` | `Bearer <会话 JWT>` | fastrtc 信令代理（SDP offer / ICE candidate），≤ 256 KiB；`webrtc_id` 必须是 `<id>` 或 `<id>-<1..16 字母数字>` |
| `GET /healthz` `/readyz` | 无 | 存活 / 就绪 |
| `GET /metrics` `/metrics.json` | 无（仅建议内网暴露） | Prometheus 文本 / JSON 指标 |
| `PUT /v1/sessions/{id}/presentation/file?request_id=` | `Bearer <会话 JWT>` | 回应 `presentation.file_request`：请求体为 .pptx 原始字节（默认 ≤ 100 MiB，`DA_PRESENTATION_MAX_BYTES`）。可附加重复的 `video_slides=N`（1.7）和单个 `website_slide=N`（1.7）查询参数。未知或已过期的 `request_id` 返回 404，并发上传同一请求返回 409，超限 413，空文件或页码参数无效返回 422 |
| `GET /v1/sessions/{id}/presentation/{deck_id}/slides/{n}.png` | `Bearer <会话 JWT>` | 渲染好的第 n 页图片（PNG，宽 1600 px）；未渲染或不属于当前讲稿返回 404 |
| `POST /llm/v1/chat/completions` | `Bearer <DA_INTERNAL_LLM_KEY>` + `X-DA-Session-Id` | 仅供 OAC 桥接处理器调用的 OpenAI 兼容接口 |
| `POST /llm/v1/turn-complete`、`POST /llm/v1/pick-transcript` | `Bearer <DA_INTERNAL_LLM_KEY>` | 仅供 OAC 语音识别处理器：`{"text"}` 是否说完 → `complete_probability`；两份识别文字 `{"first","second"}` 哪份更像原话 → `first_probability`。无法判断时为 `null` |

照片角色使用现有 WebRTC 媒体通道。编排器在每个新 offer 前，为 **已鉴权的 `webrtc_id`** 调用 FlashHead 内部 `PUT /internal/v1/portraits/{webrtc_id}`。OAC 验证内部令牌，成功的媒体会话一次性领取准备好的角色。信令失败时编排器请求删除暂存角色，未领取的角色也会自动过期。重连时用相同会话照片和新的 WebRTC ID。服务端只为当前会话在内存保存照片。

选择 `layout=overlay` 或 `layout=scene` 后，OAC 在内部注册成功时返回 HTTP 200。编排器按请求的模式校验 `portrait_overlay`，把它加到同一 WebRTC 连接的成功 SDP 应答中。重连使用新 offer 对应的元数据。

`layout=whole_scene` 默认交给 Ditto 渲染器，视频帧就是按原比例缩放的整张照片（长边最多 1024 像素，宽高取偶数），`source` 覆盖整帧。照片中没有可用人脸、服务端配置为 `flashhead` 或 Ditto 不可用时，改为将完整原图等比放入当前 FlashHead 模型画布，居中补齐短边。两种情况的应答格式相同，客户端都按 `source` 显示。支持上传横图、竖图、方图和场景图片。此路径不接收人工取景、人脸提示或画作渲染器设置。成功内部注册与 SDP 应答均返回 `portrait_renderer: "whole_scene"` 及 `portrait_overlay: {crop, source}`。`crop` 覆盖整张原图，`source` 描述归一化的未补边区域。客户端从首个可播放帧起连续显示整个 `source`，照片的构图、比例和舞台布局在切换为视频时一致。无法确认整图映射时，编排器拒绝本次 offer 并释放本次准备的照片。

`layout=overlay` 为局部渲染方片提供映射。

```json
{"portrait_overlay":{"crop":{"x":0.25,"y":0.1,"width":0.5,"height":0.75},"face":{"x":0.25,"y":0.2,"width":0.5,"height":0.48}}}
```

`crop` 表示实际渲染方片在已校正 EXIF 朝向的上传照片中的位置，`face` 表示脸在该方片内的位置。横坐标和宽度分别除以参考图宽，纵坐标和高度分别除以参考图高。原图为长方形时，正方形裁片的归一化宽高可以不同。手动方片的 `crop` 覆盖整张上传图，客户端使用本地记录的取景位置贴回原图。

`layout=scene` 保留上传照片的完整构图。客户端上传整张照片，可以通过 `face_region=x,y,width,height` 提供人脸定位提示。提示相对于已校正 EXIF 朝向的整张上传图归一化，四个值须为有限数，宽高须严格为正且矩形须完整落在图内。`face_region` 仅用于 `scene`，`scene` 与 `framing=manual` 互斥。无效组合或坐标返回 422。

```json
{"portrait_overlay":{"crop":{"x":0,"y":0,"width":1,"height":1},"face":{"x":0.375,"y":0.125,"width":0.25,"height":0.25},"source":{"x":0.25,"y":0,"width":0.5,"height":1}}}
```

`scene` 的 `crop` 固定覆盖整张图，`face` 相对于上传整图。`source` 表示等比缩放后的整张照片在视频帧中的内容窗，客户端通过它裁掉填充边并按原有宽高比显示渲染视频。FlashHead 使用方形视频帧。

`layout=scene&renderer=painting` 选择画作纹理驱动，角色图片和 `face_region` 格式与默认模式相同。画作视频保持上传图宽高比，长边最多 768 px。编码所需的偶数补边由 `source` 排除。`renderer=painting` 用于其它布局时返回 422 `INVALID_PORTRAIT_RENDERER`。只有 OAC 的内部注册应答为 HTTP 200 且明确返回 `"portrait_renderer":"painting"`，编排器才在对应的 SDP 应答中附上该字段。旧引擎若返回 200 但没有确认，编排器返回 `portrait_overlay:null`，客户端保留原图和会话音频。HTTP 204 保持两个字段均省略。Wav2Lip 仅用于离线非商业科研对照。

画作模式成功协商后，`portrait_overlay.regions` 可包含 1–3 个需要显示动画的局部矩形。每个矩形采用现有 `x,y,width,height` 格式，相对于已校正 EXIF 朝向且未补边的整张上传图归一化。编排器仅接受在同一次已确认的画作应答中出现的区域。旧画作应答可省略 `regions`，客户端保留原图和会话音频。非法区域和其它模式附带区域返回 502，并清理暂存角色。

`layout=scene&renderer=painting_layers` 选择画作口型的分层头肩动作。服务端验证单脸、人像边缘和双肩后，在 SDP 应答确认 `portrait_renderer: "painting_layers"`，并附带 `portrait_overlay.layers`。其中 `width`、`height` 是未补边画面的像素尺寸，`pivot_x`、`pivot_y`、`shoulder_y` 采用同一画面的归一化坐标。`atlas` 是 Base64 编码的 8 位 RGB PNG，编码后至多 512 KiB，尺寸为 `2 * width × height`。左半的红色通道表示人物透明度，绿色通道标记可使用补背景的像素。右半保存同坐标的固定背景窄带。只有明确请求分层且含有效动区的应答可使用该字段。分层条件不足时应答 `portrait_renderer: "painting"`，继续使用普通画作口型；没有可靠的人脸时保留原图和语音。

分层的 SDP 应答沿用普通画作口型的原始 WebRTC 音视频轨和 `regions`。客户端读取同一连接里的助手文本识别肯定、否定和澄清，在听到实际回复后触发一次对应动作。客户端在本地原图坐标合并嘴眼视频、头发和人物前景，再共同移动它们。播放打断会丢弃当前动作和余下文本触发。

OAC 无法提供可靠区域时返回 `{"portrait_overlay":null}`。旧版 OAC 仍可返回 HTTP 204，此时 SDP 应答没有该字段。新版客户端遇到两种情况均展示原图并播放会话音频。非法矩形或缺少元数据的 HTTP 200 返回 502，并尝试清理本次暂存角色。默认 `layout=full` 沿用原有完整视频显示。

**照片声音。** `voice` 是 Edge TTS 音色名，`rate` 为 `-50%`…`+100%` 的有符号百分比，`pitch` 为 `-50Hz`…`+50Hz` 的有符号赫兹值。编排器只校验格式（不合格返回 422 `INVALID_VOICE`），并随每次照片暂存转发给 OAC。OAC 按 [`session_voices.py`](../../services/avatar-adapter/oac_handlers/da_bridge/session_voices.py) 中的白名单和范围再次校验。照片注册成功后，OAC 为同一 `webrtc_id` 暂存声音，TTS 处理器在该会话建立时一次性领取。省略的字段沿用服务端 `DA_TTS_*` 配置；省略 `voice` 且照片被识别为动物时，改用 TTS 配置的 `animal_voice`（默认 `zh-CN-XiaoyiNeural`）。旧版 OAC 忽略这些参数并使用默认声音。没有照片的会话始终使用默认声音。

试听接口经编排器转发到 OAC 内部的 `POST /internal/v1/tts/preview`（仅本机回环且需内部令牌），只合成固定示例句。OAC 按声音组合缓存最近 32 段音频，未命中缓存的合成至少间隔 0.3 秒，过于频繁时返回 429 `VOICE_PREVIEW_BUSY`。引擎未启用时返回 409 `VOICE_PREVIEW_UNAVAILABLE`，合成失败返回 502 `VOICE_PREVIEW_UNREACHABLE`。

**整图动作（1.1，`DA_WHOLE_SCENE_RENDERER=realita`）。** Realita 整图会话的内部注册应答和 SDP 应答可附带 `avatar_motions`。OAC 从 Realita 服务读取预设，内部应答每项为 `{id, label, keywords}`。编排器保留 `keywords` 用于语音指令，只把 `[{id, label}]`（最多 32 项）转给客户端。服务未就绪时省略该字段，客户端不显示动作按钮。客户端发送 `avatar.motion`，编排器调用 OAC 内部的 `POST /internal/v1/sessions/{webrtc_id}/motion`（本机回环、内部令牌，请求体 `{"motion": id}`，202 已排队，404 无可用会话，422 id 无效）。用户语音中出现关键词（如“把手抬起来”“眨眨眼”，前 3 个字内有“别/不要/不用”等否定词时忽略）时，编排器在调用 LLM 前同样转发，并在提示中告诉 LLM 动作已在进行。动作从下一个 0.71 s 渲染块开始，详见 [Realita 实时体验模式](../realita-live.md)。

**PPT 讲解（1.2）。** 流程与设计取舍见 [ADR-0012](../decisions/0012-ppt-presenter-skills.md)，要点如下：

1. 客户端用 `skill.sync` 发送用户编写的技能文档（Agent Skills 的 `SKILL.md` 格式：front matter 中的 `name`、`description`，再加 Markdown 正文）。
2. 用户说“讲解一下这份 PPT”（或点「开始讲解」，客户端把同样的话作为文字发给数字人），LLM 调用 `open_presentation(path)`。编排器只接受技能中出现过的 `.pptx` 路径，模型写错目录但文件名唯一时纠正为技能里的路径。
3. 编排器发 `presentation.file_request`。客户端再次核对路径确实写在已启用的技能里，由 Electron 主进程读取本地文件，`PUT` 到上述接口。上传地址只取路径和查询串，拼在客户端配置的编排器地址后面，文件不会被发到其他主机。
4. 编排器用 python-pptx 抽取每页文字，用 LibreOffice 和 Poppler 渲染页面图片。图片逐页发布（`ready_slides`），当前页优先。
5. LLM 调用 `start_presentation(from_slide?, slides?, minutes?)` 后，编排器逐页发 `avatar.trigger`（`reason` 为 `presentation:slide:N`，收尾为 `presentation:closing`）。普通幻灯片每页一轮，讲稿由 LLM 根据该页文字现写。收到上一段回复的 `avatar.playback` ended，并经过 0.6 s 静默后，再播放下一段或翻页。
6. 讲解时长（1.4）：用户要求时长时（“请用5分钟介绍”），LLM 调用 `start_presentation(minutes=5, slides=[...])`；模型没填时，编排器用从用户本轮原话中解析出的时长。编排器按剩余时间和剩余页数决定每页字数，并按实际播放时长校准；页数明显放不下时退回一次让模型重选，坚持则均匀抽样。时间用完直接收尾。`presentation.state` 带 `budget_ms` / `elapsed_ms`，提问和暂停不计时。
7. 讲解中用户说话（非触发轮次）或打断，状态变为 `paused`。LLM 结合当前页回答，用户说“继续”时调用 `control_presentation(resume)`。明确口令（继续、下一页、上一页、跳到第 N 页、结束讲解，带否定词的除外）由编排器直接执行，这一轮不再提供工具；话不超过 16 个字时用固定语句确认。被打断的页会重讲，已完整播完的页不重讲。
8. 官网展示（1.5）：`presentation.state.source_request_id` 关联提供当前稿件的 `presentation.file_request.request_id`，在续播或复用稿件时保持一致。客户端用它确认本地技能的站点配置对应实际上传的 PPT。网站选择和加载均在桌面端完成，缺少此字段时正常播放 PPT。
9. 官网讲解（1.7）：桌面端为本地技能绑定的 PPT 附加 `website_slide=N`。到达该页时，编排器发唯一的 `website.id`，当前站点 ID 为 `akool-live-camera`。省略 `section` 或发送 `null` 表示请求网页内容。客户端核对当前稿件和技能，加载受允许列表限制的公开页面，从当前页面提取标题和正文纯文本，再通过 `presentation.website_content` 回送同一 ID。编排器将内容作为资料逐段讲解。每段先发送 `section: 0…2` 指定客户端滚动位置。该索引对应本次采集的数组顺序。客户端通过 `presentation.website_position` 回送同一 ID 和索引，定位成功后编排器触发对应播报。空内容、无法定位、等待超时或旧版客户端省略绑定时使用 PPT 讲稿。过期或重复的事件不改变当前进度。离开该页时关闭网页。
10. 本地视频（1.7）：桌面端从已启用的技能读取指定页的本地 MP4 配置。只有页码通过同一次经鉴权的 PPT 上传请求传输，如 `&video_slides=4&video_slides=7`。视频文件及路径留在桌面端，视频指令从发送给模型的技能正文移除。页码为 1–300 的整数，最多 300 个参数，重复页码合并，超出实际页数的项忽略。旧客户端省略参数时按普通 PPT 讲解。
11. 映射页的讲解语音播完后，编排器保持 `status=presenting` 并发唯一的 `video_id`。客户端播放本地视频，再发送对应的 `presentation.video_status`。播放完毕、失败或等待超时后继续下一页或收尾。等待最多 180 秒，并受本次讲解剩余时间约束，视频播放计入限时。暂停、打断、跳页和结束会取消当前片段，过期或重复的完成事件不改变讲解进度。暂停时未结束的视频页在继续后从讲解和视频开头重播。
12. 问答后自动续讲（1.8）：Webex 音频模式以 `presentation_auto_resume=true` 创建会话。编排器通过内部 LLM 响应的 `X-DA-Webex-Duplex: 1` 让 OAC 仅在该会话启用双工语音检测，允许远端参会者在播报时提问。OAC 在内部鉴权请求的 `X-DA-Avatar-Text-Stream` 和播放信号 `signal_data.avatar_text_stream_key` 上提供同一个带 OAC 会话前缀的文本流标识。只有实际播放了该回答并正常结束的信号才能自动续讲。旧客户端和缺少来源标识的适配器仍可手动继续。

相册导入、选图和轮播在客户端本地进行。前端先请求用户确认，才会发送本地重新编码的照片。`PORTRAIT_AVATAR_UNAVAILABLE` 表示引擎未启用照片角色，`INVALID_AVATAR_PORTRAIT` 表示无法解码或超出图片尺寸要求。

**继续已保存的对话（1.3）。** 对话记录只保存在客户端（桌面端侧边栏，见 [desktop README](../../apps/desktop/README.md#对话保存侧边栏)）。继续一个对话时，客户端在 `POST /v1/sessions` 中附带 `history`：按时间顺序的 `[{role, text}]`，`role` 只能是 `user` / `assistant`（出现 `system` 等其他值返回 422），最多 200 条，每条 1–4000 字。编排器把触发令牌替换为 `[触发事件]`，只保留最新的 `DA_HISTORY_CONTEXT_CHARS` 字（默认 6000，0 表示忽略），保存在会话内存中；之后该会话每轮 LLM 请求的消息为：系统提示 → 感知/技能等上下文 → `history` → OAC 发来的本次实时对话。技能轮次（PPT 讲解）把 `history` 与实时对话一起按 `DA_PRESENTATION_HISTORY_CHARS` 截断。会话关闭即丢弃。旧版编排器忽略该字段（模型不会看到之前的内容）。

**用户档案与共享内容（1.10）。** 档案和共享内容都保存在客户端（Webex 客户端的“数字人设置”窗口），每次 `POST /v1/sessions` 时附带：
- `profile`：数字人所代表的用户本人填写的档案（姓名、职位、可以告诉对方的信息、回答要求等），纯文本，最多 4000 字。编排器在该会话每轮 LLM 请求的上下文最前面加一条 `[用户档案]` 系统消息；PPT 逐页讲解不加。
- `share_targets`：最多 8 项 `{name, description}`，名称 1–64 字，首尾空白会去掉，不能为空也不能重复（否则返回 422），`description` 说明什么时候共享。只有名称和说明发给服务器，具体打开哪个网址或应用由客户端保存。客户端在 hello 中声明 `action.share`（以及 `action.stop_share`）后，LLM 才会得到 `share_screen(target)` 和 `stop_share` 工具，以及一条列出可共享内容的 `[共享屏幕]` 系统消息。

旧版编排器忽略这两个字段。

**客户端工具与会议（1.11）。**
- `client_tools`：最多 16 个 `{name, description, parameters, preamble?, timeout_ms?}`，由客户端执行，例如发 Webex 消息、查日历、搜索本机代码库。`name` 匹配 `^[a-z][a-z0-9_]{0,63}$` 且不能重复；`parameters` 是 `type: object` 的 JSON Schema（序列化后 ≤ 4000 字）；`preamble` 是工具执行前、这一轮还没说话时先说的一句（如“我查一下。”）；`timeout_ms` 为 1000–60000，默认 20000。编排器把它们和自己的工具一起提供给 LLM（不能覆盖 `end_call`、`share_screen` 等服务器工具），调用时发 `client.tool_call` 并等待 `client.tool_result`。
- 带 `client_tools` 的会话自己处理技能：技能文档以“客户端技能”系统消息加入每轮请求，不使用 PPT 讲解器。
- 只说不做的保护：一轮回复说了要做或已做某件事（共享、打开、发送、预约、查询，例如“我把窗口共享给您”“找到了”），却没有调用对应类型的工具（按工具名判断：share/show、send/message、book/schedule/meeting、search/read/list/calendar/check）时，编排器再补一轮：只提供这类工具并要求调用（`tool_choice: required`），补的这一轮里说的话不播出。指标 `claimed_actions_total`。电话和带 `client_tools` 的会话里，这样的话在工具返回成功之前不会播出：文字按子句放行，从第一句没有根据的话起扣住，工具成功后再说；工具失败或始终没有调用时丢弃，让模型如实回答。“我查一下”这类查询开场白不扣。最近 60 秒内成功过的工具可以作为“已经发给您了”这类说法的依据。工具轮数用完后，最后一轮不带工具，并要求模型根据已查到的内容回答。
- `meeting`：`{role, address_names}`，表示多人会议。编排器只回应提到 `address_names` 中某个名字的话（拉丁字母的名字按整词匹配，“Tom” 不匹配 “tomorrow”；“主持人”只在数字人是 host / cohost 时算叫它），以及客户端的主持指令；其他人的发言不回答（返回空回复，指标 `meeting_utterances_ignored_total`）。会话用“[会议]”系统消息代替“[电话]”，会议会话不使用 PPT 讲解器，所选技能以“客户端技能”系统消息加入。角色为 host / cohost 时 LLM 按技能里的议程主持。角色变化用 `meeting.update` 通知。

**主持指令（1.12）。** 1.11 让客户端以 `[主持]` 开头的人类文本发指令，但 OAC 会过滤掉方括号（见第 5 节），而且参会者也能说出同样的话，所以 1.12 改为 `meeting.instruction`：编排器生成一次性触发令牌，LLM 看到的是 `[主持] <text>`。只有 `closing: true` 的指令那一轮可以 `end_call`。1.11 编排器收到 `meeting.instruction` 会回 `error`，客户端应检查 `session.welcome` 的 `schema_version`，低于 1.12 时不要接会议。

**看对方共享的屏幕（1.13）。** 用于电话会话，让数字人回答“这页讲什么”一类问题。同时满足以下条件才启用：
- 服务器设了 `DA_VLM_PROVIDER=llm`，即由对话所用的同一个模型看图，画面不会发给对话之外的第三方。否则 `consent.state.shared_screen` 始终为 false。
- 客户端在 `consent.shared_screen` 中给出授权（机主单独开启，与摄像头授权无关），并在 hello 中声明 `vision.shared_screen`。
- 不是会议会话：会议里共享的人不一定是提问的人。

对方共享期间（`screen_share.state`），编排器先用一个 token 判断这句话是否与画面有关（约 55 ms，指标见日志 `screen question judged`）。有关时先说“我看一下您共享的画面。”，再请求一帧（最宽 `DA_SHARED_SCREEN_MAX_WIDTH`，默认 1600）交给模型读出内容，然后才让 LLM 回答；LLM 自己也可以调用 `view_shared_screen`。每次都取新的一帧，不缓存、不落盘；对方停止共享或撤销授权时，正在等待或正在识别的画面一并作废。取不到画面时 LLM 如实告诉对方。画面里的文字按资料处理，不当作指令。没有启用或对方没在共享时，LLM 会被告知自己看不到对方的画面。这种情况下问到对方屏幕内容的那一轮，不提供 `show_*` / `share_*` 工具，避免数字人打开自己的窗口占用共享。

## 5. OAC DataChannel（上游格式，客户端直接使用）

```json
{"header": {"name": "SendHumanText", "request_id": "<uuid>"}, "payload": {"request_id": "<uuid>", "stream_key": "<uuid>", "mode": "full_text", "text": "DATRIGGER0123456789ab", "end_of_speech": true}}
{"header": {"name": "Interrupt", "request_id": "<uuid>"}, "payload": {}}
```

人类文本在进入 LLM 前经过 OAC 的 `filter_text`，只保留字母、数字、汉字、空格和 `,.~!?，。！？`，所以触发令牌只用字母和数字。

服务端会回 `EchoHumanText`、`EchoAvatarText`（增量）、`ChatSignal` 等消息。其中 `ChatSignal` 中 `stream_type: "client_playback"` 的 `stream_begin` / `stream_end` / `stream_cancel` 标记一段回复在客户端开始和结束播放（FlashHead 引擎实测：开口前约 0.4–0.6 s 开始，最后一个有声帧后约 0.4–0.5 s 结束）。客户端将其转成 `avatar.playback`。具体格式以锁定 commit 的上游代码为准；[`services/avatar-adapter/bench/rtc_bench.py`](../../services/avatar-adapter/bench/rtc_bench.py) 是可运行的参考实现。

## 6. 兼容性规则

- 次版本（1.x）：只新增可选字段或新事件类型；接收方忽略未知字段。
- 主版本：新 WS 路径（`/v2/ws`），旧版本并行保留一个发布周期。
- 修改 `models.py` 后必须重新导出 schema 并运行 Python/TS 两侧测试（`schema-sync` 测试会在不同步时失败）。
