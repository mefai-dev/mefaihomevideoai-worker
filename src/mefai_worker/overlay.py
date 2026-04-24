"""FFmpeg-based post-render overlay for token-branded video output.

Takes the raw mp4 coming out of ComfyUI and composites a small token
logo (bottom-right, 85% alpha, 200 ms fade-in) before the worker
uploads it. Re-encodes with libx264 CRF 18 so the overlay is baked in
and the file is shippable to the VPS in one shot.

The helper is intentionally subprocess-only (no Python video libs) so
it composes the same way a human would run ffmpeg at a shell - easy to
reproduce locally and debug with a flag flip.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from mefai_worker.logging import get_logger

log = get_logger(__name__)

# Hard ceiling on one ffmpeg invocation. The encode itself runs in ~2-5 s
# for a 3 s 480x832 clip on this box; 60 s is an emergency bail-out.
OVERLAY_TIMEOUT_SEC: int = 60

# Token symbols that make it into a filename must look like a token
# symbol. Rejecting anything else keeps a malicious VPS payload from
# nudging `logo_dir / f"{symbol}.png"` out of the configured logo
# directory via `../` traversal.
_VALID_TOKEN_SYMBOL = re.compile(r"^[A-Za-z0-9]{1,16}$")

# Default filter: scale logo to 96px wide, 85% alpha, bottom-right with
# 24px padding, fade-in 0.2 s -> 5 s visible window. `enable=between` uses
# clock time inside the clip so it works regardless of video length.
_FILTER_COMPLEX: str = (
    "[1:v]scale=96:-1,format=rgba,colorchannelmixer=aa=0.85[logo];"
    "[0:v][logo]overlay=W-w-24:H-h-24:enable='between(t,0.2,12)'[out]"
)


class OverlayError(RuntimeError):
    """Raised when ffmpeg exits non-zero or cannot be located."""


def _resolve_logo(logo_dir: Path, token_symbol: str | None) -> Path:
    """Return the PNG for `token_symbol` or DEFAULT.png as a fallback.

    Symbols are upper-cased before lookup so the VPS can ship either
    "bnb" or "BNB" and hit the same file. Any symbol that does not
    match ``[A-Za-z0-9]{1,16}`` is ignored and DEFAULT.png is served
    instead, so a hostile value like ``../../etc/passwd`` cannot nudge
    the path outside of ``logo_dir``.
    """
    if token_symbol and _VALID_TOKEN_SYMBOL.match(token_symbol):
        specific = logo_dir / f"{token_symbol.upper()}.png"
        if specific.is_file():
            return specific
    default = logo_dir / "DEFAULT.png"
    if not default.is_file():
        raise OverlayError(
            f"no logo found for {token_symbol!r} and DEFAULT.png is missing under {logo_dir}"
        )
    return default


def apply_logo_overlay(
    input_video: Path,
    *,
    token_symbol: str | None,
    logo_dir: Path,
    crf: int = 18,
    timeout_sec: int = OVERLAY_TIMEOUT_SEC,
) -> Path:
    """Re-encode `input_video` with the token logo composited in.

    Returns the path to the new mp4 (same parent as the input, with
    `_final.mp4` suffix). Raises `OverlayError` on any non-zero ffmpeg
    exit or missing binary.
    """
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise OverlayError("ffmpeg not found on PATH")

    logo = _resolve_logo(logo_dir, token_symbol)
    output = input_video.with_name(input_video.stem + "_final.mp4")

    cmd = [
        ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(input_video),
        "-i",
        str(logo),
        "-filter_complex",
        _FILTER_COMPLEX,
        "-map",
        "[out]",
        "-map",
        "0:a?",
        "-c:v",
        "libx264",
        "-crf",
        str(int(crf)),
        "-preset",
        "veryfast",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(output),
    ]

    log.info(
        "overlay.start",
        input=str(input_video),
        output=str(output),
        logo=str(logo),
        crf=crf,
    )
    try:
        subprocess.run(
            cmd,
            check=True,
            timeout=timeout_sec,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        # Surface the ffmpeg stderr tail for log-based debugging.
        tail = (exc.stderr or "").strip().splitlines()[-5:]
        raise OverlayError(f"ffmpeg failed with rc={exc.returncode}: {' | '.join(tail)}") from exc
    except subprocess.TimeoutExpired as exc:
        raise OverlayError(f"ffmpeg overlay exceeded {timeout_sec}s on {input_video}") from exc
    log.info("overlay.done", output=str(output), size=output.stat().st_size)
    return output
