"""Unit tests for main.py helpers that don't require a live event loop."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import structlog.testing

from mefai_worker.main import (
    _describe_settings,
    _load_video_templates,
    _parse_auth,
    _workflow_path,
)
from mefai_worker.settings import Settings


def test_parse_auth_empty_is_none() -> None:
    assert _parse_auth("") is None


def test_parse_auth_splits_on_colon() -> None:
    assert _parse_auth("alice:s3cret") == ("alice", "s3cret")


def test_parse_auth_with_colon_in_password() -> None:
    assert _parse_auth("alice:a:b:c") == ("alice", "a:b:c")


def test_workflow_path_points_at_json() -> None:
    path = _workflow_path()
    assert path.name == "sdxl_turbo_lightning.json"
    # The file must exist in the checkout.
    assert path.is_file()


def test_describe_settings_excludes_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    token = "b" * 64
    env = {
        "MEFAI_WORKER_API_BASE": "https://api.example.com",
        "MEFAI_WORKER_WORKER_TOKEN": token,
        "MEFAI_WORKER_WORKER_ID": "test-worker",
        "MEFAI_WORKER_COMFY_URL": "http://127.0.0.1:8188",
        "MEFAI_WORKER_OUTPUT_DIR": str(tmp_path / "out"),
        "MEFAI_WORKER_TEMP_DIR": str(tmp_path / "tmp"),
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    settings = Settings()  # type: ignore[call-arg]
    summary = _describe_settings(settings)

    blob = json.dumps(summary)
    assert token not in blob
    assert "worker_token" not in blob


def test_load_video_templates_skips_when_fallback_unset(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When fallback_workflow is None (default), the loader emits a
    'video.workflow.skipped' event via structlog instead of trying to
    open a file, and the returned tuple's fallback slot is None.

    structlog's events are captured via capture_logs() rather than
    pytest's caplog, since the worker's configured logger writes to its
    own PrintLogger that caplog cannot intercept.
    """
    token = "c" * 64
    env = {
        "MEFAI_WORKER_API_BASE": "https://api.example.com",
        "MEFAI_WORKER_WORKER_TOKEN": token,
        "MEFAI_WORKER_WORKER_ID": "test-worker",
        "MEFAI_WORKER_COMFY_URL": "http://127.0.0.1:8188",
        "MEFAI_WORKER_OUTPUT_DIR": str(tmp_path / "out"),
        "MEFAI_WORKER_TEMP_DIR": str(tmp_path / "tmp"),
    }
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MEFAI_WORKER_FALLBACK_WORKFLOW", raising=False)

    settings = Settings()  # type: ignore[call-arg]
    assert settings.fallback_workflow is None

    with structlog.testing.capture_logs() as events:
        _, fallback, _ = _load_video_templates(settings)

    assert fallback is None

    skipped = [
        e
        for e in events
        if e.get("event") == "video.workflow.skipped"
        and e.get("role") == "fallback"
    ]
    assert len(skipped) == 1, f"expected one skipped event, got {events!r}"

    missing = [
        e
        for e in events
        if e.get("event") == "video.workflow.missing"
        and e.get("role") == "fallback"
    ]
    assert missing == []
