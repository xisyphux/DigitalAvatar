# services/orchestrator

FastAPI 会话与事件编排服务。设计见 [架构概览](../../docs/architecture/overview.md) 与 [协议](../../docs/architecture/protocol.md)。

| 模块 | 职责 |
| --- | --- |
| `api.py` | REST：创建/查询/删除会话、WebRTC 信令代理、`/v1/ws` 入口、`/healthz`、`/readyz`、`/metrics` |
| `ws.py` / `session.py` | 控制 WebSocket：握手、心跳、去重、重连、限流、空闲回收 |
| `fusion.py` | 手势/触发/授权与视觉帧缓存，生成发给 LLM 的上下文 |
| `screen_judge.py`、`transcript_judge.py`、`turn_judge.py` | 用 LLM 的一个 token 做判断：来电者的问题是否要看他共享的屏幕、两份识别文字哪份更像原话、一句话是否说完 |
| `llm_proxy.py` | OAC 调用的 OpenAI 兼容 `/llm/v1`（内部 key 鉴权，可被打断）；有技能时附带讲解工具 |
| `providers/` | LLM/VLM：`mock`、任意 OpenAI 兼容端点，或原型用的 `codex`（`codex app-server`，见 [ADR-0007](../../docs/decisions/0007-codex-cli-prototype-llm.md)） |
| `auth.py` / `ratelimit.py` / `logging_setup.py` / `metrics.py` | JWT、限流、脱敏 JSON 日志、计数器 |
| `presentation.py` / `deck.py` / `agent.py` | PPT 讲解（[ADR-0012](../../docs/decisions/0012-ppt-presenter-skills.md)）：<br>- 技能与 LLM 工具；<br>- 文件请求、上传与页面图片；<br>- 逐页讲稿与按播放进度翻页的状态机；<br>- 讲解时长：按剩余时间分配每页字数，按播放时长校准；<br>- python-pptx 抽取文字，LibreOffice + Poppler 逐页渲染；<br>- 多步工具调用循环 |
| `bench/ppt_presenter_probe.py` | 不经过 WebRTC，检查 LLM 的工具调用和讲稿（[实测](../../docs/benchmarks/ppt-presenter.md)） |

```bash
scripts/gen_dev_env.sh          # 生成 deploy/configs/generated/dev.env（随机密钥，已忽略）
scripts/orchestrator_run.sh     # 等价于加载 env 后执行 uv run da-orchestrator
uv run pytest services/orchestrator/tests -q
uv run python scripts/codex_llm_smoke.py --rounds 5   # 仅 codex 后端：不启动 OAC，测首 token 时延（需先 codex login）
```

全部配置项见 `da_orchestrator/config.py` 与 `deploy/.env.example`（前缀 `DA_`）。
