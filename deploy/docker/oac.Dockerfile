# syntax=docker/dockerfile:1.19
# OpenAvatarChat avatar engine image for DigitalAvatar, with the da_bridge handlers baked in.
# Default target: LiteAvatar + SenseVoice + Edge TTS + Silero VAD. FlashHead Lite is opt-in.
#   - Python packages: deploy/docker/oac/requirements.lock.txt, a hashed freeze of the verified
#     native venv (scripts/oac_lock_requirements.sh); torch 2.8.0+cu128 / onnxruntime-gpu 1.20.2.
#   - OAC source: third_party/OpenAvatarChat at the commit pinned in third_party/LOCK.json.
#   - NOT in the image: models, avatar data, LiteAvatar weights, TLS certs, rendered config,
#     secrets. They are bind-mounted by deploy/docker-compose.yml.
# Build from the repository root (context filtered by deploy/docker/oac.Dockerfile.dockerignore):
#   docker build -f deploy/docker/oac.Dockerfile -t da-oac:dev .
#   scripts/oac_setup_flashhead.sh
#   docker build --target flashhead -f deploy/docker/oac.Dockerfile -t da-oac:flashhead-dev .
ARG CUDA_BASE=nvidia/cuda:12.8.0-base-ubuntu24.04@sha256:e778509d37d66475120929671500377524f7278478ba08131b07ef3ffcc0dce0
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.10.9@sha256:10902f58a1606787602f303954cea099626a4adb02acbac4c69920fe9d278f82

FROM ${UV_IMAGE} AS uv

FROM ${CUDA_BASE} AS oac-base
# Runtime user; match the owner of the bind-mounted models/resource dirs (they are written to on
# first start when OAC downloads SenseVoice / avatar data from ModelScope).
ARG DA_UID=1000
ARG DA_GID=1000
ARG PYTHON_VERSION=3.11.15
ENV DEBIAN_FRONTEND=noninteractive
# libgl1/libglib2.0: opencv-python; libgomp1: torch/onnxruntime OpenMP. Audio/video codecs come
# from the PyAV / soundfile wheels; ffmpeg is only used by LiteAvatar's offline video export.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates libgl1 libglib2.0-0t64 libgomp1 \
 && rm -rf /var/lib/apt/lists/* \
 && if getent passwd "${DA_UID}" >/dev/null; then userdel -r "$(getent passwd "${DA_UID}" | cut -d: -f1)"; fi \
 && if getent group "${DA_GID}" >/dev/null; then groupdel "$(getent group "${DA_GID}" | cut -d: -f1)"; fi \
 && groupadd --gid "${DA_GID}" oac \
 && useradd --uid "${DA_UID}" --gid "${DA_GID}" --create-home --shell /usr/sbin/nologin oac

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy UV_CACHE_DIR=/root/.cache/uv
RUN uv python install "${PYTHON_VERSION}" \
 && uv venv --python "${PYTHON_VERSION}" /opt/oac/.venv

COPY deploy/docker/oac/requirements.lock.txt /tmp/requirements.lock.txt
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --python /opt/oac/.venv/bin/python --require-hashes --no-deps --compile-bytecode \
      --extra-index-url https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match \
      -r /tmp/requirements.lock.txt \
 && rm /tmp/requirements.lock.txt
# onnxruntime-gpu's CUDA EP (LiteAvatar) links CUDA/cuDNN by soname; the base image has no CUDA
# libraries, so point it at the wheels that torch already ships. Without this ORT silently falls
# back to CPU unless torch happened to be imported first.
ARG NV=/opt/oac/.venv/lib/python3.11/site-packages/nvidia
ENV LD_LIBRARY_PATH="${NV}/cublas/lib:${NV}/cuda_nvrtc/lib:${NV}/cuda_runtime/lib:${NV}/cudnn/lib:${NV}/cufft/lib:${NV}/curand/lib:${LD_LIBRARY_PATH}"
RUN missing="$(ldd /opt/oac/.venv/lib/python3.11/site-packages/onnxruntime/capi/libonnxruntime_providers_cuda.so | grep 'not found' || true)" \
 && if [ -n "$missing" ]; then echo "onnxruntime CUDA EP has unresolved libraries:"; echo "$missing"; exit 1; fi

COPY third_party/LOCK.json /opt/oac/LOCK.json
COPY third_party/OpenAvatarChat/LICENSE /opt/oac/LICENSE
COPY --exclude=handlers/avatar/flashhead/SoulX-FlashHead third_party/OpenAvatarChat/src /opt/oac/src
COPY services/avatar-adapter/oac_handlers /opt/da/oac_handlers
# - Mount points for the bind-mounted data, owned by the runtime user.
# - Upstream SenseVoice unconditionally records the user's speech to <project>/dump_talk_audio.pcm;
#   point it at /dev/null so no user audio is persisted inside the container.
RUN mkdir -p /opt/oac/models /opt/oac/resource /opt/oac/ssl_certs /opt/oac/logs \
      /opt/oac/src/handlers/avatar/liteavatar/algo/liteavatar/weights \
 && ln -s /dev/null /opt/oac/dump_talk_audio.pcm \
 && /opt/oac/.venv/bin/python -m compileall -q /opt/oac/src /opt/da/oac_handlers \
 && chown oac:oac /opt/oac /opt/oac/models /opt/oac/resource /opt/oac/logs

ENV PATH="/opt/oac/.venv/bin:$PATH" \
    VIRTUAL_ENV=/opt/oac/.venv \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NVIDIA_DRIVER_CAPABILITIES=compute,utility,video
LABEL org.opencontainers.image.title="da-oac" \
      org.opencontainers.image.description="OpenAvatarChat (LiteAvatar route) for DigitalAvatar" \
      org.opencontainers.image.licenses="Apache-2.0"
USER oac
WORKDIR /opt/oac
EXPOSE 8282
# Ready once OAC serves its init config; model loading takes ~75 s on first start.
HEALTHCHECK --interval=15s --timeout=5s --start-period=240s --retries=3 \
  CMD python -c "import ssl,sys,urllib.request as u; sys.exit(0 if u.urlopen('https://127.0.0.1:8282/openavatarchat/initconfig',timeout=4,context=ssl._create_unverified_context()).status==200 else 1)"
ENTRYPOINT ["python", "src/demo.py"]
CMD ["--config", "/opt/da/config/oac.yaml"]

FROM oac-base AS flashhead
USER root
ENV UV_NO_SYNC=1
COPY third_party/OpenAvatarChat/src/handlers/avatar/flashhead/SoulX-FlashHead/flash_head /opt/oac/src/handlers/avatar/flashhead/SoulX-FlashHead/flash_head
COPY third_party/OpenAvatarChat/src/handlers/avatar/flashhead/SoulX-FlashHead/LICENSE /opt/oac/src/handlers/avatar/flashhead/SoulX-FlashHead/LICENSE
COPY deploy/docker/oac/requirements.flashhead.lock.txt /tmp/requirements.flashhead.lock.txt
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=third_party/wheels,target=/opt/flashhead-wheels \
    uv pip install --python /opt/oac/.venv/bin/python --only-binary :all: --require-hashes --no-deps --compile-bytecode \
      -r /tmp/requirements.flashhead.lock.txt \
 && uv pip check --python /opt/oac/.venv/bin/python \
 && rm /tmp/requirements.flashhead.lock.txt
# Optional Ditto whole-photo renderer (whole_scene_renderer: ditto). Only the PyTorch inference modules are
# used; its Cython blend helper and TensorRT paths are never imported. Weights come from the models mount.
COPY third_party/ditto-talkinghead/core /opt/ditto/core
COPY third_party/ditto-talkinghead/LICENSE /opt/ditto/LICENSE
# Animal routing: LivePortrait's X-Pose keypoints and crop helper. The added __init__.py makes this `src` a
# regular package so it wins over OpenAvatarChat's `src` during the isolated import in da_bridge.ditto_animals.
COPY third_party/liveportrait/src/modules /opt/liveportrait/src/modules
COPY third_party/liveportrait/src/utils /opt/liveportrait/src/utils
COPY third_party/liveportrait/LICENSE /opt/liveportrait/LICENSE
RUN touch /opt/liveportrait/src/__init__.py \
 && /opt/oac/.venv/bin/python -m compileall -q /opt/ditto/core /opt/liveportrait/src
LABEL org.opencontainers.image.description="OpenAvatarChat (FlashHead Lite route) for DigitalAvatar"
USER oac

FROM oac-base AS runtime
