"""HTTPS client for the MEFAI Home Worker VPS job API.

All outbound traffic to `api.example.com` flows through this module. It carries
the three invariants the rest of the daemon assumes:

  * TLS is mandatory (enforced by settings.Settings, this module trusts it).
  * Bearer token goes in the Authorization header - never the URL, never a log.
  * Transient failures retry with tenacity + exponential backoff; permanent
    failures (4xx other than 429) propagate so the loop can skip the job.

Endpoints (as the VPS actually implements them today):

  * GET  /api/mefai/worker/claim
        Worker identity goes in the X-Worker-Id header (canonical);
        the worker_id query param is also sent for belt-and-suspenders.
        Returns a flat job JSON on 200; 204 when the queue is empty.
  * POST /api/mefai/worker/heartbeat
        Body: {worker_id, vram_free_mb, queue_capacity, version?}
        Returns 204.
  * POST /api/mefai/worker/result  (multipart/form-data)
        Video shape (new, canonical):
            job_id, status, duration_ms, media_kind="video",
            variant_index (0..N-1), file_sha256, file (mp4/webm),
            vram_peak_mb?, error_text? (only on status="error").
        Image shape (legacy, still accepted by the VPS):
            job_id, status, duration_ms, image_sha256, image (PNG).
        variant_index==0 is the primary upload and marks the job DONE;
        extra variants append to extra_output_media_ids. Post order is
        not significant on the VPS side - variant 0 may come first or
        last - but convention is primary first.
"""

from __future__ import annotations

from typing import Any

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from mefai_worker.logging import get_logger
from mefai_worker.settings import Settings

log = get_logger(__name__)


class ClaimResult:
    """Lightweight wrapper around the /claim response."""

    __slots__ = ("job", "raw")

    def __init__(self, raw: dict[str, Any] | None) -> None:
        self.raw: dict[str, Any] = raw or {}
        # The VPS returns a flat job payload - the presence of job_id is
        # the signal that there's work to do.
        self.job: dict[str, Any] | None = (
            self.raw if isinstance(self.raw, dict) and self.raw.get("job_id") else None
        )

    @property
    def has_job(self) -> bool:
        return self.job is not None


class VpsClient:
    """Async client for the VPS job API."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client = httpx.AsyncClient(
            base_url=str(settings.api_base).rstrip("/"),
            headers={
                "Authorization": (f"Bearer {settings.worker_token.get_secret_value()}"),
                "User-Agent": f"mefai-worker/{settings.worker_id}",
                "Accept": "application/json",
            },
            timeout=httpx.Timeout(connect=10.0, read=30.0, write=30.0, pool=5.0),
            http2=False,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> VpsClient:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        async for attempt in AsyncRetrying(
            reraise=True,
            stop=stop_after_attempt(5),
            wait=wait_exponential(multiplier=1.0, min=1.0, max=30.0),
            retry=retry_if_exception_type(
                (httpx.TransportError, httpx.HTTPStatusError)
            ),
        ):
            with attempt:
                resp = await self._client.request(method, path, **kwargs)
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    resp.raise_for_status()
                return resp
        # AsyncRetrying always either returns in the loop or raises.
        raise RuntimeError("unreachable")  # pragma: no cover

    async def claim(self) -> ClaimResult:
        """Claim the next job or return an empty ClaimResult."""
        resp = await self._request(
            "GET",
            "/api/mefai/worker/claim",
            headers={"X-Worker-Id": self._settings.worker_id},
            params={"worker_id": self._settings.worker_id},
        )
        if resp.status_code == 204:
            return ClaimResult(None)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, dict):
            return ClaimResult(None)
        return ClaimResult(data)

    async def heartbeat(
        self,
        *,
        vram_free_mb: int,
        queue_capacity: int,
        version: str | None = None,
    ) -> None:
        """Send a heartbeat with worker health metrics.

        `job_id` is intentionally absent from the wire: the VPS
        HeartbeatIn schema doesn't declare it, and while Pydantic v2's
        default extra='ignore' would swallow it quietly, matching the
        canonical shape is cheap and makes the contract readable.
        """
        body: dict[str, Any] = {
            "worker_id": self._settings.worker_id,
            "vram_free_mb": int(vram_free_mb),
            "queue_capacity": int(queue_capacity),
        }
        if version:
            body["version"] = version
        resp = await self._request("POST", "/api/mefai/worker/heartbeat", json=body)
        resp.raise_for_status()

    async def post_result_success(
        self,
        *,
        job_id: str,
        image_path: str,
        image_bytes: bytes,
        image_sha256: str,
        duration_ms: int,
    ) -> None:
        """POST a successful render back to the VPS (multipart)."""
        files = {
            "image": (image_path, image_bytes, "image/png"),
        }
        data = {
            "job_id": job_id,
            "status": "done",
            "duration_ms": str(int(duration_ms)),
            "image_sha256": image_sha256,
        }
        resp = await self._request(
            "POST",
            "/api/mefai/worker/result",
            files=files,
            data=data,
        )
        resp.raise_for_status()

    async def post_result_variant(
        self,
        *,
        job_id: str,
        variant_index: int,
        file_name: str,
        file_bytes: bytes,
        file_sha256: str,
        duration_ms: int,
        media_kind: str = "video",
        content_type: str = "video/mp4",
        vram_peak_mb: int | None = None,
    ) -> None:
        """POST one rendered variant back to the VPS (multipart, video-capable).

        The VPS accepts `file`/`file_sha256`/`media_kind`/`variant_index`
        as the canonical shape for video jobs. Image mode still works via
        `post_result_success` for backward compatibility.
        """
        files = {
            "file": (file_name, file_bytes, content_type),
        }
        data: dict[str, str] = {
            "job_id": job_id,
            "status": "done",
            "duration_ms": str(int(duration_ms)),
            "media_kind": media_kind,
            "variant_index": str(int(variant_index)),
            "file_sha256": file_sha256,
        }
        if vram_peak_mb is not None:
            data["vram_peak_mb"] = str(int(vram_peak_mb))
        resp = await self._request(
            "POST",
            "/api/mefai/worker/result",
            files=files,
            data=data,
        )
        resp.raise_for_status()

    async def post_result_error(
        self,
        *,
        job_id: str,
        duration_ms: int,
        reason: str,
    ) -> None:
        """Report a failed render via the same /result endpoint.

        Sends `error_text` (new schema) plus legacy `image_sha256=0*64`
        so both the video-capable and image-only VPS branches accept the
        payload unchanged.
        """
        log.warning("result.error", job_id=job_id, reason=reason)
        data = {
            "job_id": job_id,
            "status": "error",
            "duration_ms": str(int(duration_ms)),
            "error_text": reason[:500],
            "image_sha256": "0" * 64,
        }
        resp = await self._request(
            "POST",
            "/api/mefai/worker/result",
            data=data,
        )
        # 422 here would mean the schema changed; fail loudly rather than
        # silently retry in a loop.
        resp.raise_for_status()
