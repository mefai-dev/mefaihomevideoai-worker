"""Image I/O helpers - downloading inputs, hashing outputs.

Isolated from the HTTP and ComfyUI clients so the math is testable with
plain bytes on disk, no network involved.
"""

from __future__ import annotations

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


async def download_input(
    client: httpx.AsyncClient,
    url: str,
    dest: Path,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
) -> Path:
    """Stream an input image to `dest`, enforcing a size cap.

    Raises:
        ValueError: If the response exceeds `max_bytes`.
    """
    total = 0
    with dest.open("wb") as fh:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    # Stop before writing the overflowing chunk.
                    msg = f"input image exceeds {max_bytes} bytes"
                    raise ValueError(msg)
                fh.write(chunk)
    return dest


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
