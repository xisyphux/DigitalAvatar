#!/usr/bin/env bash
# Fetch the pinned Ditto source and PyTorch weights (~2.3 GB) for the FlashHead image's whole-photo renderer.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PATH="$HOME/.local/bin:$PATH"

if (( $# )); then
  echo "Usage: scripts/oac_setup_ditto.sh" >&2
  exit 2
fi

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
lock = json.loads((root / 'third_party/LOCK.json').read_text())['Ditto']
source = root / lock['path']
try:
    if not (source / '.git').is_dir():
        subprocess.run(['git', 'clone', '--filter=blob:none', lock['url'], str(source)], check=True)
    git = ['git', '-C', str(source)]
    if subprocess.check_output([*git, 'status', '--porcelain', '--untracked-files=no'], text=True):
        raise ValueError(f'{source} has local modifications')
    if subprocess.run([*git, 'cat-file', '-e', f'{lock["commit"]}^{{commit}}'], capture_output=True).returncode:
        subprocess.run([*git, 'fetch', 'origin'], check=True)
    subprocess.run([*git, '-c', 'advice.detachedHead=false', 'checkout', '-q', lock['commit']], check=True)

    model = lock['model']
    directory = root / model['directory']
    missing = [name for name, digest in model['files'].items() if not verified(directory / name, digest)]
    if missing:
        print(f'Downloading {len(missing)} missing or invalid Ditto file(s) from {model["repo"]}', flush=True)
        installed_hf = root / 'third_party/OpenAvatarChat/.venv/bin/hf'
        hf = [str(installed_hf)] if installed_hf.is_file() else ['uvx', '--from', 'huggingface-hub==0.36.2', 'hf']
        subprocess.run([*hf, 'download', model['repo'], *missing, '--revision', model['revision'],
                        '--local-dir', str(directory)], check=True)
    invalid = [name for name, digest in model['files'].items() if not verified(directory / name, digest)]
    if invalid:
        raise ValueError(f'SHA-256 mismatch for {", ".join(invalid)}')
except (OSError, ValueError, subprocess.CalledProcessError) as exc:
    sys.exit(f'Ditto setup failed: {exc}')
print(f'Ditto pinned at {lock["commit"][:7]}; weights verified in {model["directory"]}')
PY
