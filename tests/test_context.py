import pytest
from memory_helpers import change, entity, reply, save, twice

from nocelaios import InvalidInput, Library, NotFound, OverBudget, StaleSource, context, memory
from nocelaios.context import COMPLETE, REFUSED, SPLIT, ContextRequest
from nocelaios.text import tokens

FILLER = "街上的人来来往往，茶馆里照旧坐满了闲谈的客人，谁也没有留意窗外的天色。"


def remember(library, scene, entities, *changes):
    """给一场登记故事记忆。只有第一次出现的人和物需要列出。"""
    packet = memory.brief(library, "b", [scene], tasks=["changes"])[0]
    known = {e["id"] for e in library.load_entry("packet", packet)["known"]}
    fresh = [e for e in entities if e["id"] not in known]
    raw = reply(packet, fresh, list(changes))
    return memory.register(library, *twice(library, packet, raw))[0]


def person(entity_id, name, at):
    return entity(entity_id, (name, at))


def ask(**fields):
    return ContextRequest(**{"book": "b", "goal": "林岑去见陶宁。", **fields})


def text_of(library, package):
    return context.render(library, package)


@pytest.fixture
def story(library):
    """五章：借钱、答应还伞、换工作、还一部分、闲笔。"""
    save(library, "c1", f"{FILLER}\n林岑向陶宁借了二百元。\n林岑是修车铺的学徒。", 1)
    save(library, "c2", f"林岑答应陶宁，月底前把雨伞送回去。\n{FILLER}", 2)
    save(library, "c3", f"{FILLER}\n林岑离开修车铺，去了邮局做事。", 3)
    save(library, "c4", f"林岑还给陶宁五十元。\n{FILLER}", 4)
    save(library, "c5", f"{FILLER}\n傍晚起了风。", 5)
    lin, tao = person("lin", "林岑", "c1/p2"), person("tao", "陶宁", "c1/p2")
    borrow = {"who": "lin", "to": "tao", "op": "borrow", "amount": 200, "unit": "元"}
    repay = {"who": "lin", "to": "tao", "op": "repay", "amount": 50, "unit": "元"}
    old_job = {"who": "lin", "aspect": "身份", "value": "修车铺学徒"}
    new_job = {"who": "lin", "aspect": "身份", "value": "在邮局做事"}
    promise = {"who": "lin", "to": "tao", "op": "made", "what": "把雨伞送回去", "due": "月底"}
    remember(
        *(library, "c1", [lin, tao]),
        change("c1", "debt", "c1/p2", "林岑向陶宁借了二百元", **borrow),
        change("c2", "state", "c1/p3", "林岑是修车铺的学徒", **old_job),
    )
    remember(
        library, "c2", [], change("c1", "promise", "c2/p1", "林岑答应陶宁，月底前把雨伞送回去", **promise)
    )
    remember(library, "c3", [], change("c1", "state", "c3/p2", "林岑离开修车铺，去了邮局做事", **new_job))
    remember(library, "c4", [], change("c1", "debt", "c4/p1", "林岑还给陶宁五十元", **repay))
    remember(library, "c5", [])
    return library


# ---- 必需项和现状 ----


def test_current_state_unfinished_promise_and_unknowns_are_delivered(story):
    package = context.compile_context(story, ask(through="c5", cast=("lin", "tao")))
    text = text_of(story, package)
    assert package.status == COMPLETE and package.payload["chapter"] == 6
    assert "- 身份：在邮局做事〔第3章 c3/p2〕" in text
    assert "- 林岑还欠陶宁：150元〔第1章 c1/p2〕〔第4章 c4/p1〕" in text
    assert "- 林岑答应陶宁：把雨伞送回去，期限 月底。〔第2章 c2/p1〕，距今 4 章" in text
    assert "- 没有记录，按未知处理：处境、目标、底线、性格、身体、声口" in text
    assert text.count("林岑向陶宁借了二百元。") == 1
    assert package.payload["gaps"] == []


def test_an_outdated_state_is_only_shown_as_earlier(story):
    text = text_of(story, context.compile_context(story, ask(through="c5", cast=("lin",))))
    assert "- 身份：修车铺学徒" not in text
    assert "- 身份，早先：修车铺学徒〔第1章 c1/p3〕" in text
    early = text_of(story, context.compile_context(story, ask(through="c2", cast=("lin",))))
    assert "- 身份：修车铺学徒" in early and "邮局" not in early


def test_first_chapter_needs_no_earlier_text(library):
    request = ask(cast=({"id": "lin", "names": ["林岑"]},), rules=("不写梦境。",))
    package = context.compile_context(library, request)
    assert package.status == COMPLETE and package.payload["chapter"] == 1
    assert package.payload["sources"] == [] and package.payload["notes"] == []
    text = text_of(library, package)
    assert "1. 不写梦境。" in text and "首次登场，以前没有任何记录" in text
    with pytest.raises(InvalidInput, match="没有正文可查"):
        context.look_up(library, package.id, {"terms": [["林岑"]]})


def test_a_single_unregistered_chapter_is_sent_whole(library):
    save(library, "c1", f"林岑借了一把伞。\n{FILLER}", 1)
    package = context.compile_context(library, ask(through="c1", cast=({"id": "lin", "names": ["林岑"]},)))
    assert package.status == COMPLETE
    assert "林岑借了一把伞。" in text_of(library, package)
    assert [n["kind"] for n in package.payload["notes"]] == ["memory_missing", "no_voice"]
    assert "scene:c1" in package.payload["demands"]


def test_a_scene_without_memory_is_required_in_full(story):
    save(story, "c6", f"陶宁把铺子盘了出去。\n{FILLER * 200}", 6)
    save(story, "c7", FILLER * 100, 7)
    remember(story, "c7", [])
    request = ask(through="c7", cast=("tao",))
    package = context.compile_context(story, request)
    assert "陶宁把铺子盘了出去。" in text_of(story, package)
    small = context.compile_context(story, ask(through="c7", cast=("tao",), limit=9000))
    assert small.status == REFUSED and small.payload["over"] > 0
    assert small.payload["largest"][0]["item"].startswith("c6/")


def test_unknown_people_are_refused_instead_of_invented(story):
    package = context.compile_context(story, ask(through="c5", cast=("lin", "nobody")))
    assert package.status == REFUSED
    assert [(g["kind"], g["id"]) for g in package.payload["gaps"]] == [("unknown_cast", "nobody")]
    with pytest.raises(InvalidInput, match="没有编成"):
        text_of(story, package)


def test_voice_samples_must_still_be_in_the_text(story):
    sample = {"at": "c5/p2", "quote": "傍晚起了风。", "note": "短句收尾"}
    request = ask(through="c5", voice=(sample,))
    package = context.compile_context(story, request)
    assert "〔c5/p2〕（短句收尾）\n傍晚起了风。" in text_of(story, package)
    save(story, "c5", f"{FILLER}\n傍晚下起了雨。", 5, base=story.scene("b", "c5").active)
    assert not context.check(story, package.id)["usable"]
    again = context.compile_context(story, request)
    assert again.status == REFUSED and again.payload["gaps"][0]["kind"] == "voice_stale"
    later = context.compile_context(story, ask(through="c4", voice=(sample,)))
    assert later.status == REFUSED, "时点之后的原文不能当样本"


def test_people_sharing_a_name_are_told_apart(library):
    save(library, "c1", "修车铺的林岑借了一把伞。\n裁缝铺的林岑丢了一把尺。", 1)
    remember(
        library,
        "c1",
        [
            entity("lin1", ("林岑", "c1/p1"), ("修车铺的林岑", "c1/p1")),
            entity("lin2", ("林岑", "c1/p2"), ("裁缝铺的林岑", "c1/p2")),
        ],
    )
    package = context.compile_context(library, ask(through="c1", cast=("lin1",)))
    note = next(n for n in package.payload["notes"] if n["kind"] == "shared_name")
    assert note["id"] == "lin1" and note["names"] == ["林岑"]
    draft = context._Draft(library, ask(through="c1", cast=("lin1",)))
    assert draft._groups() == [["修车铺的林岑"]]


def test_rumours_and_mistakes_stay_marked(library):
    save(library, "c1", "陶宁告诉林岑，铺子关门了。\n林岑说：“钱早还清了。”\n林岑以为陶宁生了气。", 1)
    remember(
        *(library, "c1", [person("lin", "林岑", "c1/p1"), person("tao", "陶宁", "c1/p1")]),
        change(
            *("c1", "know", "c1/p1", "陶宁告诉林岑，铺子关门了"),
            **{"who": "lin", "what": "铺子关门了", "via": "told", "from": "tao", "stance": "believes"},
        ),
        change("c2", "event", "c1/p2", "钱早还清了", "said", by="lin", who=["lin"], what="还清了钱"),
        change(
            "c3",
            "relation",
            "c1/p3",
            "以为陶宁生了气",
            "thought",
            by="lin",
            who="tao",
            to="lin",
            value="生气",
        ),
    )
    text = text_of(library, context.compile_context(library, ask(through="c1", cast=("lin", "tao"))))
    assert "- 误信或未经证实地相信：铺子关门了（听说，来自陶宁）" in text
    assert "- 林岑说过，未必属实：还清了钱" in text
    assert "- 林岑这样以为：陶宁对林岑：生气" in text


# ---- 计划和到期 ----


def test_due_and_overdue_plans_are_required(story):
    opening = next(o["id"] for o in memory.state(story, "b", through="c5")["promises"])
    plan = (
        {"id": "p1", "text": "雨伞要还回去", "due": [3, 5], "refs": [opening]},
        {"id": "p2", "text": "让邮局的事露头", "due": [6, 8]},
        {"id": "p3", "text": "结尾重逢", "due": [90, 100]},
        {"id": "p4", "text": "不能让陶宁知道换了工作", "must": True},
    )
    package = context.compile_context(story, ask(through="c5", plan=plan))
    text = text_of(story, package)
    assert "- 已逾期 1 章，原定第 3～5 章：雨伞要还回去（p1）" in text
    assert "- 到期，最迟第 8 章：让邮局的事露头（p2）" in text
    assert "### 后续计划，只是设想\n- 预计第 90～100 章：结尾重逢（p3）" in text
    assert {"plan:p1", "plan:p2", "plan:p4", f"opening:{opening}"} <= set(package.payload["demands"])
    assert "plan:p3" not in package.payload["demands"]
    missing = context.compile_context(story, ask(through="c5", plan=({**plan[0], "refs": ["gone"]},)))
    assert missing.status == REFUSED and missing.payload["gaps"][0]["refs"] == ["gone"]


def test_a_settled_promise_is_not_demanded_again(story):
    opening = next(o["id"] for o in memory.state(story, "b", through="c5")["promises"])
    save(story, "c6", "林岑把雨伞送到陶宁手上。", 6)
    kept = {"who": "lin", "to": "tao", "op": "kept", "what": "把雨伞送回去", "ref": opening}
    remember(story, "c6", [], change("c1", "promise", "c6/p1", "林岑把雨伞送到陶宁手上", **kept))
    plan = ({"id": "p1", "text": "雨伞要还回去", "due": [3, 5], "refs": [opening]},)
    package = context.compile_context(story, ask(through="c6", plan=plan, cast=("lin", "tao")))
    assert "雨伞要还回去" not in text_of(story, package)
    assert "plan_settled" in [n["kind"] for n in package.payload["notes"]]


# ---- 预算 ----


def test_fixed_overhead_and_history_are_deducted(story):
    request = ask(through="c5", cast=("lin", "tao"))
    full = context.compile_context(story, request).payload["usage"]
    assert full["net"] == 200_000 and full["lookup"] == 200_000 - full["total"]
    tight = context.compile_context(
        story, ask(through="c5", cast=("lin", "tao"), overhead=50_000, history=150_000 - full["must"])
    )
    assert tight.status == COMPLETE and tight.payload["usage"]["lookup"] == 0
    assert tight.payload["usage"]["total"] == full["must"]
    over = context.compile_context(
        story, ask(through="c5", cast=("lin", "tao"), overhead=50_000, history=150_001 - full["must"])
    )
    assert over.status == REFUSED and over.payload["over"] == 1
    assert ask(allowance=1000, overhead=200).net == 800
    assert ask(window=100_000, output=30_000).net == 70_000


def test_the_estimate_covers_the_whole_delivered_text(story):
    for limit in (900, 1200, 2000, 200_000):
        package = context.compile_context(story, ask(through="c5", cast=("lin", "tao"), limit=limit))
        if package.status == COMPLETE:
            assert tokens(text_of(story, package)) <= package.payload["usage"]["total"] <= limit


def test_too_much_for_one_request_is_split_or_refused(library):
    for number, name in enumerate(("林岑", "陶宁"), 1):
        save(library, f"c{number}", f"{name}开口了。\n{(name + '说个不停。') * 300}", number)
        remember(library, f"c{number}", [person(f"e{number}", name, f"c{number}/p1")])
    save(library, "c3", FILLER * 60, 3)
    remember(library, "c3", [])
    needs = [{"at": f"c{n}/p2", "quote": f"{name}说个不停。"} for n, name in ((1, "林岑"), (2, "陶宁"))]
    halves = [{"goal": f"第{i + 1}场", "cast": [f"e{i + 1}"], "needs": [needs[i]]} for i in (0, 1)]
    fields = {"through": "c3", "cast": ("e1", "e2"), "needs": tuple(needs), "limit": 8000}
    assert context.compile_context(library, ask(**fields)).status == REFUSED
    whole = context.compile_context(library, ask(**fields, parts=tuple(halves)))
    assert whole.status == SPLIT and whole.payload["uncovered"] == []
    parts = [context.load(library, i) for i in whole.payload["parts"]]
    assert [p.status for p in parts] == [COMPLETE, COMPLETE]
    assert "林岑说个不停" in text_of(library, parts[0]) and "陶宁说个不停" in text_of(library, parts[1])
    dropped = context.compile_context(library, ask(**fields, parts=(halves[0], {**halves[1], "needs": []})))
    assert dropped.status == REFUSED
    assert dropped.payload["uncovered"] == ["need:c2/p2:陶宁说个不停。"]
    with pytest.raises(StaleSource):
        context.require_usable(library, whole.id)


def test_missing_required_text_in_the_sent_request_is_caught(story):
    package = context.compile_context(story, ask(through="c5", cast=("lin", "tao"), rules=("不写梦境。",)))
    text = text_of(story, package)
    assert context.delivered(story, package.id, f"系统指令\n{text}\n开始写")["complete"]
    result = context.delivered(story, package.id, text.replace("林岑向陶宁借了二百元。", ""))
    assert result["missing"] == [{"at": "c1/p2"}]
    assert not context.delivered(story, package.id, text.replace("1. 不写梦境。", ""))["complete"]


# ---- 远处的旧事 ----


@pytest.fixture(scope="module")
def long_story(tmp_path_factory):
    """310 章，每章约 1500 字。第 1、200、290 章各有一处相关旧事，其余都是闲笔。"""
    with Library.create(tmp_path_factory.mktemp("long") / "library.sqlite") as library:
        facts = {
            1: "陶宁把铜怀表锁进了柜子。",
            200: "林岑把铜怀表交给了陶宁。",
            290: "陶宁说起铜怀表就叹气。",
        }
        with library.transaction():
            for number in range(1, 311):
                body = "\n".join([FILLER * 8] * 5)
                fact = facts.get(number, "这一章没有别的事。")
                save(library, f"c{number:03}", f"{body}\n{fact}\n{body}", number)
        yield library


@pytest.mark.parametrize("through", [300, 310])
def test_evidence_is_found_ten_a_hundred_and_three_hundred_chapters_away(long_story, through):
    cast = ({"id": "tao", "names": ["陶宁"]},)
    request = ask(through=f"c{through}", cast=cast, terms=("铜怀表",), memory=False)
    package = context.compile_context(long_story, request)
    text = text_of(long_story, package)
    assert package.payload["usage"]["total"] <= 200_000
    for quote in ("陶宁把铜怀表锁进了柜子。", "林岑把铜怀表交给了陶宁。", "陶宁说起铜怀表就叹气。"):
        assert text.count(quote) == 1
    recent = {s["scene"] for s in package.payload["sources"]}
    assert {f"c{n}" for n in range(through - 9, through + 1)} <= recent
    assert "c150" not in recent


def test_later_chapters_do_not_change_an_earlier_package(long_story):
    request = ask(through="c200", terms=("铜怀表",), memory=False)
    package = context.compile_context(long_story, request)
    assert "叹气" not in text_of(long_story, package)
    base = long_story.scene("b", "c290").active
    save(long_story, "c290", "铜怀表又不见了。", 290, base=base)
    assert context.check(long_story, package.id)["usable"]
    long_story.activate("b", "c290", base)


# ---- 失效 ----


def test_only_edits_that_matter_make_a_package_stale(library):
    for number in range(1, 40):
        text = "林岑收好了钥匙。" if number == 2 else FILLER * 60
        save(library, f"c{number}", text, number)
    request = ask(through="c39", terms=("钥匙",), memory=False, limit=60_000)
    package = context.compile_context(library, request)
    assert context.compile_context(library, request).id == package.id
    save(library, "c5", FILLER * 59, 5, base=library.scene("b", "c5").active)
    assert context.check(library, package.id)["usable"], "改动没有引用的场不影响旧包"
    save(library, "c2", "林岑收好了那把钥匙。", 2, base=library.scene("b", "c2").active)
    result = context.check(library, package.id)
    assert [(r["kind"], r["scene"]) for r in result["reasons"]] == [("source_changed", "c2")]
    assert result["replacement"] and "林岑收好了钥匙。" in text_of(library, package)
    with pytest.raises(StaleSource):
        context.require_usable(library, package.id)


def test_editing_a_remembered_scene_turns_it_into_required_text(story):
    package = context.compile_context(story, ask(through="c5", cast=("lin",)))
    save(story, "c3", "林岑离开修车铺，去了码头。", 3, base=story.scene("b", "c3").active)
    assert not context.check(story, package.id)["usable"]
    again = context.compile_context(story, ask(through="c5", cast=("lin",)))
    text = text_of(story, again)
    assert "- 身份：修车铺学徒" in text and "林岑离开修车铺，去了码头。" in text
    assert "scene:c3" in again.payload["demands"]


# ---- 主创自己补查 ----


def test_lookups_are_limited_counted_and_checked(long_story):
    request = ask(through="c280", terms=("雨伞",), memory=False)
    package = context.compile_context(long_story, request)
    assert "铜怀表" not in text_of(long_story, package)
    start = context.usage(long_story, package.id)
    found = context.look_up(
        long_story, package.id, {"terms": [["铜怀表", "怀表"], ["陶宁"]], "characters": 30}
    )
    assert [h["at"] for h in found["hits"]] == ["c200/p6", "c001/p6"]
    assert "叹气" not in str(found), "看不到时点之后的原文"
    opened = context.look_up(long_story, package.id, {"at": "c200/p6"})
    assert opened["first"] == "c200/p1" and "林岑把铜怀表交给了陶宁。" in opened["text"]
    nothing = context.look_up(long_story, package.id, {"terms": [["银簪"]]})
    assert nothing["hits"] == [] and nothing["counts"] == {"银簪": 0}
    now = context.usage(long_story, package.id)
    spent = found["tokens"] + opened["tokens"] + nothing["tokens"]
    assert now["lookups"] == 3 and now["left"] == start["left"] - spent == nothing["left"]
    assert now["request"] == start["request"] + spent
    assert now["cumulative"] > 4 * start["request"], "每一轮都重发此前的全部内容"
    assert context.check(long_story, package.id)["usable"]
    with pytest.raises(NotFound):
        context.look_up(long_story, package.id, {"at": "c290/p6"})
    base = long_story.scene("b", "c100").active
    save(long_story, "c100", "柜子里多了一支银簪。", 100, base=base)
    reasons = context.check(long_story, package.id)["reasons"]
    assert [(r["kind"], r["query"]["terms"]) for r in reasons] == [("lookup_changed", [["银簪"]])]
    long_story.activate("b", "c100", base)


def test_a_lookup_that_does_not_fit_is_refused_and_not_counted(long_story):
    request = ask(through="c280", terms=("雨伞",), memory=False)
    size = context.build(long_story, request).payload["usage"]["must"]
    tight = context.compile_context(long_story, ask(through="c280", memory=False, limit=size + 100))
    with pytest.raises(OverBudget) as caught:
        context.look_up(long_story, tight.id, {"at": "c200/p6"})
    assert caught.value.details["needed"] > caught.value.details["left"]
    assert context.usage(long_story, tight.id)["lookups"] == 0


# ---- 请求格式 ----


@pytest.mark.parametrize(
    "fields",
    [
        {"goal": " "},
        {"cast": "lin"},
        {"cast": ({"id": "lin", "names": []},)},
        {"terms": ([],)},
        {"voice": ({"at": "c1/p1"},)},
        {"plan": ({"id": "p", "text": "事", "due": [5, 3]},)},
        {"plan": ({"id": "p", "text": "事"}, {"id": "p", "text": "另一件"})},
        {"parts": ({"goal": "一场", "voice": []},)},
        {"limit": -1},
        {"limit": True},
    ],
)
def test_malformed_requests_are_rejected(fields):
    with pytest.raises(InvalidInput):
        ask(**fields)


def test_requests_survive_a_round_trip():
    request = ask(cast=("lin",), terms=(["伞", "雨伞"],), plan=({"id": "p", "text": "事"},))
    assert ContextRequest.from_dict(request.as_dict()) == request
    with pytest.raises(InvalidInput):
        ContextRequest.from_dict({"book": "b", "goal": "写", "budget": 1})
