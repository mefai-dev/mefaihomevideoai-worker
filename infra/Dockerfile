# Custom image layer on top of ai-dock/comfyui. The base image ships
# torch 2.4.1+cu121, whose compiled kernel list stops at sm_90 and
# therefore cannot run on Blackwell (sm_120) GPUs such as the RTX 5070.
#
# This Dockerfile bumps torch to a Blackwell-capable build (torch
# 2.11.0 + CUDA 12.8 wheels) and strips packages whose pins would
# otherwise force the old torch version back in.
#
# The base image digest is wired in via the BASE_IMAGE build arg so
# the exact upstream bits are recorded in .env next to the custom
# layer. Pass it explicitly at build time:
#
#   docker build \
#     --build-arg BASE_IMAGE=ghcr.io/ai-dock/comfyui@sha256:... \
#     -t mefai/comfyui:local .
#
# docker-compose.yml passes it automatically from ${COMFYUI_IMAGE}@${COMFYUI_IMAGE_DIGEST}.

# BASE_IMAGE is always passed as `repo@sha256:...` by docker-compose.yml,
# which is strictly stricter than a pinned tag. hadolint's DL3006 cannot
# see through the ARG indirection, so suppress it here.
ARG BASE_IMAGE
# hadolint ignore=DL3006
FROM ${BASE_IMAGE}

# Pinned wheel versions - bump only when Blackwell support changes.
ARG TORCH_VERSION=2.11.0
ARG TORCHVISION_VERSION=0.26.0
ARG TORCHAUDIO_VERSION=2.11.0
ARG TORCH_INDEX=https://download.pytorch.org/whl/cu128

# ComfyUI core pin. WanVideoWrapper and CogVideoXWrapper need the newer
# `comfy.model_patcher.get_key_weight` API - the base image's bundled
# checkout (ai-dock/comfyui @0c7c98a) predates it, so we re-pin to a
# release tag that includes it.
ARG COMFYUI_TAG=v0.3.77

# ai-dock keeps the ComfyUI venv under /opt/environments/python/comfyui.
# Using the venv's pip directly avoids the activate/deactivate dance.
ENV COMFYUI_VENV=/opt/environments/python/comfyui
ENV COMFYUI_VENV_PIP=${COMFYUI_VENV}/bin/pip
ENV COMFYUI_DIR=/opt/ComfyUI
ENV CUSTOM_NODES_DIR=/opt/ComfyUI/custom_nodes

# Upgrade torch + torchvision + torchaudio to a Blackwell-capable build.
# xformers shipped in the base image hard-pins torch==2.4.1 and is not
# needed - ComfyUI falls back to PyTorch's native SDPA attention, which
# is on par with xformers on modern GPUs. torchaudio is required by
# ComfyUI-WanVideoWrapper (it does `import torchaudio` at module load),
# so we keep it - but the PyPI wheel is CUDA-13 while this image is
# CUDA-12.8, hence --index-url to the pytorch cu128 channel. --no-deps
# prevents pip from pulling a matching torch back over our pinned one.
# `pip check` runs last as a best-effort sanity report; the `|| true`
# keeps a surviving pin warning from failing the build after we have
# already removed the offending packages by hand.
# hadolint ignore=DL3013,SC2015
RUN ${COMFYUI_VENV_PIP} install --no-cache-dir \
        --upgrade \
        --index-url ${TORCH_INDEX} \
        "torch==${TORCH_VERSION}" \
        "torchvision==${TORCHVISION_VERSION}" \
 && ${COMFYUI_VENV_PIP} uninstall -y xformers torchaudio \
 && ${COMFYUI_VENV_PIP} install --no-cache-dir --no-deps \
        --index-url ${TORCH_INDEX} \
        "torchaudio==${TORCHAUDIO_VERSION}" \
 && ${COMFYUI_VENV_PIP} check || true

# Bump pip itself - the base image ships pip 22.x whose resolver trips
# an internal AssertionError on WanVideoWrapper / CogVideoXWrapper's
# requirements (tight transformers/accelerate bounds).
RUN ${COMFYUI_VENV_PIP} install --no-cache-dir --upgrade "pip>=26.0"

# Re-pin ComfyUI core to a release tag that exposes the newer
# comfy.model_patcher API needed by the video custom nodes, then
# re-install its requirements (newer ComfyUI pulls in comfyui-frontend,
# alembic, SQLAlchemy, aiohttp, etc. that the base image did not have).
# hadolint ignore=DL3003
RUN cd ${COMFYUI_DIR} \
 && git fetch --tags --depth 1 origin ${COMFYUI_TAG} \
 && git checkout ${COMFYUI_TAG} \
 && ${COMFYUI_VENV_PIP} install --no-cache-dir -r ${COMFYUI_DIR}/requirements.txt

# Clone the four custom nodes needed by the Wan 2.2 / CogVideoX-2B video
# workflows (plus GGUF for future quantised models) and install their
# requirements. PyAV is pulled separately because VideoHelperSuite only
# requires it at runtime via an `av` import, not in its requirements.txt.
# hadolint ignore=DL3003
RUN mkdir -p ${CUSTOM_NODES_DIR} \
 && cd ${CUSTOM_NODES_DIR} \
 && git clone --depth 1 https://github.com/Kosinkadink/ComfyUI-VideoHelperSuite.git \
 && git clone --depth 1 https://github.com/kijai/ComfyUI-WanVideoWrapper.git \
 && git clone --depth 1 https://github.com/kijai/ComfyUI-CogVideoXWrapper.git \
 && git clone --depth 1 https://github.com/city96/ComfyUI-GGUF.git \
 && ${COMFYUI_VENV_PIP} install --no-cache-dir \
        -r ${CUSTOM_NODES_DIR}/ComfyUI-VideoHelperSuite/requirements.txt \
        -r ${CUSTOM_NODES_DIR}/ComfyUI-WanVideoWrapper/requirements.txt \
        -r ${CUSTOM_NODES_DIR}/ComfyUI-CogVideoXWrapper/requirements.txt \
        -r ${CUSTOM_NODES_DIR}/ComfyUI-GGUF/requirements.txt \
 && ${COMFYUI_VENV_PIP} install --no-cache-dir "av>=12,<18"

# Harden ai-dock's default supervisord program set. The upstream image
# starts - by default and with no opt-out env vars - Syncthing (file
# sync, ports 8384/22000), Jupyter, SSHD, the ai-dock Service Portal,
# and up to 4 anonymous Cloudflare quicktunnels. Every one of those
# either opens a listening port or punches an outbound HTTPS tunnel
# that reaches back to ComfyUI, defeating the loopback-only guarantee
# we make in docker-compose.yml. Flip their autostart to false and
# strip supervisord's inet_http_server (0.0.0.0:9001).
RUN for svc in syncthing jupyter serviceportal sshd quicktunnel cloudflared; do \
      f=/etc/supervisor/supervisord/conf.d/$svc.conf; \
      if [ -f "$f" ]; then sed -i 's/^autostart=true/autostart=false/' "$f"; fi; \
    done \
 && sed -i '/\[inet_http_server\]/,/^$/d' /etc/supervisor/supervisord.conf

# Runtime verification happens via scripts/verify_gpu.sh after the
# container starts - the buildkit build sandbox has no GPU devices,
# so asserting sm_120 from `torch.cuda.get_arch_list()` here is
# flaky across backends.
