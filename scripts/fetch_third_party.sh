#!/usr/bin/env bash
# Fetch upstream projects at the commits pinned in third_party/LOCK.json.
# Usage: scripts/fetch_third_party.sh [--with-musetalk] [--with-flashhead]
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="$ROOT/third_party/LOCK.json"
DEST="$ROOT/third_party/OpenAvatarChat"

read_lock() { python3 -c "import json,sys; d=json.load(open('$LOCK'))['OpenAvatarChat']; print($1)"; }
URL="$(read_lock "d['url']")"
COMMIT="$(read_lock "d['commit']")"

EXTRA_SUBMODULES=()
for arg in "$@"; do
  case "$arg" in
    --with-musetalk) EXTRA_SUBMODULES+=("src/handlers/avatar/musetalk/MuseTalk") ;;
    --with-flashhead) EXTRA_SUBMODULES+=("src/handlers/avatar/flashhead/SoulX-FlashHead") ;;
    *) echo "unknown argument: $arg" >&2; exit 2 ;;
  esac
done

if [ ! -d "$DEST/.git" ]; then
  GIT_LFS_SKIP_SMUDGE=1 git clone "$URL" "$DEST"
fi

cd "$DEST"
CURRENT="$(git rev-parse HEAD)"
if [ "$CURRENT" != "$COMMIT" ]; then
  if ! git cat-file -e "$COMMIT^{commit}" 2>/dev/null; then
    git fetch --unshallow 2>/dev/null || git fetch origin
  fi
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "third_party/OpenAvatarChat has local modifications; refusing to checkout $COMMIT" >&2
    exit 1
  fi
  git -c advice.detachedHead=false checkout "$COMMIT"
fi

mapfile -t SUBMODULES < <(python3 -c "import json; print('\n'.join(json.load(open('$LOCK'))['OpenAvatarChat']['submodules']))")
GIT_LFS_SKIP_SMUDGE=1 git submodule update --init --depth 1 "${SUBMODULES[@]}" "${EXTRA_SUBMODULES[@]}"

echo "OpenAvatarChat pinned at $(git rev-parse --short HEAD)"
git submodule status "${SUBMODULES[@]}"
