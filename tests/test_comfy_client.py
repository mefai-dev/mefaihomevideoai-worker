"""ComfyClient network paths - submit, poll, fetch."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from mefai_worker.comfy import ComfyClient, ComfyError


def _mock_client(handler: Any) -> ComfyClient:
    c = ComfyClient("http://127.0.0.1:8188", poll_interval_sec=0.01)
    transport = httpx.MockTransport(handler)
    c._client = httpx.AsyncClient(base_url="http://127.0.0.1:8188", transport=transport)
    return c


@pytest.mark.asyncio
async def test_submit_returns_prompt_id() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/prompt"
        return httpx.Response(200, json={"prompt_id": "p-1"})

    c = _mock_client(handler)
    try:
        assert await c.submit({"1": {"class_type": "x", "inputs": {}}}) == "p-1"
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_submit_raises_on_4xx() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="bad")

    c = _mock_client(handler)
    try:
        with pytest.raises(ComfyError):
            await c.submit({})
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_submit_raises_on_missing_prompt_id() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    c = _mock_client(handler)
    try:
        with pytest.raises(ComfyError):
            await c.submit({})
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_wait_for_completion_success() -> None:
    calls = {"n": 0}

    def handler(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 2:
            return httpx.Response(200, json={})
        return httpx.Response(
            200,
            json={"p-1": {"status": {"completed": True}, "outputs": {}}},
        )

    c = _mock_client(handler)
    try:
        entry = await c.wait_for_completion("p-1")
        assert entry["status"]["completed"] is True
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_wait_for_completion_error() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"p-1": {"status": {"status_str": "error"}}},
        )

    c = _mock_client(handler)
    try:
        with pytest.raises(ComfyError):
            await c.wait_for_completion("p-1")
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_wait_for_completion_timeout() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={})

    c = ComfyClient(
        "http://127.0.0.1:8188",
        poll_interval_sec=0.01,
        max_wait_sec=0.05,
    )
    c._client = httpx.AsyncClient(
        base_url="http://127.0.0.1:8188",
        transport=httpx.MockTransport(handler),
    )
    try:
        with pytest.raises(TimeoutError):
            await c.wait_for_completion("p-1")
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_fetch_output_returns_bytes() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/view"
        return httpx.Response(200, content=b"\x89PNG")

    c = _mock_client(handler)
    try:
        data = await c.fetch_output(
            filename="out.png", subfolder="", folder_type="output"
        )
        assert data == b"\x89PNG"
    finally:
        await c.aclose()


@pytest.mark.asyncio
async def test_system_stats_roundtrip() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"system": {"os": "linux"}})

    c = _mock_client(handler)
    try:
        stats = await c.system_stats()
        assert stats["system"]["os"] == "linux"
    finally:
        await c.aclose()
