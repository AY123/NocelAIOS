"""生效、改稿影响、复核、撤回和定稿。回件都是预先写好的，不调用模型。"""

import sqlite3

import pytest
from commit_helpers import BY, passed, paused, promise, publish, written
from memory_helpers import change, person, reply, twice
from plan_helpers import QUIET, adopt, opening, put, tell
from vetting_helpers import draft

from nocelaios import Library, basis, commit, context, lookups, memory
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


def test_only_the_latest_change_can_be_taken_back(book):
    first = answered(book)
    second = publish(book, "c6", AGREED.replace("这一次", "两次"), "c5")
    with pytest.raises(Conflict, match="先撤回后来的") as stopped:
        commit.withdraw(book, "b", first["commit"], BY, "不改了")
    assert stopped.value.details["by"] == second["commit"]
    commit.withdraw(book, "b", second["commit"], BY, "不改了")
    assert book.revision("b", "c6").text == AGREED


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
    with pytest.raises(Conflict, match="未切换"):
        book.add_commit("b", "手写", {"kind": "accept", "by": BY, "parts": []}, [("c6", "r9", "r1")])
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


# ---- 牵连到哪里为止 ----


def debt(at, quote, op, amount):
    return change("d", "debt", at, quote, who="lin", to="tao", op=op, amount=amount, unit="元")


def test_a_change_that_makes_the_accounts_clash_pauses_the_chapter(library):
    """借款改小以后，后文还的比欠的多。原先没有的矛盾是哪一章引出的，那一章就要复核。"""
    tell(library)
    commit.takeover(library, "b", BY, "接管")
    lend, repay = "林岑向陶宁借了50元。", "林岑还给陶宁40元。"
    publish(library, "c6", f"{lend}\n{QUIET}", "c5", debt("c6/p1", lend, "borrow", 50))
    publish(library, "c7", f"{repay}\n{QUIET}", "c6", debt("c7/p1", repay, "repay", 40))
    raised(library, 20)
    reasons = commit.status(library, "b")["review"][0]["reasons"]
    assert paused(library) == {"c7": True} and any("还的比欠的多" in r for r in reasons), reasons
    with pytest.raises(Conflict, match="对不上"):
        commit.keep(library, "b", "c7", BY, "照旧", [{"at": "c6/p1", "quote": "借了20元"}])


@pytest.fixture
def ledger(library):
    """第六章借钱，第七章又借钱、另外还了伞，第八章还钱，第九章再借伞。"""
    tell(library)
    commit.takeover(library, "b", BY, "接管")
    umbrella = {"item": "umbrella", "from_": "lin", "to": "tao", "how": "return"}
    again = {"item": "umbrella", "from_": "tao", "to": "lin", "how": "lend"}
    lend = "林岑向陶宁借了20元。"
    publish(library, "c6", f"{lend}\n{QUIET}", "c5", debt("c6/p1", lend, "borrow", 20))
    more, back = "林岑又向陶宁借了30元。", "林岑把雨伞还给了陶宁。"
    publish(
        *(library, "c7", f"{more}\n{QUIET}\n{back}\n{QUIET}", "c6"),
        *(debt("c7/p1", more, "borrow", 30), change("h", "hold", "c7/p3", back, **umbrella)),
    )
    repay, borrow = "林岑还给陶宁10元。", "陶宁又把雨伞借给了林岑。"
    publish(library, "c8", f"{repay}\n{QUIET}", "c7", debt("c8/p1", repay, "repay", 10))
    publish(library, "c9", f"{borrow}\n{QUIET}", "c8", change("h", "hold", "c9/p1", borrow, **again))
    return library


def raised(library, amount=50):
    lend = f"林岑向陶宁借了{amount}元。"
    return publish(library, "c6", f"{lend}\n{QUIET}", "c5", debt("c6/p1", lend, "borrow", amount))


def test_another_matter_in_the_same_chapter_is_left_alone(ledger):
    """第七章因为借款要复核。第九章只用到第七章里还伞的事，不跟着暂停。"""
    raised(ledger)
    assert paused(ledger) == {"c7": True, "c8": False}
    assert commit.audit(ledger, "b")["ok"]
    owed = memory.state(ledger, "b")["debts"]
    assert [d["balance"] for d in owed] == [70], "换稿不重复记账"


def test_a_doubt_about_the_whole_chapter_reaches_all_of_it(ledger):
    commit.suspect(ledger, "b", "c7", BY, "这一章的前提变了")
    assert paused(ledger) == {"c7": True, "c8": False, "c9": False}
    assert commit.audit(ledger, "b")["ok"]


def test_a_doubt_about_one_sentence_reaches_only_what_rests_on_it(ledger):
    commit.suspect(ledger, "b", "c7", BY, "伞是不是真还了", at="c7/p3", quote="林岑把雨伞还给了陶宁")
    assert paused(ledger) == {"c7": True, "c9": False} and commit.audit(ledger, "b")["ok"]


def test_a_new_ending_asks_only_the_next_chapter(ledger):
    """第八章结尾换了一句，第九章看一眼接不接得上就行。"""
    publish(
        *(ledger, "c8", "林岑还给陶宁10元。\n天黑了。", "c7"),
        debt("c8/p1", "林岑还给陶宁10元。", "repay", 10),
    )
    assert paused(ledger) == {"c9": True}
    assert "c8 的结尾改了" in commit.status(ledger, "b")["review"][0]["reasons"][0]


def test_a_later_change_adds_to_what_is_already_under_review(ledger):
    """两处先后改动各有各的牵连，后一次撤回时，前一次的还在。"""
    raised(ledger)
    commit.suspect(ledger, "b", "c9", BY, "伞不该在这里")
    second = raised(ledger, 60)
    assert paused(ledger) == {"c7": True, "c8": False, "c9": True}
    commit.withdraw(ledger, "b", second["commit"], BY, "还是五十")
    assert paused(ledger) == {"c7": True, "c8": False, "c9": True} and commit.audit(ledger, "b")["ok"]


def test_what_the_plan_rests_on_is_a_basis_too(library):
    """本章计划写明靠“没有查到”成立，前文后来有了，写成的一章要复核。"""
    tell(library)
    commit.takeover(library, "b", BY, "接管")
    whole, volume = put("whole", "book"), put("v1", "volume", chapters=[1, 9], in_="whole")
    adopt(
        library,
        whole,
        volume,
        put("ch6", "chapter", chapters=[6, 6], in_="v1", needs=[{"absent": [["医院"]]}]),
    )
    publish(library, "c6", QUIET, "c5")
    before = library.revision("b", "c3").text
    publish(library, "c3", f"{before}\n陶宁去了一趟医院。\n{QUIET}", "c2")
    review = commit.status(library, "b")["review"]
    assert "c6" in [r["scene"] for r in review] and commit.audit(library, "b")["ok"]
    reasons = next(r["reasons"] for r in review if r["scene"] == "c6")
    assert any("本章计划的依据" in r and "医院" in r for r in reasons), reasons


def test_a_stated_reason_at_takeover_counts(library):
    tell(library)
    needs = {"c4": [{"at": "c2/p1", "quote": "没拆的信"}], "c5": [{"absent": ["天晴了"]}]}
    commit.takeover(library, "b", BY, "接管", needs=needs)
    publish(library, "c2", f"陶宁抽屉里压着一封拆开的信。\n天晴了。\n{QUIET}", "c1")
    assert paused(library) == {"c4": True, "c5": True} and commit.audit(library, "b")["ok"]
    with pytest.raises(InvalidInput, match="依据只能写"):
        commit.takeover(library, "b", BY, "接管", needs={"c4": [{"随便": "写"}]})


def test_a_new_chapter_cannot_name_a_paused_one_as_its_basis(ledger):
    """取材和核验都不给复核中的章。提交时另外写明依据了它，也一样拦下。"""
    raised(ledger)
    vet = passed(ledger, written(ledger, "c10", QUIET, "c9", cast=[]))
    needs = {"c10": [{"at": "c7/p1", "quote": "林岑又向陶宁借了30元"}]}
    with pytest.raises(Conflict, match="前文还在复核") as stopped:
        commit.accept(ledger, vet, BY, needs=needs)
    assert stopped.value.details["scenes"] == ["c7"] and ledger.scene("b", "c10").active is None
    assert commit.accept(ledger, vet, BY)["parts"], "不依据它的照常提交"


def test_the_audit_notices_a_missed_pause(book, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(basis, "affected", lambda *_: {})
        answered(book)
    assert paused(book) == {}
    found = commit.audit(book, "b")
    assert not found["ok"] and [p["scene"] for p in found["problems"]] == ["c7", "c8", "c10"]


# ---- 一章几场、可见范围、对照 ----


def test_scenes_of_one_chapter_take_effect_together(library):
    tell(library)
    commit.takeover(library, "b", BY, "接管")
    first = draft(library, f"陶宁先到了。\n{QUIET}", chapter=6)
    second = draft(library, f"林岑后到。\n{QUIET}", scene="c6b", after=first, chapter=6)
    receipt = commit.accept(library, passed(library, second), BY)
    assert [p["scene"] for p in receipt["parts"]] == ["c6", "c6b"]
    # 只改后一场，前一场不动
    work = written(library, "c6b", f"林岑没有来。\n{QUIET}", "c6", chapter=6)
    receipt = commit.accept(library, passed(library, work), BY)
    assert [p["scene"] for p in receipt["parts"]] == ["c6b"]
    now = standings(library, "b")
    assert now["c6"].commit != now["c6b"].commit and paused(library) == {}
    assert commit.audit(library, "b")["ok"]


def test_agreed_visibility_takes_effect_with_the_text(library):
    """两次提取都说只有陶宁知道的一段，生效以后就不再发给别人。"""
    tell(library)
    commit.takeover(library, "b", BY, "接管")
    work = written(library, "c6", f"陶宁心里想，信是母亲写的。\n{QUIET}", "c5")
    vet = passed(library, work, visibility=[{"at": "c6/p1", "audience": ["tao"]}])
    receipt = commit.accept(library, vet, BY)
    chosen = library.revision("b", "c6")
    assert receipt["parts"][0]["to"] == chosen.id
    assert [sorted(r.visible_to) for r in chosen.records] == [["reader", "tao"], ["reader"]]
    assert commit.diff(library, "b", "c6")["from"] is None, "只补了可见范围，不算另一稿"


def test_two_versions_side_by_side(book):
    answered(book)
    shown = commit.diff(book, "b", "c6")
    assert (shown["from"], shown["to"]) == ("r1", "r2")
    old, new = "一直到散场，周老师那边都没有消息。", "散场前周老师同意了，说只限这一次代答。"
    assert shown["changes"] == [
        {"before": [{"at": "c6/p2", "text": old}], "after": [{"at": "c6/p2", "text": new}]}
    ]


def test_the_log_cannot_be_rewritten_and_old_libraries_upgrade(book, tmp_path):
    for statement in ("UPDATE commits SET payload = '{}'", "DELETE FROM commits", "DELETE FROM bases"):
        with pytest.raises(sqlite3.IntegrityError):
            book._db.execute(statement)
    with Library.create(tmp_path / "old.sqlite") as old:
        tell(old)
    raw = sqlite3.connect(tmp_path / "old.sqlite")
    raw.executescript("DROP TABLE commits; DROP TABLE bases; PRAGMA user_version = 7;")
    raw.close()
    with Library.open(tmp_path / "old.sqlite") as old:
        before = memory.state(old, "b")
        commit.takeover(old, "b", BY, "接管")
        assert memory.state(old, "b")["holders"] == before["holders"] and old.verify()["ok"]
