"""Smoke tests for the package itself."""

from __future__ import annotations

import mefai_worker


def test_version_is_populated() -> None:
    assert isinstance(mefai_worker.__version__, str)
    assert mefai_worker.__version__.count(".") == 2
