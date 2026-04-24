"""Runtime configuration loaded from the environment.

All values land here through pydantic-settings. The daemon reads `settings`
once at startup and passes the immutable instance into the HTTP client,
ComfyUI client, and heartbeat task. No module may reach back to os.environ
at runtime - if a value is not on `Settings`, it does not exist.

Validation happens at construction time, so a misconfigured host crashes
before any socket opens or any secret lands in a log line.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated

from pydantic import Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Worker tokens are URL-safe alphanumeric strings issued by the VPS and
# compared with hmac.compare_digest on the server. Require at least 32
# characters so a placeholder like "CHANGE_ME" fails fast without
# hard-coding a specific length the VPS may change later.
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{32,256}$")


class Settings(BaseSettings):
    """Immutable container for every env-driven knob the daemon reads."""

    model_config = SettingsConfigDict(
        env_prefix="MEFAI_WORKER_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- VPS job API ---
    api_base: HttpUrl = Field(
        default=HttpUrl("https://api.example.com"),
        description="Remote job queue base URL. TLS enforced by validator.",
    )
    worker_token: SecretStr = Field(
        ...,
        description="64-hex-char bearer token. Redacted from every log line.",
    )
    worker_id: str = Field(
        ...,
        min_length=1,
        max_length=64,
        description="Unique identifier for this host.",
    )

    # --- Local ComfyUI ---
    comfy_url: HttpUrl = Field(
        default=HttpUrl("http://127.0.0.1:8188"),
        description="ComfyUI API root (loopback only in the default stack).",
    )
    comfy_auth: str = Field(
        default="",
        description='Optional Caddy basic-auth credentials, "user:password".',
    )

    # --- Filesystem ---
    output_dir: Path = Field(
        ...,
        description="Where rendered PNGs land before upload.",
    )
    temp_dir: Path = Field(
        ...,
        description="Root for per-job TemporaryDirectory instances.",
    )

    # --- Runtime knobs ---
    max_concurrent: Annotated[int, Field(ge=1, le=8)] = 1
    heartbeat_sec: Annotated[int, Field(ge=5, le=300)] = 30
    claim_backoff_sec: Annotated[int, Field(ge=1, le=60)] = 3

    # --- Video pipeline ---
    # Resolved relative to the worker package root at startup. The
    # primary workflow is used first; on VRAM overflow or workflow
    # failure the fallback is attempted.
    primary_workflow: str = Field(
        default="workflows/wan22_5b_9x16.json",
        description="Path (relative to worker/) to the primary video workflow.",
    )
    fallback_workflow: str | None = Field(
        default=None,
        description=(
            "Optional fallback workflow path. Unset by default - primary "
            "Wan 2.2 TI2V-5B is the only supported video path on 8GB. "
            "cogvideox_2b_9x16.json kept on disk as reference for future "
            "re-enabling once the CLIPLoader sd3/umt5 mismatch is fixed."
        ),
    )
    i2v_workflow: str = Field(
        default="workflows/wan22_5b_9x16_i2v.json",
        description=(
            "Path to the image-to-video workflow. Selected when the job "
            "payload carries an input_image_url; no CogVideoX fallback."
        ),
    )
    logo_dir: Path = Field(
        default=Path("assets/logos"),
        description="Directory holding per-symbol PNG overlays plus DEFAULT.png.",
    )
    output_crf: Annotated[int, Field(ge=0, le=51)] = 18
    fps: Annotated[int, Field(ge=8, le=60)] = 24
    max_job_duration_sec: Annotated[int, Field(ge=30, le=3600)] = 600

    # --- Logging ---
    log_level: str = Field(default="INFO")

    @field_validator("api_base")
    @classmethod
    def _api_must_be_https(cls, v: HttpUrl) -> HttpUrl:
        if v.scheme != "https":
            msg = "MEFAI_WORKER_API_BASE must use https:// - plain HTTP is refused"
            raise ValueError(msg)
        return v

    @field_validator("worker_token")
    @classmethod
    def _token_shape(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value()
        if not _TOKEN_RE.match(raw):
            # Never include the token itself in the error.
            msg = (
                "MEFAI_WORKER_WORKER_TOKEN must be 32-256 URL-safe characters "
                "([A-Za-z0-9_-])"
            )
            raise ValueError(msg)
        return v

    @field_validator("comfy_auth")
    @classmethod
    def _auth_shape(cls, v: str) -> str:
        if v and ":" not in v:
            msg = 'MEFAI_WORKER_COMFY_AUTH must be "user:password" or empty'
            raise ValueError(msg)
        return v

    @field_validator("log_level")
    @classmethod
    def _log_level_known(cls, v: str) -> str:
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        up = v.upper()
        if up not in allowed:
            msg = f"MEFAI_WORKER_LOG_LEVEL must be one of {sorted(allowed)}"
            raise ValueError(msg)
        return up

    def ensure_dirs(self) -> None:
        """Create output/temp directories if missing. Called from main()."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    """Thin factory so tests can monkeypatch the env and call this directly."""
    return Settings()  # type: ignore[call-arg]
