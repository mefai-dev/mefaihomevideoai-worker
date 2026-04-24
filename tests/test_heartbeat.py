"""Heartbeat task: fire-and-log semantics, clean shutdown."""

from __future__ import annotations

import asyncio

import pytest

from mefai_worker.heartbeat import Heartbeat


class _FakeClient:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, object]] = []
        self.fail = fail

    async def heartbeat(
        self,
        *,
        vram_free_mb: int,
        queue_capacity: int,
        version: str | None = None,
    ) -> None:
        self.calls.append(
            {
                "vram_free_mb": vram_free_mb,
                "queue_capacity": queue_capacity,
                "version": version,
            }
        )
        if self.fail:
            raise RuntimeError("boom")


class _FakeVram:
    def __init__(self, mb: int) -> None:
        self.mb = mb

    async def vram_free_mb(self) -> int:
        return self.mb


@pytest.mark.asyncio
async def test_heartbeat_sends_then_stops() -> None:
    client = _FakeClient()
    hb = Heartbeat(
        client,  # type: ignore[arg-type]
        interval_sec=30,
        queue_capacity=1,
        vram_source=_FakeVram(4096),
        version="0.1.0",
    )
    hb.start()
    await asyncio.sleep(0.05)
    hb.set_job("job-1")
    await asyncio.sleep(0.05)
    await hb.stop()
    assert len(client.calls) >= 1
    assert "job_id" not in client.calls[0]
    assert client.calls[0]["vram_free_mb"] == 4096
    assert client.calls[0]["queue_capacity"] == 1
    assert client.calls[0]["version"] == "0.1.0"


@pytest.mark.asyncio
async def test_heartbeat_swallows_errors() -> None:
    client = _FakeClient(fail=True)
    hb = Heartbeat(
        client,  # type: ignore[arg-type]
        interval_sec=30,
        queue_capacity=1,
    )
    hb.start()
    await asyncio.sleep(0.05)
    await hb.stop()
    assert len(client.calls) >= 1


@pytest.mark.asyncio
async def test_start_is_idempotent() -> None:
    client = _FakeClient()
    hb = Heartbeat(
        client,  # type: ignore[arg-type]
        interval_sec=30,
        queue_capacity=1,
    )
    hb.start()
    hb.start()
    await hb.stop()
