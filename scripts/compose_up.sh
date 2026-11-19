#!/usr/bin/env bash
# Render configs and start the Docker Compose stack.
# Usage: scripts/compose_up.sh [--build-oac] [compose up args...]   e.g. --profile turn
# Requires deploy/.env (copy deploy/.env.example). OAC model weights must already be present in
# third_party/OpenAvatarChat (scripts/oac_setup_native.sh, or upstream's download scripts).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/deploy/.env"
GEN="$ROOT/deploy/configs/generated"
COMPOSE=(docker compose -f "$ROOT/deploy/docker-compose.yml" --env-file "$ENV_FILE")
export PATH="$HOME/.local/bin:$PATH"

[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (cp deploy/.env.example deploy/.env and fill it in)"; exit 1; }
set -a; source "$ENV_FILE"; set +a

if [[ "${1:-}" == "--build-oac" ]]; then
  shift
  "$ROOT/scripts/fetch_third_party.sh"
  commit="$(python3 -c "import json; print(json.load(open('$ROOT/third_party/LOCK.json'))['OpenAvatarChat']['commit'][:7])")"
  docker build -t "open-avatar-chat:cuda128-$commit" "$ROOT/third_party/OpenAvatarChat"
fi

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

"${COMPOSE[@]}" up -d "$@"
"${COMPOSE[@]}" ps
