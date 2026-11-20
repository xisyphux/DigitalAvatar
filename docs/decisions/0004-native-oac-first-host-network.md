# ADR-0004：先原生运行 OAC，容器化采用 host 网络

- 状态：已采纳。原生路径与容器路径均已在单机验证；OAC 镜像不使用上游 Dockerfile，改为自建，见 [ADR-0009](0009-oac-container-image.md)

## 背景

RTX 5090 为 Blackwell sm_120，需 CUDA 12.8+ 与对应 PyTorch。上游 OAC 提供 uv 安装与 CUDA 12.8 Dockerfile。fastrtc/aiortc 使用动态 UDP 端口。

## 决策

- P1 用 `scripts/oac_setup_native.sh` + `scripts/oac_run.sh` 在 py3.11 venv 中原生运行（torch 2.8.0+cu128，已验证 sm_120）。
- Compose（`deploy/docker-compose.yml`）全部服务 `network_mode: host`，OAC HTTP 只监听 127.0.0.1，由编排器鉴权代理信令。（原计划用上游 Dockerfile 构建 OAC 镜像、以卷挂载桥接处理器，已被 ADR-0009 取代。）
- 跨 NAT 使用 coturn（`turn` profile），默认拒绝私网 peer 地址。

## 后果

- 避免 Docker 端口映射与 ICE 动态端口冲突；代价是容器间隔离变弱，需靠主机防火墙。
- 容器路径已于 2026-11-20 单独验证（[容器化基准](../benchmarks/container-stack.md)）：显存、帧率与原生一致。
