"""回件的逐行写法，以及提取材料只带用得上的旧编号。"""

import json

import pytest
from memory_helpers import change, entity, reply, save, send, twice

from nocelaios import InvalidInput, memory

TEXT = "周师傅把锯子借给了小何。\n小何说：“三天内准还。”\n宣统三年九月十四日，周师傅添了五斤六两铁钉。\n屋里没有人。"

LINES = """packet | {packet}
entity | zhou | person | 周师傅@c1/p1
entity | he | person | 小何@c1/p1
entity | saw | item | 锯子@c1/p1
entity | nail | item | 铁钉@c1/p3
hold | item=saw | from=zhou | to=he | how=lend | @c1/p1 周师傅把锯子借给了小何
promise | id=a1 | who=he | to=zhou | what=三天内还锯子 | op=made | due=三天内 | @c1/p2 三天内准还
number | who=nail | measure=进货日期 | value=宣统三年九月十四日 | @c1/p3 宣统三年九月十四日
number | who=nail | measure=重量 | value=五斤六两 | @c1/p3 添了五斤六两铁钉
event | who=zhou,he | what=小何答应了周师傅 | said=he | past | @c1/p2 三天内准还 | @c1/p1 小何
see | c1/p1..c1/p3 | zhou,he
see | c1/p4 |
end"""


@pytest.fixture
def scene(library):
    save(library, "c1", TEXT, 1)
    return library, memory.brief(library, "b", ["c1"])[0]


def as_json(packet):
    at = {"zhou": ("周师傅", "c1/p1"), "he": ("小何", "c1/p1")}
    people = [entity(k, v) for k, v in at.items()]
    things = [
        entity("saw", ("锯子", "c1/p1"), kind="item"),
        entity("nail", ("铁钉", "c1/p3"), kind="item"),
    ]
    day, weight = "宣统三年九月十四日", "五斤六两"
    changes = [
        change(
            "#1", "hold", "c1/p1", "周师傅把锯子借给了小何", item="saw", from_="zhou", to="he", how="lend"
        ),
        change(
            *("a1", "promise", "c1/p2", "三天内准还"),
            **dict(who="he", to="zhou", what="三天内还锯子", op="made", due="三天内"),
        ),
        change("#3", "number", "c1/p3", day, who="nail", measure="进货日期", value=day),
        change("#4", "number", "c1/p3", "添了五斤六两铁钉", who="nail", measure="重量", value=weight),
        change(
            *("#5", "event", "c1/p2", "三天内准还", "said"),
            **dict(who=["zhou", "he"], what="小何答应了周师傅", by="he", past=True),
            also=[{"at": "c1/p1", "quote": "小何"}],
        ),
    ]
    marks = [{"at": f"c1/p{n}", "audience": ["zhou", "he"]} for n in (1, 2, 3)]
    return reply(packet, people + things, changes, [*marks, {"at": "c1/p4", "audience": []}])


def plainly(library, raw, packet):
    result = memory.assess(library, *twice(library, packet, raw))
    items = [{k: v for k, v in i.items() if k != "id"} for i in result["items"]]
    items.sort(key=lambda i: (i["evidence"][0]["order"], i["kind"]))
    return items, result["entities"], result["visibility"], result["problems"]


def test_lines_and_json_mean_the_same(scene):
    library, packet = scene
    lines = plainly(library, LINES.format(packet=packet), packet)
    assert lines == plainly(library, as_json(packet), packet)
    assert [i["status"] for i in lines[0]] == ["accepted"] * 5
    fenced = f"```text\n{LINES.format(packet=packet)}\n```"
    assert plainly(library, fenced, packet) == lines


def test_an_unfinished_reply_is_refused(scene):
    library, packet = scene
    with pytest.raises(InvalidInput, match="没有写完"):
        memory.assess(library, send(library, packet, LINES.format(packet=packet).removesuffix("\nend")))


@pytest.mark.parametrize(
    "row",
    [
        "hold | item=saw | to=he | how=lend",  # 没有依据
        "hold | item=saw | to=he | how=lend | 周师傅把锯子借给了小何",
        "hold | item=saw | item=saw | to=he | how=lend | @c1/p1 周师傅把锯子借给了小何",
        "rumour | who=he | @c1/p1 小何",
        "说明：以上是全部变化",
        "debt | who=he | to=zhou | op=borrow | amount=许多 | unit=元 | @c1/p1 小何",
    ],
)
def test_a_bad_line_is_rejected_alone(scene, row):
    library, packet = scene
    raw = LINES.format(packet=packet).replace("\nsee | c1/p1", f"\n{row}\nsee | c1/p1")
    result = memory.assess(library, *twice(library, packet, raw))
    assert result["counts"] == {"accepted": 5, "pending": 0, "rejected": 2}
    assert {i["flags"][0] for i in result["items"] if i["status"] == "rejected"} == {"malformed"}


def test_copied_dates_must_be_in_the_quote(scene):
    library, packet = scene
    good = LINES.format(packet=packet)
    wrong = good.replace("value=宣统三年九月十四日", "value=宣统三年九月十五日")
    items = memory.assess(library, *twice(library, packet, wrong))["items"]
    assert [i["flags"] for i in items if i.get("measure") == "进货日期"] == [["number_not_quoted"]]
    shorter = good.replace("value=宣统三年九月十四日", "value=九月十四日")
    extract, audit = send(library, packet, good), send(library, packet, shorter, "audit")
    assert memory.assess(library, extract, audit)["counts"]["accepted"] == 5  # 少抄了年份仍是同一天


def test_a_range_cannot_run_backwards_or_leave_the_scene(library):
    save(library, "c1", TEXT, 1)
    save(library, "c2", "小何走了。", 2)
    packet, _ = memory.brief(library, "b", ["c1", "c2"])
    for span in ("c1/p3..c1/p1", "c1/p4..c2/p1", "c1/p1..c1/p9"):
        raw = LINES.format(packet=packet).replace("c1/p1..c1/p3", span)
        result = memory.assess(library, *twice(library, packet, raw))
        assert set(result["visibility"]) == {"c1/p4"}
        assert len(result["problems"]) == 2


def test_review_lines_decide_like_json(scene):
    library, packet = scene
    full = LINES.format(packet=packet)
    extract = send(library, packet, full)
    audit = send(
        library, packet, "\n".join(r for r in full.splitlines() if not r.startswith("number")), "audit"
    )
    ids = [i["id"] for i in memory.assess(library, extract, audit)["items"] if i["status"] == "pending"]
    raw = f"packet | {packet}\naccept | {ids[0]}\nreject | {ids[1]} | 原文没有这样写\nend"
    review = send(library, packet, raw, "review", reviews=(extract, audit))
    result = memory.assess(library, extract, audit, review)
    decided = {i["id"]: (i["status"], i["review"]) for i in result["items"] if "review" in i}
    assert decided == {
        ids[0]: ("accepted", {"decision": "accept"}),
        ids[1]: ("rejected", {"decision": "reject", "reason": "原文没有这样写"}),
    }


def test_what_someone_made_up_themselves_needs_no_source(library):
    save(library, "c1", "林岑给仓库定了一个新暗号。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    knows = dict(who="lin", what="新暗号", via="self", stance="knows")
    raw = reply(
        packet, [entity("lin", ("林岑", "c1/p1"))], [change("a", "know", "c1/p1", "定了一个新暗号", **knows)]
    )
    memory.register(library, *twice(library, packet, raw))
    assert memory.state(library, "b")["issues"] == []


# ---- 只带用得上的旧编号 ----


def test_only_people_who_matter_here_are_listed(library):
    save(library, "c1", "周师傅收了小何做徒弟。\n钱掌柜答应周师傅，月底送木料来。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    people = [
        entity("zhou", ("周师傅", "c1/p1")),
        entity("he", ("小何", "c1/p1")),
        entity("qian", ("钱掌柜", "c1/p2")),
    ]
    took = change("a", "event", "c1/p1", "周师傅收了小何做徒弟", who=["zhou", "he"], what="收徒")
    owes = dict(who="qian", to="zhou", what="月底送木料", op="made")
    vow = change("b", "promise", "c1/p2", "月底送木料来", **owes)
    memory.register(library, *twice(library, packet, reply(packet, people, [took, vow])))
    save(library, "c2", "小何一个人看店。", 2)
    packet, _ = memory.brief(library, "b", ["c2"], tasks=["changes"])
    memory.register(library, *twice(library, packet, reply(packet, [], [])))

    save(library, "c3", "他推开门，看见小何。\n店里来了一位姓钱的客人，叫钱多。", 3)
    packet, _ = memory.brief(library, "b", ["c3"], tasks=["changes"])
    stored = library.load_memory("packet", packet)
    assert [e["id"] for e in stored["known"]] == ["he"]
    assert stored["reserved"] == ["qian", "zhou"]
    assert stored["open"] == []  # 当事人都没有出现的承诺不带
    text = memory.render_brief(library, packet).split("# 这份材料")[1]
    assert "周师傅" not in text and "钱掌柜" not in text

    # 新客人的编号碰巧与没有列出的钱掌柜相同，不能并成一个人
    came = change("a", "event", "c3/p2", "店里来了一位姓钱的客人", who=["qian"], what="钱多来店里")
    raw = reply(packet, [entity("qian", ("钱多", "c3/p2"))], [came])
    memory.register(library, *twice(library, packet, raw))
    now = memory.state(library, "b")
    assert now["clean"] and now["entities"]["qian"]["names"][0]["name"] == "钱掌柜"
    assert [e["who"] for e in now["events"]][-1] == [f"qian~{packet[2:8]}"]


def test_people_of_the_previous_scene_stay_listed(library):
    """下一场开头常常只写“他”，上一场的人要带上。"""
    save(library, "c1", "周师傅把门锁上。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    lock = change("a", "event", "c1/p1", "周师傅把门锁上", who=["zhou"], what="锁门")
    raw = json.loads(reply(packet, [entity("zhou", ("周师傅", "c1/p1"))], [lock]))
    memory.register(library, *twice(library, packet, json.dumps(raw, ensure_ascii=False)))
    save(library, "c2", "他回头看了一眼。", 2)
    packet, _ = memory.brief(library, "b", ["c2"])
    assert [e["id"] for e in library.load_memory("packet", packet)["known"]] == ["zhou"]
