"""核验候选稿。回件都是预先写好的，稿子用记录式短句，不调用模型。"""

import pytest
from memory_helpers import change, person, remember, reply, save
from plan_helpers import QUIET, adopt, opening, put, tell
from test_writing import FIXED, packed
from vetting_helpers import (
    LETTER,
    NONE,
    PEOPLE,
    SAID,
    UNTOLD,
    checked,
    do,
    draft,
    following,
    give,
    issue,
    know,
    move,
    work_of,
)

from nocelaios import memory, vetting, writing
from nocelaios.errors import Conflict, InvalidInput, NotFound, StaleSource


@pytest.fixture
def book(library):
    return tell(library)


# ---- 在没有生效的稿子上提取 ----


def test_a_clean_draft_passes_without_touching_the_book(book):
    before = ([(s.id, s.active) for s in book.scenes("b")], book.memory_sets("b"))
    ref = opening(book, "送回雨伞")
    kept = change(
        "a", "promise", "c6/p1", "林岑把雨伞还给了陶宁",
        who="lin", to="tao", what="送回雨伞", op="kept", ref=ref,
    )  # fmt: skip
    vet, found = checked(book, f"林岑把雨伞还给了陶宁。\n{QUIET}", kept)
    assert found == []
    assert do(book, vet) == "judge"
    sent = give(book, vet, NONE)[0]
    assert "[c6/p1] 林岑把雨伞还给了陶宁。" in sent and "天晴就把雨伞送回来" in sent
    assert do(book, vet) == "passed"
    assert vetting.require_passed(book, vet).id == vet
    after = ([(s.id, s.active) for s in book.scenes("b")], book.memory_sets("b"))
    assert after == ([*before[0], ("c6", None)], before[1]), "通过也不会生效或登记故事记忆"
    assert book.verify()["ok"]


def test_the_two_extractions_see_the_draft_as_a_new_scene(book):
    vet = vetting.start(book, draft(book, "林岑把雨伞还给了陶宁。"))
    text = vetting.brief(book, move(book, vet))
    assert "林岑把雨伞还给了陶宁" in text and "c6" in text
    assert do(book, vet) == "extract"
    with pytest.raises(StaleSource):
        vetting.record(book, {**move(book, vet), "do": "audit"}, "x", FIXED)


def test_a_vet_needs_a_chosen_draft(book):
    work = writing.start(book, packed(book), "c6")
    with pytest.raises(InvalidInput, match="还没有选定"):
        vetting.start(book, work)


def test_a_chapter_of_several_scenes_is_checked_together(book):
    first = draft(book, "林岑把雨伞还给了陶宁。", chapter=6)
    second = draft(book, f"陶宁把雨伞收进柜子。\n{QUIET}", scene="c6b", after=first, chapter=6)
    vet = vetting.load(book, vetting.start(book, second))
    assert [p["scene"] for p in vet.parts] == ["c6", "c6b"]
    assert vet.payload["through"] == "c5"
    text = vetting.brief(book, move(book, vet.id))
    assert "林岑把雨伞还给了陶宁" in text and "陶宁把雨伞收进柜子" in text


def test_an_inactive_scene_in_front_cannot_be_skipped(book):
    book.save_text("b", "c5b", "还没有生效的一场。", chapter=5)
    with pytest.raises(InvalidInput):
        vetting.start(book, draft(book, "雨停了。"))


def test_facts_lost_to_a_misquote_are_handed_to_the_reader(book):
    vet = vetting.start(book, draft(book, "林岑把雨伞还给了陶宁。"))
    packet = vetting.load(book, vet).payload["packet"]
    row = {"item": "umbrella", "from_": "lin", "to": "tao", "how": "return"}
    bad = reply(packet, [], [change("a", "hold", "c6/p1", "林岑归还了雨伞", **row)])
    give(book, vet, bad, bad)
    vetting.prepare(book, vet)
    sent = vetting.brief(book, move(book, vet))
    assert "全稿：提取时登记过“hold | " in sent and "item=雨伞" in sent and "没有采用" in sent


def test_the_reader_is_told_who_cannot_know_a_passage(library):
    said = [("他们在街上碰见。", ["lin", "tao"]), ("林岑想起那封信。", ["lin"]), ("起风了。", [])]
    records = [
        {"id": f"p{n}", "text": text, "visible_to": [*who, "reader"]} for n, (text, who) in enumerate(said, 1)
    ]
    revision = {"id": "r1", "parent": None, "records": records}
    bundle = {"book_id": "b", "scene_id": "c5", "revisions": [revision], "active_revision": "r1"}
    library.import_scene(bundle, 1)
    work = draft(library, "林岑和陶宁都没有说话。", cast=PEOPLE)
    both = [person("lin", "林岑", "c6/p1"), person("tao", "陶宁", "c6/p1")]
    vet = checked(library, "", entities=both, work=work)[0]
    sent = vetting.brief(library, move(library, vet))
    assert "- c5/p2：陶宁不在场或看不到" in sent and sent.count("不在场或看不到") == 1
    give(library, vet, issue("知情", "c6/p1", "林岑和陶宁都没有说话", searched=["信"]))
    assert "- c5/p2：陶宁不在场或看不到" in vetting.brief(library, move(library, vet)), "复核也看得到"


# ---- 程序硬检查 ----


def test_handing_over_something_held_by_someone_else(book):
    zhou = person("zhou", "周明", "c6/p1")
    gives = change(
        "a", "hold", "c6/p1", "陶宁把雨伞送给了周明", item="umbrella", from_="tao", to="zhou", how="give"
    )
    vet, found = checked(book, "陶宁把雨伞送给了周明。", gives, entities=[zhou])
    assert found == [("归属", "conflict", "c6/p1")]
    finding = vetting.load(book, vet).findings[0]
    assert "雨伞在林岑手里" in finding["message"] and "由陶宁交出" in finding["message"]
    assert {"at": "c1/p1", "quote": "林岑向陶宁借走了雨伞"} in finding["evidence"]


def debt(change_id, at, quote, op, amount, **fields):
    given = {"who": "lin", "to": "tao", "unit": "元", "op": op, "amount": amount, **fields}
    return change(change_id, "debt", at, quote, **given)


@pytest.fixture
def owing(book):
    """第六章起林岑欠陶宁三十元。"""
    save(book, "c6", "林岑向陶宁借了三十元。", 6)
    remember(book, "c6", [], debt("a", "c6/p1", "林岑向陶宁借了三十元", "borrow", 30))
    return book


@pytest.mark.parametrize(
    "text, op, amount, wanted",
    [
        ("林岑还了陶宁二十元。", "repay", 20, []),
        ("林岑还了陶宁四十元。", "repay", 40, [("账目", "conflict", "c7/p1")]),
        ("林岑又还了陶宁四十元，两清。", "clear", 40, [("账目", "missing", "c7/p1")]),
        ("林岑又还了陶宁三十元，两清。", "clear", 30, []),
        ("林岑还欠陶宁三十元。", "balance", 30, []),
        ("林岑还欠陶宁十元。", "balance", 10, [("账目", "conflict", "c7/p1")]),
    ],
)
def test_debts_are_recomputed_from_every_entry(owing, text, op, amount, wanted):
    work = draft(owing, text, scene="c7", through="c6")
    vet, found = checked(owing, text, debt("a", "c7/p1", text[:-1], op, amount), work=work)
    assert found == wanted


def test_the_same_promise_cannot_be_kept_twice(book):
    again = change(
        "a", "promise", "c6/p1", "林岑把雨伞还给了陶宁", who="lin", to="tao", what="送回雨伞", op="kept"
    )
    vet, found = checked(book, "林岑把雨伞还给了陶宁。", again)
    assert found == [("承诺", "missing", "c6/p1")], "没有写明是哪一件时要求说清"


def test_knowing_without_a_source_is_pointed_out(book):
    text = "林岑早就知道陶宁抽屉里有一封信。"
    found = checked(book, text, know("a", "c6/p1", text[:-1], "lin", "陶宁有一封没拆的信"))[1]
    assert found == [("知情", "missing", "c6/p1")]


def test_being_told_in_the_draft_is_a_source(book):
    text = "陶宁告诉林岑抽屉里有一封信。"
    told = know("a", "c6/p1", text[:-1], "lin", "陶宁有一封没拆的信", "told", from_="tao")
    assert checked(book, text, told)[1] == []


def test_old_problems_in_the_book_are_not_charged_to_the_draft(book):
    save(book, "c6", "陶宁把雨伞借给了周明。", 6)
    wrong = change(
        *("a", "hold", "c6/p1", "陶宁把雨伞借给了周明"),
        **{"item": "umbrella", "from_": "tao", "to": "zhou", "how": "lend"},
    )
    remember(book, "c6", [person("zhou", "周明", "c6/p1")], wrong)
    assert memory.history(book, "b", through="c6")[1].summary["issues"], "前文自己有一处矛盾"
    work = draft(book, "雨停了。", scene="c7", through="c6")
    assert checked(book, "雨停了。", work=work)[1] == []


def test_a_person_must_not_learn_what_the_plan_still_hides(book):
    hide = {"until": 9, "from": ["lin", "reader"], "what": "陶宁有一封没拆的信", "terms": [["没拆的信"]]}
    adopt(book, put("letter", "line", "信的事最后才说开", hide=hide, due=[9, 12]))
    told = know("a", "c6/p1", "陶宁把没拆的信拿给林岑看", "lin", "陶宁有一封没拆的信", "told", from_="tao")
    vet, found = checked(book, f"陶宁把没拆的信拿给林岑看。\n{QUIET}", told)
    assert found == [("揭示", "conflict", "c6/p1")]
    sent = vetting.brief(book, move(book, vet))
    assert "# 请特别留意" in sent and "才让读者知道" in sent


@pytest.mark.parametrize(
    "extra, level", [({}, "hint"), ({"source": "author", "approval": "第六章还伞"}, "conflict")]
)
def test_an_author_deadline_must_be_met_and_a_soft_one_only_reminds(book, extra, level):
    ref = opening(book, "送回雨伞")
    adopt(book, put("umbrella", "line", "还伞", refs=[ref], due=[6, 6], **extra))
    vet, found = checked(book, "雨停了。")
    assert found == [("期限", level, None)]


def test_marks_left_in_the_text_must_go(book):
    vet, found = checked(book, "他想起那把伞〔第1章 c1/p1〕。")
    assert found == [("夹带", "conflict", "c6/p1")]


def test_what_two_readings_cannot_settle_waits(book):
    vet = vetting.start(book, draft(book, "雨伞到了陶宁手里。"))
    packet = vetting.load(book, vet).payload["packet"]
    row = {"item": "umbrella", "from_": "lin", "to": "tao"}
    one = change("a", "hold", "c6/p1", "雨伞到了陶宁手里", how="return", **row)
    give(book, vet, reply(packet, [], [one]), reply(packet, [], []))
    assert do(book, vet) == "review"
    items = vetting.assessed(book, vetting.load(book, vet))["items"]
    unsure = [{"id": i["id"], "decision": "unsure"} for i in items]
    give(book, vet, vetting.canonical({"packet": packet, "decisions": unsure}))
    vetting.prepare(book, vet)
    assert [(f["kind"], f["level"], f["status"]) for f in vetting.load(book, vet).findings] == [
        ("归属", "unclear", "open")
    ]
    give(book, vet, NONE)
    assert do(book, vet) == "held"
    vetting.answer(book, vet, "f1", "主创", "有意不写是谁送来的")
    assert do(book, vet) == "passed"


# ---- 通读核对 ----


@pytest.fixture
def talk(book):
    """程序查不出问题，要靠通读才能看出林岑没有办法知道那封信。"""
    vet, found = checked(book, f"{LETTER}\n{QUIET}")
    assert found == []
    return vet


def status(library, vet):
    return [(f["id"], f["status"]) for f in vetting.load(library, vet).findings]


def test_reading_can_look_up_the_text_before_deciding(book, talk):
    give(book, talk, "【查原文】\n没拆的信\nc2/p1\nc9")
    sent = vetting.brief(book, move(book, talk))
    assert "## 查原文：没拆的信" in sent and "陶宁抽屉里压着一封没拆的信" in sent
    assert "没有" in sent.partition("## 查原文：c9")[2]
    give(book, talk, UNTOLD)
    finding = vetting.load(book, talk).findings[0]
    assert (finding["by"], finding["level"], finding["status"]) == ("model", "missing", "new")
    assert do(book, talk) == "second"


def test_the_second_reader_sees_the_passage_not_who_raised_it(book, talk):
    give(book, talk, UNTOLD)
    sent = vetting.brief(book, move(book, talk))
    assert "## f1（知情）" in sent and SAID in sent and "说明：前文没有人告诉过他" in sent
    assert "“信 林岑”在前文同一段里同时出现 0 处" in sent, "程序按写下的词重查一遍"
    assert "model" not in sent and "【查原文】" not in sent


@pytest.mark.parametrize(
    "word, status_, then",
    [("成立", "open", "held"), ("不成立", "dismissed", "passed"), ("拿不准", "open", "held")],
)
def test_only_a_refuted_finding_goes_away(book, talk, word, status_, then):
    give(book, talk, UNTOLD, f"{word} | f1 | 理由\nend")
    assert status(book, talk) == [("f1", status_)] and do(book, talk) == then


def test_what_the_program_worked_out_is_not_dismissed_on_a_hunch(owing):
    text = "林岑还欠陶宁十元。"
    work = draft(owing, text, scene="c7", through="c6")
    vet, _ = checked(owing, text, debt("a", "c7/p1", text[:-1], "balance", 10), work=work)
    give(owing, vet, NONE)
    assert move(owing, vet)["of"] == ["f1"]
    give(owing, vet, "不成立 | f1 | 也许后来还过\nend")
    assert status(owing, vet) == [("f1", "open")], "算出来的冲突不能凭一句话驳回"
    with pytest.raises(InvalidInput, match="没有新的出处"):
        vetting.answer(owing, vet, "f1", "主创", "后来还过", [])
    with pytest.raises(NotFound):
        vetting.answer(owing, vet, "f1", "主创", "后来还过", ["c6/p9"])
    vetting.answer(owing, vet, "f1", "主创", "街上还过", ["c4/p2"])
    assert QUIET in vetting.brief(owing, move(owing, vet)).partition("补充依据：")[2]
    give(owing, vet, "不成立 | f1 | 补充的原文写明了\nend")
    assert (status(owing, vet), do(owing, vet)) == ([("f1", "dismissed")], "passed")


@pytest.mark.parametrize(
    "bad, why",
    [
        (issue("知情", "c6/p9", "", searched=["信"]), "候选稿的这一段里没有这句话"),
        (issue("知情", "c6/p1", "那封拆过的信", searched=["信"]), "候选稿的这一段里没有这句话"),
        (issue("事实", "c6/p1", SAID, evidence=["c2/p1 陶宁把信拆开了"]), "所引依据 c2/p1 里没有这句话"),
        (issue("事实", "c6/p1", SAID, evidence=["c8/p1 陶宁把信拆开了"]), "所引依据 c8/p1 里没有这句话"),
    ],
)
def test_a_misquote_is_sent_back_once_and_never_kept(book, talk, bad, why):
    good = issue("事实", "c6/p1", "那封没拆的信", evidence=["c2/p1 一封没拆的信"])
    give(book, talk, f"{bad}\n{good}")
    assert do(book, talk) == "judge" and why in vetting.brief(book, move(book, talk))
    give(book, talk, "【查原文】\n信", "【查原文】\n伞")
    assert move(book, talk)["final"]
    assert "这是最后一轮" in vetting.brief(book, move(book, talk))
    with pytest.raises(InvalidInput, match="最后一轮"):
        give(book, talk, "【查原文】\n信")
    give(book, talk, f"{bad}\n{good}")
    shown = vetting.show(book, talk)
    assert [f["quote"] for f in shown["findings"]] == ["那封没拆的信"]
    assert [d["why"] for d in shown["dropped"]] == [why], "没有采用的也留底"


def test_a_miscounted_passage_is_put_right_when_the_sentence_is_unique(book, talk):
    give(book, talk, issue("事实", "c6/p9", SAID, evidence=["c2/p7 陶宁抽屉里压着一封没拆的信"]))
    finding = vetting.load(book, talk).findings[0]
    assert (finding["at"], finding["evidence"][0]["at"]) == ("c6/p1", "c2/p1")


def test_a_repeated_sentence_needs_the_right_passage(book, talk):
    give(book, talk, issue("事实", "c6/p1", SAID, evidence=[f"c2/p7 {QUIET}"]))
    assert "所引依据 c2/p7 里没有这句话" in vetting.brief(book, move(book, talk)), "同一句在几章里都有"


@pytest.mark.parametrize(
    "text",
    [
        "没有问题",
        f"{NONE}\n{UNTOLD}",
        "【查原文】\n",
        issue("文笔", "c6/p1", SAID, searched=["信"]),
        issue("知情", "c6/p1", SAID),
        issue("知情", "c6/p1", SAID, why="", searched=["信"]),
        "【问题】知情\n查过=信\n说明=没有写原句",
    ],
)
def test_a_reading_that_breaks_the_form_leaves_no_trace(book, talk, text):
    steps = vetting.load(book, talk).steps
    with pytest.raises(InvalidInput):
        give(book, talk, text)
    assert vetting.load(book, talk).steps == steps


@pytest.mark.parametrize(
    "text",
    [
        "成立 | f1 | 理由",
        "成立 | f2 | 理由\nend",
        "成立 | f1 | 甲\n不成立 | f1 | 乙\nend",
        "end",
        "也许 | f1 | 理由\nend",
    ],
)
def test_a_second_reading_must_settle_every_point(book, talk, text):
    give(book, talk, UNTOLD)
    with pytest.raises(InvalidInput):
        give(book, talk, text)
    assert do(book, talk) == "second"


# ---- 解决发现 ----


@pytest.fixture
def held(book, talk):
    give(book, talk, UNTOLD, "成立 | f1 | 没有人告诉过他\nend")
    return talk


def test_a_person_can_rule_and_it_only_counts_for_this_draft(book, held):
    vetting.rule(book, held, "f1", "wilson", "他前世就知道")
    assert (status(book, held), do(book, held)) == ([("f1", "ruled")], "passed")
    with pytest.raises(InvalidInput):
        vetting.rule(book, held, "f1", "wilson", "再说一次")
    other = draft(book, f"{LETTER}\n雨停了。\n{QUIET}", again=1)
    assert vetting.load(book, vetting.start(book, other)).findings == []


def test_findings_go_back_to_the_writer_and_a_new_draft_is_checked_afresh(book, held):
    work = work_of(book, held)
    assert vetting.send(book, held) == [work]
    now = following(book, work)
    sent = writing.brief(book, now)
    assert SAID in sent and "复核：没有人告诉过他" in sent
    assert not vetting.check(book, held)["usable"], "等主创重新选定期间不能放行"
    writing.record(book, now, f"【改稿】d1\n【原句】\n{LETTER}\n【改为】\n林岑没有说话。", FIXED)
    while following(book, work)["do"] != "settle":
        writing.record(book, following(book, work), "选=甲\n理由=顺", {**FIXED, "run": "s"})
    writing.settle(book, work)
    assert {r["kind"] for r in vetting.check(book, held)["reasons"]} >= {"draft_changed"}
    with pytest.raises(StaleSource):
        vetting.require_passed(book, held)
    fresh = vetting.start(book, work)
    assert fresh != held and do(book, fresh) == "extract"


def keep(library, vet, note):
    vetting.send(library, vet)
    work = work_of(library, vet)
    writing.record(library, following(library, work), f"【想法】{note}\n【留用】d1", FIXED)
    writing.settle(library, work)


def test_a_writer_who_keeps_the_draft_can_point_to_the_source(book, held):
    keep(book, held, "第二章写过，见 c2/p1。")
    assert vetting.listen(book, held) == 1
    assert vetting.listen(book, held) == 0
    assert move(book, held)["of"] == ["f1"]
    sent = vetting.brief(book, move(book, held))
    assert "补充依据：〔第2章 c2/p1〕陶宁抽屉里压着一封没拆的信" in sent
    give(book, held, "成立 | f1 | 那一段只有陶宁在\nend")
    assert do(book, held) == "held"


def test_keeping_the_draft_without_a_source_changes_nothing(book, held):
    keep(book, held, "我觉得没有问题。")
    assert vetting.listen(book, held) == 0
    assert do(book, held) == "held"
    with pytest.raises(Conflict, match="没有新的进展"):
        vetting.send(book, held)


# ---- 依据变了 ----


def test_a_changed_book_memory_or_plan_makes_a_vet_stale(book, talk):
    assert vetting.start(book, work_of(book, talk)) == talk, "什么都没变就是同一次核验"
    late = move(book, talk)
    adopt(book, put("r", "rule", "这一章不写雨", source="author", approval="不写雨"))
    assert not vetting.check(book, talk)["usable"]
    with pytest.raises(StaleSource):
        vetting.brief(book, late)
    with pytest.raises(StaleSource):
        vetting.record(book, late, NONE, FIXED)


def test_a_late_reply_does_not_count(book, talk):
    late = move(book, talk)
    give(book, talk, "【查原文】\n信")
    with pytest.raises(StaleSource, match="新的一步"):
        vetting.record(book, late, NONE, FIXED)


def test_an_edit_in_an_earlier_chapter_makes_a_passed_vet_unusable(book, talk):
    give(book, talk, NONE)
    vetting.require_passed(book, talk)
    save(book, "c1", "林岑向陶宁借走了雨伞。\n林岑答应陶宁，明天就把雨伞送回来。", 1, base="r1")
    with pytest.raises(StaleSource):
        vetting.require_passed(book, talk)


def test_an_unfinished_or_held_vet_is_refused(book, talk):
    with pytest.raises(Conflict, match="还没有通过核验"):
        vetting.require_passed(book, talk)
    give(book, talk, UNTOLD, "成立 | f1 | 理由\nend")
    with pytest.raises(Conflict) as refused:
        vetting.require_passed(book, talk)
    assert refused.value.details["open"] == ["f1"]


def test_after_the_plan_changes_the_extraction_need_not_be_repeated(book, talk):
    old = vetting.load(book, talk)
    adopt(book, put("a", "line", "雨停以后再说", due=[9, 12]))
    work = writing.start(book, packed(book), "c6", carry=[f"{work_of(book, talk)}:d1"])
    writing.settle(book, work)
    fresh = vetting.start(book, work)
    assert fresh != talk and do(book, fresh) == "prepare"
    assert vetting.load(book, fresh).replies == old.replies
    assert do(book, vetting.start(book, work, again=1)) == "extract", "有意另做一次时从头提取"


def test_checking_stays_on_with_all_creative_help_off(book):
    work = writing.start(book, packed(book, memory=False, cast=PEOPLE), "c6", rehearse=False)
    writing.record(book, following(book, work), f"【正文】\n{LETTER}", FIXED)
    writing.settle(book, work)
    text = "林岑说"
    vet, found = checked(book, "", know("a", "c6/p1", text, "lin", "陶宁有一封没拆的信"), work=work)
    assert found == [("知情", "missing", "c6/p1")]


def test_a_stale_vet_starts_over_from_the_program_check(book):
    """创作时没有带计划，计划变了稿子仍然有效，只有核验要重新做。"""
    work = draft(book, "雨停了。", cast=PEOPLE, memory=False)
    old, _ = checked(book, "", work=work)
    give(book, old, NONE)
    adopt(book, put("a", "line", "雨停以后再说", due=[6, 6]))
    assert writing.check(book, work)["usable"] and not vetting.check(book, old)["usable"]
    fresh = vetting.start(book, work)
    assert fresh != old and do(book, fresh) == "prepare"
    vetting.prepare(book, fresh)
    assert vetting.start(book, work) == fresh
    assert "雨停以后再说" in vetting.brief(book, move(book, fresh))
