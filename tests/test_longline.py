import pytest
from memory_helpers import accept, change, person, remember, save
from plan_helpers import QUIET, adopt, found, give_back, only, opening, propose, put, tell

from nocelaios import NotFound, context, longline
from nocelaios.context import COMPLETE, REFUSED, SPLIT, ContextRequest
from nocelaios.plan import timing


@pytest.fixture
def story(library):
    return tell(library)


def settle(library):
    """主创已经看过的两件事都有长线接着，后面只看新出现的提醒。"""
    refs = {n: opening(library, w) for n, w in (("umbrella-line", "送回雨伞"), ("letter", "没拆的信"))}
    rest = {"rest": 99, "due": [90, 95]}
    return adopt(library, *(put(name, "line", refs=[ref], **rest) for name, ref in refs.items()))


def quiet(library, first, last):
    for number in range(first, last + 1):
        save(library, f"c{number}", QUIET, number)
        remember(library, f"c{number}", [])


# ---- 到期、逾期与留白 ----


def test_the_window_counts_both_ends():
    assert [timing([8, 10], n) for n in (7, 8, 10, 11)] == [
        ("early", 1),
        ("due", 2),
        ("due", 0),
        ("overdue", 1),
    ]


def test_quiet_chapters_are_not_nagged(story):
    settle(story)
    quiet(story, 6, 9)
    assert found(story) == [], "没有推进长线的日常不算问题"


def test_due_and_overdue_follow_the_text_not_the_plan(story):
    adopt(story, put("a", "line", refs=[opening(story, "送回雨伞")], due=[7, 8]))
    assert found(story, "due", "overdue") == []
    assert found(story, "due", "overdue", chapter=8) == [("due", "a")]
    late = only(story, "overdue", chapter=11)
    assert late["level"] == "now" and "已逾期 3 章" in late["message"]
    give_back(story)
    assert found(story, "due", "overdue", chapter=11) == [], "原文已经了结，不再催"


def test_a_due_line_that_was_never_planted_is_pointed_out(story):
    adopt(story, put("a", "line", "铺子被人盯上", due=[6, 8]))
    assert "还没有对应的承诺或线索" in only(story, "due")["message"]


def test_long_silence_is_mentioned_unless_the_lead_put_it_aside(story):
    ref = opening(story, "没拆的信")
    base = adopt(story, put("a", "line", refs=[ref], due=[80, 90]))
    assert found(story, "idle", chapter=31) == []
    assert only(story, "idle", chapter=32)["message"] == "30 章没有推进"
    calm = propose(story, {"op": "set", "id": "a", "rest": 60}, base=base)
    assert found(story, "idle", chapter=59, plan_id=calm) == []
    assert found(story, "idle", chapter=60, plan_id=calm) == [("idle", "a")]


def test_promises_nobody_picked_up_are_listed(story):
    promise, letter = opening(story, "送回雨伞"), opening(story, "没拆的信")
    base = adopt(story, put("a", "line", refs=[promise]))
    assert found(story, "unplanned") == [("unplanned", letter)]
    adopt(story, {"op": "leave", "refs": [letter], "why": "闲笔"})
    assert found(story, "unplanned") == []
    save(story, "c6", "陶宁把那封信翻了个面。", 6)
    step = {"what": "又看了那封信", "op": "advanced", "ref": letter}
    remember(story, "c6", [], change("a", "thread", "c6/p1", "陶宁把那封信翻了个面", **step))
    assert found(story, "unplanned") == [("unplanned", letter)], "随它去以后又有变化，要重新决定"
    dropped = propose(story, {"op": "drop", "id": "a", "why": "不写了"}, base=base)
    texts = [
        r["message"]
        for r in longline.remind(story, "b", plan_id=dropped)["reminders"]
        if r.get("ref") == promise
    ]
    assert texts == ["原来的长线已经放弃，读者可能还在等"]


# ---- 重现、兑现与重复回收 ----


def test_an_old_thing_reappearing_is_not_progress(story):
    adopt(
        story,
        put("a", "line", refs=[opening(story, "送回雨伞")], props=["umbrella"], who=["lin"], due=[20, 30]),
    )
    seen = only(story, "reappeared")
    assert "没有登记到任何人因此改变" in seen["message"]
    assert [m["at"] for m in seen["mentions"]] == ["c5/p1"]
    save(story, "c6", "林岑撑着雨伞去了码头，辞掉了修车的活。", 6)
    job = {"who": "lin", "aspect": "处境", "value": "辞了修车的活"}
    remember(story, "c6", [], change("a", "state", "c6/p1", "辞掉了修车的活", **job))
    seen = only(story, "reappeared")
    assert "同一段有变化" in seen["message"]
    assert [m["changes"] for m in seen["mentions"]] == [[], ["state"]]
    quiet(story, 7, 16)
    assert found(story, "reappeared") == [], "只提醒近十章里的"


def test_without_named_people_every_change_beside_the_old_thing_is_shown(story):
    letter = opening(story, "没拆的信")
    adopt(story, put("a", "line", refs=[letter], props=["那封信"], due=[20, 30]))
    save(story, "c6", "林岑看见那封信，把修车的活辞了。", 6)
    job = {"who": "lin", "aspect": "处境", "value": "辞了修车的活"}
    remember(story, "c6", [], change("a", "state", "c6/p1", "把修车的活辞了", **job))
    assert only(story, "reappeared")["mentions"][0]["changes"] == ["state"]


def test_a_closed_promise_asks_what_changed(story):
    adopt(story, put("a", "line", refs=[opening(story, "送回雨伞")], due=[20, 30]))
    give_back(story)
    asked = only(story, "confirm")
    assert [(c["who"], c["kind"], c["at"]) for c in asked["changes"]] == [(["lin", "tao"], "hold", "c6/p2")]


def test_a_payoff_without_any_consequence_shows_none(story):
    adopt(story, put("a", "line", refs=[opening(story, "送回雨伞")]))
    give_back(story, consequence=False)
    assert only(story, "confirm")["changes"] == []


def test_the_same_promise_is_not_collected_twice(story):
    ref = opening(story, "送回雨伞")
    adopt(story, put("a", "line", refs=[ref]), put("b", "line", "再还一次伞", refs=[ref], due=[20, 30]))
    give_back(story)
    key = {"who": "lin", "what": "得到钥匙", "at": "c6/p2", "quote": "陶宁把铺子的钥匙交给了林岑"}
    done = {"op": "settle", "id": "a", "result": "paid", "why": "还了", "changed": [key]}
    adopt(story, {**done, "evidence": [{"at": "c6/p1", "quote": "林岑把雨伞还给了陶宁"}]}, through="c6")
    assert found(story, "paid_twice", "confirm") == [("paid_twice", "b")]
    save(story, "c7", "林岑又一次把雨伞还给了陶宁。", 7)
    again = {"who": "lin", "to": "tao", "what": "送回雨伞", "op": "kept", "ref": ref}
    accept(story, "c7", change("a", "promise", "c7/p1", "又一次把雨伞还给了陶宁", **again))
    repeat = only(story, "no_beginning")
    assert repeat["at"] == "c7/p1" and [(m["ref"], m["at"]) for m in repeat["maybe"]] == [(ref, "c6/p1")]


def test_one_chapter_collecting_twice_is_a_conflict(story):
    ref = opening(story, "送回雨伞")
    adopt(story, put("a", "line", refs=[ref]))
    save(story, "c6", "林岑把雨伞还给了陶宁。\n林岑又把雨伞还给了陶宁。", 6)
    kept = {"who": "lin", "to": "tao", "what": "送回雨伞", "op": "kept", "ref": ref}
    first = change("a", "promise", "c6/p1", "林岑把雨伞还给了陶宁", **kept)
    remember(story, "c6", [], first, change("b", "promise", "c6/p2", "林岑又把雨伞还给了陶宁", **kept))
    twice = only(story, "paid_twice")
    assert (twice["lines"], twice["places"]) == (["a"], ["c6/p1", "c6/p2"])


# ---- 提前揭示 ----


HIDE = {"from": ["tao", "reader"], "what": "林岑要离开这条街", "terms": [["离开这条街", "搬走"]], "until": 20}


def learn(library, who, stance="knows"):
    save(library, "c6", "周明悄悄告诉陶宁，林岑过了年就要搬走。", 6)
    fact = {"who": who, "what": "林岑要搬走", "via": "told", "from": "zhou", "stance": stance}
    remember(
        *(library, "c6", [person("zhou", "周明", "c6/p1")]),
        change("a", "know", "c6/p1", "周明悄悄告诉陶宁，林岑过了年就要搬走", **fact),
    )


def test_secrets_told_too_early_are_caught(story):
    adopt(story, put("a", "line", hide=HIDE, due=[20, 30]))
    assert found(story, "leaked") == []
    learn(story, "tao")
    leaks = [r for r in longline.remind(story, "b")["reminders"] if r["kind"] == "leaked"]
    assert [(r["who"], r["at"], r["chapter"]) for r in leaks] == [("tao", "c6/p1", 6), ("reader", "c6/p1", 6)]
    assert all(r["level"] == "now" for r in leaks)


def test_other_people_knowing_or_doubting_is_not_a_leak(story):
    adopt(story, put("a", "line", hide={**HIDE, "from": ["tao"]}, due=[20, 30]))
    learn(story, "lin")
    assert found(story, "leaked") == []
    base = story.scene("b", "c6").active
    save(story, "c6", "周明悄悄告诉陶宁，林岑过了年就要搬走。陶宁不信。", 6, base=base)
    doubt = {"who": "tao", "what": "林岑要搬走", "via": "told", "stance": "doubts"}
    remember(story, "c6", [], change("a", "know", "c6/p1", "陶宁不信", **doubt))
    assert found(story, "leaked") == []


def test_a_secret_may_come_out_when_its_time_has_come(story):
    adopt(story, put("a", "line", hide={**HIDE, "until": 6}, due=[6, 30]))
    learn(story, "tao")
    assert found(story, "leaked") == []


def test_a_leak_stops_mattering_once_the_reveal_is_written(story):
    adopt(story, put("a", "line", hide={**HIDE, "until": 8}, due=[8, 30]))
    learn(story, "tao")
    told, seen = (r["message"] for r in longline.remind(story, "b", chapter=8)["reminders"][:2])
    assert "陶宁在第 6 章已经知道" in told and "核对读者是否已经看破" in seen
    assert found(story, "leaked", chapter=9) == []


def test_someone_unregistered_cannot_be_watched(story):
    adopt(story, put("a", "line", hide={**HIDE, "from": ["toa"]}, due=[20, 30]))
    assert only(story, "unknown_person")["who"] == ["toa"]


# ---- 依据变动 ----


def test_changed_grounds_pause_everything_that_rests_on_them(story):
    base = adopt(
        story,
        put("a", "line", "还伞时把话说开", needs=[{"holder": "umbrella"}], due=[20, 25]),
        put("b", "line", "合伙开店", needs=[{"on": "a"}], due=[30, 35]),
        put("n", "chapter", "开张", needs=[{"on": "b"}], chapters=[36, 36]),
        put("free", "line", "信的来历", needs=[{"at": "c2/p1", "quote": "一封没拆的信"}], due=[40, 45]),
    )
    assert found(story, "paused") == []
    save(story, "c6", "林岑把雨伞送给了路过的孩子。", 6)
    given = {"item": "umbrella", "from_": "lin", "to": "child", "how": "give"}
    remember(
        *(story, "c6", [person("child", "孩子", "c6/p1")]),
        change("a", "hold", "c6/p1", "林岑把雨伞送给了路过的孩子", **given),
    )
    held = [r for r in longline.remind(story, "b")["reminders"] if r["kind"] == "paused"]
    assert [r["id"] for r in held] == ["a", "b", "n"], "直接和间接的都在，先因后果，无关的不受影响"
    assert (held[0]["reasons"][0]["before"], held[0]["reasons"][0]["now"]) == ("lin", "child")
    assert held[1]["reasons"][0]["via"] == "a"
    # 内容不变、只确认依据，下游随之恢复
    kept = propose(story, {"op": "keep", "id": "a", "why": "伞不在也能说开"}, base=base, through="c6")
    assert found(story, "paused", plan_id=kept) == []
    # 内容改了，下游各自复核
    changed = propose(
        *(story, put("a", "line", "没有伞也去见一面", needs=[{"holder": "umbrella"}])),
        **{"base": base, "through": "c6"},
    )
    held = [r for r in longline.remind(story, "b", plan_id=changed)["reminders"] if r["kind"] == "paused"]
    assert [(r["id"], r["reasons"][0]["message"]) for r in held][0] == ("b", "所依赖的计划 a 改过了")
    last = propose(story, {"op": "keep", "id": "b", "why": "仍然成立"}, base=changed, through="c6")
    assert found(story, "paused", plan_id=last) == []


def test_every_kind_of_ground_is_watched(story):
    ref = opening(story, "送回雨伞")
    needs = {
        "quote": {"at": "c4/p1", "quote": "陶宁在铺子里记账"},
        "state": {"state": ["tao", "处境"]},
        "relation": {"relation": ["tao", "lin"]},
        "debt": {"debt": ["lin", "tao"]},
        "number": {"number": ["tao", "年龄"]},
        "opening": {"opening": ref},
        "absent": {"absent": [["陶宁"], ["答应", "同意"]]},
    }
    adopt(story, *(put(name, "line", needs=[need]) for name, need in needs.items() if name != "absent"))
    text = "陶宁把雨伞记在账上，说自己二十岁，借给林岑五元钱，心里很感激，也同意关掉铺子。林岑还了伞。"
    adopt(story, put("absent", "line", needs=[{"absent": [["陶宁"], ["同意"]]}]))
    save(story, "c6", text, 6)
    remember(
        *(story, "c6", []),
        change("a", "state", "c6/p1", "同意关掉铺子", who="tao", aspect="处境", value="要关铺子"),
        change("b", "relation", "c6/p1", "心里很感激", who="tao", to="lin", value="感激"),
        change("c", "debt", "c6/p1", "借给林岑五元钱", who="lin", to="tao", op="borrow", amount=5, unit="元"),
        change("d", "number", "c6/p1", "说自己二十岁", who="tao", measure="年龄", value=20, unit="岁"),
        change(
            "e", "promise", "c6/p1", "林岑还了伞", who="lin", to="tao", what="送回雨伞", op="kept", ref=ref
        ),
    )
    base = story.scene("b", "c4").active
    save(story, "c4", f"陶宁在铺子里打盹。\n{QUIET}", 4, base=base)
    assert {i for _, i in found(story, "paused")} == set(needs)


def test_an_edited_payoff_reopens_the_line(story):
    adopt(story, put("a", "line", refs=[opening(story, "送回雨伞")], due=[6, 8]))
    give_back(story)
    key = {"who": "lin", "what": "得到钥匙", "at": "c6/p2", "quote": "陶宁把铺子的钥匙交给了林岑"}
    done = {"op": "settle", "id": "a", "result": "paid", "why": "还了", "changed": [key]}
    adopt(story, {**done, "evidence": [{"at": "c6/p1", "quote": "林岑把雨伞还给了陶宁"}]}, through="c6")
    assert found(story, "paused", "due", "overdue", "confirm") == []
    save(story, "c6", f"林岑撑着雨伞走了。\n{QUIET}", 6, base=story.scene("b", "c6").active)
    remember(story, "c6", [])
    assert found(story, "paused", "due") == [("paused", "a"), ("due", "a")]


def test_a_renumbered_promise_points_to_its_successor(story):
    old = opening(story, "送回雨伞")
    adopt(story, put("a", "line", refs=[old], due=[6, 9]))
    save(story, "c1", f"林岑向陶宁借走了雨伞。\n林岑答应陶宁，明天就把雨伞送回来。\n{QUIET}", 1, base="r1")
    reasons = only(story, "paused")["reasons"][0]
    assert "c1 改稿后还没有重新登记故事记忆" in reasons["message"] and "maybe" not in reasons
    promise = {"who": "lin", "to": "tao", "what": "明天送回雨伞", "op": "made"}
    packet = [person("lin", "林岑", "c1/p1"), person("tao", "陶宁", "c1/p1")]
    remember(story, "c1", packet, change("z", "promise", "c1/p2", "明天就把雨伞送回来", **promise))
    new = opening(story, "明天送回雨伞")
    assert new != old and only(story, "paused")["reasons"][0]["maybe"] == [new]


# ---- 次序、范围与上级 ----


def test_windows_that_cannot_work_are_pointed_out(story):
    adopt(
        story,
        put("whole", "book", chapters=[1, 100]),
        put("a", "line", due=[20, 25], needs=[{"on": "b"}]),
        put("b", "line", due=[30, 35]),
        put("c", "line", due=[90, 120]),
        put("d", "line", due=[10, 15], hide=HIDE),
        put("e", "line", due=[30, 40], needs=[{"on": "a"}]),
        put("f", "line", refs=[opening(story, "没拆的信")]),
    )
    assert found(story, "order", "outside", "no_window") == [
        *(("order", "a"), ("outside", "c"), ("order", "d"), ("no_window", "f"))
    ]
    assert ("waiting", "a") in found(story, chapter=22) and ("waiting", "e") not in found(story, chapter=22)


def test_a_changed_parent_asks_for_a_second_look(story):
    adopt(story, put("v", "volume", chapters=[1, 40]), put("u", "unit", in_="v", chapters=[8, 12]))
    adopt(story, put("v", "volume", "换个走向"))
    assert found(story, "parent_changed") == [("parent_changed", "u")]
    adopt(story, {"op": "keep", "id": "u", "why": "仍然成立"})
    assert found(story, "parent_changed", "paused") == []


# ---- 重复局面 ----


def round_(item_id, chapters, move="当众拿出证据", result="对方认错", trouble="对手压价", **fields):
    return put(item_id, "round", chapters=chapters, trouble=trouble, move=move, result=result, **fields)


def test_only_swapping_the_rival_or_the_amount_is_the_same_situation(story):
    base = adopt(
        story,
        round_("r1", [7, 8], trouble="林岑被压价三十元", against=["lin"]),
        round_("r2", [12, 13], trouble="陶宁被压价 500 元！", against=["tao"]),
        round_("r3", [16, 17], trouble="林岑被压价九元", move="请陶宁出面", result="各让一步"),
        put("calm", "chapter", "两个人去河边坐了一下午", chapters=[18, 18]),
    )
    again = only(story, "repeated")
    assert (again["id"], again["same"][0]["id"], again["changed"]) == ("r2", "r1", ["against"])
    excused = propose(
        story, {"op": "set", "id": "r2", "differs": {"from": ["r1"], "why": "有意照应"}}, base=base
    )
    assert found(story, "repeated", plan_id=excused) == []


def test_situations_in_one_chapter_follow_the_text(story):
    """编号排在前面的不一定先发生。"""
    first, second = ({"at": f"c1/p{n}", "quote": q} for n, q in ((1, "林岑向陶宁借走了雨伞"), (2, "天晴")))
    adopt(
        story,
        round_("a-later", [1, 1], evidence=[second]),
        round_("b-earlier", [1, 1], evidence=[first]),
    )
    again = only(story, "repeated")
    assert (again["id"], again["same"][0]["id"]) == ("a-later", "b-earlier")


@pytest.mark.parametrize("varies", ["trouble", "move", "result"])
def test_two_of_three_parts_alike_is_noticed_the_third_time(story, varies):
    adopt(story, *(round_(f"r{n}", [n, n], **{varies: f"换成{'甲乙丙丁'[n - 7]}"}) for n in (7, 8, 9)))
    again = only(story, "repeated")
    assert (again["id"], again["changed"]) == ("r9", [varies])


def test_far_apart_partial_likeness_is_fine(story):
    adopt(story, *(round_(f"r{n}", [n, n], result=f"结果{'甲乙丙'[n // 40]}") for n in (7, 45, 85)))
    assert found(story, "repeated") == []


def test_written_situations_need_the_original_words(story):
    evidence = [{"at": "c4/p1", "quote": "陶宁在铺子里记账"}]
    with pytest.raises(Exception) as caught:
        propose(story, round_("r1", [4, 4]))
    assert "须附 evidence" in str(caught.value.details)
    with pytest.raises(Exception) as caught:
        propose(story, round_("r1", [3, 3], evidence=evidence))
    assert "不在所写的章里" in str(caught.value.details)
    adopt(story, round_("r1", [4, 4], evidence=evidence), round_("r2", [9, 9]))
    assert found(story, "repeated") == [("repeated", "r2")]
    save(story, "c4", f"陶宁在铺子里打盹。\n{QUIET}", 4, base=story.scene("b", "c4").active)
    assert found(story, "repeated", "paused") == [("paused", "r1")], "原句已改的局面不再用来比较"


def test_old_repeats_do_not_come_back_forever(story):
    adopt(story, round_("r1", [6, 6]), round_("r2", [8, 8]))
    assert found(story, "repeated", chapter=18) == [("repeated", "r2")]
    assert found(story, "repeated", chapter=19) == []


# ---- 回读与卷末 ----


def test_rereading_and_volume_ends_are_mentioned(story):
    adopt(story, put("v", "volume", chapters=[1, 10]), put("w", "volume", chapters=[11, 20]))
    assert found(story, "review", "volume_end") == []
    quiet(story, 6, 10)
    assert found(story, "review", "volume_end") == [("review", None), ("volume_end", "v")]


def test_scenes_without_memory_make_the_check_incomplete(story):
    settle(story)
    save(story, "c6", QUIET, 6)
    assert only(story, "memory_missing")["scenes"] == ["c6"]


def test_checking_needs_a_chosen_plan(story):
    with pytest.raises(NotFound, match="还没有选定的计划"):
        longline.remind(story, "b")
    made = propose(story, put("a", "line"))
    assert longline.remind(story, "b", plan_id=made)["plan"] == made


# ---- 写作前的上下文 ----


def ask(**fields):
    return ContextRequest(
        **{"book": "b", "goal": "两个人碰面。", "through": "c5", "cast": ("lin",), **fields}
    )


def test_the_chosen_plan_reaches_the_writing_context(story):
    ref = opening(story, "送回雨伞")
    adopt(
        story,
        put("whole", "book", "两个人守住一条街", chapters=[1, 300]),
        put("v1", "volume", "从赊账到合伙", in_="whole", chapters=[1, 40]),
        put("n6", "chapter", "雨停了", in_="v1", chapters=[6, 6]),
        put("n9", "chapter", "去码头", in_="v1", chapters=[9, 9]),
        put("n30", "chapter", "很远的打算", in_="v1", chapters=[30, 30]),
        put("a", "line", "伞什么时候还", refs=[ref], due=[4, 5], after="陶宁愿意先开口"),
        put("b", "line", "信里写了什么", due=[50, 60]),
        put("c", "line", "林岑要走", hide=HIDE),
        put("r", "rule", "不写梦境", source="author", approval="别写梦"),
        through="c3",
    )
    package = context.compile_context(story, ask())
    text = context.render(story, package)
    assert package.status == COMPLETE
    assert "- 全书，第 1～300 章：两个人守住一条街（whole）" in text
    assert "### 本章在计划中的位置" in text and "- 章，第 6 章：雨停了（n6）" in text
    assert "- 已逾期 1 章，原定第 4～5 章：伞什么时候还。预想兑现以后：陶宁愿意先开口（a）" in text
    assert "- 第 20 章前不能让陶宁、读者得知：林岑要离开这条街（c）" in text
    assert "1. （作者硬要求）不写梦境" in text
    later = text[text.index("### 后续计划，只是设想") :]
    assert "去码头" in later and "信里写了什么" in later and "很远的打算" not in text
    assert f"opening:{ref}" in package.payload["demands"], "到期的线连同原文出处一起送达"
    assert set(package.payload["plan"]) == {"whole", "v1", "n6", "n9", "a", "b", "c", "r"}
    without = context.compile_context(story, ask(outline=False))
    assert without.payload["plan"] == {} and "守住一条街" not in context.render(story, without)


def test_a_due_plan_whose_grounds_changed_blocks_writing(story):
    needs = [{"at": "c4/p1", "quote": "陶宁在铺子里记账"}]
    adopt(story, put("a", "line", needs=needs, due=[6, 8]), put("b", "line", needs=needs, due=[60, 80]))
    assert "陶宁在铺子里记账" in context.render(story, context.compile_context(story, ask()))
    save(story, "c4", f"陶宁在铺子里打盹。\n{QUIET}", 4, base=story.scene("b", "c4").active)
    remember(story, "c4", [])
    package = context.compile_context(story, ask())
    assert package.status == REFUSED
    assert [(g["kind"], g["plan"]) for g in package.payload["gaps"]] == [("plan_paused", "a")]
    assert [n["plan"] for n in package.payload["notes"] if n["kind"] == "plan_paused"] == ["b"]


def test_only_plan_changes_that_were_used_make_a_package_stale(story):
    adopt(story, put("a", "line", "伞什么时候还", due=[6, 8]), put("far", "chapter", chapters=[90, 90]))
    package = context.compile_context(story, ask())
    adopt(story, put("far", "chapter", "换个打算"))
    assert context.check(story, package.id)["usable"], "没用到的计划改了不影响"
    adopt(story, {"op": "keep", "id": "a", "why": "没有变"})
    assert context.check(story, package.id)["usable"]
    adopt(story, put("a", "line", "伞不还了"))
    reasons = context.check(story, package.id)["reasons"]
    assert [(r["kind"], r["ids"]) for r in reasons] == [("plan_changed", ["a"])]
    quiet(story, 6, 6)
    adopt(story, put("a", "line", "第六章之后才想到的"), through="c6")
    fresh = context.compile_context(story, ask())
    assert "第六章之后才想到的" not in context.render(story, fresh), "后来的计划不能带回到早先的时点"


def test_split_parts_must_still_cover_every_due_line(library):
    for number, name in enumerate(("林岑", "陶宁"), 1):
        save(library, f"c{number}", f"{name}开口了。\n{(name + '说个不停。') * 300}", number)
        remember(library, f"c{number}", [person(f"e{number}", name, f"c{number}/p1")])
    save(library, "c3", QUIET * 90, 3)
    remember(library, "c3", [])
    needs = [[{"at": f"c{n}/p2", "quote": f"{w}说个不停。"}] for n, w in ((1, "林岑"), (2, "陶宁"))]
    hide = {"from": ["e2"], "what": "底细", "terms": [["底细"]], "until": 9}
    adopt(
        *(
            library,
            put("a", "line", needs=needs[0], due=[4, 5], hide=hide),
            put("b", "line", needs=needs[1], due=[4, 5]),
        ),
        through="c3",
    )
    halves = [{"goal": "前半", "plan": ["a"]}, {"goal": "后半", "plan": ["b"]}]
    fields = {"book": "b", "goal": "两场", "through": "c3", "limit": 8000}
    whole = context.compile_context(library, ContextRequest(**fields, parts=tuple(halves)))
    assert whole.status == SPLIT, whole.payload["uncovered"]
    parts = [context.render(library, context.load(library, i)) for i in whole.payload["parts"]]
    assert all("不能让陶宁得知：底细" in p for p in parts), "不能揭示的事每一场都要知道"
    dropped = context.compile_context(library, ContextRequest(**fields, parts=(halves[1], halves[1])))
    assert dropped.status == REFUSED and "plan:a" in dropped.payload["uncovered"]


# ---- 规划材料 ----


def test_the_brief_shows_the_plan_the_reminders_and_open_promises(story):
    blank = longline.brief(story, "b")
    assert "还没有选定的计划" in blank and f"`{opening(story, '送回雨伞')}` `lin` 对 `tao` 送回雨伞" in blank
    made = adopt(
        *(story, put("a", "line", "伞什么时候还", refs=[opening(story, "送回雨伞")], due=[4, 5])),
        *(round_("r1", [7, 7]), round_("r2", [9, 9])),
        through="c3",
    )
    assert "`umbrella` 雨伞" not in longline.brief(story, "b", chapter=30), "只列用得上的编号"
    text = longline.brief(story, "b")
    assert f"现行计划 `{made}`" in text
    assert "- `a` 长线（预计第 4～5 章，没有了结，上次推进在第 1 章）：伞什么时候还" in text
    assert "- 先处理，`a` 已逾期 1 章，原定第 4～5 章" in text
    assert "- `r1` 第 7～7 章：对手压价，当众拿出证据，对方认错" in text
    assert "- `lin` 林岑" in text and "- `umbrella` 雨伞" in text
