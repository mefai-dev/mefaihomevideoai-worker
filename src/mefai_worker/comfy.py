"""Client for the local ComfyUI instance and the workflow-patch helper.

The worker owns one canonical workflow graph (workflows/sdxl_turbo_lightning.json)
and patches it per job - positive/negative prompts, seed, and resolution
are the only fields we touch. Every other node is left as authored so
the output is reproducible from the JSON alone.
"""

from __future__ import annotations

import asyncio
import copy
import json
import uuid
from pathlib import Path
from typing import Any

import httpx

from mefai_worker.logging import get_logger

log = get_logger(__name__)

# Node IDs in the canonical workflow. Keep in sync with
# worker/workflows/sdxl_turbo_lightning.json.
NODE_POSITIVE: str = "6"
NODE_NEGATIVE: str = "7"
NODE_KSAMPLER: str = "3"
NODE_EMPTY_LATENT: str = "5"


class ComfyError(RuntimeError):
    """Raised when ComfyUI returns a bad status or a malformed payload."""


class ComfyClient:
    """Thin async wrapper around the ComfyUI HTTP API.

    Lives for the process lifetime; reuses a single `httpx.AsyncClient`
    so keep-alive works and DNS resolution happens once.
    """

    def __init__(
        self,
        base_url: str,
        *,
        auth: tuple[str, str] | None = None,
        poll_interval_sec: float = 0.5,
        max_wait_sec: float = 600.0,
    ) -> None:
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(
            base_url=self._base,
            auth=auth,
            timeout=httpx.Timeout(30.0, read=60.0),
        )
        self._poll = poll_interval_sec
        self._max_wait = max_wait_sec

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> ComfyClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def system_stats(self) -> dict[str, Any]:
        """Return `/system_stats` payload. Used by the readiness probe."""
        resp = await self._client.get("/system_stats")
        resp.raise_for_status()
        data: dict[str, Any] = resp.json()
        return data

    async def vram_free_mb(self) -> int:
        """Best-effort free VRAM reading in MiB.

        Returns 0 if ComfyUI does not report a device. The VPS only needs
        this for workload scheduling heuristics; a stale or missing value
        never breaks correctness.
        """
        try:
            stats = await self.system_stats()
        except Exception:
            return 0
        devices = stats.get("devices")
        if isinstance(devices, list) and devices:
            free = devices[0].get("vram_free")
            if isinstance(free, int | float):
                return int(free // (1024 * 1024))
        return 0

    async def submit(self, workflow: dict[str, Any]) -> str:
        """POST a workflow to /prompt and return the prompt_id."""
        client_id = uuid.uuid4().hex
        payload = {"prompt": workflow, "client_id": client_id}
        resp = await self._client.post("/prompt", json=payload)
        if resp.status_code >= 400:
            raise ComfyError(f"/prompt returned {resp.status_code}: {resp.text[:200]}")
        body = resp.json()
        prompt_id = body.get("prompt_id")
        if not isinstance(prompt_id, str):
            raise ComfyError(f"missing prompt_id in /prompt response: {body!r}")
        return prompt_id

    async def wait_for_completion(self, prompt_id: str) -> dict[str, Any]:
        """Poll /history until the prompt's entry shows up, then return it.

        Raises:
            TimeoutError: If the prompt does not land in history before
                `max_wait_sec`.
            ComfyError: If the history entry reports a failure.
        """
        deadline = asyncio.get_running_loop().time() + self._max_wait
        while True:
            resp = await self._client.get(f"/history/{prompt_id}")
            if resp.status_code == 200:
                body = resp.json()
                entry = body.get(prompt_id)
                if isinstance(entry, dict):
                    status = entry.get("status", {})
                    if status.get("completed") is True:
                        return entry
                    if status.get("status_str") == "error":
                        raise ComfyError(
                            f"ComfyUI reported failure for {prompt_id}: " f"{status!r}"
                        )
            if asyncio.get_running_loop().time() > deadline:
                raise TimeoutError(
                    f"ComfyUI prompt {prompt_id} did not complete within "
                    f"{self._max_wait}s"
                )
            await asyncio.sleep(self._poll)

    async def upload_image(self, path: Path, name: str) -> str:
        """Upload a local image file to ComfyUI's input directory.

        Uses the core `POST /upload/image` endpoint so no host->container
        bind mount on `/opt/ComfyUI/input` is required. Files land under
        the name ComfyUI echoes back, which is what subsequent LoadImage
        nodes consume.

        Args:
            path: Local file to stream.
            name: Requested filename in the input dir. ComfyUI may rename
                it (adding a suffix if a clash exists); trust the echoed
                `name` over the requested one.

        Returns:
            The filename as recorded by ComfyUI - ready to drop into a
            LoadImage node's `image` input.
        """
        with path.open("rb") as fh:
            files = {"image": (name, fh, "image/png")}
            data = {"overwrite": "true", "type": "input"}
            resp = await self._client.post("/upload/image", files=files, data=data)
        if resp.status_code >= 400:
            raise ComfyError(
                f"/upload/image returned {resp.status_code}: {resp.text[:200]}"
            )
        body = resp.json()
        echoed = body.get("name")
        if not isinstance(echoed, str) or not echoed:
            raise ComfyError(f"missing name in /upload/image response: {body!r}")
        return echoed

    async def fetch_output(
        self,
        *,
        filename: str,
        subfolder: str,
        folder_type: str,
    ) -> bytes:
        """GET /view for a rendered image and return the raw bytes."""
        params = {
            "filename": filename,
            "subfolder": subfolder,
            "type": folder_type,
        }
        resp = await self._client.get("/view", params=params)
        resp.raise_for_status()
        content: bytes = resp.content
        return content


def load_workflow_template(path: Path) -> dict[str, Any]:
    """Read the canonical workflow JSON from disk."""
    with path.open("r", encoding="utf-8") as fh:
        data: dict[str, Any] = json.load(fh)
    return data


def patch_workflow(
    template: dict[str, Any],
    *,
    positive: str,
    negative: str,
    seed: int,
    width: int,
    height: int,
    steps: int | None = None,
    cfg: float | None = None,
) -> dict[str, Any]:
    """Return a deep copy of `template` with per-job fields substituted.

    Only the fields the VPS is allowed to influence are touched. The
    sampler, scheduler, checkpoint, and LoRA choices stay pinned to
    whatever the template declares.
    """
    wf = copy.deepcopy(template)

    pos_node = wf.get(NODE_POSITIVE)
    neg_node = wf.get(NODE_NEGATIVE)
    k_node = wf.get(NODE_KSAMPLER)
    latent_node = wf.get(NODE_EMPTY_LATENT)

    if not (pos_node and neg_node and k_node and latent_node):
        missing = [
            n
            for n, v in (
                (NODE_POSITIVE, pos_node),
                (NODE_NEGATIVE, neg_node),
                (NODE_KSAMPLER, k_node),
                (NODE_EMPTY_LATENT, latent_node),
            )
            if not v
        ]
        raise ComfyError(f"workflow template missing nodes: {missing}")

    pos_node["inputs"]["text"] = positive
    neg_node["inputs"]["text"] = negative
    k_node["inputs"]["seed"] = int(seed)
    if steps is not None:
        k_node["inputs"]["steps"] = int(steps)
    if cfg is not None:
        k_node["inputs"]["cfg"] = float(cfg)
    latent_node["inputs"]["width"] = int(width)
    latent_node["inputs"]["height"] = int(height)

    return wf


def extract_output_refs(history_entry: dict[str, Any]) -> list[dict[str, str]]:
    """Pull (filename, subfolder, type) triples out of a /history entry.

    Inspects `images`, `gifs`, and `videos` arrays. VHS_VideoCombine
    emits under `gifs` (even when the container is mp4/webm - the array
    name is a historical quirk of the node). Raw SaveImage emits under
    `images`. Some future video nodes use `videos`; covered for safety.
    """
    outputs = history_entry.get("outputs") or {}
    refs: list[dict[str, str]] = []
    for node_out in outputs.values():
        if not isinstance(node_out, dict):
            continue
        for key in ("images", "gifs", "videos"):
            for item in node_out.get(key) or []:
                if not isinstance(item, dict):
                    continue
                filename = item.get("filename")
                subfolder = item.get("subfolder", "")
                folder_type = item.get("type", "output")
                if isinstance(filename, str):
                    refs.append(
                        {
                            "filename": filename,
                            "subfolder": (
                                subfolder if isinstance(subfolder, str) else ""
                            ),
                            "type": (
                                folder_type
                                if isinstance(folder_type, str)
                                else "output"
                            ),
                        }
                    )
    return refs
