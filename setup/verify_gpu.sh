#!/usr/bin/env bash
# Runtime verification that the container has a Blackwell-capable torch
# and that the expected GPU is visible.
#
# Run after `docker compose up -d` and before kicking off any workload.
# Exits non-zero if any precondition fails.

set -euo pipefail

CID="${1:-mefai-comfyui}"

# -i keeps stdin open so the heredoc script is actually delivered to the
# python interpreter. Without it, docker exec closes stdin immediately.
docker exec -i "$CID" /opt/environments/python/comfyui/bin/python - <<'PY'
import json
import sys

import torch

info = {
    "torch_version": torch.__version__,
    "cuda_available": torch.cuda.is_available(),
    "arch_list": torch.cuda.get_arch_list(),
    "device_name": torch.cuda.get_device_name(0) if torch.cuda.is_available() else None,
}
print(json.dumps(info, indent=2))

errs = []
if not info["cuda_available"]:
    errs.append("CUDA is not available inside the container")
if "sm_120" not in info["arch_list"]:
    errs.append(f"sm_120 missing from arch_list: {info['arch_list']}")
if info["device_name"] and "RTX 5070" not in info["device_name"]:
    errs.append(f"unexpected device: {info['device_name']!r}")

if errs:
    for e in errs:
        print(f"ERROR: {e}", file=sys.stderr)
    sys.exit(1)

print("ok: torch + CUDA + sm_120 + RTX 5070 all look right", file=sys.stderr)
PY
