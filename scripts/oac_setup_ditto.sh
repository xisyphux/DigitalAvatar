#!/usr/bin/env bash
# Fetch the pinned Ditto source and PyTorch weights (~2.3 GB) for the FlashHead image's whole-photo renderer,
# plus LivePortrait's animal networks, X-Pose and the MediaPipe COCO detector (~1 GB) for animal photos.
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
import shutil
import subprocess
import sys
from pathlib import Path


def verified(path: Path, digest: str) -> bool:
    if not path.is_file():
        return False
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest() == digest


root = Path(sys.argv[1])
locks = json.loads((root / 'third_party/LOCK.json').read_text())
installed_hf = root / 'third_party/OpenAvatarChat/.venv/bin/hf'
hf = [str(installed_hf)] if installed_hf.is_file() else ['uvx', '--from', 'huggingface-hub==0.36.2', 'hf']


def checkout(lock: dict) -> None:
    source = root / lock['path']
    if not (source / '.git').is_dir():
        subprocess.run(['git', 'clone', '--filter=blob:none', lock['url'], str(source)], check=True)
    git = ['git', '-C', str(source)]
    if subprocess.check_output([*git, 'status', '--porcelain', '--untracked-files=no'], text=True):
        raise ValueError(f'{source} has local modifications')
    if subprocess.run([*git, 'cat-file', '-e', f'{lock["commit"]}^{{commit}}'], capture_output=True).returncode:
        subprocess.run([*git, 'fetch', 'origin'], check=True)
    subprocess.run([*git, '-c', 'advice.detachedHead=false', 'checkout', '-q', lock['commit']], check=True)


def fetch_model(model: dict, directory: Path, strip: str = '') -> None:
    """Download pinned Hugging Face files into directory, dropping the repo prefix `strip` from their paths."""
    target = {name: directory / name.removeprefix(strip) for name in model['files']}
    missing = [name for name, path in target.items() if not verified(path, model['files'][name])]
    if missing:
        print(f'Downloading {len(missing)} missing or invalid file(s) from {model["repo"]}', flush=True)
        staging = directory / '.download'
        subprocess.run([*hf, 'download', model['repo'], *missing, '--revision', model['revision'],
                        '--local-dir', str(staging)], check=True)
        for name in missing:
            target[name].parent.mkdir(parents=True, exist_ok=True)
            (staging / name).replace(target[name])
        shutil.rmtree(staging, ignore_errors=True)
    invalid = [name for name, path in target.items() if not verified(path, model['files'][name])]
    if invalid:
        raise ValueError(f'SHA-256 mismatch for {", ".join(invalid)}')


try:
    ditto = locks['Ditto']
    checkout(ditto)
    fetch_model(ditto['model'], root / ditto['model']['directory'])

    animals = locks['LivePortraitAnimals']
    checkout(animals)
    directory = root / animals['directory']
    fetch_model(animals['model'], directory, strip='liveportrait_animals/')
    detector = animals['detector']
    path = directory / detector['filename']
    if not verified(path, detector['sha256']):
        print('Downloading the pinned COCO object detector', flush=True)
        pending = path.with_suffix('.partial')
        subprocess.run(['curl', '-fLsS', '--retry', '3', '-o', str(pending), detector['url']], check=True)
        if not verified(pending, detector['sha256']):
            raise ValueError(f'SHA-256 mismatch for {pending}')
        pending.replace(path)
except (OSError, ValueError, subprocess.CalledProcessError) as exc:
    sys.exit(f'Ditto setup failed: {exc}')
print(f'Ditto pinned at {ditto["commit"][:7]} and LivePortrait at {animals["commit"][:7]}; weights verified')
PY
