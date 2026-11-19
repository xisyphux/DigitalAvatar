# ADR-0001：编排器以 OpenAI 兼容 LLM 端点接入 OpenAvatarChat

- 状态：已采纳（P1 实测可用）
- 日期：2026-11

## 背景

需要在 OAC 的 `VAD → ASR → LLM → TTS → Avatar` 链路中加入感知融合、手势触发、按需视觉、模型路由和打断控制，同时遵守“不直接修改第三方源码”的约定。

## 决策

- 在 `services/avatar-adapter/oac_handlers/da_bridge/` 中实现 `LLMOrchestratorBridge`，继承上游 `LLMOpenAICompatible`，只改：API key 取 `DA_INTERNAL_LLM_KEY`、每次请求带 `X-DA-Session-Id`、更长超时。
- 编排器提供 `/llm/v1/chat/completions`（OpenAI 兼容、SSE 流式），在其中完成融合/触发/视觉/路由/取消。
- OAC 配置由 `da-avatar-adapter render-config` 从模板渲染，通过 `handler_search_path` 加载桥接处理器；模板测试会检测上游处理器列表漂移。

## 后果

- 优点：ASR/TTS/口型同步完全复用 OAC；编排逻辑可在无 GPU 环境单元测试；更换 LLM 不涉及 OAC。
- 代价：多一跳本机 HTTP（实测编排器首 token 约 30 ms，含 mock LLM 的 30 ms 分片延迟）；OAC 的会话 id 必须等于编排器会话 id（通过 `webrtc_id` 约束保证）。
- 上游升级时需复核 `LLMOpenAICompatible` 的构造/流式接口（模板漂移测试 + E2E 基准）。

## 备选方案

- 修改 OAC 源码插入钩子：违反上游优先原则，升级成本高。
- 客户端直接调用 LLM：密钥暴露到客户端，否决。
