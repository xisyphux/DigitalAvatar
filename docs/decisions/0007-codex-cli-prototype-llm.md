# ADR-0007：原型阶段用 Codex CLI（`codex app-server`）作为 LLM/VLM

- 状态：已采纳（仅限原型/可行性验证；已用登录账号实测时延，见[基准](../benchmarks/codex-llm-smoke.md)）。2026-11-23 起线上对话改用本地 vLLM（[ADR-0006 更新](0006-mock-providers.md#更新2026-11-23)），Codex 仍配置为 VLM，视觉问答尚未实测。

## 背景

当前开发者没有 OpenAI 兼容的 API Key，手头可用的大模型通道只有 Codex CLI 与 Copilot CLI（均基于个人订阅登录）。为了在 P1/P3 阶段用真实模型验证对话、手势触发与视觉问答链路，需要在不删除现有 `openai` 路径的前提下，接入一个“借用本机 CLI 登录”的后端。

## 决策

- 新增 `DA_LLM_PROVIDER=codex`（以及 `DA_VLM_PROVIDER=codex`），实现位于 `services/orchestrator/da_orchestrator/providers/codex.py`；`mock` / `openai` 保持不变，仍是默认与正式路径。
- 采用 **`codex app-server`**（stdio 上的 JSONL JSON-RPC），不用 `codex exec`：
  - app-server 提供 `item/agentMessage/delta` 流式增量，可直接喂给 TTS；`codex exec --json` 只在消息完成后输出整段文本。
  - app-server 支持 `turn/interrupt`，与编排器的打断/取代语义对应：消费端被取消 → 发送 `turn/interrupt`。
- 编排器只维护一个常驻 app-server 进程，并在启动时后台预热：拉起进程并通过 `account/read` 检查登录状态。线程的处理方式：
  - 使用 `ephemeral` 线程，不写入 `~/.codex/sessions`。
  - 沙箱设为 `sandbox=read-only`，审批策略设为 `approvalPolicy=never`。
  - `cwd` 为私有临时目录；释放线程时发送 `thread/unsubscribe`。
  - 人设 system 消息放入 `developerInstructions`，并加上“语音数字人、口语、不调用工具”的规则。感知上下文放在每轮输入中。
  - 新线程把历史对话展平成一条输入。
- 线程复用（2026-11-20 补充，见[时延分析](../benchmarks/latency-analysis.md)）：每个线程有约 2.3 s 的固定建立开销。
  - 同一编排器会话的下一轮复用上一轮的线程，只发送新一轮的输入。
  - 复用前校验人设，以及上一轮回复与 OAC 历史中的回复一致（去掉标点后比较）；不一致、被打断或出错时，改用新线程重放历史。
  - 另外预建一个备用线程，供新会话的第一轮使用。
  - 复用只按会话 id 匹配，不跨会话匹配内容。空闲线程按 `DA_CODEX_THREAD_IDLE_S` 和 LRU 回收。
  - 实测复用轮次首 token 约 1.6–1.9 s（关闭复用时约 3.9–4.9 s）。
- 关闭会访问本机或外部资源的能力：
  - `--disable shell_tool unified_exec view_image apps plugins multi_agent image_generation browser_use computer_use goals tool_suggest skill_search`
  - `-c web_search="disabled"`
  - 若 server 仍发来审批请求，一律拒绝。
- 子进程环境剔除所有 `DA_*` 变量，编排器的秘密不会进入 Codex 进程。
- 失败处理：
  - 未登录：快速失败，并提示执行 `codex login --device-auth`；下一次请求会重启进程，以便读到新的登录状态。
  - 401/403：立即失败，不等待 Codex 自身约 17 s 的重试；同时中断该轮。
  - 其他情况：进程崩溃、轮次失败、空闲超时（`DA_LLM_TIMEOUT_S`）都转换为 `ProviderError`，由编排器输出兜底回复。
- 视觉问答（`DA_VLM_PROVIDER=codex`）：
  - 把已授权的单帧写成工作目录内权限为 0600 的临时文件，以 `localImage` 输入传入，结束后立即删除。
  - 与 LLM 共用同一个 app-server 进程。

## 后果

- 无需 API Key 即可用真实模型做原型，接口、打断与兜底逻辑与 `openai` 路径一致，切换只改环境变量。
- 风险与限制：
  - **时延高**：Codex 是代理框架，自带较长的基础指令和推理过程。实测（`effort=low`，5 轮）首 token P50 4798 ms / P95 6997 ms，整轮 P50 5555 ms / P95 7437 ms，app-server 启动约 1.8 s，见[基准](../benchmarks/codex-llm-smoke.md)。这远高于语音交互约 1–2 s 的目标，只适合验证功能链路，不适合评估交互体验。引入线程复用后，复用轮次的首 token 降到约 1.6–1.9 s，首音约 2.8–3.3 s（文字输入、本机客户端），但仍高于目标。
  - **条款**：使用的是个人 ChatGPT/Codex 订阅额度，且受其使用条款与速率限制约束，**不得作为产品后端或多用户服务**。生产必须回到 `openai` 路径（有合同的 API 或自托管模型）。
  - **协议不稳定**：app-server API 上游标注为 experimental。当前实现按 codex-cli 0.171.0 的 `generate-json-schema` 编写，升级 Codex 后需复跑测试与冒烟脚本。
  - `max_tokens` 无法下发，只能靠提示词要求简短回答。
  - 用户级 `~/.codex/config.toml` 中的 MCP 服务器等配置仍会加载；如需隔离，可用 `DA_CODEX_HOME` 指向独立目录，并在该目录重新登录。
  - 禁用工具后的文字对话已用登录账号验证（简短中文回复、可打断）；`localImage` 视觉输入与真实模型的配合**尚未验证**。
- `~/.codex/auth.json` 等同密码，只存在于服务器用户目录，绝不进入仓库、容器镜像或日志。
  - 容器部署时，`deploy/docker-compose.codex.yml` 把该目录读写挂载进编排器容器（[ADR-0009](0009-oac-container-image.md)），以宿主用户身份运行；镜像本身不含登录态。
  - 容器内语音首音实测单轮 8.2 s（首 token 6.0 s），见[容器化基准](../benchmarks/container-stack.md)。

## 备选方案

- `codex exec --json`：实现更简单，但不能流式输出，打断只能杀进程，首音时延会再叠加整段生成时间。
- Copilot CLI（`@github/copilot`）：同样可行，但需要另行调研其非交互/流式接口与条款；暂不实现。
- 本地 vLLM（GPU1）：没有条款问题，但需要下载大模型并验证 sm_120 兼容，按 AGENTS.md 需先确认资源影响。
