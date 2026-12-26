from pathlib import Path

import pytest

from nocelaios import Library


@pytest.fixture
def library(tmp_path: Path):
    with Library.create(tmp_path / "library.sqlite") as opened:
        yield opened
