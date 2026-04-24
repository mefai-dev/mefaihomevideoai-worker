#!/usr/bin/env bash
#
# Bootstrap the local environment for Linux hosts.
#
# What it does:
#   1. Copies .env.example to .env (if .env does not already exist).
#   2. Generates a 32-byte base64 password for WEB_PASSWORD, if empty.
#   3. Pulls the ComfyUI image and pins its digest into COMFYUI_IMAGE_DIGEST.
#   4. Locks .env down to the current user via chmod.
#
# Never prints secret values. Re-running is safe.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${REPO_ROOT}/.env"
ENV_EXAMPLE="${REPO_ROOT}/.env.example"

if [ ! -f "${ENV_EXAMPLE}" ]; then
  echo "error: ${ENV_EXAMPLE} not found" >&2
  exit 1
fi

if [ ! -f "${ENV_FILE}" ]; then
  cp "${ENV_EXAMPLE}" "${ENV_FILE}"
  echo "created .env from .env.example"
fi

get_env_value() {
  local key="$1"
  awk -F= -v k="^${key}$" '$1 ~ k { sub(/^[^=]+=/, ""); print; exit }' "${ENV_FILE}"
}

set_env_value() {
  local key="$1"
  local value="$2"
  local tmp
  tmp="$(mktemp)"
  local replaced=0
  while IFS= read -r line || [ -n "${line}" ]; do
    if [[ "${line}" =~ ^${key}= ]]; then
      echo "${key}=${value}" >> "${tmp}"
      replaced=1
    else
      echo "${line}" >> "${tmp}"
    fi
  done < "${ENV_FILE}"
  if [ "${replaced}" -eq 0 ]; then
    echo "${key}=${value}" >> "${tmp}"
  fi
  mv "${tmp}" "${ENV_FILE}"
}

# --- Generate WEB_PASSWORD if empty ---
if [ -z "$(get_env_value WEB_PASSWORD)" ]; then
  if ! command -v openssl >/dev/null 2>&1; then
    echo "error: openssl not found on PATH" >&2
    exit 1
  fi
  generated="$(openssl rand -base64 32 | tr -d '\n')"
  set_env_value WEB_PASSWORD "${generated}"
  echo "generated WEB_PASSWORD, see .env"
  unset generated
else
  echo "WEB_PASSWORD already set, left alone"
fi

# --- Pin the ComfyUI image digest ---
image="$(get_env_value COMFYUI_IMAGE)"
digest="$(get_env_value COMFYUI_IMAGE_DIGEST)"

if [ -z "${image}" ]; then
  echo "error: COMFYUI_IMAGE is empty; set it in .env and re-run." >&2
  exit 1
fi

if [ -z "${digest}" ]; then
  if ! command -v docker >/dev/null 2>&1; then
    echo "error: docker CLI not on PATH." >&2
    exit 1
  fi
  echo "pulling ${image}:latest ..."
  docker pull "${image}:latest" >/dev/null

  repo_digest="$(docker inspect --format '{{index .RepoDigests 0}}' "${image}:latest")"
  if [[ ! "${repo_digest}" =~ @sha256:[0-9a-f]{64}$ ]]; then
    echo "error: could not read a sha256 digest from docker inspect: ${repo_digest}" >&2
    exit 1
  fi
  digest="${repo_digest##*@}"
  set_env_value COMFYUI_IMAGE_DIGEST "${digest}"
  echo "pinned COMFYUI_IMAGE_DIGEST=${digest}"
else
  echo "COMFYUI_IMAGE_DIGEST already set, left alone"
fi

# --- Lock .env down ---
chmod 0600 "${ENV_FILE}"
echo ".env permissions restricted to the current user"

echo "bootstrap complete"
