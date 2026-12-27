import pytest
from memory_helpers import remember, save
from plan_helpers import QUIET, adopt, give_back, opening, propose, put, tell

from nocelaios import Conflict, InvalidInput, NotFound, memory, plan


@pytest.fixture
def story(library):
    return tell(library)


def problems(library, *edits, **extra):
    with pytest.raises(InvalidInput) as caught:
        propose(library, *edits, **extra)
    return "\n".join(caught.value.details["problems"])


def past(library):
    """书稿和故事记忆的全部内容。"""
    scenes = library.scenes("b")
    texts = [library.revision("b", s.id).digest for s in scenes]
    return scenes, texts, library.memory_sets("b"), memory.state(library, "b")


# ---- 分版 ----


def test_plans_never_touch_the_text_or_the_memory(story):
    before = past(story)
    first = adopt(story, put("whole", "book"), put("v1", "volume", in_="whole", chapters=[1, 40]))
    adopt(
        story,
        put("v1", "volume", "换一个走向"),
        {"op": "drop", "id": "whole", "why": "x", "approval": "可以"},
    )
    assert past(story) == before
    assert plan.load(story, first).items["v1"]["text"] == "一句话", "旧版一直可读"
    assert story.verify()["ok"]


def test_saving_does_not_choose_and_rivals_stay_readable(story):
    one = propose(story, put("a", "line", "找回旧铺子"))
    two = propose(story, put("a", "line", "离开这条街"))
    assert plan.current(story, "b", "c5") is None
    plan.choose(story, two, "wilson")
    assert plan.current(story, "b", "c5").items["a"]["text"] == "离开这条街"
    listed = {p["plan"]: p for p in plan.listing(story, "b")}
    assert listed[two]["current"] and listed[two]["chosen_by"] == "wilson"
    assert not listed[one]["current"] and "chosen_by" not in listed[one]


def test_the_same_submission_is_saved_once(story):
    edit = put("a", "line")
    assert propose(story, edit) == propose(story, edit)
    assert len(story.plans("b")) == 1


def test_leaving_the_current_direction_must_be_explicit(story):
    root = adopt(story, put("a", "line"))
    branch = propose(story, put("b", "line"), base=root)
    now = adopt(story, put("c", "line"), base=root)
    with pytest.raises(Conflict, match="放弃当前计划"):
        plan.choose(story, branch, "wilson")
    with pytest.raises(Conflict):
        plan.choose(story, branch, "wilson", expect=root)
    assert plan.choose(story, branch, "wilson", expect=now)["changed"]
    assert not plan.choose(story, branch, "wilson")["changed"]
    assert set(plan.current(story, "b", "c5").items) == {"a", "b"}


def test_an_earlier_moment_only_sees_the_plan_of_that_time(story):
    early = adopt(story, put("a", "line", "早先的打算"), through="c2")
    adopt(story, put("a", "line", "后来的打算"), through="c5")
    assert plan.current(story, "b", "c1") is None
    assert plan.current(story, "b", "c4").id == early
    assert plan.current(story, "b", "c5").items["a"]["text"] == "后来的打算"
    assert plan.current(story, "b", "c5", "p1").id == early, "写到第五章中途时，还没有写完第五章才定的计划"
    with pytest.raises(InvalidInput, match="已经知道后文"):
        propose(story, put("b", "line"), through="c2", base=plan.current(story, "b", "c5").id)


def test_the_first_plan_can_come_before_any_text(library):
    made = adopt(library, put("whole", "book"), put("c", "chapter", chapters=[1, 1]), through=None)
    assert plan.current(library, "b").id == made
    save(library, "c1", QUIET, 1)
    assert "须用 through" in str(
        pytest.raises(InvalidInput, propose, library, put("x", "line"), through=None).value
    )


def test_every_change_to_an_item_can_be_traced(story):
    adopt(story, put("a", "line", "起初", due=[8, 9]), through="c2")
    adopt(story, put("b", "line"), through="c3")
    last = adopt(story, {"op": "set", "id": "a", "due": [10, 12], "why": "推后"}, through="c5")
    steps = plan.trace(story, last, "a")
    assert [s["edit"].get("due") for s in steps] == [[8, 9], [10, 12]]
    assert [s["through"] for s in steps] == ["c2", "c5"]
    assert plan.load(story, last).items["a"]["text"] == "起初", "只写变了的字段"
    with pytest.raises(NotFound):
        plan.trace(story, last, "nobody")


# ---- 只改未来 ----


def test_written_chapters_cannot_be_replanned(story):
    adopt(
        *(story, put("v1", "volume", chapters=[1, 9]), put("n3", "chapter", in_="v1", chapters=[3, 3])),
        through="c2",
    )
    base = plan.current(story, "b", "c5").id
    assert "已经写成" in problems(story, put("n3", "chapter", "改掉"), base=base)
    assert "已经写成" in problems(story, {"op": "drop", "id": "n3", "why": "x"}, base=base)
    assert "已经写过" in problems(story, put("n4", "chapter", chapters=[4, 4]), base=base)
    assert "起始章不能再改" in problems(story, put("v1", "volume", chapters=[4, 9]), base=base)
    assert "起始章不能再改" in problems(story, put("v1", "volume", chapters=None), base=base)
    assert "已经动笔" in problems(story, {"op": "drop", "id": "v1", "why": "x"}, base=base)
    assert "兑现区间已经过去" in problems(story, put("a", "line", due=[2, 4]), base=base)
    propose(story, put("v1", "volume", "后半段换个走向", chapters=[1, 20]), base=base)


def test_dropping_a_future_part_takes_its_children_but_not_its_lines(story):
    adopt(
        *(story, put("v2", "volume", chapters=[20, 40]), put("u", "unit", in_="v2", chapters=[20, 25])),
        *(put("k", "chapter", in_="u", chapters=[20, 20]), put("a", "line", in_="v2")),
    )
    items = plan.load(story, adopt(story, {"op": "drop", "id": "v2", "why": "走不通"})).items
    assert {i: items[i]["status"] for i in items} == {
        **dict.fromkeys(("v2", "u", "k"), "dropped"),
        "a": "active",
    }
    assert items["u"]["reason"] == "走不通"


@pytest.mark.parametrize(
    ("edits", "message"),
    [
        ([put("v", "volume", chapters=[6, 9]), put("u", "unit", in_="v", chapters=[8, 12])], "超出上级"),
        ([put("u", "unit"), put("v", "volume", in_="u")], "须是更高的一级"),
        ([put("u", "unit", in_="gone")], "不是计划里的一级"),
        ([put("w1", "book"), put("w2", "book")], "只能有一份"),
        ([put("w", "book", in_="w")], "没有上级"),
        ([put("c", "chapter", chapters=[6, 7])], "起止须相同"),
        ([put("c", "chapter")], "缺少 chapters"),
        ([put("a", "line", chapters=[6, 7])], "长线不能写 chapters"),
        ([put("a", "line", due=[9, 7])], "起止两个章号"),
        ([put("a", "line", who=[])], "非空文字列表"),
        ([put("a", "line", refs=["i-gone"])], "不在这个时点的记录里"),
        ([put("a", "line", needs=[{"holder": ["x", "y"]}])], "1 个编号"),
        ([put("a", "line", needs=[{"state": ["lin", "心情"]}])], "state 第二项"),
        ([put("a", "line", needs=[{"holder": "nobody"}])], "没有登记过 nobody"),
        ([put("a", "line", needs=[{"at": "c1/p1", "quote": "没有的话"}])], "没有这句话"),
        ([put("a", "line", needs=[{"absent": [["雨伞"]]}])], "现在有了"),
        ([put("a", "line", needs=[{"on": "b"}])], "不在计划里"),
        ([put("a", "line", hide={"from": ["tao"], "what": "x", "until": 9})], "terms"),
        ([put("a", "plan")], "kind 须为"),
        ([put("reader", "line")], "不能是 reader"),
        ([{"op": "erase", "id": "a"}], "op 须为"),
        ([{"op": "drop", "id": "a", "why": "x"}], "没有这一项"),
        ([{"op": "drop", "id": "a"}], "缺少 why"),
    ],
)
def test_malformed_plans_are_refused_with_the_reason(story, edits, message):
    assert message in problems(story, *edits)
    assert story.plans("b") == []


def test_all_problems_are_listed_at_once(story):
    found = problems(
        story,
        put("a", "line", refs=["i-1"]),
        put("c", "chapter"),
        {"op": "leave", "refs": ["i-2"], "why": "x"},
    )
    assert len(found.splitlines()) == 3


def test_plans_cannot_depend_on_each_other_in_a_circle(story):
    ring = [put(a, "line", needs=[{"on": b}]) for a, b in ("ab", "bc", "ca")]
    assert "a → b → c → a" in problems(story, *ring)


def test_another_book_cannot_be_the_base(story):
    made = propose(story, put("a", "line"))
    with pytest.raises(InvalidInput, match="另一本书"):
        plan.propose(
            story, {"book": "other", "by": "x", "why": "x", "base": made, "edits": [put("a", "line")]}
        )


# ---- 作者定下的事 ----


def test_what_the_author_fixed_needs_the_authors_words_to_change(story):
    assert "作者原话" in problems(story, put("r", "rule", "不写梦境", source="author"))
    words = {"approval": "不要写梦"}
    base = adopt(
        *(
            story,
            put("r", "rule", "不写梦境", source="author", **words),
            put("whole", "book", "两个人守住一条街"),
        ),
        put("a", "line", "重逢", source="author", due=[20, 30], **words),
    )
    assert "作者原话" in problems(story, put("r", "rule", "少写梦境"), base=base)
    assert "作者原话" in problems(story, {"op": "drop", "id": "r", "why": "x"}, base=base)
    assert "作者原话" in problems(story, put("whole", "book", "各奔东西"), base=base)
    assert "作者原话" in problems(story, {"op": "set", "id": "a", "due": [40, 50]}, base=base)
    propose(story, {"op": "set", "id": "a", "refs": [opening(story, "送回雨伞")]}, base=base)
    propose(story, put("whole", "book", "各奔东西", approval="改成散场"), base=base)


# ---- 兑现 ----


def paid(changed=(), **extra):
    edit = {"op": "settle", "id": "a", "result": "paid", "why": "还了"}
    return {
        **edit,
        "evidence": [{"at": "c6/p1", "quote": "林岑把雨伞还给了陶宁"}],
        "changed": list(changed),
        **extra,
    }


KEY = {"who": "lin", "what": "得到铺子的钥匙", "at": "c6/p2", "quote": "陶宁把铺子的钥匙交给了林岑"}


def test_payoff_needs_someone_to_have_changed(story):
    adopt(story, put("a", "line", refs=[opening(story, "送回雨伞")], props=["umbrella"]))
    base = plan.current(story, "b", "c5").id
    seen = [{"at": "c5/p1", "quote": "雨伞还靠在林岑门后"}]
    assert "还没有了结" in problems(story, paid(evidence=seen), base=base), "旧物重现不算兑现"
    give_back(story)
    late = {"base": base, "through": "c6"}
    assert "没有写谁因此改变" in problems(story, paid(), **late)
    assert "没有登记到 tao" in problems(
        story, paid([{**KEY, "who": "tao", "at": "c6/p1", "quote": "还给了陶宁"}]), **late
    )
    before = {"who": "tao", "what": "守着铺子", "at": "c4/p1", "quote": "陶宁在铺子里记账"}
    assert "在兑现之前" in problems(story, paid([before]), **late)
    assert "没有这句原文" in problems(story, paid([{**KEY, "quote": "交出了整间铺子"}]), **late)
    items = plan.load(story, adopt(story, paid([KEY]), through="c6")).items
    assert items["a"]["status"] == "paid" and items["a"]["settled"]["changed"] == [KEY]
    late["base"] = plan.current(story, "b", "c6").id
    assert "不能重复回收" in problems(story, paid([KEY]), **late)
    assert "另立一条" in problems(story, put("a", "line", "再还一次"), **late)


def test_consequences_cannot_be_checked_without_memory(story):
    adopt(story, put("a", "line", "旧伞的来历"))
    save(story, "c6", "林岑把雨伞还给了陶宁。\n陶宁把铺子的钥匙交给了林岑。", 6)
    assert "还没有登记故事记忆" in problems(
        story, paid([KEY]), through="c6", base=plan.current(story, "b", "c5").id
    )
    remember(story, "c6", [])
    assert "没有登记到 lin" in problems(
        story, paid([KEY]), through="c6", base=plan.current(story, "b", "c5").id
    )


def test_a_line_can_be_left_open_on_purpose(story):
    ref = opening(story, "没拆的信")
    base = adopt(story, put("a", "line", "信里写了什么", refs=[ref]))
    blank = {"op": "settle", "id": "a", "result": "blank", "why": "不拆更好"}
    assert "没有这句原文" in problems(
        story, {**blank, "evidence": [{"at": "c2/p1", "quote": "信拆了"}]}, base=base
    )
    adopt(story, {**blank, "evidence": [{"at": "c2/p1", "quote": "一封没拆的信"}]})
    assert plan.current(story, "b", "c5").items["a"]["status"] == "blank"
