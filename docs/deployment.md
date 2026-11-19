# 部署指南

适用：Ubuntu 24.04 + NVIDIA 驱动（已在 2×RTX 5090、驱动 595.99.02 上验证原生方式）。所有密钥只放在被 git 忽略的文件中。

## 0. 端口与拓扑

| 组件 | 默认端口 | 说明 |
| --- | --- | --- |
| orchestrator（FastAPI） | 8100/TCP | REST（`/v1/sessions`、信令代理 `/v1/sessions/{id}/avatar/offer`）+ 控制 WebSocket `/v1/ws` + OAC 专用 `/llm/v1` |
| OpenAvatarChat | 8282/TCP（HTTPS，自签名） | WebRTC 信令；媒体走 aiortc 动态 UDP 端口 |
| coturn（可选） | 3478/UDP+TCP，中继端口段 | 跨 NAT 时必需 |
| vLLM（可选） | 8000/TCP | 本地 LLM，默认未启用 |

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

`oac_run.sh` 调用 `da-avatar-adapter render-config` 生成 OAC 配置（参数可透传，如 `--concurrent-limit`、`--voice`、`--avatar-name`、`--cpu`），且只向 OAC 进程导出 `DA_INTERNAL_LLM_KEY`，不泄露其他密钥。

## 2. Docker Compose（编排器镜像已构建验证；OAC 镜像未验证）

```bash
cp deploy/.env.example deploy/.env && chmod 600 deploy/.env   # 填写密钥
scripts/compose_up.sh --build-oac -d                 # 首次需构建 OAC 镜像
scripts/compose_up.sh -d --profile turn              # 同时启用 coturn
```

- `compose_up.sh` 会渲染 `deploy/configs/generated/oac.docker.yaml` 与 `turnserver.conf`。
- OAC 模型权重需事先存在于 `third_party/OpenAvatarChat/models`（挂载进容器）。
- GPU 绑定：`DA_OAC_GPU`（默认 0）、`DA_LLM_GPU`（默认 1，`local-llm` profile）。

## 3. 关键环境变量（`deploy/.env.example`）

| 变量 | 说明 |
| --- | --- |
| `DA_JWT_SECRET` / `DA_CLIENT_ACCESS_TOKENS` / `DA_INTERNAL_LLM_KEY` | 必填；用 `python3 -c "import secrets; print(secrets.token_urlsafe(48))"` 生成 |
| `DA_LLM_PROVIDER` / `DA_VLM_PROVIDER` | `mock`（默认）或 `openai`（任意 OpenAI 兼容端点：DashScope、OpenAI、本地 vLLM） |
| `DA_LLM_BASE_URL` / `DA_LLM_API_KEY` / `DA_LLM_MODEL` | 云 LLM 配置（VLM 同理） |
| `DA_MAX_SESSIONS` | PoC 每张 GPU 1 个 LiteAvatar 会话 |
| `DA_ICE_SERVERS_JSON` / `DA_OAC_TURN_CONFIG_JSON` | 客户端与 OAC 两侧的 TURN 配置 |
| `DA_TURN_*` | coturn 渲染参数，`DA_TURN_EXTERNAL_IP` 填公网 IP |

桌面端只需 `VITE_ORCHESTRATOR_URL`（见 `apps/desktop/.env.example`）；访问令牌在应用设置中填写，不打包进应用。

## 4. TURN / 跨网络

局域网直连可不配 TURN。跨 NAT 时：启用 `turn` profile，开放 3478 与中继端口段，并把同一组 TURN 地址/凭据写入 `DA_ICE_SERVERS_JSON` 与 `DA_OAC_TURN_CONFIG_JSON`。**该路径尚未实测**。

## 5. 运维检查

- `GET /healthz` / `GET /readyz`：编排器存活/就绪；`GET /metrics`（Prometheus 文本）与 `/metrics.json`：计数器；`uv run da-avatar-adapter health --insecure`：OAC 可达。
- 日志为 JSON 行，已对 token/API key 打码；不记录原始图像/音频。
- 单卡显存：LiteAvatar 路线实测约 5 GB（见 [P1 基准](benchmarks/p1-liteavatar-baseline.md)）。

## 6. 未验证项

OAC Docker 镜像构建与运行；vLLM 在 sm_120 上运行；真实云 LLM/VLM；TURN 跨网络；Tauri 原生打包；多会话并发。
