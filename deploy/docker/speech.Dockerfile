# syntax=docker/dockerfile:1.19
# DigitalAvatar speech service (services/speech): a Qwen3-ASR second pass for OAC's SenseVoice and voice-cloning
# TTS for the owner's own voice. Loopback HTTP on DA_SPEECH_PORT, token = DA_INTERNAL_LLM_KEY.
#   - Python packages: deploy/docker/speech/requirements{.cuda,}.lock.txt, hashed freezes of the verified native venv
#     (scripts/speech_setup_native.sh, then scripts/speech_lock_requirements.sh); torch 2.11.0+cu128.
#   - CosyVoice inference code: third_party/CosyVoice at the commit pinned in third_party/LOCK.json (cloned by
#     scripts/speech_setup_native.sh); only cosyvoice/ and Matcha-TTS/matcha/ are copied.
#   - NOT in the image: model weights. They are bind-mounted read-only from third_party/speech/models
#     (scripts/speech_fetch_models.py; revisions and sha256 in third_party/LOCK.json).
# Build from the repository root (context filtered by deploy/docker/speech.Dockerfile.dockerignore):
#   scripts/speech_setup_native.sh && docker build -f deploy/docker/speech.Dockerfile -t da-speech:dev .
ARG CUDA_BASE=nvidia/cuda:12.8.0-base-ubuntu24.04@sha256:e778509d37d66475120929671500377524f7278478ba08131b07ef3ffcc0dce0
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.10.9@sha256:10902f58a1606787602f303954cea099626a4adb02acbac4c69920fe9d278f82

FROM ${UV_IMAGE} AS uv

# Packages are installed in a build stage: a few come as sdists (pyworld, imported by CosyVoice's config, needs a C++
# compiler), which then stays out of the runtime image.
FROM ${CUDA_BASE} AS build
ARG PYTHON_VERSION=3.12.3
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates build-essential \
 && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy UV_CACHE_DIR=/root/.cache/uv
RUN uv python install "${PYTHON_VERSION}" \
 && uv venv --python "${PYTHON_VERSION}" /opt/speech/.venv
COPY deploy/docker/speech/requirements.cuda.lock.txt deploy/docker/speech/requirements.lock.txt /tmp/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /opt/speech/.venv/bin/python --require-hashes --no-deps --compile-bytecode \
      --index-url https://download.pytorch.org/whl/cu128 -r /tmp/requirements.cuda.lock.txt \
 && uv pip install --python /opt/speech/.venv/bin/python --require-hashes --no-deps --compile-bytecode \
      -r /tmp/requirements.lock.txt

FROM ${CUDA_BASE}
ARG DA_UID=1000
ARG DA_GID=1000
ENV DEBIAN_FRONTEND=noninteractive
# libgomp1: torch/onnxruntime OpenMP; sox: qwen-tts imports the sox wrapper, which shells out to it.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates libgomp1 sox \
 && rm -rf /var/lib/apt/lists/* \
 && if getent passwd "${DA_UID}" >/dev/null; then userdel -r "$(getent passwd "${DA_UID}" | cut -d: -f1)"; fi \
 && if getent group "${DA_GID}" >/dev/null; then groupdel "$(getent group "${DA_GID}" | cut -d: -f1)"; fi \
 && groupadd --gid "${DA_GID}" speech \
 && useradd --uid "${DA_UID}" --gid "${DA_GID}" --create-home --shell /usr/sbin/nologin speech
COPY --from=build /opt/python /opt/python
COPY --from=build /opt/speech/.venv /opt/speech/.venv

COPY third_party/CosyVoice/LICENSE /opt/cosyvoice/LICENSE
COPY third_party/CosyVoice/cosyvoice /opt/cosyvoice/cosyvoice
COPY third_party/CosyVoice/third_party/Matcha-TTS/LICENSE /opt/cosyvoice/third_party/Matcha-TTS/LICENSE
COPY third_party/CosyVoice/third_party/Matcha-TTS/matcha /opt/cosyvoice/third_party/Matcha-TTS/matcha
COPY services/speech/da_speech /opt/speech/da_speech
ENV PATH="/opt/speech/.venv/bin:$PATH" \
    DA_SPEECH_COSYVOICE_SRC=/opt/cosyvoice \
    PYTHONPATH=/opt/speech \
    PYTHONDONTWRITEBYTECODE=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    HOME=/home/speech \
    DA_SPEECH_HOST=127.0.0.1 \
    DA_SPEECH_PORT=8291
WORKDIR /opt/speech
USER speech
# Listening starts only after the models are loaded and warmed up.
HEALTHCHECK --interval=15s --timeout=5s --start-period=300s \
  CMD python -c "import os,sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:%s/healthz' % os.environ['DA_SPEECH_PORT'], timeout=4).status == 200 else 1)"
ENTRYPOINT ["python", "-m", "da_speech"]
