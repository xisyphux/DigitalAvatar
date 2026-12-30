# 部署指南

适用：Ubuntu 24.04 + NVIDIA 驱动。原生方式与 Docker Compose 方式均已在 2×RTX 5090、驱动 595.99.02 上验证。所有密钥只放在被 git 忽略的文件中。

## 0. 端口与拓扑

组件关系与编号数据流见[系统总览图](architecture/system-overview.drawio.svg)与[组件详图](architecture/system-components.drawio.svg)。

| 组件 | 默认端口 | 说明 |
| --- | --- | --- |
| orchestrator（FastAPI） | 8100/TCP | REST（`/v1/sessions`、照片上传 `/v1/sessions/{id}/avatar/portrait`、信令代理 `/v1/sessions/{id}/avatar/offer`、试听 `/v1/tts/preview`）+ 控制 WebSocket `/v1/ws` + OAC 专用 `/llm/v1` |
| OpenAvatarChat | 8282/TCP（HTTPS，自签名，仅 127.0.0.1） | WebRTC 信令，以及照片暂存与试听用的 `/internal/v1/*`（需内部令牌）；媒体走 aiortc 动态 UDP 端口 |
| coturn（可选） | 3478/UDP+TCP，中继端口段 | 跨 NAT 时必需 |
| vLLM（可选） | 8000/TCP | 本地 LLM（`local-llm` profile），仅监听 127.0.0.1，需 API Key |
| speech（可选） | 8291/TCP | 语音服务（`speech` profile，设 `DA_SPEECH_URL` 时启用）：Qwen3-ASR 第二遍识别、机主声音克隆，仅监听 127.0.0.1，见 [services/speech](../services/speech/README.md) |

生产环境需在 8100/8282 前放 TLS 反向代理，并只对外开放必要端口。容器使用 `network_mode: host`，原因见 [ADR-0004](decisions/0004-native-oac-first-host-network.md)。

## 1. 原生运行（已验证）

```bash
# 1) 拉取锁定版本的上游（不修改上游源码）
scripts/fetch_third_party.sh
# 2) 安装 OAC 依赖与 LiteAvatar 权重（约数 GB 依赖 + 1.3 GB 权重；首次启动还会下载 SenseVoiceSmall 与形象素材）
scripts/oac_setup_native.sh
# 3) 生成本地开发 env（随机密钥，写入 deploy/configs/generated/dev.env，已忽略）
scripts/gen_dev_env.sh
# 4) 启动编排器（终端 1）
scripts/orchestrator_run.sh
# 5) 启动 OAC（终端 2；DA_OAC_GPU 选择显卡，约 75 秒后就绪）
DA_OAC_GPU=0 scripts/oac_run.sh --host 127.0.0.1
# 6) 冒烟/基准（可选）
set -a && source deploy/configs/generated/dev.env && set +a
third_party/OpenAvatarChat/.venv/bin/python services/avatar-adapter/bench/rtc_bench.py --rounds 3 --interrupt-rounds 3
```

`oac_run.sh` 调用 `da-avatar-adapter render-config` 生成 OAC 配置（参数可透传，如 `--concurrent-limit`、`--voice`、`--rate`、`--avatar-name`、`--cpu`），且只向 OAC 进程导出 `DA_INTERNAL_LLM_KEY`，不泄露其他密钥。

## 2. 原型：用 Codex CLI 作为 LLM/VLM（无 API Key 时，可选）

仅用于单人可行性验证，背景与限制见 [ADR-0007](decisions/0007-codex-cli-prototype-llm.md)。下面是原生运行编排器的步骤；容器方式见第 3 节，需要宿主机已执行过第 1、2 步完成登录。

```bash
# 1) 安装到用户目录（npm 包约 0.4 GB，含各平台原生二进制；无需 sudo）
npm install -g @openai/codex@0.171.0      # 已在本服务器安装到 ~/.local/node
# 用户级 Node 不在默认 PATH 中；本服务器已写入 ~/.bashrc 与 ~/.profile，新开终端或 source 后生效
export PATH="$HOME/.local/node/bin:$PATH"
codex --version                           # codex-cli 0.171.0
# 2) 登录（需本人在浏览器完成；无图形界面的服务器用设备码流程）
codex login --device-auth
codex login status
# 3) 不启动 OAC，单独测真实模型首 token 时延
uv run python scripts/codex_llm_smoke.py --rounds 5 --out docs/benchmarks/raw/codex_smoke.json
# 4) 切换编排器后端（追加到 dev.env，最后一次赋值生效），然后按第 1 节启动
printf 'DA_LLM_PROVIDER=codex\nDA_VLM_PROVIDER=codex\n' >> deploy/configs/generated/dev.env
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DA_CODEX_BIN` | `codex` | 可执行文件；`scripts/orchestrator_run.sh` 会把 `~/.local/node/bin` 加入 PATH（npm 启动器依赖 `node`） |
| `DA_CODEX_MODEL` | 空 | 空表示用 Codex 默认模型；可用模型以 app-server `model/list` 为准 |
| `DA_CODEX_EFFORT` | `low` | 推理强度，越低首 token 越快；空表示用模型默认值 |
| `DA_LLM_TIMEOUT_S` | `30` | 单轮内两个事件之间的最长等待时间，超时后输出兜底回复 |
| `DA_VLM_TIMEOUT_S` | `8` | 视觉问答整体超时；Codex 可能更慢，必要时调大 |
| `DA_CODEX_HOME` | 空 | 指向独立的 `CODEX_HOME`，用于隔离用户级配置/MCP；需在该目录下重新登录 |
| `DA_CODEX_WORKDIR` | 空 | Codex 线程的 cwd；空表示使用私有临时目录，关闭时删除 |
| `DA_CODEX_EXTRA_ARGS` | 空 | 追加给 `codex app-server` 的参数（JSON 数组），例如 `["-c","model_provider=\"ollama\""]` |
| `DA_CODEX_REUSE_THREADS` | `true` | 同一会话的下一轮复用上一轮的 Codex 线程，省去每个线程约 2 s 的建立开销 |
| `DA_CODEX_PRESTART_THREADS` | `true` | 始终预建一个备用线程，供下一个新会话的第一轮使用 |
| `DA_CODEX_WARM_PERSONA` | OAC 模板的 `system_prompt` | 编排器启动时就按这段人设预建第一个备用线程，重启后第一轮不必等新线程。须与 OAC 实际发送的 system prompt 一致（设置了 `DA_PERSONA_PROMPT` 时改用它）；不一致只会失去这次提前量 |
| `DA_CODEX_THREAD_IDLE_S` | `600` | 会话线程空闲超过该秒数后释放 |

- 编排器启动时会后台预热 app-server。未登录时日志出现 `llm warmup failed: Codex CLI 未登录…`；此时请求会在约 0.15 s 内返回兜底回复（已实测），而不是卡住。
- 已登录时实测首 token P50 约 4.8 s、P95 约 7.0 s（`effort=low`，5 轮），见[基准](benchmarks/codex-llm-smoke.md)。
- 开启复用后，复用线程的轮次首 token 约 1.6–1.9 s（关闭时约 3.9–4.9 s），见[时延分析](benchmarks/latency-analysis.md)。复用只按会话匹配；上一轮被打断或历史不一致时，会改用新线程重放历史。
- 线程为 ephemeral、只读沙箱，并禁用 shell、文件、网页搜索等工具；子进程环境中不包含任何 `DA_*` 变量。
- `~/.codex/auth.json` 等同密码：不要复制进仓库、镜像或日志；不用时可执行 `codex logout`。

## 3. Docker Compose（已验证，推荐）

镜像设计见 [ADR-0009](decisions/0009-oac-container-image.md)，实测见[容器化基准](benchmarks/container-stack.md)。前提：

- 安装 NVIDIA Container Toolkit；
- 已按第 1 节第 2 步准备好 OAC 模型、LiteAvatar 权重与自签名证书（`scripts/oac_setup_native.sh`）。这些数据挂载进容器，不打进镜像。
- 如果只想要容器、不需要原生 venv，至少要准备好 `third_party/OpenAvatarChat/{models,resource,ssl_certs}` 与 LiteAvatar `weights/`。

```bash
cp deploy/.env.example deploy/.env && chmod 600 deploy/.env   # 填写密钥；跨机器访问时改 DA_PUBLIC_BASE_URL
scripts/compose_up.sh --build              # 构建 da-orchestrator / da-oac 并启动（OAC 在 GPU0）
scripts/compose_up.sh --profile turn       # 同时启用 coturn（未实测）
docker compose -f deploy/docker-compose.yml --env-file deploy/.env ps
docker compose -f deploy/docker-compose.yml --env-file deploy/.env logs -f oac
docker compose -f deploy/docker-compose.yml --env-file deploy/.env down
```

| 镜像 | 大小 | 内容 |
| --- | --- | --- |
| `da-oac:dev` | 9.95 GB | `nvidia/cuda:12.8.0-base-ubuntu24.04` + Python 3.11.15，torch 2.8.0+cu128 / onnxruntime-gpu 1.20.2；锁定 OAC 源码与 `da_bridge` 处理器。首次构建约 3 分钟 |
| `da-orchestrator:dev` | 163 MB | mock / OpenAI 兼容后端 |
| `da-orchestrator:dev-codex` | 607 MB | 加入 `codex-cli 0.171.0`（静态二进制，按 sha256 校验） |

- **启动流程**：`compose_up.sh` 依次完成以下步骤：
  - 读取 `deploy/.env`；
  - 检查权重与证书是否存在；
  - 渲染 `deploy/configs/generated/oac.docker.yaml`（启用 `turn` profile 时还渲染 `turnserver.conf`）；
  - 执行 `docker compose up -d`。

  `--build` 会先构建镜像；OAC 源码缺失时会先拉取锁定的版本。
- **就绪时间**：模型已缓存时，OAC 约 15 s 就绪；容器健康检查的宽限期为 240 s。首次启动会从 ModelScope 下载 SenseVoice 与形象素材，写入挂载的 `models/` 与 `resource/` 目录。
- **用户与挂载**：两个容器以构建参数 `DA_UID`/`DA_GID` 指定的非 root 用户运行，默认取执行脚本的用户。配置、证书和权重以只读方式挂载；`models/` 与 `resource/` 可写。
- **密钥**：OAC 容器只获得 `DA_INTERNAL_LLM_KEY`；编排器读取整个 `deploy/.env`。
- **GPU**：
  - OAC 由 `DA_OAC_GPU`（默认 0）指定。整卡显存实测：LiteAvatar 约 5 GB；FlashHead Lite + Ditto 约 10 GB，加载动物模型后空闲约 10.8 GB。
  - vLLM 由 `DA_LLM_GPU` 指定（默认 1）。数字人在 GPU1 时请设为空闲的 GPU0；GPU0 整卡实测约 28–29 GB（Qwen3.6-35B-A3B-NVFP4 或 Qwen3-32B-AWQ）。
  - 容器内看到的显卡索引会被重映射为 0，因此不要在容器内设置 `CUDA_VISIBLE_DEVICES`。
- **重启策略**：`restart: unless-stopped`，Docker 或主机重启后会自动拉起，执行 `down` 后不会。
- **隐私**：上游 SenseVoice 会把用户语音写入 `dump_talk_audio.pcm`，镜像中已将该文件链接到 `/dev/null`。原生运行时该文件仍会写在 `third_party/OpenAvatarChat/` 下。
- **依赖锁**：镜像的 Python 依赖来自 `deploy/docker/oac/requirements.lock.txt`（带哈希）。更换 OAC 版本或处理器后，先在原生环境验证，再执行 `scripts/oac_lock_requirements.sh` 重新生成。

### FlashHead Lite（可选）

FlashHead Lite 从服务端的一张照片生成 512×512 数字人画面。此路线沿用现有的编排器、SenseVoice、VAD 和 Edge TTS，容器仍以 `oac` 服务名运行。需要 Docker Compose 2.24.4 或更新版本。[Compose 配置合并规则](https://docs.docker.com/reference/compose-file/merge/#replace-value)

先运行 `scripts/oac_setup_flashhead.sh` 准备锁定的 FlashHead Lite 和 Wav2Vec2 权重、FlashAttention wheel 以及自签名证书。首次下载的权重约 8.2 GB，wheel 约 256 MB。然后在 `deploy/.env` 中设置以下变量。`DA_FLASHHEAD_PHOTO` 指向服务器上的可读 PNG 或 JPEG 文件。请使用已获授权、光线均匀的正面单人照片，确保面部和嘴唇位于画面中央。文件以只读方式挂载到容器中。

```dotenv
DA_AVATAR_ENGINE=flashhead-lite
DA_FLASHHEAD_PHOTO=/absolute/path/to/portrait.jpg
DA_OAC_GPU=1
DA_MAX_SESSIONS=1
```

```bash
./simple_run.py restart --build oac       # 已有 Docker 栈时切换引擎
./simple_run.py status
./simple_run.py logs -f oac
```

首次部署整个栈时使用 `./simple_run.py start --build`。首次构建 FlashHead 镜像会生成 `da-oac:flashhead-dev`。启动前确认 `DA_OAC_GPU` 指定的显卡可用。若同时更改 `DA_MAX_SESSIONS`，需重启编排器读取新值。仅更换照片时修改 `DA_FLASHHEAD_PHOTO` 后运行 `./simple_run.py restart oac`。要切回 LiteAvatar，将 `DA_AVATAR_ENGINE` 改为 `liteavatar` 后重启 `oac`。如果相应镜像尚未构建，重启时加 `--build`。

FlashHead Lite 已在 Ubuntu 单张 RTX 5090 的隔离容器中通过 WebRTC 语音、打断和重新建会话测试。Mac 独立客户端与真实麦克风需复测。模型和照片的许可见[许可证清单](licenses.md)，数据和测试方法见[单图形象基准](benchmarks/container-stack.md#flashhead-lite-单图形象)。

**相册「整图渲染」默认使用 Ditto。** Ditto 在 FlashHead 镜像和进程内运行，由音频驱动头部、口型和眨眼。合成时移动原照片的像素，只有张嘴后露出的口腔等原图没有的内容取自模型渲染。视频按照片原始比例输出，长边最多 1024 像素，背景与身体保持原图像素。首次使用前运行 `scripts/oac_setup_ditto.sh`，它按 `third_party/LOCK.json` 拉取锁定的代码，下载并校验约 2.3 GB 权重，然后用 `--build` 重建 OAC。若要退回 FlashHead 整幅重绘，在 `deploy/.env` 设置 `DA_WHOLE_SCENE_RENDERER=flashhead` 后重启 `oac`。OAC 启动时会用 `DA_FLASHHEAD_PHOTO` 预热 Ditto，约增加 25 秒。日志出现 `Ditto portrait status=ready` 表示该照片走 Ditto。照片中没有可用人脸或 Ditto 加载失败时，自动回退 FlashHead 整图画布。

同一脚本还会准备动物照片所需的 LivePortrait 动物模型、X-Pose 和 COCO 物体检测器，约 1 GB。注册照片时依次判断：人脸经 InsightFace 和 MediaPipe 人脸网格确认，并且不位于没有人物框的动物框内，判为人；否则若检测到哺乳动物，并且 X-Pose 关键点是足够大的正脸，判为动物，由 LivePortrait 动物网络渲染；其余照片回退。日志中的 `subject=human`、`subject=animal label=…` 或 `status=no_subject reason=…` 记录判定结果。要关闭动物路由，在生成的 OAC 配置中将 `ditto_animals` 设为 `false`。X-Pose 仅限非商业科研，见[许可证清单](licenses.md)。Ditto 随附的两个人脸模型仅限非商业研究，商用前见[许可证清单](licenses.md)。测试数据见[Ditto 整图出画](benchmarks/container-stack.md#ditto-整图出画与蒙娜丽莎三方对照)。

**桌面相册的照片角色**由这个引擎提供。保留 `DA_FLASHHEAD_PHOTO` 作为服务端默认形象。升级时重建编排器和 OAC（`./simple_run.py restart --build`），再更新桌面端。之后可从相册直接选择其他人物发起通话，每次通话可以使用不同的照片。照片角色仍使用单 GPU、单会话配置。普通相册与照片轮播只依赖桌面端。

如果默认角色能通话，而照片角色立即提示 `Failed to fetch`，可在服务器检查编排器是否允许桌面端上传照片：

```bash
curl -i -X OPTIONS http://127.0.0.1:8100/v1/sessions/check/avatar/portrait \
  -H 'Origin: app://desktop' -H 'Access-Control-Request-Method: PUT' \
  -H 'Access-Control-Request-Headers: authorization,content-type'
```

预检应返回 HTTP 200 且允许 `PUT`。若返回 `400 Disallowed CORS method`，常见原因是编排器仍在运行旧镜像。确认已选择 `flashhead-lite` 后，用上面的 `restart --build` 同时更新编排器和 OAC。

### Codex 后端（容器）

在 `deploy/.env` 中设置 `DA_LLM_PROVIDER=codex` 和/或 `DA_VLM_PROVIDER=codex`，然后运行 `scripts/compose_up.sh`。脚本会：

- 检查 `~/.codex/auth.json` 是否存在；
- 自动叠加 `deploy/docker-compose.codex.yml`；
- 只重建编排器容器，OAC 容器不受影响。

- 宿主机的 Codex 登录目录（`DA_CODEX_HOST_DIR`，默认 `~/.codex`）以**读写**方式挂载到容器的 `/codex-home`。Codex 会在其中刷新 token、写入状态；复制一份会导致容器与宿主 CLI 互相使对方的 refresh token 失效。
- 编排器容器以该目录的属主身份运行。容器能读写账号凭据，只适合单人原型。
- 启动日志应出现 `codex app-server started` 与 `codex account ready`。若未登录，先在宿主机执行 `codex login --device-auth`。
- 实测：容器内单轮首 token 6.0 s，语音首音 8.2 s。

### 日常运维：`simple_run.py`

[simple_run.py](../simple_run.py) 封装了上面的 Compose 命令，只依赖系统 `python3`（不需要 uv）：

```bash
./simple_run.py status                    # 容器状态 + 编排器 /readyz + GPU 显存；--watch 持续刷新，--json 输出 JSON
./simple_run.py start [--build]           # 渲染配置、启动并等待就绪
./simple_run.py restart [--build] [oac]   # 重新创建容器；不带服务名则重启 oac 与 orchestrator
./simple_run.py logs -f oac               # 跟随日志；-n 行数、--since 10m、-t 显示时间戳
./simple_run.py stop                      # 停止（保留容器）
./simple_run.py down                      # 停止并删除容器（镜像与挂载数据保留）
./simple_run.py model [ditto|realita]     # 查看或一行切换相册整图的后台模型（也可选 flashhead）
./simple_run.py client --server URL       # 在 Mac / Windows 的仓库副本里启动桌面客户端（见 apps/desktop/README.md）
```

- **复用 `compose_up.sh`**：`start` / `restart` 最终调用 `scripts/compose_up.sh`，因此沿用配置渲染、权重与证书检查以及 Codex 和 FlashHead 的 Compose 叠加配置。`restart` 额外传 `--force-recreate`。指定服务名时会加 `--no-deps`，只重启指定的容器。
- **何时用 `restart`**：它会重新创建容器，因此会重新读取 `deploy/.env` 并重新渲染配置。`oac_handlers/` 或编排器代码打在镜像里，修改后要用 `restart --build [服务]` 才会生效，只执行 `restart` 仍然运行旧代码。
- **活动会话保护**：`restart`、`start --build`、`stop`、`down` 会先读取编排器 `/readyz`，有活动会话时拒绝执行，加 `--force` 才继续（会中断通话）。`--dry-run` 只打印将执行的命令。
- **等待就绪**：要求容器 `running` 且 `healthy`，编排器还要求 `/readyz` 为 `ok`。容器退出或反复重启时立即失败并打印最近 30 行日志，不会空等到超时（`--timeout` 默认 300 s，`--no-wait` 不等待）。
- **用于监控**：容器或 `/readyz` 异常时 `status` 退出码为 1，可以接到 cron / systemd 做探活。其余退出码：`2` 参数错误，`130` 被 Ctrl-C 中断。
- **范围**：管理 `oac` 与 `orchestrator`，以及当前配置要求运行的 GPU 服务：`COMPOSE_PROFILES=local-llm` 时的 `vllm`，整图渲染器为 `realita` 时的 `realita`，设了 `DA_SPEECH_URL` 时的 `speech`。不指定服务的 `start`/`restart` 会一并启动并等待它们，`status` 也会显示它们。coturn（`turn`）档位未纳入，仍用 `scripts/compose_up.sh --profile …`。
- **客户端**：`client` 在有桌面的机器上运行（没有 `DISPLAY` 的 Linux 服务器会拒绝），按需 `npm ci` 后启动 Electron，并先检查服务器 `/readyz` 与开发模式的 CORS 来源。脚本只用标准库，macOS 自带的 Python 3.9 可直接运行。在本机 Xvfb 中实测启动过 Electron 窗口；Mac / Windows 真机未测。
- **切换整图模型**：`model ditto|flashhead|realita` 改写 `deploy/.env` 的 `DA_WHOLE_SCENE_RENDERER`，执行 `compose_up.sh --force-recreate` 并等待就绪；同一模型只确保服务在运行，不重建。切到 `realita` 时，同卡的本地 vLLM 自动停用，LLM 改走 `DA_REALITA_LLM_PROVIDER`（默认 `codex`），切回后恢复（[Realita 实时体验模式](realita-live.md#启用与恢复)）。2026-12-18 在真实服务上依次执行 Realita → Ditto → Realita → Ditto 三次切换，用时 158 s、95 s、155 s。
- **验证情况**：单元测试覆盖参数解析、会话守卫、就绪等待与失败路径（`tests/test_simple_run.py`）；真实服务上执行过 `status`、`logs`、`--dry-run` 与两次 `restart --build oac`。**`stop` / `down` / `start` 只做过 `--dry-run` 与单元测试，没有在真实服务上执行。**
- **会话残留**：守卫只看 `/readyz.sessions`。客户端断开后，会话最多保留 `DA_IDLE_TIMEOUT_S`（默认 120 s）；仍显示为已连接的会话最长保留到 `DA_SESSION_TTL_S`（默认 900 s）。客户端进程被强杀时，OAC 还会占用它的 WebRTC 连接约 30 s（等 ICE 超时），此期间新会话的 offer 会返回 409 `concurrency_limit_reached`。此期间如果确认没人在用，可以加 `--force`。

## 4. 关键环境变量（`deploy/.env.example`）

| 变量 | 说明 |
| --- | --- |
| `DA_JWT_SECRET` / `DA_CLIENT_ACCESS_TOKENS` / `DA_INTERNAL_LLM_KEY` | 必填；用 `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` 生成 |
| `DA_LLM_PROVIDER` / `DA_VLM_PROVIDER` | `mock`（默认）、`openai`（任意 OpenAI 兼容端点：DashScope、OpenAI、本地 vLLM）或 `codex`（原型，见第 2 节）。`DA_VLM_PROVIDER` 还可以是 `llm`：直接用对话 LLM 看图（须为多模态模型），数字人也只有在这时才能看来电者共享的屏幕 |
| `DA_LLM_CLOCK_CONTEXT` / `DA_TIMEZONE` | 每轮在实时上下文中告诉 LLM 当前时间（默认按 `Asia/Shanghai`）。不设置时只对 `openai` 提供者开启，Codex 自身已知道日期 |
| `DA_LLM_BASE_URL` / `DA_LLM_API_KEY` / `DA_LLM_MODEL` | 云 LLM 配置（VLM 同理） |
| `DA_MAX_SESSIONS` | PoC 每张 GPU 1 个数字人会话 |
| `DA_SESSION_TTL_S` / `DA_SESSION_TOKEN_TTL_S` | 单个会话最长时长（默认 900 s），同时决定 OAC 的 WebRTC 连接时长（`compose_up.sh` 渲染为 `connection_ttl`）。两者应一起调大：会话令牌过期后，客户端既不能重连也不能删除会话。Webex 代接的长通话部署为 3600 |
| `DA_AVATAR_ENGINE` | `liteavatar`（默认）或 `flashhead-lite` |
| `DA_FLASHHEAD_PHOTO` | FlashHead Lite 所用照片的宿主机路径，可用绝对路径或相对仓库根目录的路径 |
| `DA_WHOLE_SCENE_RENDERER` | `flashhead-lite` 引擎下相册整图会话的渲染器：`ditto`（默认，需 `scripts/oac_setup_ditto.sh`）、`flashhead`，或 `realita`（体验模式，占用整张 GPU0，需停用本地 vLLM，见 [Realita 实时体验模式](realita-live.md)） |
| `DA_REALITA_ROOT` / `DA_REALITA_GPU` / `DA_REALITA_VAE_GPU` / `DA_REALITA_PIXELS` | 仅 `realita` 渲染器：LightX2V 检出与权重目录、DiT 所在 GPU（默认 0）、视频 VAE 所在 GPU（默认 1）、每帧像素预算（默认 221184） |
| `DA_TTS_VOICE` | Edge TTS 音色，默认 `zh-CN-XiaoxiaoNeural`，可试听 `zh-CN-XiaoyiNeural` |
| `DA_TTS_RATE` | 相对音色默认语速的有符号百分比，默认 `+0%`，可试 `+15%` |
| `DA_TTS_PITCH` | 相对音色默认音高的有符号赫兹值，默认 `+0Hz`。`-10Hz` 降低音高，`+10Hz` 提高音高 |
| `DA_LLM_FILLER_TEXT` | 默认关闭。设为例如 `嗯，` 时，用户说完后、回复生成前先说这一小段（至多 8 个字），按音色缓存音频，不进入对话历史。本地 LLM 首字已在百毫秒内，开启反而推迟正式回复约 0.4 s |
| `DA_TTS_SPLIT_ON_COMMAS` | 默认 `true`，逗号处即可开始合成。设为 `false` 时保留句内逗号，等到句末标点或回复结束再合成；每段回复的第一个分句（至少 5 个字）仍单独合成，以便尽早开口 |
| `DA_ICE_SERVERS_JSON` / `DA_OAC_TURN_CONFIG_JSON` | 客户端与 OAC 两侧的 TURN 配置 |
| `DA_TURN_*` | coturn 渲染参数，`DA_TURN_EXTERNAL_IP` 填公网 IP |
| `DA_PRESENTATION_*` | PPT 讲解（[ADR-0012](decisions/0012-ppt-presenter-skills.md)）：`ENABLED`（默认 true）、`MAX_BYTES`（默认 100 MiB）、`FILE_TIMEOUT_S`（等待客户端上传，默认 120）、`RENDER`（默认 true）与 `RENDER_PARALLEL`（默认 4 个 pdftoppm 进程）、`DIR`（默认系统临时目录下 `da-presentations/`，会话结束即删除）、`SLIDE_CHARS`、`TOOL_STEPS`、`HISTORY_CHARS`。需要 LLM 提供方支持工具调用（`openai` 或 `mock`） |
| `DA_HISTORY_CONTEXT_CHARS` | 默认 6000。桌面端继续一个已保存的对话时随建会话请求附带之前的内容（协议 1.3 `history`），编排器只把其中最新的这么多字放在每轮 LLM 请求的实时对话之前；0 表示忽略 |
| `DA_VAD_STALL_DUMP_S` | 诊断用，默认关闭。设为秒数后，若 VAD 在该时长内没有收到麦克风音频，就把 OAC 进程全部线程的调用栈写入容器内 `/tmp/da-vad-stall-<pid>.log` |

**调整播报节奏**可在服务端的 `deploy/.env` 设置 `DA_TTS_RATE=+15%` 和 `DA_TTS_SPLIT_ON_COMMAS=false`。语速和音高传给合成服务，数字人引擎用合成后的音频生成口型。整句合成保留句内语调，也可能等更久才开始合成第一句。情感和说话风格需要支持风格控制的 TTS 后端。更新处理器代码时运行 `./simple_run.py restart --build oac`。之后仅修改这些配置时运行 `./simple_run.py restart oac`。

**每张照片的声音**在桌面端「与这张照片对话？」对话框中设置：音色（12 个中文 Edge 音色，含东北话、陕西话、粤语、台湾腔）、语速、音高，并可试听。选择随相册照片保存在本机，每次通话随照片一起上传（协议见[接口文档](architecture/protocol.md)）。「自动」及数值为 0 时沿用上表的 `DA_TTS_*`；照片被识别为动物且音色为「自动」时，OAC 使用 `EdgeTTS.animal_voice`（默认 `zh-CN-XiaoyiNeural`）。2026-11-23 用真实 Edge 服务实测：12 个音色均可合成；语速 −30% / +50% 使示例句时长从 4.75 s 变为 6.77 s / 3.19 s；音高 +20Hz 使云希的中位基频约升高 18 Hz，−20Hz 只降低约 3 Hz，所以向下调音高效果有限。`zh-TW-YunJheNeural` 虽在官方列表中，但合成时连接被关闭或无响应，已从可选列表移除。Edge TTS 是非官方接口，音色可能随微软服务变化而失效。

桌面端只需 `VITE_ORCHESTRATOR_URL`（见 `apps/desktop/.env.example`）；访问令牌在应用设置中填写，不打包进应用。

客户端从另一台机器（Mac/Windows）连接时，编排器需要：

- 监听外部网卡：`DA_HOST=0.0.0.0`（默认）；
- 把 `DA_PUBLIC_BASE_URL` 设为客户端能访问到的地址，例如 `http://<局域网 IP>:8100`。`gen_dev_env.sh` 生成的是 `127.0.0.1`，会导致返回的 `ws_url` 不可达；
- `DA_CORS_ORIGINS` 包含 `app://desktop`（默认已包含）。客户端用 `npm run electron:dev` 开发模式时，页面源是 `http://127.0.0.1:1420`，还需追加 `http://127.0.0.1:1420,http://localhost:1420`。`.env.example` 只保留 `app://desktop`，否则开发模式会在创建会话时被 CORS 拒绝（预检返回 400）。

以上 REST / CORS / WS 已用 `app://desktop` 源实测；跨机器 WebRTC 媒体未测。

### 本地 LLM（vLLM，已在线上使用）

2026-12-18 起，线上对话使用 GPU0 上的 `nvidia/Qwen3.6-35B-A3B-NVFP4`（`1355db6`）：vLLM v0.33.0，关闭思考模式，64K 上下文，开启工具调用。视觉问答仍走 Codex。

- 实测首字中位 62 ms，整句中位 149 ms，解码约 276 tok/s。
- 权重 20.3 GiB，GPU0 整卡约 28.7 GiB，KV 池约 46.5 万 token。
- 之前用的 `Qwen/Qwen3-32B-AWQ`（2026-11-23 至 12-18）仍保留在缓存中，可随时回退。
- 对比数据与选型过程见[本地 LLM 选型调研](benchmarks/llm-survey-2026-12.md)，旧模型评估见[容器化基准](benchmarks/container-stack.md)。

**模型配置档**：每个模型特有的 vLLM 参数（上下文、量化内核、工具调用和推理解析器、关闭思考）放在 [`deploy/configs/vllm/<名称>.yaml`](../deploy/configs/vllm/)，用 `--config` 加载。`DA_LOCAL_LLM_CONFIG` 选择配置档，Compose 里只保留模型、版本、服务名、端口、密钥和显存比例。

| `DA_LOCAL_LLM_CONFIG` | 模型（`DA_LOCAL_LLM_MODEL` @ `DA_LOCAL_LLM_REVISION`） | 其他 |
| --- | --- | --- |
| `qwen3.6-35b-a3b-nvfp4`（当前） | `nvidia/Qwen3.6-35B-A3B-NVFP4` @ `1355db6a052410cfd62085d94b58866fd0f2c3c5` | `DA_LOCAL_LLM_FLASHINFER_CUBIN=1`，`DA_LLM_MODEL=qwen3.6-35b-a3b`。参数取自 vLLM 官方配方的 `rtx_5090` 项：ModelOpt NVFP4/FP8 混合精度、Marlin MoE、FlashInfer TRT-LLM 注意力、FP8 KV、`qwen3_coder` 工具解析器。多 token 预测（MTP）投机解码和 `--language-model-only` 未开启，视觉编码器保留以便以后看图 |
| `qwen3-32b-awq`（回退） | `Qwen/Qwen3-32B-AWQ` @ `0499c3ac83fdef8810b907a23894ba91e95eddd8` | `DA_LOCAL_LLM_FLASHINFER_CUBIN=0`，`DA_LLM_MODEL=qwen3-32b`。16K 上下文，Hermes 工具解析器 |

1. 预先下载权重到 `DA_HF_CACHE`（默认 `~/.cache/huggingface`）。vLLM 以离线模式加载，不会自行下载。例如 `uvx --from "huggingface_hub[hf_xet]" hf download nvidia/Qwen3.6-35B-A3B-NVFP4 --revision 1355db6a052410cfd62085d94b58866fd0f2c3c5`，本机约 22 GB，耗时 6 分钟左右。
2. `deploy/.env`：
   - 启用本地 LLM：`COMPOSE_PROFILES=local-llm`、`DA_LLM_GPU=0`、`DA_LOCAL_LLM_API_KEY`（随机值）。
   - 选择模型：`DA_LOCAL_LLM_MODEL`、`DA_LOCAL_LLM_REVISION`、`DA_LOCAL_LLM_CONFIG`，按上表填写。
   - 让编排器使用它：`DA_LLM_PROVIDER=openai`、`DA_LLM_BASE_URL=http://127.0.0.1:8000/v1`、`DA_LLM_API_KEY`（与 `DA_LOCAL_LLM_API_KEY` 相同）、`DA_LLM_MODEL`（同时作为 vLLM 的服务名）。
3. 运行 `bash scripts/compose_up.sh --force-recreate --no-deps vllm`，只重建 vLLM，不动 OAC 和编排器。Qwen3.6 约 2 分钟通过健康检查。然后运行 `./simple_run.py restart orchestrator`，让新的 `DA_LLM_MODEL` 生效。**换模型期间本地 LLM 不可用。**

**注意**：
- Qwen3.5 及之后版本的聊天模板只允许第一条消息是 system，否则返回 400 `System message must be at the beginning`。编排器在 OpenAI 兼容提供方中把所有 system 消息合并为开头一条，任何模型都适用。
- 讲解中的明确口令（“继续”“下一页”“跳到第 N 页”“结束讲解”）由编排器直接执行并用固定语句确认。实测 Qwen3.6 有时不调用 resume 工具，而是自己编出下一页的内容（[PPT 讲解实测](benchmarks/ppt-presenter.md)）。

**回退到 Codex**：把 `DA_LLM_PROVIDER` 改回 `codex`，运行 `./simple_run.py restart orchestrator`；不再需要 vLLM 时去掉 `COMPOSE_PROFILES` 并 `docker compose -f deploy/docker-compose.yml --env-file deploy/.env --profile local-llm stop vllm` 释放 GPU0。

本地模型比 Codex 更容易编造事实（如天气）、难以复述上一轮原文；Qwen3 的许可为 Apache-2.0。

## 5. TURN / 跨网络

局域网直连可不配 TURN。跨 NAT 时：启用 `turn` profile，开放 3478 与中继端口段，并把同一组 TURN 地址/凭据写入 `DA_ICE_SERVERS_JSON` 与 `DA_OAC_TURN_CONFIG_JSON`。**该路径尚未实测**。

OAC 服务端的 WebRTC peer 默认只用 host 候选（模板中 `RtcClient.server_ice_servers: []`）。这样不会去访问 aiortc 内置的 Google STUN：它在本服务器上不可达，会让每次 `/webrtc/offer` 多等 5 s。设置 `DA_OAC_TURN_CONFIG_JSON` 后，渲染器会把同一组 TURN 也写入 `server_ice_servers`。详见[时延分析](benchmarks/latency-analysis.md)。

## 6. 运维检查

- `./simple_run.py status`：一次看到容器健康、编排器 `/readyz`（含活动会话数）与 GPU 显存，异常时退出码为 1（见第 3 节“日常运维”）。
- `GET /healthz` / `GET /readyz`：编排器存活/就绪；`GET /metrics`（Prometheus 文本）与 `/metrics.json`：计数器；`uv run da-avatar-adapter health --insecure`：OAC 可达。
- 编排器日志为 JSON 行，已对 token/API key 打码；不记录原始图像/音频。**OAC 日志是上游的 loguru 文本，没有打码，并且包含 ASR 识别出的用户语音文字以及 LLM 的输入和回复文本**，对外分享前先检查。
- 单卡显存：LiteAvatar 路线实测约 5 GB（见 [P1 基准](benchmarks/p1-liteavatar-baseline.md)）；FlashHead Lite + Ditto 约 10–10.8 GB；vLLM 约 28.7 GB（Qwen3.6-35B-A3B-NVFP4；回退用的 Qwen3-32B-AWQ 约 28 GB，见[容器化基准](benchmarks/container-stack.md)）。

## 7. 未验证项

真实云 LLM/VLM；本地 LLM 的长时间运行与多会话并发；Codex 视觉输入（文字对话与语音首音已测，见[基准](benchmarks/codex-llm-smoke.md)、[容器化基准](benchmarks/container-stack.md)）；容器内首次启动的模型下载耗时；TURN 跨网络；跨机器 WebRTC 媒体；Electron 安装包（dmg/nsis）与 macOS/Windows 真机；多会话并发。
