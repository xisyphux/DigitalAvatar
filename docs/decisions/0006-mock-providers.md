# ADR-0006：LLM/VLM 默认 mock，可切换 OpenAI 兼容云服务

- 状态：已采纳

## 决策

- `DA_LLM_PROVIDER` / `DA_VLM_PROVIDER` 取值 `mock` 或 `openai`（任意 OpenAI 兼容端点，默认示例为 DashScope 兼容模式 `qwen-plus` / `qwen-vl-plus`）。原型阶段另有 `codex`（借用本机 Codex CLI 登录，见 [ADR-0007](0007-codex-cli-prototype-llm.md)）。
- 默认 `mock`：确定性、可离线、无费用，用于测试与链路基准；mock LLM 按 `mock_llm_chunk_delay_ms` 分片流式输出。
- 密钥只经环境变量注入编排器；缺失时 `openai` 模式拒绝启动。
- 本地 vLLM（GPU1）作为可选 profile，模型未下载、sm_120 兼容性未验证。

## 后果

- 当前所有基准的“首音”不含真实 LLM 首 token 时延；接入云 LLM 后必须重测。

## 更新（2026-11-23）

- 本地 vLLM 已验证：`vllm/vllm-openai:v0.33.0` 在 RTX 5090（sm_120）上运行 Qwen3-8B 与 Qwen3-32B-AWQ，启动和推理均无内核报错。线上对话已改用 GPU0 上的 Qwen3-32B-AWQ，走 `openai` 提供者，单路首字中位 84 ms（[容器化基准](../benchmarks/container-stack.md#本地-llm-评估vllm--qwen32026-11-23)、[部署指南](../deployment.md#本地-llmvllm已在线上使用)）。vLLM 绑定的显卡由 `DA_LLM_GPU` 指定。
- 上面“首音不含真实 LLM 首 token”的结论只适用于 mock 基准。Codex 与本地 vLLM 的实测见 [Codex 基准](../benchmarks/codex-llm-smoke.md) 与容器化基准。OpenAI 兼容**云端**服务仍未实测。
