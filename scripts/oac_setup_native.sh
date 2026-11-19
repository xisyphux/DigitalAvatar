#!/usr/bin/env bash
# Native (non-Docker) OpenAvatarChat setup for the LiteAvatar + Edge TTS route.
# Downloads: Python deps (~several GB), LiteAvatar weights (~1.3 GB). SenseVoiceSmall and the
# avatar sample data are fetched by OAC from ModelScope on first start.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OAC="$ROOT/third_party/OpenAvatarChat"
export PATH="$HOME/.local/bin:$PATH"

command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/"; exit 1; }
"$ROOT/scripts/fetch_third_party.sh"

cd "$OAC"
[[ -d .venv ]] || uv venv --python 3.11 --seed
uv run install.py --config config/chat_with_openai_compatible_edge_tts.yaml

if [[ ! -f src/handlers/avatar/liteavatar/algo/liteavatar/weights/model_1.onnx ]]; then
  bash scripts/download_liteavatar_weights.sh
fi

if [[ ! -f ssl_certs/localhost.crt ]]; then
  openssl req -newkey rsa:2048 -nodes -x509 -days 365 -subj "/CN=localhost" \
    -keyout ssl_certs/localhost.key -out ssl_certs/localhost.crt
  chmod 600 ssl_certs/localhost.key
fi
echo "OpenAvatarChat ready at $OAC"
