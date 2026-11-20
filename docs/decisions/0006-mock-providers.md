# ADR-0006：LLM/VLM 默认 mock，可切换 OpenAI 兼容云服务

- 状态：已采纳

## 决策

- `DA_LLM_PROVIDER` / `DA_VLM_PROVIDER` 取值 `mock` 或 `openai`（任意 OpenAI 兼容端点，默认示例为 DashScope 兼容模式 `qwen-plus` / `qwen-vl-plus`）。原型阶段另有 `codex`（借用本机 Codex CLI 登录，见 [ADR-0007](0007-codex-cli-prototype-llm.md)）。
- 默认 `mock`：确定性、可离线、无费用，用于测试与链路基准；mock LLM 按 `mock_llm_chunk_delay_ms` 分片流式输出。
- 密钥只经环境变量注入编排器；缺失时 `openai` 模式拒绝启动。
- 本地 vLLM（GPU1）作为可选 profile，模型未下载、sm_120 兼容性未验证。

## 后果

- 当前所有基准的“首音”不含真实 LLM 首 token 时延；接入云 LLM 后必须重测。
