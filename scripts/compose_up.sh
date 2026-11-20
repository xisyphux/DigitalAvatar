#!/usr/bin/env bash
# Render configs and start the Docker Compose stack (orchestrator + OAC; optional coturn / vLLM).
# Usage: scripts/compose_up.sh [--build] [compose up args...]   e.g. --build, --profile turn
#   --build  (re)build da-orchestrator / da-oac first (fetches the pinned OAC source if missing)
# Requires deploy/.env (copy deploy/.env.example). Runtime data is bind-mounted, not baked into
# the images: SenseVoice/avatar data under third_party/OpenAvatarChat/{models,resource}, LiteAvatar
# weights and ssl_certs (scripts/oac_setup_native.sh prepares all of them).
# With DA_LLM_PROVIDER or DA_VLM_PROVIDER=codex, deploy/docker-compose.codex.yml is added and the
# host Codex login (DA_CODEX_HOST_DIR, default ~/.codex) is mounted into the orchestrator.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/deploy/.env"
GEN="$ROOT/deploy/configs/generated"
OAC="$ROOT/third_party/OpenAvatarChat"
export PATH="$HOME/.local/bin:$PATH"

[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (cp deploy/.env.example deploy/.env and fill it in)"; exit 1; }
set -a; source "$ENV_FILE"; set +a
# Container users must own the bind-mounted data / Codex login: default to the invoking user.
export DA_UID="${DA_UID:-$(id -u)}" DA_GID="${DA_GID:-$(id -g)}"

COMPOSE=(docker compose -f "$ROOT/deploy/docker-compose.yml")
if [[ "${DA_LLM_PROVIDER:-mock}" == codex || "${DA_VLM_PROVIDER:-mock}" == codex ]]; then
  codex_dir="${DA_CODEX_HOST_DIR:-$HOME/.codex}"
  [[ -f "$codex_dir/auth.json" ]] || { echo "provider=codex but $codex_dir/auth.json is missing (run: codex login --device-auth)"; exit 1; }
  export DA_CODEX_HOST_DIR="$codex_dir"
  COMPOSE+=(-f "$ROOT/deploy/docker-compose.codex.yml")
fi
COMPOSE+=(--env-file "$ENV_FILE")

if [[ " $* " == *" --build "* ]]; then
  "$ROOT/scripts/fetch_third_party.sh"
fi
for f in "$OAC/src/handlers/avatar/liteavatar/algo/liteavatar/weights/model_1.onnx" \
         "$OAC/ssl_certs/localhost.crt" "$OAC/ssl_certs/localhost.key"; do
  [[ -f "$f" ]] || { echo "missing $f (run scripts/oac_setup_native.sh, or see docs/deployment.md)"; exit 1; }
done
mkdir -p "$OAC/models" "$OAC/resource"

mkdir -p "$GEN"
# Host users cannot traverse the directory; bind-mounted files stay readable by container users.
chmod 700 "$GEN"
(cd "$ROOT" && uv run da-avatar-adapter render-config -o "$GEN/oac.docker.yaml" \
  --host 127.0.0.1 --llm-url "http://127.0.0.1:${DA_PORT:-8100}/llm/v1" \
  --concurrent-limit "${DA_MAX_SESSIONS:-1}" --handlers-dir /opt/da/oac_handlers)
chmod 644 "$GEN/oac.docker.yaml"

if [[ " $* " == *" turn "* ]]; then
  : "${DA_TURN_PASSWORD:?DA_TURN_PASSWORD is required for the turn profile}"
  python3 - "$ROOT/deploy/configs/turnserver.conf.example" "$GEN/turnserver.conf" <<'EOF'
import os, re, sys
src, dst = sys.argv[1:3]
text = re.sub(r"\$\{(DA_[A-Z_]+)\}", lambda m: os.environ.get(m.group(1), ""), open(src).read())
open(dst, "w").write(text)
EOF
  chmod 644 "$GEN/turnserver.conf"
fi

# Global flags such as --profile must precede the `up` subcommand.
global=() up=()
while (($#)); do
  case "$1" in
    --profile) global+=("$1" "$2"); shift 2 ;;
    --profile=*) global+=("$1"); shift ;;
    *) up+=("$1"); shift ;;
  esac
done
"${COMPOSE[@]}" "${global[@]}" up -d "${up[@]}"
"${COMPOSE[@]}" "${global[@]}" ps
