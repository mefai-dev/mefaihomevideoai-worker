# Home worker setup

Step-by-step for bringing the home PC online as a GPU worker for the
[cloud side](https://github.com/mefai-dev/mefaihomevideoai). The whole
flow should take under an hour on a fresh host, less on a host that
already has Docker.

The stack is designed so that every inbound port on the home network
stays closed. You never open a firewall hole; you never run ngrok or
cloudflared; you never type your public IP into anything. The worker
dials out to the cloud; the cloud never dials home.

## 0. Hardware sanity check

- NVIDIA GPU with `>= 8 GB` VRAM for the video workflows (Wan 2.2 TI2V-5B
  quantized fits in ~7 GB). `>= 12 GB` recommended if you also want the
  CogVideoX fallback.
- 32 GB system RAM recommended; 16 GB is the minimum and will swap on
  the larger workflows.
- `>= 80 GB` free disk for the ComfyUI image layer + model weights.

## 1. Install Docker + NVIDIA Container Toolkit

### Linux (Ubuntu/Debian)

```sh
# Docker Engine (upstream repo, not the distro package)
curl -fsSL https://get.docker.com | sh

# NVIDIA Container Toolkit
distribution=$(. /etc/os-release; echo $ID$VERSION_ID)
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
  | sudo gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
  | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#' \
  | sudo tee /etc/apt/sources.list.d/nvidia-container-toolkit.list

sudo apt-get update
sudo apt-get install -y nvidia-container-toolkit
sudo nvidia-ctk runtime configure --runtime=docker
sudo systemctl restart docker

# Verify.
docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu22.04 nvidia-smi
```

### Windows

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/).
2. In **Settings -> General**, enable "Use the WSL 2 based engine".
3. In **Settings -> Resources -> WSL Integration**, enable your default
   WSL distro.
4. Install a recent NVIDIA Studio or Game Ready driver. Docker Desktop
   exposes the GPU to containers automatically via the NVIDIA
   Container Toolkit bundled with the driver.
5. Run `docker run --rm --gpus all nvidia/cuda:12.8.0-base-ubuntu22.04 nvidia-smi`
   in PowerShell to verify.

## 2. Clone and configure

```sh
git clone https://github.com/mefai-dev/mefaihomevideoai-worker.git
cd mefaihomevideoai-worker

cp .env.example .env
# Edit .env. At minimum set:
#   MEFAI_WORKER_API_BASE    - the cloud API base URL (https:// only)
#   MEFAI_WORKER_WORKER_TOKEN - the bearer token issued by the cloud operator
#   MEFAI_WORKER_WORKER_ID   - any unique string for this host
#   WEB_PASSWORD             - a password for the ComfyUI web UI
#   COMFYUI_IMAGE_DIGEST     - filled by bootstrap on first pull
```

The `.env` file is gitignored. Never commit a populated `.env`; the
`CHANGE_ME` placeholders are what belongs in source control.

## 3. Bring up ComfyUI

```sh
cd infra
docker compose up -d
docker compose logs -f comfyui   # Ctrl-C once you see "starting server"
```

ComfyUI is now reachable at `http://127.0.0.1:8188` (loopback only).
Visit it in a browser and log in with `WEB_USER` / `WEB_PASSWORD`.

## 4. Download model weights

The repo ships ComfyUI workflow JSONs but **not** model weights. You
fetch them from their official upstream:

| Model | Upstream | Place under |
|-------|----------|-------------|
| Wan 2.2 TI2V-5B (primary, text-to-video + image-to-video) | [Wan 2.2 on HuggingFace](https://huggingface.co/Wan-AI) | `infra/models/diffusion_models/` |
| CogVideoX-2B (fallback, reference) | [CogVideoX on HuggingFace](https://huggingface.co/THUDM) | `infra/models/diffusion_models/` |
| SDXL Turbo + Lightning LoRA (image example) | [SDXL Turbo on HuggingFace](https://huggingface.co/stabilityai/sdxl-turbo) | `infra/models/checkpoints/` and `infra/models/loras/` |

Exact filenames referenced by each workflow are listed in the workflow
JSON's `CheckpointLoaderSimple` / `LoraLoader` / `UNETLoader` nodes.

## 5. Smoke test ComfyUI

```sh
./setup/smoke_test.sh
```

This submits a trivial SDXL Turbo prompt to the local ComfyUI over its
API and asserts the history endpoint returns a completed row. If this
fails, fix ComfyUI before you wire up the worker.

## 6. Install and run the worker

```sh
cd ..
python -m venv .venv
# PowerShell:  .venv\Scripts\Activate.ps1
# bash:        source .venv/bin/activate
pip install -e '.[dev]'

python -m mefai_worker
```

Logs stream to stdout as JSON. `Ctrl-C` triggers a clean shutdown
(outstanding job aborts, heartbeat stops, HTTP client closes).

## 7. Promote to an auto-start service

### Windows (NSSM)

Run an elevated PowerShell:

```powershell
# Installs MefaiWorker as a Windows service that starts at boot and
# restarts on crash, with stdout/stderr rotated at 10 MiB.
./setup/install_nssm_service.ps1
```

Check with:

```powershell
Get-Service MefaiWorker
Get-Content ./out/worker.log -Tail 20
```

### Linux (systemd)

Create `/etc/systemd/system/mefai-worker.service`:

```ini
[Unit]
Description=MEFAI home GPU worker
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/mefai-worker
Environment=PATH=/opt/mefai-worker/.venv/bin:/usr/bin:/bin
ExecStart=/opt/mefai-worker/.venv/bin/python -m mefai_worker
Restart=always
RestartSec=5s
StandardOutput=append:/var/log/mefai-worker.log
StandardError=append:/var/log/mefai-worker.err

[Install]
WantedBy=multi-user.target
```

Then:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now mefai-worker
journalctl -u mefai-worker -f
```

## 8. Verification

- `./setup/verify_gpu.sh` - confirms ComfyUI sees the GPU inside the
  container.
- `./setup/heartbeat-watch.ps1` (Windows) - tails the heartbeat event
  stream so you can eyeball that the cloud is receiving them.
- In the cloud-side admin view, the worker id you set in
  `MEFAI_WORKER_WORKER_ID` should appear with a recent heartbeat and
  report `state=idle` when the queue is empty.

## Troubleshooting

- **`docker: Error response from daemon: could not select device driver`** -
  the NVIDIA Container Toolkit is not installed or Docker was not
  restarted after `nvidia-ctk runtime configure`.
- **Worker fails at startup with `VALIDATION_ERROR: api_base must be
  https`** - `.env` has an `http://` URL. The settings validator
  rejects plain HTTP on purpose.
- **ComfyUI responds to `127.0.0.1:8188` but not to LAN IPs** - by
  design. `infra/compose.yml` hard-pins the host publish to loopback.
  Don't change this.
- **RTX 50-series (Blackwell) GPU kernels fail at the first forward
  pass** - the base image ships a CUDA 12.1 torch that has no sm_120
  kernels. The `infra/Dockerfile` layers a CUDA 12.8 torch on top; if
  you removed that layer, add it back.
