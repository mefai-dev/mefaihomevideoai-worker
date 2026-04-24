#!/usr/bin/env bash
# Run the smoke-test workflow twice against ComfyUI and report cold/warm/VRAM.
#
# Runs entirely through `docker exec` so the API never needs to be exposed
# on the host. Assumes:
#   - mefai-comfyui is up and healthy
#   - raw ComfyUI is listening on 127.0.0.1:18188 inside the container
#   - workflows/smoke_test.json exists next to this script's repo root
#
# Outputs three numbers per run: wall seconds, frontend-reported seconds,
# and peak VRAM used (bytes). The generated PNG lands in output/ via
# the bind mount.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORKFLOW="${REPO_ROOT}/workflows/smoke_test.json"
CID="mefai-comfyui"
API="http://127.0.0.1:18188"

if [[ ! -f "$WORKFLOW" ]]; then
  echo "missing workflow: $WORKFLOW" >&2
  exit 1
fi

build_payload() {
  # Inject a distinct seed for each run so ComfyUI's execution cache
  # cannot short-circuit subsequent runs and return a cached image.
  local seed="$1"
  cat "$WORKFLOW" | python -c "
import json, sys
wf = json.load(sys.stdin)
wf['3']['inputs']['seed'] = int('$seed')
print(json.dumps({'prompt': wf}))
"
}

run_one() {
  local label="$1" seed="$2"
  local vram_before vram_total prompt_id start end wall peak_used status payload
  payload=$(build_payload "$seed")

  vram_total=$(docker exec "$CID" curl -fsS "$API/system_stats" \
    | python -c 'import json,sys; print(json.load(sys.stdin)["devices"][0]["vram_total"])')
  vram_before=$(docker exec "$CID" curl -fsS "$API/system_stats" \
    | python -c 'import json,sys; d=json.load(sys.stdin)["devices"][0]; print(d["vram_total"]-d["vram_free"])')

  start=$(date +%s.%N)
  prompt_id=$(printf '%s' "$payload" \
    | docker exec -i "$CID" curl -fsS -H 'Content-Type: application/json' \
        --data-binary @- "$API/prompt" \
    | python -c 'import json,sys; print(json.load(sys.stdin)["prompt_id"])')
  echo "[$label] prompt_id=$prompt_id"

  peak_used=$vram_before
  while true; do
    # Poll VRAM mid-flight to catch the peak.
    local cur
    cur=$(docker exec "$CID" curl -fsS "$API/system_stats" \
      | python -c 'import json,sys; d=json.load(sys.stdin)["devices"][0]; print(d["vram_total"]-d["vram_free"])' 2>/dev/null || echo 0)
    if [[ -n "$cur" && "$cur" -gt "$peak_used" ]]; then
      peak_used=$cur
    fi

    status=$(docker exec "$CID" curl -fsS "$API/history/$prompt_id" \
      | python -c "
import json, sys
h = json.load(sys.stdin)
e = h.get('$prompt_id')
if not e:
    print('pending')
else:
    s = e.get('status', {})
    if s.get('completed'):
        print('completed')
    elif s.get('status_str') == 'error':
        print('error')
    else:
        print(s.get('status_str','running'))
" 2>/dev/null || echo pending)

    if [[ "$status" == "completed" ]]; then
      break
    fi
    if [[ "$status" == "error" ]]; then
      echo "[$label] ComfyUI reported error" >&2
      docker exec "$CID" curl -fsS "$API/history/$prompt_id"
      exit 2
    fi
    sleep 0.25
  done
  end=$(date +%s.%N)

  wall=$(python -c "print(f'{$end-$start:.3f}')")
  echo "[$label] wall_s=$wall"
  echo "[$label] vram_total_bytes=$vram_total"
  echo "[$label] vram_before_bytes=$vram_before"
  echo "[$label] vram_peak_used_bytes=$peak_used"
}

echo "--- COLD RUN ---"
run_one cold 42
echo
echo "--- WARM RUN ---"
run_one warm 4242
echo
echo "done. outputs in ${REPO_ROOT}/output/"
