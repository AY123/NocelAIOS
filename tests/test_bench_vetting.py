"""在长卷末尾接候选稿，检验程序硬检查。全部用固定回件，不调用模型。"""

import json
import shutil

import pytest

from nocelaios import Library, vetting
from nocelaios.bench import longform, replay
from nocelaios.bench import vetting as bench
from nocelaios.cli import main


@pytest.fixture(scope="module")
def volume(tmp_path_factory):
    path = tmp_path_factory.mktemp("volume")
    longform.write(longform.generate(3, 20, 6), path, seed=3)
    return path


@pytest.fixture(scope="module")
def loaded(volume, tmp_path_factory):
    path = tmp_path_factory.mktemp("loaded") / "library.sqlite"
    with Library.create(path) as library:
        replay.load(volume, library)
    return path


@pytest.fixture
def ended(loaded, tmp_path):
    """写到最后一章的全书，每次用一份新的副本。"""
    shutil.copy(loaded, tmp_path / "copy.sqlite")
    with Library.open(tmp_path / "copy.sqlite") as library:
        yield library


def test_right_and_wrong_sentences_are_told_apart_at_the_end_of_a_volume(ended):
    result = bench.examine(ended)
    assert result["ok"], result["drafts"]
    assert result["sentences"]["wrong"] >= 12 and result["sentences"]["right"] > result["sentences"]["wrong"]
    assert all(result["groups"].values()), "每一类都有题"


@pytest.mark.parametrize(
    "name, broken, sign",
    [
        ("_issue", lambda *_: vetting._finding("别的", "conflict", "x", None, None), "missed"),
        ("_hidden", lambda *_: ([], []), "missed"),
        ("_unopened", lambda *_: [], "missed"),
        ("_is_new", lambda *_: False, "missed"),
    ],
)
def test_a_broken_check_is_noticed(ended, monkeypatch, name, broken, sign):
    monkeypatch.setattr(vetting, name, broken)
    result = bench.examine(ended)
    assert not result["ok"] and result["sentences"][sign]


def test_the_command(tmp_path, capsys, volume):
    assert main(["bench", "vetting", str(volume), "--workspace", str(tmp_path / "work")]) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
