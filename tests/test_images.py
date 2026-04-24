"""Image helpers - hashing, size cap, and normalization."""

from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path

import httpx
import pytest
from PIL import Image

from mefai_worker.images import (
    download_input,
    normalize_input,
    sha256_bytes,
    sha256_file,
)


def test_sha256_bytes_matches_hashlib() -> None:
    data = b"hello world"
    assert sha256_bytes(data) == hashlib.sha256(data).hexdigest()


def test_sha256_file_streams_correctly(tmp_path: Path) -> None:
    path = tmp_path / "f.bin"
    data = b"x" * (1 << 20) + b"tail"
    path.write_bytes(data)
    assert sha256_file(path) == hashlib.sha256(data).hexdigest()


@pytest.mark.asyncio
async def test_download_input_respects_size_cap(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"A" * 2048)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        dest = tmp_path / "input.bin"
        with pytest.raises(ValueError, match="exceeds"):
            await download_input(client, "https://example/a.png", dest, max_bytes=512)


@pytest.mark.asyncio
async def test_download_input_writes_file(tmp_path: Path) -> None:
    payload = b"small-bytes"

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload)

    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        dest = tmp_path / "in.bin"
        await download_input(client, "https://example/a.png", dest)
        assert dest.read_bytes() == payload


def test_normalize_input_caps_resolution(tmp_path: Path) -> None:
    src = tmp_path / "big.png"
    im = Image.new("RGB", (4096, 2048), color=(10, 20, 30))
    buf = BytesIO()
    im.save(buf, format="PNG")
    src.write_bytes(buf.getvalue())

    normalize_input(src, max_edge=1024)

    with Image.open(src) as shrunk:
        assert max(shrunk.size) == 1024
        assert shrunk.mode == "RGB"
