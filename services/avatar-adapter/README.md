# services/avatar-adapter

OpenAvatarChat（OAC）适配层：不修改上游源码，通过配置模板与 `handler_search_path` 注入自有处理器。

| 路径 | 内容 |
| --- | --- |
| `da_avatar_adapter/` | `da-avatar-adapter` CLI：`render-config` 渲染 OAC 配置，`health` 探测 OAC；信令代理辅助 |
| `templates/oac_liteavatar_edgetts.yaml` | LiteAvatar + Edge TTS 路线模板 |
| `oac_handlers/da_bridge/llm_handler_orchestrator_bridge.py` | OAC 的 LLM 处理器，转发到编排器 `/llm/v1`（[ADR-0001](../../docs/decisions/0001-orchestrator-as-oac-llm.md)） |
| `oac_handlers/da_bridge/tts_handler_edgetts_interruptible.py` | 打断后丢弃旧文本流的 Edge TTS（[ADR-0005](../../docs/decisions/0005-adapter-side-interrupt-fix.md)） |
| `oac_handlers/da_bridge/avatar_handler_liteavatar_interruptible.py` | 打断后追加幂等打断、丢弃已取消音频流的 LiteAvatar（ADR-0005） |
| `bench/rtc_bench.py` | 端到端基准客户端（[P1 报告](../../docs/benchmarks/p1-liteavatar-baseline.md)） |
| `tests/` | 模板渲染与上游漂移测试（仓库 venv） |
| `oac_tests/` | `da_bridge` 处理器行为测试（需 OAC venv） |

```bash
uv run pytest services/avatar-adapter/tests -q
third_party/OpenAvatarChat/.venv/bin/python -m pytest services/avatar-adapter/oac_tests -q -p no:cacheprovider
```

升级 OAC 版本时：更新 `third_party/LOCK.json`，运行两组测试，再用 `rtc_bench.py --interrupt-rounds 5` 复测打断。
