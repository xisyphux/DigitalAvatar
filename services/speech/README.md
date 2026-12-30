# services/speech

语音服务：给 OAC 的 SenseVoice 做第二遍识别（Qwen3-ASR），并用机主本人约 10 秒的录音克隆声音（CosyVoice3）。只监听 127.0.0.1，OAC 和编排器用 `DA_INTERNAL_LLM_KEY` 调用。选型过程与实测数据见 [container-stack.md 的“语音模型”一节](../../docs/benchmarks/container-stack.md#语音模型asr-与声音克隆-tts2026-12-25)。

| 路径 | 内容 |
| --- | --- |
| `da_speech/app.py` | HTTP 接口；TTS 在工作线程里合成、边合成边返回，调用方断开（回复被打断）后在下一个分块处停止 |
| `da_speech/engines.py` | 引擎：`qwen3-asr`；`cosyvoice3`（默认）、`qwen3-tts`。含 CosyVoice 在新版 transformers 下的修正（见下） |
| `da_speech/audio.py` | 参考音频校验：16/24/32 位 PCM 或 32 位浮点 WAV，≥16 kHz，3–30 秒，非静音 |
| `da_speech/__main__.py` | 读环境变量、加载并预热模型、启动 uvicorn |

## 接口

| 请求 | 应答 |
| --- | --- |
| `GET /healthz`（不需令牌） | `{"ok", "asr", "tts"}`，模型加载和预热完才开始监听 |
| `POST /v1/asr`，正文为 16 kHz 单声道 float32 小端 PCM | `{"text", "ms"}` |
| `POST /v1/voices?text=<样本对应的文字>`，正文为 WAV | `{"id"}`：同一样本同一 id；只存在内存里（LRU，`DA_SPEECH_VOICES` 个） |
| `HEAD /v1/voices/{id}` | 200 / 404 |
| `POST /v1/tts {"voice","text","language"?}` | 流式 float32 PCM，采样率在 `X-Sample-Rate`；未知声音 404 |

调用方：

- OAC `da_bridge/asr_handler_sensevoice_empty_signal.py`：SenseVoice 判为语音的片段再送 `/v1/asr`，用其文字；两遍文字不一致时由编排器的 `POST /llm/v1/pick-transcript`（本地 LLM，约 0.11 s）选更像原话的一个，选不了就用第二遍；噪声判断仍用 SenseVoice 的事件标签；服务失败时用 SenseVoice 的文字。
- OAC `da_bridge/tts_handler_edgetts_interruptible.py`：会话声音为 `clone:<id>` 时从 `/v1/tts` 流式取音频；还没出声就失败的句子改用 Edge TTS 说。
- 编排器 `PUT /v1/sessions/{id}/avatar/voice-sample?text=&consent=owner`：注册样本，换掉该会话形象里的 Edge 声音；`POST /v1/voices/preview` 给客户端试听。

## 声音授权

克隆只用于机主本人的声音。客户端（Webex 面板）要先勾选“这是我本人的声音，我同意数字人用它代我接听”才能录音、试听和上传；编排器只接受带 `consent=owner` 的样本，并在日志里记录。样本保存在客户端，每通电话随会话上传，服务端不落盘。

## 部署

```bash
scripts/speech_setup_native.sh            # 拉取固定版本的 CosyVoice，建本机 venv 并自检（也用于重新生成锁文件）
scripts/speech_fetch_models.py Qwen3-ASR-0.6B Fun-CosyVoice3-0.5B-2512   # 按 LOCK.json 校验 sha256
# deploy/.env：DA_SPEECH_URL=http://127.0.0.1:8291，按需设 DA_SPEECH_GPU / DA_SPEECH_ASR_CONTEXT（见 .env.example）
./simple_run.py restart --build          # 或 scripts/compose_up.sh --build；有 DA_SPEECH_URL 时加 speech 档位
```

- 镜像：`deploy/docker/speech.Dockerfile`，依赖来自 `deploy/docker/speech/requirements{.cuda,}.lock.txt`（`scripts/speech_lock_requirements.sh` 从验证过的本机 venv 冻结，带哈希）。模型只读挂载自 `third_party/speech/models`，镜像里不含权重，也不联网下载。
- 服务器访问 ModelScope 很慢时，可以在别的机器上运行 `speech_fetch_models.py --dest <目录>`，再 rsync 到 `third_party/speech/models`。
- 显存：Qwen3-ASR-0.6B 约 1.7 GiB，CosyVoice3 约 3.5 GiB；和 OAC 放同一张卡（默认 GPU1）。通话中与数字人渲染共用 GPU，CosyVoice3 首音从空闲时的约 0.45 s 变为 0.65–0.87 s，数字人开口比用 Edge TTS 晚约 0.5–0.8 s。
- 不设 `DA_SPEECH_URL` 就回到 SenseVoice + Edge TTS，客户端的录音也不会被使用。

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DA_SPEECH_TOKEN` | （必填） | compose 里取 `DA_INTERNAL_LLM_KEY` |
| `DA_SPEECH_ASR` | `qwen3-asr:/models/Qwen3-ASR-0.6B` | 空 = 不做识别 |
| `DA_SPEECH_ASR_CONTEXT` | 空 | 识别时提示的名字和产品词，如 `Webex, 席海东, 海东, Haidong, PPT, share, screen, meeting, review, deadline, 共享, 屏幕, 日程, 会议, 周几, 星期几, 下一页`。[实测](../../docs/benchmarks/container-stack.md#两遍识别不一致时选哪一个2026-12-30)对含这些词的句子有帮助，对其他句子无明显影响，偶尔会凭空多出词表里的词 |
| `DA_SPEECH_TTS` | `cosyvoice3:/models/Fun-CosyVoice3-0.5B-2512` | 空 = 不克隆声音 |
| `DA_SPEECH_TTS_HOP` | `15` | CosyVoice3 每个流式分块的语音 token 数（每秒 25 个）；上游默认 25，首音晚约 0.15 秒 |
| `DA_SPEECH_PORT` / `DA_SPEECH_HOST` | `8291` / `127.0.0.1` | |
| `DA_SPEECH_VOICES` | `16` | 内存里保留的声音数 |

## CosyVoice 的三处修正（`engines.py`）

1. **注意力掩码**：CosyVoice 解码每一步都传一个只有 1 个 token 的掩码。transformers 4.51 会忽略它，4.53 起照字面执行，新 token 看不到提示词，模型要么胡说到 16 秒上限，要么立刻停。单条、无填充的序列本来不需要掩码，去掉后在 4.57.6 下的输出与 4.51.3 逐位相同（Qwen3-ASR 需要 4.57）。
2. **流式分块**：上游每出一块就把模型上的 `token_hop_len` 翻倍且不复位，几次请求后每句都只出一整块，等于不流式。每次请求前复位为 `DA_SPEECH_TTS_HOP`。
3. **读音频**：torchaudio 2.9 起 `torchaudio.load` 需要 torchcodec 和系统 FFmpeg，改用 soundfile 读取参考音频。

另外，采样偶尔会让一句话拖得很长。超过按文字长度估算的上限（2 秒 + 每个汉字 0.35 秒 + 其他字符每个 0.1 秒）时截断并记一条警告。

## 测试

```bash
uv run pytest -q services/speech/tests                      # 接口、样本校验、断开后停止合成（假引擎）
third_party/OpenAvatarChat/.venv/bin/python -m pytest -q services/avatar-adapter/oac_tests/test_speech_service.py
```

模型对比用 `services/avatar-adapter/bench/asr_bench.py`、`tts_bench.py`，语料与打分在 webex-apps 的 `da_webex_bridge.asr_corpus`。
