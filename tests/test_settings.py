"""Environment-driven settings validation."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from mefai_worker.settings import Settings


def _base_env(tmp_path: Path) -> dict[str, str]:
    return {
        "MEFAI_WORKER_API_BASE": "https://api.example.com",
        "MEFAI_WORKER_WORKER_TOKEN": "a" * 64,
        "MEFAI_WORKER_WORKER_ID": "test-worker",
        "MEFAI_WORKER_COMFY_URL": "http://127.0.0.1:8188",
        "MEFAI_WORKER_OUTPUT_DIR": str(tmp_path / "out"),
        "MEFAI_WORKER_TEMP_DIR": str(tmp_path / "tmp"),
    }


def test_happy_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for k, v in _base_env(tmp_path).items():
        monkeypatch.setenv(k, v)
    s = Settings()  # type: ignore[call-arg]
    assert s.worker_id == "test-worker"
    assert str(s.api_base) == "https://api.example.com/"
    # Token must not leak via str/repr.
    assert "a" * 64 not in repr(s)
    assert s.worker_token.get_secret_value() == "a" * 64


def test_http_api_base_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    env["MEFAI_WORKER_API_BASE"] = "http://api.example.com"
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValidationError, match="https"):
        Settings()  # type: ignore[call-arg]


def test_bad_token_rejected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    env["MEFAI_WORKER_WORKER_TOKEN"] = "not-hex"
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValidationError) as excinfo:
        Settings()  # type: ignore[call-arg]
    # Our custom validator message must explain the format requirement.
    assert "URL-safe" in str(excinfo.value)


def test_bad_comfy_auth_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    env["MEFAI_WORKER_COMFY_AUTH"] = "no-colon"
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValidationError):
        Settings()  # type: ignore[call-arg]


def test_log_level_normalized(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    env = _base_env(tmp_path)
    env["MEFAI_WORKER_LOG_LEVEL"] = "debug"
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    s = Settings()  # type: ignore[call-arg]
    assert s.log_level == "DEBUG"


def test_ensure_dirs_creates_paths(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for k, v in _base_env(tmp_path).items():
        monkeypatch.setenv(k, v)
    s = Settings()  # type: ignore[call-arg]
    s.ensure_dirs()
    assert s.output_dir.is_dir()
    assert s.temp_dir.is_dir()


def test_video_pipeline_defaults(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for k, v in _base_env(tmp_path).items():
        monkeypatch.setenv(k, v)
    s = Settings()  # type: ignore[call-arg]
    assert s.primary_workflow.endswith("wan22_5b_9x16.json")
    assert s.fallback_workflow is None
    assert str(s.logo_dir) == str(Path("assets/logos"))
    assert s.output_crf == 18
    assert s.fps == 24
    assert s.max_job_duration_sec == 600


def test_video_pipeline_overrides(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    env["MEFAI_WORKER_PRIMARY_WORKFLOW"] = "workflows/custom.json"
    env["MEFAI_WORKER_OUTPUT_CRF"] = "23"
    env["MEFAI_WORKER_FPS"] = "30"
    env["MEFAI_WORKER_MAX_JOB_DURATION_SEC"] = "120"
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    s = Settings()  # type: ignore[call-arg]
    assert s.primary_workflow == "workflows/custom.json"
    assert s.output_crf == 23
    assert s.fps == 30
    assert s.max_job_duration_sec == 120


def test_output_crf_out_of_range_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env = _base_env(tmp_path)
    env["MEFAI_WORKER_OUTPUT_CRF"] = "99"
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(ValidationError):
        Settings()  # type: ignore[call-arg]
