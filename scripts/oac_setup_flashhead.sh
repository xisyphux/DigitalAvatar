#!/usr/bin/env bash
# Prepare the pinned FlashHead Lite code, weights and GPU wheel for the optional OAC image.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OAC="$ROOT/third_party/OpenAvatarChat"
export PATH="$HOME/.local/bin:$PATH"

if (( $# )); then
  echo "Usage: scripts/oac_setup_flashhead.sh" >&2
  exit 2
fi

"$ROOT/scripts/fetch_third_party.sh" --with-flashhead
python3 - "$ROOT" <<'PY'
import hashlib
import json
import subprocess
import sys
from pathlib import Path


def verified(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest() == digest


root = Path(sys.argv[1])
oac = root / 'third_party/OpenAvatarChat'
lock = json.loads((root / 'third_party/LOCK.json').read_text())['FlashHeadLite']
submodule = lock['submodule']
source = oac / submodule['path']
try:
    revision = subprocess.check_output(['git', '-C', str(source), 'rev-parse', 'HEAD'], text=True).strip()
    dirty = subprocess.check_output(
        ['git', '-C', str(source), 'status', '--porcelain', '--untracked-files=no'], text=True,
    )
    if revision != submodule['commit'] or dirty:
        raise ValueError(f'FlashHead source must be a clean checkout at {submodule["commit"]}')

    wheel = lock['wheel']
    wheel_path = root / 'third_party/wheels' / wheel['filename']
    if not verified(wheel_path, wheel['sha256']):
        print('Downloading the pinned FlashAttention wheel (~256 MB)', flush=True)
        wheel_path.parent.mkdir(parents=True, exist_ok=True)
        pending = wheel_path.with_suffix('.whl.partial')
        subprocess.run(['curl', '-fLsS', '--retry', '3', '-o', str(pending), wheel['url']], check=True)
        if not verified(pending, wheel['sha256']):
            raise ValueError(f'SHA-256 mismatch for {pending}')
        pending.replace(wheel_path)

    installed_hf = oac / '.venv/bin/hf'
    hf = [str(installed_hf)] if installed_hf.is_file() else ['uvx', '--from', 'huggingface-hub==0.36.2', 'hf']
    for repo, model in lock['models'].items():
        directory = oac / 'models' / repo.rsplit('/', 1)[1]
        missing = [name for name, digest in model['files'].items() if not verified(directory / name, digest)]
        if missing:
            print(f'Downloading {len(missing)} missing or invalid file(s) from {repo}', flush=True)
            subprocess.run([
                *hf, 'download', repo, *missing, '--revision', model['revision'], '--local-dir', str(directory),
                '--force-download',
            ], check=True)
            for name in missing:
                if not verified(directory / name, model['files'][name]):
                    raise ValueError(f'SHA-256 mismatch for {directory / name}')
        print(f'Verified {repo} at {model["revision"]}', flush=True)
except (OSError, ValueError, subprocess.CalledProcessError) as exc:
    sys.exit(f'FlashHead setup failed: {exc}')
PY

cert="$OAC/ssl_certs/localhost.crt"
key="$OAC/ssl_certs/localhost.key"
if [[ ! -e "$cert" && ! -e "$key" && ! -L "$cert" && ! -L "$key" ]]; then
  mkdir -p "$OAC/ssl_certs"
  (umask 077; openssl req -newkey rsa:2048 -nodes -x509 -days 365 -subj "/CN=localhost" -keyout "$key" -out "$cert")
elif [[ ! -f "$cert" || ! -f "$key" ]]; then
  echo "Incomplete OAC TLS pair: supply both $cert and $key" >&2
  exit 1
fi

echo "FlashHead Lite source, weights, wheel and TLS files are ready."
