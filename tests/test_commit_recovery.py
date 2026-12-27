"""生效途中断电、重复交回和同时交回：旧稿要么原样，要么整章换新，同一件事只算一次。"""

import json
import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest
from commit_helpers import BY, passed, paused, promise, publish, written
from memory_helpers import person, reply
from plan_helpers import QUIET, tell
from test_commit import AGREED, SILENT

from nocelaios import Library, commit, vetting
from nocelaios.standing import standings

SOURCE = str(Path(__file__).resolve().parents[1] / "src")

START = """
import json, os, signal, sys, time
from pathlib import Path
from nocelaios import Library, commit, vetting
from nocelaios.errors import NocelError
library = Library.open(sys.argv[1])
def die(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)
"""


@pytest.fixture(scope="module")
def ready(tmp_path_factory):
    """第七章依据第六章没有答复写成。第六章的新稿已经核验通过，还没有提交。"""
    path = tmp_path_factory.mktemp("ready") / "book.sqlite"
    zhou = [person("zhou", "周老师", "c6/p1")]
    with Library.create(path) as library:
        tell(library)
        commit.takeover(library, "b", BY, "接管")
        publish(library, "c6", SILENT, "c5", entities=zhou)
        publish(
            *(library, "c7", f"陶宁没有等到答复，答应林岑自己去值这个班。\n{QUIET}", "c6"),
            promise("a", "c7/p1", "答应林岑自己去值这个班", "tao", "lin", "自己去值班"),
            looks=["周老师 同意|答应"],
        )
        vet = passed(library, written(library, "c6", AGREED, "c5"), entities=zhou)
        other = passed(library, written(library, "c6", f"{SILENT}\n{QUIET}", "c5", again=1), entities=zhou)
    return path, vet, other


@pytest.fixture
def copied(ready, tmp_path):
    path, vet, other = ready
    shutil.copy(path, tmp_path / "copy.sqlite")
    return tmp_path / "copy.sqlite", vet, other


def launch(script, *args):
    environment = {**os.environ, "PYTHONPATH": SOURCE}
    command = [sys.executable, "-c", START + script, *map(str, args)]
    return subprocess.Popen(command, stdout=subprocess.PIPE, text=True, env=environment)


def killed(script, *args):
    """跑到指定的地方就断电。"""
    process = launch(script, *args)
    shown = process.communicate(timeout=60)[0]
    assert process.returncode == -signal.SIGKILL and not shown


def seen(library):
    """书稿库里每张表的条数，和各场的效力。"""
    with library.transaction(write=False):
        tables = library._db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        counts = {t: library._db.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for (t,) in tables}
    return counts, {s: (h.revision, h.status, h.paused) for s, h in standings(library, "b").items()}


# ---- 断电 ----


def test_power_lost_before_the_extraction_came_back(tmp_path):
    with Library.create(tmp_path / "book.sqlite") as library:
        tell(library)
        commit.takeover(library, "b", BY, "接管")
        vet = vetting.start(library, written(library, "c6", QUIET, "c5"))
        before = seen(library)
    script = """
raw = sys.argv[3]
library.add_check_step = die
vetting.record(library, {"vet": sys.argv[2], "do": "extract"}, raw, {"model": "固定回件", "run": "a", "fixed": True})
"""
    with Library.open(tmp_path / "book.sqlite") as library:
        raw = reply(vetting.load(library, vet).payload["packet"], [], [])
    killed(script, tmp_path / "book.sqlite", vet, raw)
    with Library.open(tmp_path / "book.sqlite") as library:
        assert seen(library) == before and library.verify()["ok"]
        assert vetting.next_move(library, vetting.load(library, vet))["do"] == "extract", "接着从提取做起"
        work = vetting.load(library, vet).parts[0]["work"]
        receipt = commit.accept(library, passed(library, work), BY)
        assert not receipt["repeated"] and len(library.commits("b")) == 2


@pytest.mark.parametrize(
    "place",
    [
        "library.save_entry = die",
        "library._switch = die",
        "import nocelaios.commit as c; c._shown = die",  # 全部写完，只差提交
    ],
)
def test_power_lost_inside_the_commit(copied, place):
    path, vet, _ = copied
    with Library.open(path) as library:
        before = seen(library)
    killed(f"{place}\ncommit.accept(library, sys.argv[2], {BY!r})", path, vet)
    with Library.open(path) as library:
        assert seen(library) == before and library.verify()["ok"], "旧稿、旧登记和后文都原样"
        receipt = commit.accept(library, vet, BY)
        assert not receipt["repeated"] and paused(library) == {"c7": True}
        assert commit.audit(library, "b")["ok"] and library.verify()["ok"]


def test_power_lost_after_success_before_the_receipt_arrived(copied):
    path, vet, _ = copied
    killed(f"commit.accept(library, sys.argv[2], {BY!r}, request='改第六章')\ndie()", path, vet)
    with Library.open(path) as library:
        done = seen(library)
        receipt = commit.accept(library, vet, BY, request="改第六章")
        assert receipt["repeated"] and receipt["current"] and list(receipt["paused"]) == ["c7"]
        assert seen(library) == done, "再交一次什么也没有增加"


def test_power_lost_while_taking_it_back_and_confirming(copied):
    path, vet, _ = copied
    with Library.open(path) as library:
        done = commit.accept(library, vet, BY)["commit"]
        before = seen(library)
    act = f"commit.withdraw(library, 'b', sys.argv[2], {BY!r}, '不改了')"
    killed(f"import nocelaios.commit as c; c._shown = die\n{act}", path, done)
    with Library.open(path) as library:
        assert seen(library) == before
    killed(f"{act}\ndie()", path, done)
    with Library.open(path) as library:
        assert commit.withdraw(library, "b", done, BY, "不改了")["repeated"] and paused(library) == {}
        rows = commit.sheet(library, "b")["scenes"]
        count = len(library.commits("b"))
    killed(f"commit.confirm(library, 'b', json.loads(sys.argv[2]), {BY!r})\ndie()", path, json.dumps(rows))
    with Library.open(path) as library:
        again = commit.confirm(library, "b", rows, BY)
        assert len(again["already"]) == len(rows) and len(library.commits("b")) == count + 1


# ---- 同时交回 ----

TOGETHER = """
Path(sys.argv[2] + f".{os.getpid()}").touch()
while not Path(sys.argv[2]).exists():
    time.sleep(0.001)
def attempt(action):
    try:
        result = action()
        print(json.dumps({"commit": result["commit"], "repeated": result["repeated"]}))
    except NocelError as error:
        print(json.dumps({"error": type(error).__name__}))
"""


def together(tmp_path, *calls):
    """几个进程都准备好以后同时放行。"""
    gate = tmp_path / "gate"
    running = [
        launch(TOGETHER + f"attempt(lambda: {call})", path, gate, *args) for call, path, *args in calls
    ]
    while len(list(tmp_path.glob("gate.*"))) < len(calls):
        assert all(p.poll() is None for p in running)
    gate.touch()
    return [json.loads(p.communicate(timeout=60)[0]) for p in running]


def test_the_same_chapter_handed_in_at_once(copied, tmp_path):
    path, vet, _ = copied
    call = f"commit.accept(library, sys.argv[3], {BY!r})"
    results = together(tmp_path, *[(call, path, vet)] * 4)
    assert sorted(r["repeated"] for r in results) == [False, True, True, True]
    assert len({r["commit"] for r in results}) == 1
    with Library.open(path) as library:
        assert len(library.commits("b")) == 4 and paused(library) == {"c7": True}
        assert len(library.history("b", "c6")["revisions"]) == 3 and library.verify()["ok"]


def test_two_versions_handed_in_at_once(copied, tmp_path):
    path, vet, other = copied
    call = f"commit.accept(library, sys.argv[3], {BY!r})"
    results = together(tmp_path, (call, path, vet), (call, path, other))
    assert sorted(r.get("error", "") for r in results) == ["", "StaleSource"]
    with Library.open(path) as library:
        assert len(library.commits("b")) == 4 and commit.audit(library, "b")["ok"]


def test_the_same_sheet_confirmed_at_once(copied, tmp_path):
    path, *_ = copied
    with Library.open(path) as library:
        rows = json.dumps(commit.sheet(library, "b")["scenes"])
    results = together(
        tmp_path, *[(f"commit.confirm(library, 'b', json.loads(sys.argv[3]), {BY!r})", path, rows)] * 3
    )
    assert len({r["commit"] for r in results if r["commit"]}) == 1, (
        "后到的要么拿到同一张回执，要么得知已经是定稿"
    )
    with Library.open(path) as library:
        assert [e["kind"] for e in library.commits("b")].count("confirm") == 1
