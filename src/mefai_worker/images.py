"""Image I/O helpers - downloading inputs, hashing outputs.

Isolated from the HTTP and ComfyUI clients so the math is testable with
plain bytes on disk, no network involved.
"""

from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image

# Cap per-input download. A single source frame should never exceed this,
# and letting the VPS feed us arbitrarily large blobs is a DoS vector.
MAX_INPUT_BYTES: int = 25 * 1024 * 1024  # 25 MB

# Upper bound on input resolution. Resizing to this keeps ComfyUI memory
# predictable regardless of what the VPS hands us.
MAX_INPUT_EDGE: int = 2048

# Hard ceiling on the entire download, independent of per-chunk read
# timeouts. Without a wall-clock deadline a hostile origin could drip a
# byte every 59 s and keep a worker busy forever.
DOWNLOAD_TOTAL_TIMEOUT_SEC: float = 60.0


def sha256_file(path: Path) -> str:
    """Return the lowercase hex sha256 of the file at `path`."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    """Return the lowercase hex sha256 of an in-memory byte string."""
    return hashlib.sha256(data).hexdigest()


async def _stream_to_disk(client: httpx.AsyncClient, url: str, dest: Path, max_bytes: int) -> Path:
    total = 0
    with dest.open("wb") as fh:
        async with client.stream("GET", url, follow_redirects=False) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    # Stop before writing the overflowing chunk.
                    msg = f"input image exceeds {max_bytes} bytes"
                    raise ValueError(msg)
                fh.write(chunk)
    return dest


async def download_input(
    client: httpx.AsyncClient,
    url: str,
    dest: Path,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
    total_timeout_sec: float = DOWNLOAD_TOTAL_TIMEOUT_SEC,
) -> Path:
    """Stream an input image to `dest`, enforcing a size cap.

    Wraps the streaming loop in an ``asyncio.wait_for`` so a slow-drip
    origin cannot hold a worker open indefinitely: the per-chunk read
    timeout on the httpx client alone is insufficient if the server
    sends one byte just inside every read window. Redirects are
    explicitly disabled on the streaming request so a hostile URL
    cannot bounce us to a different host or an internal service.

    Raises:
        ValueError: If the response exceeds ``max_bytes``.
        asyncio.TimeoutError: If the total download exceeds
            ``total_timeout_sec``.
    """
    return await asyncio.wait_for(
        _stream_to_disk(client, url, dest, max_bytes),
        timeout=total_timeout_sec,
    )


def normalize_input(path: Path, *, max_edge: int = MAX_INPUT_EDGE) -> Path:
    """Resize to fit within `max_edge` and convert to RGB PNG in place.

    Pillow's `thumbnail` preserves aspect ratio and is a no-op if the
    image is already within bounds.
    """
    with Image.open(path) as src:
        rgb = src.convert("RGB")
        rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buf = BytesIO()
        rgb.save(buf, format="PNG", optimize=True)
    path.write_bytes(buf.getvalue())
    return path
