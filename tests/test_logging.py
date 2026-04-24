"""Logging - secrets must never escape to stdout."""

from __future__ import annotations

import json

import pytest
import structlog

from mefai_worker.logging import configure_logging, get_logger


@pytest.fixture(autouse=True)
def _reset_structlog() -> None:
    structlog.reset_defaults()


def test_secret_is_redacted_from_string_fields(
    capsys: pytest.CaptureFixture[str],
) -> None:
    token = "f" * 64
    configure_logging("INFO", secrets=[token])
    log = get_logger("test")
    log.info("hello", token_field=token, url=f"https://x/?tok={token}")

    captured = capsys.readouterr().out.strip().splitlines()
    # At least one line should be JSON with the token replaced.
    found = False
    for line in captured:
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        blob = json.dumps(data)
        assert token not in blob
        if "***REDACTED***" in blob:
            found = True
    assert found, "expected a redacted marker in emitted logs"


def test_no_secrets_means_passthrough(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", secrets=[])
    log = get_logger("test")
    log.info("plain", value="nothing-secret")
    captured = capsys.readouterr().out
    assert "nothing-secret" in captured


def test_redaction_walks_nested_structures(capsys: pytest.CaptureFixture[str]) -> None:
    token = "c" * 64
    configure_logging("INFO", secrets=[token])
    log = get_logger("test")
    log.info(
        "nested",
        payload={"auth": f"Bearer {token}", "items": [token, "ok"]},
        tup=(token,),
    )
    captured = capsys.readouterr().out
    assert token not in captured
    assert "***REDACTED***" in captured
