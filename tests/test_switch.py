"""在隔离副本里换主笔：章界切换，迟到的旧回件不算数，退回后接着最新有效的一章。用替身程序，不调用模型。"""

import os
import subprocess
import sys

import pytest
from commit_helpers import BY
from memory_helpers import reply
from plan_helpers import QUIET, tell
from run_helpers import ROOT, allow
from test_writing import packed
from vetting_helpers import NONE

from nocelaios import Library, commit, context, memory, run, vetting, writing
from nocelaios.errors import StaleSource
from nocelaios.standing import standings

OLD, NEW = "claude-opus-5-6", "claude-sonnet-5-6"

WRITING = """
import sys
from nocelaios import Library, run
from nocelaios.errors import NocelError
with Library.open(sys.argv[1]) as library:
    try:
        run.compose(library, sys.argv[2])
        print("done")
    except NocelError as error:
        print(error.details.get("outcome"))
"""


def begin(library, scene, through):
    return run.begin(library, packed(library, through=through, goal=f"写 {scene}。"), scene)


def finish(library, fake, work, text):
    """主笔交稿，核验通过，提交。返回回执和每一步实际用的模型。"""
    scene, used = writing.load(library, work).payload["scene"], []
    fake.replies(f"【正文】\n{text}")
    run.compose(library, work)
    used += models(fake)
    revision = writing.load(library, work).chosen["revision"]
    packet = memory.compose(vetting.Preview(library, "b", {scene: revision}), "b", [scene])
    none = reply(library.save_entry("packet", "b", packet)[0], [], [])
    fake.replies(none, none, NONE)
    vet = run.vet(library, work)["vet"]
    used += models(fake)
    return commit.accept(library, vet, BY), used


def models(fake):
    return [c["arguments"][c["arguments"].index("--model") + 1] for c in fake.calls]


@pytest.fixture
def copy(library, fake, tmp_path):
    """原主笔写到第六章。试用只在备份出来的副本里进行。"""
    allow(library)
    tell(library)
    commit.takeover(library, "b", BY, "接管")
    finish(library, fake, begin(library, "c6", "c5"), f"原主笔的第六章。\n{QUIET}")
    library.backup(tmp_path / "trial.sqlite")
    with Library.open(tmp_path / "trial.sqlite") as opened:
        yield opened


def test_switching_the_writer_at_a_chapter_and_back(library, copy, fake):
    # 第七章已由原主笔动笔，请求还没回来，这时换主笔
    late = begin(copy, "c7", "c6")
    fake.script(("slow", f"【正文】\n原主笔迟到的第七章。\n{QUIET}"))
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    command = [sys.executable, "-c", WRITING, str(copy.path), late]
    waiting = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, text=True)
    fake.wait_for("waiting")
    run.configure(copy, "b", "write", {"model": NEW}, BY)

    # 新主笔另起一项，提取和核验仍用原来的模型
    fresh = begin(copy, "c7", "c6")
    assert fresh != late, "换了主笔就是另一项创作，不接着旧的往下写"
    receipt, used = finish(copy, fake, fresh, f"新主笔的第七章。\n{QUIET}")
    assert used == [NEW, OLD, OLD, OLD]

    # 旧请求这时才回来，留下记录但不采用
    (fake.home / "go").touch()
    assert waiting.communicate(timeout=30)[0].strip() == "stale"
    assert writing.load(copy, late).drafts == {}
    with pytest.raises(StaleSource):
        writing.require(copy, writing.load(copy, late))
    now = standings(copy, "b")
    assert copy.revision("b", "c7").text.startswith("新主笔") and now["c7"].commit == receipt["commit"]

    # 退回原主笔，接着最新有效的第七章写第八章
    run.configure(copy, "b", "write", {"model": OLD}, BY)
    back = begin(copy, "c8", "c7")
    package = context.load(copy, writing.load(copy, back).payload["context"])
    sent = context.render(copy, package)
    assert "新主笔的第七章" in sent and "迟到" not in sent
    _, used = finish(copy, fake, back, f"原主笔的第八章。\n{QUIET}")
    assert used == [OLD] * 4
    assert commit.status(copy, "b")["paused"] == 0 and commit.audit(copy, "b")["ok"]
    assert [s.id for s in copy.scenes("b") if s.active][-3:] == ["c6", "c7", "c8"], "没有丢章"

    # 正本自始至终没有变
    assert run.setting(library, "b", "write")["model"] == OLD
    assert [s.id for s in library.scenes("b")][-1] == "c6" and len(library.commits("b")) == 2
    assert copy.verify()["ok"] and library.verify()["ok"]


def test_a_chapter_begun_before_the_switch_keeps_its_writer(copy, fake):
    """已经开始的一章按原配置写完，新配置从下一章起用。"""
    work = begin(copy, "c7", "c6")
    run.configure(copy, "b", "write", {"model": NEW}, BY)
    _, used = finish(copy, fake, work, f"原主笔写完第七章。\n{QUIET}")
    assert used[0] == OLD
    _, used = finish(copy, fake, begin(copy, "c8", "c7"), f"新主笔的第八章。\n{QUIET}")
    assert used[0] == NEW


def test_the_draft_that_lost_the_chapter_cannot_be_handed_in(copy, fake):
    """两位主笔各写完一稿都通过了核验，先提交的生效，另一稿只留作候选。"""
    one = begin(copy, "c7", "c6")
    fake.replies(f"【正文】\n原主笔的第七章。\n{QUIET}")
    run.compose(copy, one)
    run.configure(copy, "b", "write", {"model": NEW}, BY)
    finish(copy, fake, begin(copy, "c7", "c6"), f"新主笔的第七章。\n{QUIET}")
    with pytest.raises(StaleSource):
        run.vet(copy, one)
    assert copy.revision("b", "c7").text.startswith("新主笔")
