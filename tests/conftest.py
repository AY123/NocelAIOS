from pathlib import Path

import pytest
from run_helpers import ROOT, Fake

from nocelaios import Library


@pytest.fixture
def library(tmp_path: Path):
    with Library.create(tmp_path / "library.sqlite") as opened:
        yield opened


@pytest.fixture
def fake(tmp_path, monkeypatch):
    made = Fake(tmp_path / "fake")
    monkeypatch.setenv("NOCELAIOS_CLAUDE", str(ROOT / "tests/fake_claude.py"))
    monkeypatch.setenv("FAKE_CLAUDE", str(made.home))
    return made
