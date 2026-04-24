"""FFmpeg overlay helper tests.

The heavy lifting is delegated to ffmpeg-the-binary, so these tests
focus on argument shape and fallback behaviour. The real encode is
exercised end-to-end only in the integration smoke test.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mefai_worker import overlay
from mefai_worker.overlay import OverlayError, apply_logo_overlay


def _write_logos(dir_: Path) -> None:
    dir_.mkdir(parents=True, exist_ok=True)
    (dir_ / "BNB.png").write_bytes(b"\x89PNG\r\n\x1a\nBNB")
    (dir_ / "DEFAULT.png").write_bytes(b"\x89PNG\r\n\x1a\nDEFAULT")


def test_resolve_logo_prefers_symbol_specific(tmp_path: Path) -> None:
    _write_logos(tmp_path)
    chosen = overlay._resolve_logo(tmp_path, "bnb")
    assert chosen.name == "BNB.png"


def test_resolve_logo_falls_back_to_default(tmp_path: Path) -> None:
    _write_logos(tmp_path)
    chosen = overlay._resolve_logo(tmp_path, "UNKNOWN")
    assert chosen.name == "DEFAULT.png"


def test_resolve_logo_none_symbol_uses_default(tmp_path: Path) -> None:
    _write_logos(tmp_path)
    chosen = overlay._resolve_logo(tmp_path, None)
    assert chosen.name == "DEFAULT.png"


def test_resolve_logo_raises_when_default_missing(tmp_path: Path) -> None:
    (tmp_path / "BNB.png").write_bytes(b"not-default")
    with pytest.raises(OverlayError):
        overlay._resolve_logo(tmp_path, "ETH")


def test_apply_overlay_raises_when_ffmpeg_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_logos(tmp_path)
    src = tmp_path / "in.mp4"
    src.write_bytes(b"\x00")
    monkeypatch.setattr("mefai_worker.overlay.shutil.which", lambda _: None)
    with pytest.raises(OverlayError, match="ffmpeg not found"):
        apply_logo_overlay(src, token_symbol="BNB", logo_dir=tmp_path)


def test_apply_overlay_invokes_ffmpeg_with_expected_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_logos(tmp_path)
    src = tmp_path / "in.mp4"
    src.write_bytes(b"\x00")

    captured: dict[str, Any] = {}

    def fake_run(cmd: list[str], **kwargs: Any) -> Any:
        captured["cmd"] = cmd
        captured["timeout"] = kwargs.get("timeout")
        # Simulate ffmpeg writing the output file.
        out_path = Path(cmd[-1])
        out_path.write_bytes(b"\x00\x00\x00\x20ftypmp42")

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        return R()

    monkeypatch.setattr(
        "mefai_worker.overlay.shutil.which",
        lambda _: r"C:\Windows\System32\ffmpeg.exe",
    )
    monkeypatch.setattr("mefai_worker.overlay.subprocess.run", fake_run)

    # structlog's PrintLogger writes to stdout; pytest's captured
    # stdout is torn down between lines, producing a spurious
    # I/O-on-closed-file crash. Swap in a silent logger.
    class _Silent:
        def __getattr__(self, _name: str) -> Any:
            return lambda *a, **kw: None

    monkeypatch.setattr(overlay, "log", _Silent())

    result = apply_logo_overlay(
        src, token_symbol="BNB", logo_dir=tmp_path, crf=20, timeout_sec=45
    )
    assert result.name == "in_final.mp4"
    assert result.exists()

    cmd = captured["cmd"]
    assert "-crf" in cmd and "20" in cmd
    assert "-filter_complex" in cmd
    assert "libx264" in cmd
    assert "yuv420p" in cmd
    assert "+faststart" in cmd
    # Inputs: [0] = source video, [1] = logo.
    assert str(src) in cmd
    assert str(tmp_path / "BNB.png") in cmd
    # Timeout plumbed through.
    assert captured["timeout"] == 45
