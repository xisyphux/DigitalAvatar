#!/usr/bin/env bash
# Native venv for the speech service (services/speech) on the GPU server, verified before it is frozen into
# deploy/docker/speech/requirements.lock.txt (scripts/speech_lock_requirements.sh) for the image.
#
#   scripts/speech_setup_native.sh            # third_party/speech/.venv, CosyVoice in third_party/CosyVoice
#   DA_SPEECH_VENV=/path/.venv scripts/speech_setup_native.sh
#
# qwen-asr and qwen-tts pin different transformers patch releases (4.57.6 / 4.57.3) and list their Gradio demos as
# dependencies, so both are installed without dependencies on top of one explicit, shared set. CosyVoice (pinned in
# third_party/LOCK.json) is not a package: its inference dependencies are listed here and its source is put on
# PYTHONPATH (DA_SPEECH_COSYVOICE_SRC). Models are fetched by scripts/speech_fetch_models.py.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${DA_SPEECH_VENV:-$ROOT/third_party/speech/.venv}"
PYTHON_VERSION=3.12
COSYVOICE="$ROOT/third_party/CosyVoice"
export PATH="$HOME/.local/bin:$PATH"

read_lock() { python3 -c "import json; d = json.load(open('$ROOT/third_party/LOCK.json'))['CosyVoice']; print($1)"; }
if [[ ! -d "$COSYVOICE/.git" ]]; then
  git clone -q "$(read_lock "d['url']")" "$COSYVOICE"
fi
git -C "$COSYVOICE" -c advice.detachedHead=false checkout -q "$(read_lock "d['commit']")"
git -C "$COSYVOICE" submodule update -q --init --depth 1 third_party/Matcha-TTS
[[ "$(git -C "$COSYVOICE/third_party/Matcha-TTS" rev-parse HEAD)" == "$(read_lock "d['submodules']['third_party/Matcha-TTS']")" ]] \
  || { echo "Matcha-TTS is not at the locked commit" >&2; exit 1; }

[[ -x "$VENV/bin/python" ]] || uv venv -q --python "$PYTHON_VERSION" "$VENV"
PY="$VENV/bin/python"
uv pip install -q --python "$PY" torch==2.11.0 torchaudio==2.11.0 --index-url https://download.pytorch.org/whl/cu128
uv pip install -q --python "$PY" \
  transformers==4.57.6 accelerate==1.12.0 huggingface-hub==0.36.2 safetensors==0.8.0 tokenizers==0.22.2 \
  numpy==2.5.5 scipy==1.18.1 librosa==1.0.1 soundfile==0.14.0 sox==1.5.0 einops==0.8.2 onnxruntime==1.32.0 \
  nagisa==0.2.11 soynlp==0.0.493 qwen-omni-utils==0.0.9 \
  conformer==0.3.2 diffusers==0.39.0 hydra-core==1.3.8 HyperPyYAML==1.2.3 inflect==7.6.0 modelscope==1.40.3 \
  omegaconf==2.3.1 onnx==1.24.0 openai-whisper==20250625 pyworld==0.3.5 x-transformers==2.35.21 wetext==0.2.1 \
  lightning==2.6.6 rich==15.0.0 gdown==7.0.1 matplotlib==3.11.2 wget==3.2 pyarrow==27.0.0 \
  fastapi==0.168.4 uvicorn==0.58.0 pydantic==2.14.4
uv pip install -q --python "$PY" --no-deps qwen-asr==0.0.6 qwen-tts==0.1.1
# Expected: the Gradio demo dependencies of qwen-asr / qwen-tts and qwen-tts's transformers patch pin.
uv pip check --python "$PY" 2>&1 | grep -v -E "package .qwen-(asr|tts). requires" || true
PYTHONPATH="$COSYVOICE:$COSYVOICE/third_party/Matcha-TTS" "$PY" - <<'EOF'
import torch
from cosyvoice.cli.cosyvoice import AutoModel  # noqa: F401
from qwen_asr import Qwen3ASRModel  # noqa: F401
from qwen_tts import Qwen3TTSModel  # noqa: F401

assert torch.cuda.is_available(), "no CUDA device"
print("speech venv ok:", torch.__version__, "sm_%d%d" % torch.cuda.get_device_capability(0))
EOF
