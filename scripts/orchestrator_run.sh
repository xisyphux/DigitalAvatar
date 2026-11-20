#!/usr/bin/env bash
# Run the orchestrator with an env file (default deploy/configs/generated/dev.env).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="${DA_ENV_FILE:-$ROOT/deploy/configs/generated/dev.env}"
export PATH="$HOME/.local/bin:$PATH"
# The npm-installed `codex` launcher (DA_LLM_PROVIDER=codex) needs `node` on PATH.
[[ -d "$HOME/.local/node/bin" ]] && export PATH="$HOME/.local/node/bin:$PATH"
[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (run scripts/gen_dev_env.sh)"; exit 1; }
set -a; source "$ENV_FILE"; set +a
cd "$ROOT"
exec uv run da-orchestrator
