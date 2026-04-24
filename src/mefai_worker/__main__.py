"""Console entry point for the worker daemon.

Thin shim around `mefai_worker.main.run` so `python -m mefai_worker`
and the installed `mefai-worker` script share one code path.
"""

from __future__ import annotations

from mefai_worker.main import run


def main() -> int:
    """Delegate to the asyncio loop in `main.run`."""
    return run()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
