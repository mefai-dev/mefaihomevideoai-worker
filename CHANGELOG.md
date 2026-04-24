# Changelog

All notable changes to this project are documented here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] — 2026-04-24

Initial public release of the home-side GPU worker for the MEFAI
image-to-video pipeline.

### Added
- Outbound-only polling daemon · claims jobs from a cloud queue via
  HTTPS Bearer, never opens an inbound port on the home network.
- Pinned ComfyUI stack under `infra/` · `compose.yml` hard-binds the
  container publish to `127.0.0.1` so a forgotten firewall rule cannot
  expose ComfyUI to the LAN, and `Dockerfile` layers a Blackwell-capable
  torch 2.11 + cu128 on top of the base image.
- Ships ComfyUI workflow graphs in-tree (`workflows/`) · Wan 2.2 TI2V-5B,
  Wan 2.2 I2V, SDXL Turbo + Lightning, CogVideoX-2B reference.
- Workflow JSON is patched declaratively at claim time (pinned node ids
  for prompt, seed, resolution, input image URL) rather than constructed
  dynamically, so the graph shape stays reviewable in source control.
- Idempotent result upload · every job carries a server-side id and the
  final `POST /worker/result` is safe to retry on transient network
  failure without duplicating artifacts.
- Heartbeat-based liveness · background task pings the cloud every 30 s
  and surfaces free VRAM so the cloud watchdog can reclaim stuck jobs.
- Bearer token redaction processor (`structlog`) · walks every log
  record (dict / list / tuple / str) and scrubs any substring matching
  the configured secret, including URL query strings.
- Input image download hardened · 25 MiB size cap, overall `asyncio`
  timeout against slow-loris, explicit `follow_redirects=False`.
- FFmpeg overlay step · subprocess invocation in list form only (no
  shell), `token_symbol` validated against an alphanumeric charset so a
  hostile symbol cannot escape out of the logo directory.
- Operator onboarding · scripted NSSM installer for Windows (auto-start,
  10 MiB log rotation, restart-on-crash) plus a systemd example for
  Linux, both documented in `setup/SETUP.md`.
- CI · `ruff`, `mypy --strict`, `pytest --cov` gated at 70%, and
  `gitleaks` secret scan on every push / PR.
- Dependabot watches pip (weekly), GitHub Actions (monthly), and the
  ComfyUI base image in `/infra` (weekly).
- `SECURITY.md` private disclosure policy.

### Notes
- Model weights (Wan 2.2 TI2V-5B, CogVideoX-2B, SDXL Turbo, SDXL
  Lightning LoRA) are **not** distributed by this repo; each upstream
  publisher carries its own license. `setup/SETUP.md` points at the
  official downloads.

[0.1.0]: https://github.com/mefai-dev/mefaihomevideoai-worker/releases/tag/v0.1.0
