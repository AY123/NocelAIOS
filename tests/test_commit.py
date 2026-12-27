"""生效、改稿影响、复核、撤回和定稿。回件都是预先写好的，不调用模型。"""

import pytest
from commit_helpers import BY, passed, paused, promise, publish, written
from memory_helpers import change, person, reply, twice
from plan_helpers import QUIET, opening, tell

from nocelaios import Library, commit, context, lookups, memory
from nocelaios.context import ContextRequest, compile_context
from nocelaios.errors import Conflict, InvalidInput, StaleSource
from nocelaios.standing import FINAL, PROVISIONAL, standings

ASKED = "陶宁托人问周老师，这一次能不能替他答话。"
SILENT = f"{ASKED}\n一直到散场，周老师那边都没有消息。"
AGREED = f"{ASKED}\n散场前周老师同意了，说只限这一次代答。"


@pytest.fixture
def book(library):
    """前五章直接导入后接管。第六章问过没有答复，第七章据此决定，第八章照决定安排，第十章再提起。

    第九章还伞，只与第一章有关。
    """
    tell(library)
    commit.takeover(library, "b", BY, "从这里开始由程序管理")
    publish(library, "c6", SILENT, "c5", entities=[person("zhou", "周老师", "c6/p1")])
    publish(
        *(library, "c7", f"陶宁没有等到答复，答应林岑自己去值这个班。\n{QUIET}", "c6"),
        promise("a", "c7/p1", "答应林岑自己去值这个班", "tao", "lin", "自己去值班"),
        looks=["周老师 同意|答应"],
    )
    publish(
        *(library, "c8", f"陶宁把值班改到了周五，林岑记在了本子上。\n{QUIET}", "c7"),
        promise(
            *("a", "c8/p1", "陶宁把值班改到了周五", "tao", "lin", "周五去值班", "changed"),
            ref=opening(library, "自己去值班"),
        ),
    )
    publish(
        *(library, "c9", f"林岑把雨伞还给了陶宁。\n{QUIET}", "c8"),
        promise(
            *("a", "c9/p1", "林岑把雨伞还给了陶宁", "lin", "tao", "送回雨伞", "kept"),
            ref=opening(library, "送回雨伞"),
        ),
        change(
            "b", "hold", "c9/p1", "林岑把雨伞还给了陶宁", item="umbrella", from_="lin", to="tao", how="return"
        ),
    )
    publish(
        *(library, "c10", f"周五陶宁去值了班。\n{QUIET}", "c9"),
        promise(
            *("a", "c10/p1", "周五陶宁去值了班", "tao", "lin", "值班", "kept"),
            ref=opening(library, "周五去值班"),
        ),
    )
    return library


def answered(library):
    """第六章改成有了答复。"""
    return publish(library, "c6", AGREED, "c5", entities=[person("zhou", "周老师", "c6/p1")])


def test_a_passed_chapter_becomes_usable_in_one_step(book):
    now = standings(book, "b")
    assert [now[s].status for s in ("c1", "c6", "c10")] == ["imported", PROVISIONAL, PROVISIONAL]
    assert not commit.status(book, "b")["paused"] and commit.audit(book, "b")["ok"]
    story = memory.history(book, "b")[1]
    assert story.openings[opening(book, "周五去值班")]["status"] == "kept"
    assert story.holders["umbrella"]["holder"] == "tao"


def test_an_answer_pauses_everything_built_on_its_absence(book):
    receipt = answered(book)
    assert paused(book) == {"c7": True, "c8": False, "c10": False}
    assert "当时没有查到“周老师 同意|答应”，现在有了：c6" in receipt["paused"]["c7"][0]
    assert commit.audit(book, "b")["ok"]


# ---- 改稿影响 ----


def test_new_work_cannot_rest_on_a_chapter_under_review(book):
    answered(book)
    shift = opening(book, "周五去值班")
    request = ContextRequest("b", "接着写。", through="c10", cast=("lin", "tao"), focus=(shift,))
    package = compile_context(book, request)
    assert package.status == "refused"
    held = next(g for g in package.payload["gaps"] if g["kind"] == "paused_source")
    assert held["scenes"] == ["c7", "c8", "c10"]


def test_unrelated_work_goes_on_without_the_paused_chapter(book):
    """只有第二章存疑时，后文照常写，只是不给第二章，查到了也只说正在复核。"""
    commit.suspect(book, "b", "c2", BY, "信的来历要改", at="c2/p1", quote="没拆的信")
    package = compile_context(book, ContextRequest("b", "接着写。", through="c10", cast=("lin", "tao")))
    assert package.status == "complete", package.payload["gaps"]
    sent = context.render(book, package)
    assert "抽屉里压着" not in sent and "第 2 章（c2）因前文改动正在复核" in sent
    looks = lookups.fetch(book, package, ["没拆的信", "c2/p1"], earlier=[], room=10**6)
    assert "正在复核" in lookups.show(book, package, looks[0]) and "抽屉里压着" not in str(looks[0]["found"])
    assert "正在复核" in looks[1]["refused"]
    needed = compile_context(
        book, ContextRequest("b", "拆信。", through="c10", cast=("tao",), focus=(opening(book, "没拆的信"),))
    )
    assert needed.status == "refused"


def test_review_goes_from_cause_to_effect(book):
    answered(book)
    with pytest.raises(Conflict) as early:
        commit.keep(book, "b", "c8", BY, "照旧")
    assert early.value.details["scenes"] == ["c7"]
    with pytest.raises(InvalidInput, match="引出原文"):
        commit.keep(book, "b", "c7", BY, "照旧")
    quote = {"at": "c6/p2", "quote": "说只限这一次代答"}
    receipt = commit.keep(book, "b", "c7", BY, "周老师只答应代答，值班还得自己去", [quote])
    assert receipt["released"] == ["c7", "c8", "c10"] and paused(book) == {}
    assert commit.audit(book, "b")["ok"]
    # 保留的理由成了新的依据，那句话再改，又要复核
    publish(book, "c6", AGREED.replace("说只限这一次代答", "以后都可以"), "c5")
    assert paused(book) == {"c7": True, "c8": False, "c10": False}


def test_a_rewritten_cause_pauses_only_what_no_longer_holds(book):
    answered(book)
    publish(book, "c7", f"有了周老师的话，陶宁不用去值班了。\n{QUIET}", "c6")
    assert paused(book) == {"c8": True, "c10": False}
    reasons = commit.status(book, "b")["review"][0]["reasons"]
    assert any("现在是没有记录" in r for r in reasons), reasons
    with pytest.raises(Conflict, match="对不上"):
        commit.keep(book, "b", "c8", BY, "照旧", [{"at": "c7/p1", "quote": "陶宁不用去值班了"}])
    assert commit.audit(book, "b")["ok"]


def test_the_same_promise_keeps_its_number_through_a_rewrite(book):
    """第七章只改了闲笔。承诺那一段没动，重新提取时说法略有不同，也还是同一条。"""
    before = opening(book, "自己去值班", through="c7")
    text = f"陶宁没有等到答复，答应林岑自己去值这个班。\n风吹得窗纸直响。\n{QUIET}"
    publish(
        *(book, "c7", text, "c6"),
        promise("x", "c7/p1", "答应林岑自己去值这个班", "tao", "lin", "亲自去值这个班"),
        looks=["周老师 同意|答应"],
    )
    assert opening(book, "自己去值班", through="c7") == before and paused(book) == {}


def test_taking_a_change_back_is_another_checked_commit(book):
    change_ = answered(book)
    receipt = commit.withdraw(book, "b", change_["commit"], BY, "还是不给答复")
    assert receipt["parts"] == [{"chapter": 6, "scene": "c6", "from": "r2", "to": "r1"}]
    assert receipt["released"] == ["c7", "c8", "c10"]
    assert book.revision("b", "c6").text == SILENT
    assert [r["what"] for r in commit.trail(book, "b", "c7")] == ["生效", "暂停", "解除暂停"]
    assert commit.audit(book, "b")["ok"]


def test_taking_back_does_not_revive_what_was_rewritten_since(book):
    change_ = answered(book)
    publish(book, "c7", f"周老师同意了代答，陶宁不用去值班了。\n{QUIET}", "c6", needs={"c7": [ANSWER]})
    commit.withdraw(book, "b", change_["commit"], BY, "还是不给答复")
    assert "c7" in paused(book) and commit.audit(book, "b")["ok"]


ANSWER = {"at": "c6/p2", "quote": "周老师同意了"}


def test_rechecking_the_same_text_binds_it_to_the_new_past(book):
    answered(book)
    before = book.revision("b", "c7").id
    work = commit.recheck(book, "b", "c7", BY)
    vet = passed(
        *(book, work),
        promise("a", "c7/p1", "答应林岑自己去值这个班", "tao", "lin", "自己去值班"),
    )
    receipt = commit.accept(book, vet, BY)
    assert book.revision("b", "c7").id == before and paused(book) == {}
    assert receipt["parts"][0]["from"] == receipt["parts"][0]["to"]
    assert commit.audit(book, "b")["ok"]


def test_a_chapter_waits_for_the_paused_chapters_it_uses(book):
    """第八章按改动前的第七章写成的新稿，等第七章复核完才能提交。"""
    ref = opening(book, "自己去值班", through="c7")
    work = written(book, "c8", f"陶宁把值班改到了周六。\n{QUIET}", "c7")
    text = ("c8/p1", "陶宁把值班改到了周六", "tao", "lin", "周六去值班", "changed")
    vet = passed(book, work, promise("a", *text, ref=ref))
    answered(book)
    with pytest.raises(StaleSource):
        commit.accept(book, vet, BY)


# ---- 重复与并发 ----


def test_the_same_request_is_done_once(book):
    vet = passed(book, written(book, "c6", AGREED, "c5"), entities=[person("zhou", "周老师", "c6/p1")])
    first = commit.accept(book, vet, BY, request="改第六章")
    again = commit.accept(book, vet, BY, request="改第六章")
    assert again == {**first, "repeated": True} and len(book.commits("b")) == 7
    with pytest.raises(Conflict, match="别的内容"):
        commit.accept(book, vet, "别人", request="改第六章")
    commit.withdraw(book, "b", first["commit"], BY, "不改了")
    assert not commit.accept(book, vet, BY, request="改第六章")["current"], "已经撤回的不能说成现在有效"


def test_a_change_during_preparation_is_noticed(book, monkeypatch):
    """事务外算好之后别处又提交了，重算后按新的状态写入。"""
    vet = passed(book, written(book, "c11", QUIET, "c10"))
    prepare, inner, times = commit._accepting, book.transaction, []
    monkeypatch.setattr(commit, "_accepting", lambda *args: times.append(1) or prepare(*args))

    def interrupted(*, write=True):
        if write and len(times) == 1 and not book._db.in_transaction:
            with Library.open(book.path) as other:
                commit.confirm(other, "b", commit.sheet(other, "b")["scenes"][:1], BY)
        return inner(write=write)

    monkeypatch.setattr(book, "transaction", interrupted)
    receipt = commit.accept(book, vet, BY)
    assert len(times) == 2 and [e["kind"] for e in book.commits("b")[-2:]] == ["confirm", "accept"]
    assert book.commits("b")[-1]["commit"] == receipt["commit"]


def test_two_drafts_of_one_chapter_cannot_both_win(book):
    one = passed(book, written(book, "c10", f"周五陶宁没有去。\n{QUIET}", "c9"))
    two = passed(book, written(book, "c10", f"周五下了雨。\n{QUIET}", "c9", again=1))
    commit.accept(book, one, BY)
    with pytest.raises(StaleSource):
        commit.accept(book, two, BY)


def test_nothing_goes_around_the_entry(book):
    with pytest.raises(Conflict, match="生效入口"):
        book.save_text("b", "c1", "换一句。", base="r1", activate=True)
    memory_before = memory.state(book, "b")
    packet = memory.brief(book, "b", ["c3"], tasks=["changes"])[0]
    memory.register(book, *twice(book, packet, reply(packet, [person("feng", "风", "c3/p2")], [])))
    assert memory.state(book, "b") == memory_before, "自行登记的不算数"


# ---- 定稿 ----


def test_a_person_confirms_what_they_read(book):
    seen = commit.sheet(book, "b")["scenes"]
    receipt = commit.confirm(book, "b", seen, BY)
    assert len(receipt["confirmed"]) == 10 and not receipt["refused"]
    again = commit.confirm(book, "b", seen, BY)
    assert again["commit"] is None and len(again["already"]) == 10
    answered(book)
    now = standings(book, "b")
    assert now["c6"].status == PROVISIONAL and now["c9"].status == FINAL
    late = commit.confirm(book, "b", seen, BY)
    why = {r["scene"]: r["why"] for r in late["refused"]}
    assert why == {"c6": "看过的不是现在这一稿", **dict.fromkeys(["c7", "c8", "c10"], "正在复核")}


def test_a_confirmation_is_tied_to_the_basis_not_only_the_text(book):
    seen = [r for r in commit.sheet(book, "b")["scenes"] if r["scene"] == "c7"]
    commit.confirm(book, "b", seen, BY)
    answered(book)
    commit.keep(book, "b", "c7", BY, "照旧", [{"at": "c6/p2", "quote": "只限这一次"}])
    now = standings(book, "b")
    assert now["c7"].status == PROVISIONAL, "依据变过，要重新确认"
    refused = commit.confirm(book, "b", seen, BY)["refused"]
    assert [r["why"] for r in refused] == ["稿子没变，但它的依据后来变过，请重看"]
