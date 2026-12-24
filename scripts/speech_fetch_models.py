#!/usr/bin/env python3
"""Fetch the speech service's model weights pinned in third_party/LOCK.json ("SpeechModels").

    scripts/speech_fetch_models.py Qwen3-ASR-0.6B Qwen3-TTS-12Hz-0.6B-Base   # into third_party/speech/models
    scripts/speech_fetch_models.py --dest /path/to/models --list

Files come from ModelScope at the locked commit and must match the locked sha256; files already present with the
right hash are skipped, so an interrupted run can simply be repeated. Downloads use curl, which trusts the system
CA store (some networks intercept TLS). On a host with a slow link, fetch on another machine and rsync the folder.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "third_party" / "LOCK.json"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(name: str, spec: dict, dest: Path) -> bool:
    ok = True
    for rel, expected in spec["files"].items():
        target = dest / name / rel
        if target.is_file() and sha256(target) == expected:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://modelscope.cn/models/{spec['repo']}/resolve/{spec['revision']}/{rel}"
        part = target.with_name(target.name + ".part")
        print(f"{name}/{rel}", flush=True)
        # ModelScope ignores Range requests, so a broken transfer starts over.
        for _ in range(3):
            done = subprocess.run(["curl", "-fsSL", "--retry", "3", "--speed-time", "60", "--speed-limit", "10000",
                                   "-o", str(part), url]).returncode == 0
            if done and sha256(part) == expected:
                part.replace(target)
                break
        else:
            part.unlink(missing_ok=True)
            print(f"  FAILED: {url} (download or sha256 mismatch)", file=sys.stderr)
            ok = False
    return ok


def main() -> int:
    models = {k: v for k, v in json.loads(LOCK.read_text())["SpeechModels"].items() if isinstance(v, dict)}
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("models", nargs="*", help=f"default: all of {', '.join(models)}")
    p.add_argument("--dest", type=Path, default=ROOT / "third_party" / "speech" / "models")
    p.add_argument("--list", action="store_true", help="list the locked models and exit")
    args = p.parse_args()
    if args.list:
        for name, spec in models.items():
            print(f"{name}: {spec['repo']}@{spec['revision'][:12]} ({spec['license']}, {len(spec['files'])} files)")
        return 0
    unknown = [m for m in args.models if m not in models]
    if unknown:
        p.error(f"unknown model(s): {', '.join(unknown)}")
    results = [fetch(name, models[name], args.dest) for name in (args.models or models)]
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
