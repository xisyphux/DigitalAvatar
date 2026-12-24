#!/usr/bin/env bash
# Render configs and start the Docker Compose stack (orchestrator + OAC; optional coturn / vLLM).
# Usage: scripts/compose_up.sh [--build] [compose up args...]   e.g. --build, --profile turn
#   --build  (re)build da-orchestrator / da-oac first (fetches the pinned OAC source if missing)
# Requires deploy/.env (copy deploy/.env.example). Runtime data is bind-mounted, not baked into
# the images: models, avatar data and TLS certificates under third_party/OpenAvatarChat.
# DA_AVATAR_ENGINE=flashhead-lite selects the FlashHead image and a host portrait instead of LiteAvatar.
# With DA_LLM_PROVIDER or DA_VLM_PROVIDER=codex, deploy/docker-compose.codex.yml is added and the
# host Codex login (DA_CODEX_HOST_DIR, default ~/.codex) is mounted into the orchestrator.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ENV_FILE="$ROOT/deploy/.env"
GEN="$ROOT/deploy/configs/generated"
OAC="$ROOT/third_party/OpenAvatarChat"
export PATH="$HOME/.local/bin:$PATH"

# Global flags such as --profile must precede the `up` subcommand.
global=() up=() services=()
with_dependencies=true
build=false
while (($#)); do
  case "$1" in
    --profile) global+=("$1" "${2:?--profile requires a value}"); shift 2 ;;
    --profile=*) global+=("$1"); shift ;;
    --attach|--no-attach|--exit-code-from|--pull|--scale|--timeout|-t|--wait-timeout)
      up+=("$1" "${2:?$1 requires a value}"); shift 2 ;;
    --no-deps) with_dependencies=false; up+=("$1"); shift ;;
    --build) build=true; up+=("$1"); shift ;;
    -*) up+=("$1"); shift ;;
    *) services+=("$1"); up+=("$1"); shift ;;
  esac
done

start_oac=false
if ((${#services[@]} == 0)); then
  start_oac=true
fi
for service in "${services[@]}"; do
  if [[ "$service" == oac || ( "$service" == orchestrator && "$with_dependencies" == true ) ]]; then
    start_oac=true
  fi
done

[[ -f "$ENV_FILE" ]] || { echo "missing $ENV_FILE (cp deploy/.env.example deploy/.env and fill it in)"; exit 1; }
set -a; source "$ENV_FILE"; set +a
# Container users must own the bind-mounted data / Codex login: default to the invoking user.
export DA_UID="${DA_UID:-$(id -u)}" DA_GID="${DA_GID:-$(id -g)}"

# Whole-photo renderer (simple_run.py model ditto|flashhead|realita). Realita needs all of DA_REALITA_GPU: a local
# vLLM on that GPU is left out of this run and the LLM falls back to DA_REALITA_LLM_PROVIDER (default codex).
# deploy/.env keeps the vLLM settings, so switching back to ditto restores them. Keep in sync with
# simple_run.py:effective_stack().
gpu_service_off=realita
if [[ "${DA_AVATAR_ENGINE:-liteavatar}" == flashhead-lite && "${DA_WHOLE_SCENE_RENDERER:-ditto}" == realita ]]; then
  gpu_service_off=""
  if [[ ",${COMPOSE_PROFILES:-}," == *",local-llm,"* && "${DA_LLM_GPU:-1}" == "${DA_REALITA_GPU:-0}" ]]; then
    profiles=",${COMPOSE_PROFILES},"
    profiles="${profiles//,local-llm,/,}"
    profiles="${profiles#,}"
    export COMPOSE_PROFILES="${profiles%,}"
    gpu_service_off=vllm
    if [[ "${DA_LLM_PROVIDER:-mock}" == openai && "${DA_LLM_BASE_URL:-}" =~ ^https?://(127\.0\.0\.1|localhost):8000(/|$) ]]; then
      export DA_LLM_PROVIDER="${DA_REALITA_LLM_PROVIDER:-codex}"
    fi
    echo "Realita needs GPU ${DA_REALITA_GPU:-0}: local vLLM stays stopped; LLM provider for this run: ${DA_LLM_PROVIDER:-mock}"
  fi
fi

# Speech service (services/speech): only with DA_SPEECH_URL; OAC and the orchestrator get the URL from deploy/.env.
if [[ -n "${DA_SPEECH_URL:-}" ]]; then
  for spec in "${DA_SPEECH_ASR-qwen3-asr:/models/Qwen3-ASR-0.6B}" "${DA_SPEECH_TTS-cosyvoice3:/models/Fun-CosyVoice3-0.5B-2512}"; do
    [[ -z "$spec" ]] && continue
    model="$ROOT/third_party/speech/models/${spec#*:/models/}"
    [[ -d "$model" ]] || { echo "missing $model (services/speech/README.md)" >&2; exit 1; }
  done
  global+=(--profile speech)
fi

COMPOSE=(docker compose -f "$ROOT/deploy/docker-compose.yml")
if [[ "${DA_LLM_PROVIDER:-mock}" == codex || "${DA_VLM_PROVIDER:-mock}" == codex ]]; then
  codex_dir="${DA_CODEX_HOST_DIR:-$HOME/.codex}"
  [[ -f "$codex_dir/auth.json" ]] || { echo "provider=codex but $codex_dir/auth.json is missing (run: codex login --device-auth)"; exit 1; }
  export DA_CODEX_HOST_DIR="$codex_dir"
  COMPOSE+=(-f "$ROOT/deploy/docker-compose.codex.yml")
fi
if [[ "$start_oac" == true ]]; then
  fetch_args=() render_args=()
  case "${DA_AVATAR_ENGINE:-liteavatar}" in
    liteavatar)
      setup_script=scripts/oac_setup_native.sh
      weights=("$OAC/src/handlers/avatar/liteavatar/algo/liteavatar/weights/model_1.onnx")
      ;;
    flashhead-lite)
      setup_script=scripts/oac_setup_flashhead.sh
      weights=("$OAC/models/SoulX-FlashHead-1_3B/Model_Lite/diffusion_pytorch_model.safetensors"
               "$OAC/models/SoulX-FlashHead-1_3B/VAE_LTX/diffusion_pytorch_model.safetensors"
               "$OAC/models/wav2vec2-base-960h/model.safetensors")
      : "${DA_FLASHHEAD_PHOTO:?set DA_FLASHHEAD_PHOTO to a host PNG or JPEG file in deploy/.env}"
      if [[ "$DA_FLASHHEAD_PHOTO" != /* ]]; then
        DA_FLASHHEAD_PHOTO="$ROOT/$DA_FLASHHEAD_PHOTO"
      fi
      if [[ ! -f "$DA_FLASHHEAD_PHOTO" || ! -r "$DA_FLASHHEAD_PHOTO" ]]; then
        echo "DA_FLASHHEAD_PHOTO must be a readable file" >&2
        exit 1
      fi
      python3 - "$DA_FLASHHEAD_PHOTO" <<'PY'
import sys

with open(sys.argv[1], "rb") as photo:
    signature = photo.read(8)
if not signature.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
    sys.exit("DA_FLASHHEAD_PHOTO must contain a PNG or JPEG image")
PY
      export DA_FLASHHEAD_PHOTO
      COMPOSE+=(-f "$ROOT/deploy/docker-compose.flashhead.yml")
      fetch_args=(--with-flashhead)
      whole_scene="${DA_WHOLE_SCENE_RENDERER:-ditto}"
      render_args=(--avatar-engine flashhead-lite --avatar-image /opt/da/portrait/condition.png
                   --whole-scene-renderer "$whole_scene")
      if [[ "$whole_scene" == realita ]]; then
        : "${DA_REALITA_ROOT:?DA_WHOLE_SCENE_RENDERER=realita needs DA_REALITA_ROOT (docs/realita-live.md)}"
        for f in LightX2V/lightx2v/infer.py base/tokenizer fp8/realita_dit_fp8.safetensors \
                 fp8/realita_text_encoder_fp8.safetensors fp8/realita_video_vae_fp8.safetensors \
                 compact-original verified-adaln-cache runtime-extras; do
          [[ -e "$DA_REALITA_ROOT/$f" ]] || { echo "missing $DA_REALITA_ROOT/$f (docs/realita-live.md)" >&2; exit 1; }
        done
        export DA_REALITA_CACHE="${DA_REALITA_CACHE:-$HOME/.cache/da-realita}"
        mkdir -p "$DA_REALITA_CACHE"
        global+=(--profile realita)
        render_args+=(--realita-port "${DA_REALITA_PORT:-8390}" --realita-pixels "${DA_REALITA_PIXELS:-221184}")
      fi
      if [[ "$whole_scene" == ditto ]]; then
        setup_script="$setup_script and scripts/oac_setup_ditto.sh"
        weights+=("$OAC/models/ditto-talkinghead/ditto_pytorch/models/decoder.pth"
                  "$OAC/models/ditto-talkinghead/ditto_pytorch/aux_models/hubert_streaming_fix_kv.onnx"
                  "$OAC/models/liveportrait-animals/base_models_v1.1/spade_generator.pth"
                  "$OAC/models/liveportrait-animals/xpose.pth"
                  "$OAC/models/liveportrait-animals/efficientdet_lite2.tflite")
        if [[ "$build" == true ]]; then
          weights+=("$ROOT/third_party/ditto-talkinghead/core/atomic_components/audio2motion.py"
                    "$ROOT/third_party/liveportrait/src/utils/animal_landmark_runner.py")
        fi
      fi
      if [[ "$build" == true ]]; then
        wheel=$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["FlashHeadLite"]["wheel"]["filename"])' \
          "$ROOT/third_party/LOCK.json")
        weights+=("$ROOT/third_party/wheels/$wheel")
      fi
      ;;
    *) echo "DA_AVATAR_ENGINE must be liteavatar or flashhead-lite" >&2; exit 1 ;;
  esac

  if [[ "$build" == true ]]; then
    "$ROOT/scripts/fetch_third_party.sh" "${fetch_args[@]}"
  fi
  for f in "${weights[@]}" "$OAC/ssl_certs/localhost.crt" "$OAC/ssl_certs/localhost.key"; do
    [[ -f "$f" ]] || { echo "missing $f (run $setup_script, or see docs/deployment.md)" >&2; exit 1; }
  done
  mkdir -p "$OAC/models" "$OAC/resource" "$GEN"
  # Host users cannot traverse the directory; bind-mounted files stay readable by container users.
  chmod 700 "$GEN"
  (cd "$ROOT" && uv run da-avatar-adapter render-config -o "$GEN/oac.docker.yaml" \
    --host 127.0.0.1 --llm-url "http://127.0.0.1:${DA_PORT:-8100}/llm/v1" \
    --concurrent-limit "${DA_MAX_SESSIONS:-1}" --connection-ttl "${DA_SESSION_TTL_S:-900}" \
    --handlers-dir /opt/da/oac_handlers "${render_args[@]}")
  chmod 644 "$GEN/oac.docker.yaml"
fi
COMPOSE+=(--env-file "$ENV_FILE")

if [[ " ${global[*]} " == *" --profile turn "* || " ${global[*]} " == *" --profile=turn "* ]]; then
  : "${DA_TURN_PASSWORD:?DA_TURN_PASSWORD is required for the turn profile}"
  mkdir -p "$GEN"
  chmod 700 "$GEN"
  python3 - "$ROOT/deploy/configs/turnserver.conf.example" "$GEN/turnserver.conf" <<'EOF'
import os, re, sys
src, dst = sys.argv[1:3]
text = re.sub(r"\$\{(DA_[A-Z_]+)\}", lambda m: os.environ.get(m.group(1), ""), open(src).read())
open(dst, "w").write(text)
EOF
  chmod 644 "$GEN/turnserver.conf"
fi

if [[ "$start_oac" == true && -n "$gpu_service_off" ]]; then
  # Free the GPU of the other whole-photo mode before its replacement starts (no-op when it is not running).
  "${COMPOSE[@]}" --profile realita --profile local-llm stop "$gpu_service_off"
fi
"${COMPOSE[@]}" "${global[@]}" up -d "${up[@]}"
"${COMPOSE[@]}" "${global[@]}" ps
