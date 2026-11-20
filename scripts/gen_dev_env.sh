#!/usr/bin/env bash
# Generate a local development env file with random secrets (never committed).
# Usage: scripts/gen_dev_env.sh [output]   (default: deploy/configs/generated/dev.env)
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${1:-$ROOT/deploy/configs/generated/dev.env}"

if [[ -f "$OUT" ]]; then
  echo "exists: $OUT (delete it to regenerate)"
  exit 0
fi
mkdir -p "$(dirname "$OUT")"
rand() { python3 -c "import secrets; print(secrets.token_urlsafe($1))"; }
umask 077
cat >"$OUT" <<EOF
# Local development secrets — generated $(date -u +%FT%TZ). Do NOT commit.
DA_JWT_SECRET=$(rand 48)
DA_CLIENT_ACCESS_TOKENS=$(rand 24)
DA_INTERNAL_LLM_KEY=$(rand 32)
DA_LLM_PROVIDER=mock
DA_VLM_PROVIDER=mock
# Prototype with the local Codex CLI login instead (see docs/deployment.md §Codex):
# DA_LLM_PROVIDER=codex
# DA_VLM_PROVIDER=codex
DA_HOST=127.0.0.1
DA_PUBLIC_BASE_URL=http://127.0.0.1:8100
DA_OAC_BASE_URL=https://127.0.0.1:8282
DA_OAC_VERIFY_TLS=false
DA_MAX_SESSIONS=1
EOF
echo "wrote $OUT"
echo "client access token: grep DA_CLIENT_ACCESS_TOKENS $OUT"
