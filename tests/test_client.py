"""VPS client retry + redaction tests using httpx.MockTransport."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
import tenacity

from mefai_worker.client import VpsClient
from mefai_worker.settings import Settings


def _settings(tmp_path: Path) -> Settings:
    env = {
        "MEFAI_WORKER_API_BASE": "https://api.example.com",
        "MEFAI_WORKER_WORKER_TOKEN": "a" * 64,
        "MEFAI_WORKER_WORKER_ID": "test-worker",
        "MEFAI_WORKER_COMFY_URL": "http://127.0.0.1:18188",
        "MEFAI_WORKER_OUTPUT_DIR": str(tmp_path / "out"),
        "MEFAI_WORKER_TEMP_DIR": str(tmp_path / "tmp"),
    }
    for k, v in env.items():
        os.environ[k] = v
    try:
        return Settings()  # type: ignore[call-arg]
    finally:
        for k in env:
            os.environ.pop(k, None)


def _replace_transport(client: VpsClient, handler: Any) -> None:
    """Swap the httpx.AsyncClient's transport for a MockTransport."""
    transport = httpx.MockTransport(handler)
    old = client._client
    client._client = httpx.AsyncClient(
        base_url=str(old.base_url).rstrip("/"),
        headers=old.headers,
        timeout=old.timeout,
        transport=transport,
    )


@pytest.mark.asyncio
async def test_claim_returns_empty_on_204(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        assert request.url.path == "/api/mefai/worker/claim"
        assert request.url.params["worker_id"] == "test-worker"
        assert request.headers["x-worker-id"] == "test-worker"
        assert request.headers["authorization"].startswith("Bearer ")
        return httpx.Response(204)

    _replace_transport(client, handler)
    try:
        result = await client.claim()
        assert result.has_job is False
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_claim_returns_job(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "job_id": "abc123",
                "motion_preset": "BULL_RUN",
                "prompt": "a bull",
                "token_symbol": "BNB",
            },
        )

    _replace_transport(client, handler)
    try:
        result = await client.claim()
        assert result.has_job is True
        assert result.job is not None
        assert result.job["job_id"] == "abc123"
        assert result.job["motion_preset"] == "BULL_RUN"
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_retries_on_transient_5xx(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)

    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503)
        return httpx.Response(204)

    _replace_transport(client, handler)
    try:
        orig_sleep = tenacity.nap.sleep
        tenacity.nap.sleep = lambda _s: None  # type: ignore[assignment]
        try:
            result = await client.claim()
        finally:
            tenacity.nap.sleep = orig_sleep  # type: ignore[assignment]
        assert result.has_job is False
        assert calls["n"] == 3
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_no_retry_on_400(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)

    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, json={"error": "bad-request"})

    _replace_transport(client, handler)
    try:
        with pytest.raises(httpx.HTTPStatusError):
            await client.claim()
        assert calls["n"] == 1
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_post_result_success_is_multipart(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)

    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(200, json={"ok": True})

    _replace_transport(client, handler)
    try:
        await client.post_result_success(
            job_id="job-1",
            image_path="job-1.png",
            image_bytes=b"\x89PNG\r\n\x1a\n",
            image_sha256="deadbeef",
            duration_ms=1234,
        )
    finally:
        await client.aclose()

    assert "multipart/form-data" in captured["content_type"]
    body = captured["body"]
    assert b"job-1" in body
    assert b"deadbeef" in body
    assert b"done" in body
    assert b"1234" in body


@pytest.mark.asyncio
async def test_heartbeat_includes_vram_and_queue(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(204)

    _replace_transport(client, handler)
    try:
        await client.heartbeat(vram_free_mb=4096, queue_capacity=1, version="0.1.0")
    finally:
        await client.aclose()

    assert captured["path"] == "/api/mefai/worker/heartbeat"
    assert captured["body"] == {
        "worker_id": "test-worker",
        "vram_free_mb": 4096,
        "queue_capacity": 1,
        "version": "0.1.0",
    }
    assert "job_id" not in captured["body"]


@pytest.mark.asyncio
async def test_post_result_error_uses_same_endpoint(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(200, json={"ok": True})

    _replace_transport(client, handler)
    try:
        await client.post_result_error(job_id="job-x", duration_ms=500, reason="boom")
    finally:
        await client.aclose()

    assert captured["path"] == "/api/mefai/worker/result"
    assert b"error" in captured["body"]
    assert b"job-x" in captured["body"]
    # New schema carries error_text so the VPS can surface a reason.
    assert b"error_text" in captured["body"]
    assert b"boom" in captured["body"]


@pytest.mark.asyncio
async def test_post_result_variant_video_shape(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    client = VpsClient(settings)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["content_type"] = request.headers.get("content-type", "")
        captured["body"] = request.content
        return httpx.Response(200, json={"ok": True})

    _replace_transport(client, handler)
    try:
        await client.post_result_variant(
            job_id="job-v1",
            variant_index=0,
            file_name="job-v1_v0.mp4",
            file_bytes=b"\x00\x00\x00\x20ftypmp42",
            file_sha256="cafebabe",
            duration_ms=8200,
            media_kind="video",
            content_type="video/mp4",
            vram_peak_mb=7123,
        )
    finally:
        await client.aclose()

    assert captured["path"] == "/api/mefai/worker/result"
    assert "multipart/form-data" in captured["content_type"]
    body = captured["body"]
    # New canonical fields MUST be on the wire, not the legacy ones.
    assert b"media_kind" in body
    assert b"video" in body
    assert b"variant_index" in body
    assert b"file_sha256" in body
    assert b"cafebabe" in body
    assert b"vram_peak_mb" in body
    assert b"7123" in body
    # File part name is `file`, not `image`.
    assert b'name="file"' in body
    assert b'name="image"' not in body
