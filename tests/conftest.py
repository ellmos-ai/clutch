"""Shared fixtures for the Clutch test suite."""

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def isolate_clutch_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Keep local overrides and test-generated config out of the user's Clutch home."""
    monkeypatch.setenv("CLUTCH_HOME", str(tmp_path / "clutch-home"))
