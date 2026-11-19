#!/usr/bin/env bash
# Run OpenAvatarChat with the DigitalAvatar bridge config.
#   DA_OAC_GPU      GPU index for the avatar engine (default 0)
#   DA_ENV_FILE     env file providing DA_INTERNAL_LLM_KEY (default deploy/configs/generated/dev.env)
#   extra args are passed to `da-avatar-adapter render-config` (e.g. --concurrent-limit 2)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OAC="$ROOT/third_party/OpenAvatarChat"
ENV_FILE="${DA_ENV_FILE:-$ROOT/deploy/configs/generated/dev.env}"
CONFIG="$ROOT/deploy/configs/generated/oac_liteavatar_edgetts.yaml"
export PATH="$HOME/.local/bin:$PATH"

[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (run scripts/gen_dev_env.sh)"; exit 1; }
set -a; source "$ENV_FILE"; set +a
: "${DA_INTERNAL_LLM_KEY:?DA_INTERNAL_LLM_KEY must be set}"

(cd "$ROOT" && uv run da-avatar-adapter render-config -o "$CONFIG" \
  --llm-url "${DA_ORCHESTRATOR_LLM_URL:-http://127.0.0.1:8100/llm/v1}" "$@")

cd "$OAC"
export CUDA_VISIBLE_DEVICES="${DA_OAC_GPU:-0}"
# OAC handlers shell out to venv CLIs (e.g. `modelscope download` for LiteAvatar avatar data).
export PATH="$OAC/.venv/bin:$PATH"
# Keep only what OAC needs; the orchestrator's other secrets are not exported to it.
exec env -u DA_JWT_SECRET -u DA_CLIENT_ACCESS_TOKENS -u DA_LLM_API_KEY -u DA_VLM_API_KEY \
  .venv/bin/python src/demo.py --config "$CONFIG"
