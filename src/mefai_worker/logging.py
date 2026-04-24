"""Structured logging with hard guarantees against token leaks.

Two processors carry the contract:
  * `_redact_secrets` scrubs the worker token wherever it appears in an
    event dict, including nested dicts and string fields like `url`.
  * The final renderer is JSON so log shippers can parse cleanly.

Modules must `from mefai_worker.logging import get_logger` and never
call `print()` or use the stdlib `logging` module directly - the
redactor only sees events that flow through structlog.
"""

from __future__ import annotations

import logging
import sys
from typing import Any, cast

import httpx
import structlog
from structlog.types import EventDict, Processor

# Populated once at configure() time. Keeping it module-global (rather
# than a processor closure) lets ad-hoc structlog calls pick up redaction
# without having to thread the token through every call site.
_SECRETS: set[str] = set()


def _redact_secrets(_logger: Any, _method: str, event_dict: EventDict) -> EventDict:
    """Walk the event dict and replace any known secret substring."""
    if not _SECRETS:
        return event_dict

    def scrub(value: Any) -> Any:
        if isinstance(value, str):
            out = value
            for secret in _SECRETS:
                if secret and secret in out:
                    out = out.replace(secret, "***REDACTED***")
            return out
        # httpx.URL instances render to str() eventually but structured
        # logging frameworks may render the repr() or access .query
        # directly, both of which can carry the token. Stringify first
        # so the same substring-replace contract applies.
        if isinstance(value, httpx.URL):
            return scrub(str(value))
        if isinstance(value, dict):
            return {k: scrub(v) for k, v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, tuple):
            return tuple(scrub(v) for v in value)
        return value

    return {k: scrub(v) for k, v in event_dict.items()}


def configure_logging(level: str, secrets: list[str]) -> None:
    """Wire up structlog once at startup.

    Args:
        level: Log level name (DEBUG, INFO, WARNING, ERROR, CRITICAL).
        secrets: Strings that must never appear verbatim in any log line.
            The worker token belongs here; add anything else that gets
            formatted into URLs or payloads.
    """
    _SECRETS.clear()
    _SECRETS.update(s for s in secrets if s)

    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=numeric_level,
    )

    processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _redact_secrets,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
        structlog.processors.JSONRenderer(),
    ]

    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a logger bound with the given module name."""
    logger = structlog.get_logger(name) if name else structlog.get_logger()
    return cast(structlog.stdlib.BoundLogger, logger)
