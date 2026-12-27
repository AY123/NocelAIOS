"""在长卷里改稿的演练。全部用固定回件，不调用模型。"""

import json

import pytest

from nocelaios import Library, basis, commit, memory
from nocelaios.bench import commit as bench
from nocelaios.bench import longform
from nocelaios.cli import main


@pytest.fixture(scope="module", params=[(3, 24, 4), (5, 40, 10)], ids=str)
def volume(request, tmp_path_factory):
    seed, chapters, chains = request.param
    path = tmp_path_factory.mktemp("volume")
    longform.write(longform.generate(seed, chapters, chains, 200), path, seed=seed)
    return path


def failed(result):
    return [c["name"] for c in result["checks"] if not c["passed"]]


def test_a_change_reaches_exactly_what_rests_on_it(volume, tmp_path, capsys):
    assert main(["bench", "commit", str(volume), "--workspace", str(tmp_path / "work")]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and len(result["checks"]) == 20, failed(result)


def _forget(entry, name):
    return lambda *args: [w for w in entry(*args) if name not in w.need]


@pytest.mark.parametrize(
    "module, name, broken, sign",
    [
        (basis, "_upstream", lambda *_: [], "第 13、14 章"),
        (basis, "_doubtful", lambda _: None, "这笔账"),
        (basis, "registered", _forget(basis.registered, "debt"), "这笔账"),
        (basis, "registered", _forget(basis.registered, "opening"), "第 13、14 章"),
        (basis, "_again", lambda _, __, entry, ___: (entry["value"], entry["on"]), "累积的与从头重算的一致"),
        (commit, "_same", lambda *_: {}, "闲笔不影响"),
        (memory, "adopt", lambda result, _: result, "闲笔不影响"),
    ],
)
def test_a_broken_rule_is_noticed(tmp_path_factory, tmp_path, monkeypatch, module, name, broken, sign):
    longform.write(longform.generate(3, 24, 4, 200), tmp_path / "volume", seed=3)
    monkeypatch.setattr(module, name, broken)
    with Library.create(tmp_path / "book.sqlite") as library:
        try:
            result = bench.exercise(tmp_path / "volume", library)
        except Exception as error:
            pytest.fail(f"{type(error).__name__}: {error}")
    assert any(sign in name for name in failed(result)), failed(result)
