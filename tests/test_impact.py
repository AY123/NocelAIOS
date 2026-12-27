"""改稿以后请 AI 另查没有登记到的牵连。由替身程序回话，不调用模型。"""

import json

import pytest
from commit_helpers import BY, paused, promise, publish
from memory_helpers import person
from plan_helpers import QUIET, tell
from run_helpers import allow
from test_commit import AGREED, SILENT

from nocelaios import commit, impact, run
from nocelaios.cli import main
from nocelaios.errors import InvalidInput, NotFound, Paused

GRUDGE = "陶宁心里埋怨周老师不肯开口。"
ASK = "【查原文】\n周老师 开口|说话\n埋怨\n医院"
FOUND = f"【牵连】\n原句=c8/p1 {GRUDGE[:-1]}\n说明=周老师已经同意代答，埋怨没有来由"
NONE = "【没有牵连】"


@pytest.fixture
def book(library, fake):
    """第七章登记过依据。第八章只是心里埋怨，没有登记。第六章已经改成有了答复。"""
    allow(library)
    tell(library)
    commit.takeover(library, "b", BY, "接管")
    zhou = [person("zhou", "周老师", "c6/p1")]
    publish(library, "c6", SILENT, "c5", entities=zhou)
    publish(
        *(library, "c7", f"陶宁没有等到答复，答应林岑自己去值这个班。周老师没有开口。\n{QUIET}", "c6"),
        promise("a", "c7/p1", "答应林岑自己去值这个班", "tao", "lin", "自己去值班"),
        looks=["周老师 同意|答应"],
    )
    publish(library, "c8", f"{GRUDGE}\n{QUIET}", "c7")
    publish(library, "c9", f"陶宁去铺子里开口要了一壶茶。\n{QUIET}", "c8")
    publish(library, "c6", AGREED, "c5", entities=zhou)
    assert paused(library) == {"c7": True}
    return library


def changed(library):
    return library.commits("b")[-1]["commit"]


def test_an_unregistered_consequence_is_held_for_review(book, fake):
    change = changed(book)
    fake.replies(ASK, FOUND)
    done = run.check_impact(book, "b", change)
    assert [(f["scene"], f["at"]) for f in done["found"]] == [("c8", "c8/p1")]
    assert paused(book) == {"c7": True, "c8": True} and commit.audit(book, "b")["ok"]
    first, second = (c["prompt"] for c in fake.calls)
    assert "一直到散场，周老师那边都没有消息" in first and "散场前周老师同意了" in first
    assert GRUDGE not in first and GRUDGE in second
    assert "答应林岑自己去值这个班" not in second, "已经在复核的不再送去看"
    assert "- 医院：后文里没有查到" in second and "- 周老师 开口|说话：查到 1 处" in second

    again = run.check_impact(book, "b", change)
    assert len(fake.calls) == 2 and again["found"][0]["quote"] == GRUDGE[:-1] and again["marked"]["repeated"]
    assert commit.status(book, "b")["suspicions"] == {impact.BY: {"待复核": 1}}
    with pytest.raises(InvalidInput):
        commit.keep(book, "b", "c8", BY, "")
    commit.keep(book, "b", "c8", BY, "陶宁那时还不知道有了答复，照旧埋怨")
    assert "c8" not in paused(book)
    assert commit.status(book, "b")["suspicions"] == {impact.BY: {"原样保留": 1}}, "误报单独计数"


def test_taking_the_change_back_clears_its_doubts(book, fake):
    change = changed(book)
    fake.replies(ASK, FOUND)
    run.check_impact(book, "b", change)
    commit.suspect(book, "b", "c9", BY, "茶钱还没有交代")
    receipt = commit.withdraw(book, "b", change, BY, "还是不给答复")
    assert receipt["released"] == ["c7", "c8"] and paused(book) == {"c9": True}
    outcomes = {r["scene"]: r["outcome"] for r in commit.suspicions(book, "b")}
    assert outcomes == {"c8": "改动已撤回", "c9": "待复核"} and commit.audit(book, "b")["ok"]


def test_nothing_found_changes_nothing(book, fake):
    change, count = changed(book), len(book.commits("b"))
    fake.replies(ASK, NONE)
    done = run.check_impact(book, "b", change)
    assert done["found"] == [] and done["marked"] is None and len(fake.calls) == 2
    assert run.check_impact(book, "b", change)["found"] == [] and len(fake.calls) == 2
    fake.replies(NONE)
    assert run.check_impact(book, "b", change, again=1)["lines"] == [] and len(fake.calls) == 1
    assert len(book.commits("b")) == count


@pytest.mark.parametrize(
    "answers, reason",
    [
        (["写得很好"], "只须写"),
        ([ASK.splitlines()[0]], "没有写要查什么"),
        ([ASK, ASK], "回件须只写牵连"),
        ([ASK, "【牵连】\n原句=c8/p1 陶宁恨透了周老师\n说明=x"], "逐字复制"),
        ([ASK, "【牵连】\n原句=c5/p1 雨伞还靠在林岑门后\n说明=前文不在材料里"], "逐字复制"),
        ([ASK, f"【牵连】\n原句=c8/p1 {GRUDGE}"], "原句和说明"),
        ([ASK, f"{FOUND}\n{NONE}"], "回件须只写牵连"),
    ],
)
def test_a_reply_that_cannot_be_checked_is_not_used(book, fake, answers, reason):
    fake.replies(*answers)
    with pytest.raises(Paused) as stopped:
        run.check_impact(book, "b", changed(book))
    assert stopped.value.details["outcome"] == "unusable" and paused(book) == {"c7": True}
    assert reason.replace("只须写", "回件须只写查原文") in stopped.value.details["reason"]


def test_a_wrong_number_is_corrected_and_a_wrong_quote_left_out(book, fake):
    fake.replies(ASK, f"{FOUND.replace('c8/p1', '[c9/p1]')}\n【牵连】\n原句=c8/p1 并没有这句\n说明=x")
    done = run.check_impact(book, "b", changed(book))
    assert [f["at"] for f in done["found"]] == ["c8/p1"]


def test_an_edit_while_waiting_makes_the_answer_late(book, fake, monkeypatch):
    change, send = changed(book), run._send
    fake.replies(ASK, FOUND)

    def edited_meanwhile(*args):
        ending = send(*args)
        if len(fake.calls) == 2:
            commit.suspect(book, "b", "c8", BY, "另有原因")
        return ending

    monkeypatch.setattr(run, "_send", edited_meanwhile)
    with pytest.raises(Paused) as stopped:
        run.check_impact(book, "b", change)
    assert stopped.value.details["outcome"] == "stale"


def test_what_does_not_fit_is_counted(book, monkeypatch):
    monkeypatch.setattr(impact, "ROOM", 30)
    text = impact.brief(book, "b", changed(book), ["陶宁", "没有这个词"])
    assert "- 陶宁：查到 2 处，还有 2 处放不下，没有列出" in text and "- 没有这个词：后文里没有查到" in text


def test_only_a_change_of_text_can_be_checked(book):
    first = book.commits("b")[0]["commit"]
    with pytest.raises(InvalidInput, match="没有改动"):
        run.check_impact(book, "b", first)
    with pytest.raises(NotFound):
        run.check_impact(book, "b", "v-没有")


def test_the_command(book, fake, capsys):
    fake.replies(ASK, FOUND)
    assert main(["--db", str(book.path), "run", "impact", "b", changed(book)]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["found"][0]["scene"] == "c8" and list(shown["marked"]["paused"]) == ["c8"]
