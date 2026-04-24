"""Background heartbeat task.

Fire-and-log: heartbeat failures never crash the main loop. The VPS
handles missed heartbeats via its reclaim-stuck timeout, so the worst
case of a single dropped beat is a brief reclaim delay, not a broken
job. Keep this contract - do NOT add `raise` branches here without
updating the main loop's exception policy too.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Protocol

from mefai_worker.client import VpsClient
from mefai_worker.logging import get_logger

log = get_logger(__name__)


class VramSource(Protocol):
    """Any object that can report free VRAM in MiB."""

    async def vram_free_mb(self) -> int: ...


class Heartbeat:
    """Manages a single asyncio task that pings the VPS on a fixed interval."""

    def __init__(
        self,
        client: VpsClient,
        interval_sec: int,
        *,
        queue_capacity: int,
        vram_source: VramSource | None = None,
        version: str | None = None,
    ) -> None:
        self._client = client
        self._interval = interval_sec
        self._queue_capacity = queue_capacity
        self._vram = vram_source
        self._version = version
        # Tracked purely so heartbeat.send_failed log lines carry the
        # active job id for triage; the wire payload does NOT include it.
        self._job_id: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()

    def set_job(self, job_id: str | None) -> None:
        """Switch the heartbeat payload to point at the active job (or None)."""
        self._job_id = job_id

    async def _vram_mb(self) -> int:
        if self._vram is None:
            return 0
        try:
            return await self._vram.vram_free_mb()
        except Exception:
            return 0

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                vram = await self._vram_mb()
                await self._client.heartbeat(
                    vram_free_mb=vram,
                    queue_capacity=self._queue_capacity,
                    version=self._version,
                )
            except Exception as exc:
                log.warning(
                    "heartbeat.send_failed",
                    error=str(exc),
                    job_id=self._job_id,
                )
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._interval)
            except TimeoutError:
                continue

    def start(self) -> None:
        """Kick off the background task. Safe to call once per instance."""
        if self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="mefai-heartbeat")

    async def stop(self) -> None:
        """Signal shutdown and wait for the task to drain."""
        self._stop.set()
        task = self._task
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        self._task = None
