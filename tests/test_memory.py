import json
import re
import sqlite3

import pytest
from memory_helpers import change, entity, remember, reply, save, send, twice

from nocelaios import InvalidInput, Library, NotFound, Request, StaleSource, memory
from nocelaios.library import _UPGRADES, APPLICATION_ID
from nocelaios.materials import build

LOAN = "周一，林岑向陶宁借了二百元。\n周二，林岑还给陶宁五十元。\n林岑说：“剩下的早就还清了。”陶宁没有接话。"
PEOPLE = [entity("lin", ("林岑", "c1/p1")), entity("tao", ("陶宁", "c1/p1"))]
BORROW = change(
    "c1", "debt", "c1/p1", "林岑向陶宁借了二百元", who="lin", to="tao", op="borrow", amount=200, unit="元"
)
REPAY = change(
    "c2", "debt", "c1/p2", "林岑还给陶宁五十元", who="lin", to="tao", op="repay", amount=50, unit="元"
)
LIE = change("c3", "event", "c1/p3", "剩下的早就还清了", "said", by="lin", who=["lin"], what="林岑说已经还清")


@pytest.fixture
def loan(library):
    save(library, "c1", LOAN, 1)
    return library, memory.brief(library, "b", ["c1"])[0]


def check(library, packet, *changes, entities=PEOPLE):
    """只交一份提取，返回各条的疑点，去掉“只有一方提到”。"""
    result = memory.assess(library, send(library, packet, reply(packet, entities, list(changes))))
    return [sorted(set(i["flags"]) - {"found_once"}) for i in result["items"]], result


# ---- 出处核对 ----


@pytest.mark.parametrize(
    ("edit", "flag"),
    [
        ({"quote": "林岑向陶宁借了二百块"}, "quote_not_found"),
        ({"at": "c1/p9"}, "bad_location"),
        ({"at": "c2/p1"}, "bad_location"),
        ({"who": "nobody"}, "unknown_entity"),
        ({"op": "steal"}, "malformed"),
        ({"amount": "二百"}, "malformed"),
        ({"kind": "rumour"}, "malformed"),
        ({"basis": "said"}, "malformed"),
        ({"basis": "certain"}, "malformed"),
        ({"also": [{"at": "c1/p2"}]}, "malformed"),
    ],
)
def test_items_without_a_valid_source_are_rejected(loan, edit, flag):
    flags, result = check(*loan, {**BORROW, **edit})
    assert flags == [[flag]]
    assert result["counts"] == {"accepted": 0, "pending": 0, "rejected": 1}


@pytest.mark.parametrize(
    ("edit", "flag"),
    [
        ({"amount": 150}, "number_not_quoted"),
        ({"quote": "林岑"}, "number_not_quoted"),
        ({"basis": "inferred"}, "inferred"),
        ({"at": "c1/p3", "quote": "剩下的早就还清了", "op": "clear", "amount": None}, "in_dialogue"),
    ],
)
def test_doubtful_items_wait_for_review(loan, edit, flag):
    flags, result = check(*loan, {**BORROW, **edit})
    assert flags == [[flag]]
    assert result["counts"]["pending"] == 1


def test_repeated_words_are_not_guessed(library):
    save(library, "c1", "林岑点头。陶宁看见林岑点头。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    nod = change("c1", "event", "c1/p1", "林岑点头", who=["lin"], what="林岑点头")
    assert check(library, packet, nod)[0] == [["quote_ambiguous"]]


def test_names_must_appear_in_the_text(loan):
    ghost = entity("tao", ("陶宁宁", "c1/p1"))
    flags, result = check(*loan, BORROW, entities=[PEOPLE[0], ghost])
    assert flags == [["unplaced_entity"]]
    assert len(result["problems"]) == 1


def test_pronouns_need_a_second_reader(library):
    save(library, "c1", "林岑进了门。\n他把钥匙放下了。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    people = [entity("lin", ("林岑", "c1/p1")), entity("key", ("钥匙", "c1/p2"), kind="item")]
    drop = change("c1", "hold", "c1/p2", "他把钥匙放下了", item="key", to=None, how="lose", from_="lin")
    assert check(library, packet, drop, entities=people)[0] == [["unnamed"]]
    told = {**drop, "also": [{"at": "c1/p1", "quote": "林岑进了门"}]}
    assert check(library, packet, told, entities=people)[0] == [[]]
    extract, audit = twice(library, packet, reply(packet, people, [drop]))
    assert memory.assess(library, extract, audit)["counts"]["accepted"] == 1


def test_unreadable_or_foreign_replies_are_refused(loan):
    library, packet = loan
    for raw in ("我看不懂", "[]", reply("k-other", PEOPLE, [BORROW])):
        with pytest.raises(InvalidInput):
            memory.assess(library, send(library, packet, raw))
    fenced = f"```json\n{reply(packet, PEOPLE, [BORROW])}\n```"
    assert memory.assess(library, send(library, packet, fenced))["counts"]["pending"] == 1


# ---- 两次提取与复核 ----


def test_one_reader_alone_is_never_enough(loan):
    library, packet = loan
    result = memory.assess(library, send(library, packet, reply(packet, PEOPLE, [BORROW])))
    assert result["counts"] == {"accepted": 0, "pending": 1, "rejected": 0}


def test_agreement_does_not_depend_on_ids_or_wording(loan):
    library, packet = loan
    other = [entity("a", ("陶宁", "c1/p2")), entity("b", ("林岑", "c1/p2"))]
    same = {**BORROW, "id": "x", "who": "b", "to": "a", "unit": "块钱", "quote": "借了二百元"}
    same["also"] = [{"at": "c1/p1", "quote": "林岑向陶宁"}]
    extract = send(library, packet, reply(packet, PEOPLE, [BORROW, REPAY]))
    audit = send(library, packet, reply(packet, other, [same]), "audit")
    result = memory.assess(library, extract, audit)
    assert [i["status"] for i in result["items"]] == ["accepted", "pending"]
    assert result["items"][1]["flags"] == ["found_once"]
    assert set(result["entities"]) == {"lin", "tao"}


def test_a_debt_without_an_amount_needs_no_unit(loan):
    library, packet = loan
    unsized = {**BORROW, "amount": None, "unit": None}
    assert check(library, packet, unsized, {**BORROW, "id": "c2", "unit": None})[0] == [[], ["malformed"]]
    extract = send(library, packet, reply(packet, PEOPLE, [unsized]))
    guessed = send(library, packet, reply(packet, PEOPLE, [{**unsized, "unit": "钱"}]), "audit")
    assert memory.assess(library, extract, guessed)["counts"]["accepted"] == 1


@pytest.mark.parametrize(
    ("steps", "balance", "issues"),
    [
        ([("borrow", None)], None, []),
        ([("borrow", None), ("clear", None)], 0, []),
        ([("borrow", None), ("balance", 80), ("repay", 30)], 50, []),
        ([("borrow", 200), ("borrow", None), ("balance", 230)], 230, []),
        ([("borrow", 200), ("repay", None), ("balance", 120)], 120, []),
        ([("borrow", 200), ("balance", None)], 200, []),
        ([("borrow", 200), ("clear", None)], 0, []),
        ([("borrow", 200), ("clear", 200)], 0, []),
        ([("borrow", 200), ("clear", 150)], 0, []),
        ([("borrow", 200), ("clear", 250)], 0, ["cleared_over"]),
        ([("borrow", 200), ("repay", 200), ("clear", 200)], 0, []),
        ([("borrow", None), ("clear", 250)], 0, []),
        ([("clear", 250)], 0, []),
        ([("repay", None)], None, ["no_loan"]),
    ],
)
def test_debts_with_unstated_amounts_stay_in_one_account(library, steps, balance, issues):
    lines = [f"林岑与陶宁的第{n}笔账，写着{amount or '若干'}元。" for n, (_, amount) in enumerate(steps, 1)]
    save(library, "c1", "\n".join(lines), 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    changes = [
        change(f"c{n}", "debt", f"c1/p{n}", lines[n - 1], who="lin", to="tao", op=op)
        | {"amount": amount, "unit": "元" if amount else None}
        for n, (op, amount) in enumerate(steps, 1)
    ]
    memory.register(library, *twice(library, packet, reply(packet, PEOPLE, changes)))
    story = memory.state(library, "b")
    assert [d["balance"] for d in story["debts"]] == [balance]
    assert [i["kind"] for i in story["issues"]] == issues


@pytest.mark.parametrize(
    ("edit", "field"),
    [({"amount": 50}, "amount"), ({"op": "repay"}, "op"), ({"basis": "said", "by": "lin"}, "basis")]
    + [({"who": "tao", "to": "lin"}, "who")],
)
def test_disagreement_goes_to_review(loan, edit, field):
    library, packet = loan
    extract = send(library, packet, reply(packet, PEOPLE, [BORROW]))
    audit = send(library, packet, reply(packet, PEOPLE, [{**BORROW, **edit}]), "audit")
    items = memory.assess(library, extract, audit)["items"]
    assert [i["status"] for i in items] == ["pending", "pending"]
    assert all("disagree" in i["flags"] and field in i["differs"] for i in items)
    assert items[0]["rival"] == items[1]["id"]


def reviewed(library, packet, first, second, decide):
    extract = send(library, packet, reply(packet, PEOPLE, first))
    audit = send(library, packet, reply(packet, PEOPLE, second), "audit")
    items = memory.assess(library, extract, audit)["items"]
    raw = json.dumps({"packet": packet, "decisions": [{"id": i["id"], **decide(i)} for i in items]})
    review = send(library, packet, raw, "review", reviews=(extract, audit))
    return memory.assess(library, extract, audit, review), (extract, audit, review)


def test_review_picks_one_of_two_versions(loan):
    wrong = {**BORROW, "op": "repay"}
    result, _ = reviewed(
        *loan, [BORROW], [wrong], lambda i: {"decision": "accept" if i["op"] == "borrow" else "unsure"}
    )
    assert {i["op"]: i["status"] for i in result["items"]} == {"borrow": "accepted", "repay": "rejected"}
    result, _ = reviewed(*loan, [BORROW], [wrong], lambda i: {"decision": "accept"})
    assert [i["flags"] for i in result["items"]] == [["review_conflict"]] * 2


def test_review_can_reject_or_leave_open(loan):
    answers = {"borrow": "reject", "repay": "unsure"}
    result, _ = reviewed(*loan, [BORROW, REPAY], [], lambda i: {"decision": answers[i["op"]]})
    assert [i["status"] for i in result["items"]] == ["rejected", "pending"]


def test_review_cannot_turn_a_guess_into_a_fact(loan):
    guess = change(
        "g", "relation", "c1/p3", "陶宁没有接话", "inferred", who="tao", to="lin", value="已经原谅"
    )
    result, _ = reviewed(*loan, [guess], [guess], lambda i: {"decision": "accept"})
    assert (result["items"][0]["status"], result["items"][0]["flags"]) == ("pending", ["inferred"])


def test_review_cannot_rescue_a_missing_quote(loan):
    ghost = {**BORROW, "quote": "林岑向陶宁借了三百元", "amount": 300}
    result, _ = reviewed(*loan, [ghost], [ghost], lambda i: {"decision": "accept"})
    assert result["counts"] == {"accepted": 0, "pending": 0, "rejected": 2}


def test_review_brief_hides_where_items_came_from(loan):
    library, packet = loan
    extract = send(library, packet, reply(packet, PEOPLE, [BORROW, REPAY]))
    audit = send(library, packet, reply(packet, PEOPLE, [{**BORROW, "amount": 50}, REPAY]), "audit")
    text = memory.review_brief(library, extract, audit)
    listed = text.split("## 待核条目")[1].strip().splitlines()
    assert sorted(re.search(r"amount=(\d+)", line)[1] for line in listed) == [
        "200",
        "50",
    ]  # 一致的还款不送复核
    first, second = ({"id": line.split(" | ")[0], "rival": line.rpartition("=")[2]} for line in listed)
    assert (first["rival"], second["rival"]) == (second["id"], first["id"])
    assert not any(word in text for word in (extract, audit, "found_once", "extract", "audit"))


def test_the_same_loan_from_two_sentences_is_not_counted_twice(library):
    save(library, "c1", "林岑向陶宁借了二百元。\n这二百元是林岑借来修车的。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    again = {
        **BORROW,
        "at": "c1/p2",
        "quote": "这二百元是林岑借来修车的",
        "also": [{"at": "c1/p1", "quote": "陶宁"}],
    }
    extract = send(library, packet, reply(packet, PEOPLE, [{**BORROW, "quote": "借了二百元"}]))
    audit = send(library, packet, reply(packet, PEOPLE, [{**again, "also": []}]), "audit")
    items = memory.assess(library, extract, audit)["items"]
    assert [i["flags"][-1] for i in items] == ["found_once", "maybe_repeat"]
    listed = memory.review_brief(library, extract, audit).split("## 待核条目")[1].strip().splitlines()
    assert "可能重复=debt | who=林岑 | to=陶宁" in listed[1] and "可能重复" not in listed[0]


def test_two_loans_in_one_paragraph_are_not_rivals(library):
    save(library, "c1", "林岑向陶宁借了二百元，隔天又借了五十元。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    first = {**BORROW, "quote": "借了二百元"}
    second = {**BORROW, "quote": "又借了五十元", "amount": 50}
    people = [PEOPLE[0], entity("tao", ("陶宁", "c1/p1"))]
    extract = send(library, packet, reply(packet, people, [first]))
    audit = send(library, packet, reply(packet, people, [second]), "audit")
    assert [i["flags"] for i in memory.assess(library, extract, audit)["items"]] == [["found_once"]] * 2


def test_items_keep_their_id_in_the_review(library):
    """物品条目自己也有 item 字段，不能与条目编号混淆。"""
    save(library, "c1", "林岑把伞给了陶宁。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    people = [PEOPLE[0], entity("tao", ("陶宁", "c1/p1")), entity("san", ("伞", "c1/p1"), kind="item")]
    gave = change("c1", "hold", "c1/p1", "把伞给了陶宁", item="san", from_="lin", to="tao", how="give")
    extract = send(library, packet, reply(packet, people, [gave]))
    audit = send(library, packet, reply(packet, people, []), "audit")
    listed = memory.review_brief(library, extract, audit).strip().splitlines()[-1]
    item = memory.assess(library, extract, audit)["items"][0]["id"]
    assert listed.startswith(
        f"{item} | hold | item=伞 | to=陶宁 | from=林岑 | how=give | @c1/p1 把伞给了陶宁 | 疑点="
    )


def test_repeating_who_holds_it_is_no_conflict(library):
    save(library, "c1", "林岑把伞给了陶宁。\n陶宁收着林岑给的伞。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    people = [PEOPLE[0], entity("tao", ("陶宁", "c1/p1")), entity("san", ("伞", "c1/p1"), kind="item")]
    fields = dict(item="san", from_="lin", to="tao", how="give")
    gave = [
        change("c1", "hold", "c1/p1", "林岑把伞给了陶宁", **fields),
        change("c2", "hold", "c1/p2", "陶宁收着林岑给的伞", **fields),
    ]
    memory.register(library, *twice(library, packet, reply(packet, people, gave)))
    now = memory.state(library, "b")
    assert (now["clean"], now["holders"]["san"]["holder"]) == (True, "tao")


def test_replies_must_be_independent_and_matched(loan):
    library, packet = loan
    raw = reply(packet, PEOPLE, [BORROW])
    extract, audit = twice(library, packet, raw)
    same_run = send(library, packet, raw, "audit", run="extract")
    with pytest.raises(InvalidInput, match="独立运行"):
        memory.assess(library, extract, same_run)
    with pytest.raises(InvalidInput, match="用途"):
        memory.assess(library, audit, extract)
    decisions = json.dumps({"packet": packet, "decisions": []})
    elsewhere = send(library, packet, decisions, "review", reviews=(extract, same_run))
    with pytest.raises(InvalidInput, match="另外两份"):
        memory.assess(library, extract, audit, elsewhere)


def test_same_name_is_kept_apart(library):
    save(library, "c1", "米店的陆明借走了伞。\n船厂的陆明借走了灯。\n陆明走了。", 1)
    packet, _ = memory.brief(library, "b", ["c1"])
    people = [
        entity("rice", ("米店的陆明", "c1/p1"), ("陆明", "c1/p1")),
        entity("yard", ("船厂的陆明", "c1/p2"), ("陆明", "c1/p2")),
    ]
    swapped = [{**people[1], "id": "rice"}, {**people[0], "id": "yard"}]
    left = change("c1", "event", "c1/p3", "陆明走了", who=["rice"], what="陆明走了")
    assert check(library, packet, left, entities=people)[0] == [["shared_name"]]
    borrowed = change("c2", "event", "c1/p1", "米店的陆明借走了伞", who=["rice"], what="借伞")
    extract = send(library, packet, reply(packet, people, [borrowed]))
    audit = send(library, packet, reply(packet, swapped, [{**borrowed, "who": ["yard"]}]), "audit")
    result = memory.assess(library, extract, audit)
    assert (result["counts"]["accepted"], len(result["entities"])) == (1, 2)


# ---- 保存与版本 ----


def test_replies_are_kept_word_for_word(loan):
    library, packet = loan
    raw = "```json\n" + reply(packet, PEOPLE, [BORROW]) + "\n```\n"
    first = memory.submit(library, packet, raw, role="extract", model="m", run="1")
    assert memory.submit(library, packet, raw, role="extract", model="m", run="1") == (first[0], False)
    assert library.load_entry("reply", first[0])["raw"] == raw
    assert memory.brief(library, "b", ["c1"]) == (packet, False)
    for table in ("memory_packets", "memory_replies"):
        with pytest.raises(sqlite3.IntegrityError, match="只增不改"):
            library._db.execute(f"DELETE FROM {table}")
    assert library.verify()["entries"] == 2


def test_candidates_never_touch_the_manuscript(loan):
    library, packet = loan
    seen = [build(library, Request("b", ("c1",), "reader", "接着写")).id, library.history("b", "c1")]
    memory.register(library, *twice(library, packet, reply(packet, PEOPLE, [BORROW, REPAY, LIE])))
    assert memory.state(library, "b")["debts"][0]["balance"] == 150
    assert seen == [
        build(library, Request("b", ("c1",), "reader", "接着写")).id,
        library.history("b", "c1"),
    ]


def test_changed_text_disables_the_candidates(loan):
    library, packet = loan
    replies = twice(library, packet, reply(packet, PEOPLE, [BORROW]))
    memory.register(library, *replies)
    save(library, "c1", LOAN.replace("二百", "三百"), 1, base="r1")
    with pytest.raises(StaleSource):
        memory.assess(library, *replies)
    now = memory.state(library, "b")
    assert (now["debts"], now["missing"], now["stale"][0]["changes"][0]["to"]) == ([], ["c1"], "r2")
    library.activate("b", "c1", "r1")
    assert memory.state(library, "b")["debts"][0]["balance"] == 200


def test_latest_set_replaces_the_earlier_one(loan):
    library, packet = loan
    memory.register(library, *twice(library, packet, reply(packet, PEOPLE, [BORROW])))
    memory.register(library, *twice(library, packet, reply(packet, PEOPLE, [BORROW, REPAY])))
    assert memory.state(library, "b")["debts"][0]["balance"] == 150


def test_a_library_from_the_first_version_is_upgraded(tmp_path):
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    old.executescript(_UPGRADES[0][0])
    old.execute("INSERT INTO books VALUES ('b', '2026')")
    old.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    old.execute("PRAGMA user_version = 1")
    old.commit()
    old.close()
    for _ in range(2):
        with Library.open(path) as library:
            assert library.books() == ["b"]
            assert library.memory_sets("b") == []
            assert library.verify()["ok"]


# ---- 按时点推算 ----


@pytest.fixture
def serial(library):
    """三章：借钱并答应还，中途换名，最后还清。第二章起沿用前一章的编号。"""
    save(library, "c1", "学徒阿福向陶宁借了八十元，答应年底还清。", 1)
    save(library, "c2", "阿福改名谷立成。", 2)
    save(library, "c3", "年底，谷立成把八十元全部还给陶宁，兑现了那句话。", 3)
    people = [entity("fu", ("阿福", "c1/p1")), entity("tao", ("陶宁", "c1/p1"))]
    loan = change(
        *("c1", "debt", "c1/p1", "学徒阿福向陶宁借了八十元"),
        **dict(who="fu", to="tao", op="borrow", amount=80, unit="元"),
    )
    vow = change("c2", "promise", "c1/p1", "答应年底还清", who="fu", to="tao", what="年底还清", op="made")
    packets = [memory.brief(library, "b", ["c1"])[0]]
    memory.register(library, *twice(library, packets[0], reply(packets[0], people, [loan, vow])))
    packets.append(memory.brief(library, "b", ["c2"])[0])
    renamed = change("c1", "name", "c2/p1", "阿福改名谷立成", who="fu", name="谷立成", op="new")
    raw = reply(packets[1], [entity("fu", ("谷立成", "c2/p1"))], [renamed])
    memory.register(library, *twice(library, packets[1], raw))
    packets.append(memory.brief(library, "b", ["c3"])[0])
    return library, packets


def test_an_absent_promise_maker_is_still_known(serial):
    """承诺的一方出场，另一方整场没有出现，也要能登记这件事已经落空。"""
    library, _ = serial
    save(library, "c3", "街上起了风。", 3, base=library.scene("b", "c3").active)
    remember(library, "c3", [])
    save(library, "c4", "陶宁说，那笔钱不要了。", 4)
    packet = library.load_entry("packet", memory.brief(library, "b", ["c4"])[0])
    assert [e["id"] for e in packet["known"]] == ["fu", "tao"] and len(packet["open"]) == 1


def test_later_chapters_reuse_ids_and_close_promises(serial):
    library, packets = serial
    known = library.load_entry("packet", packets[2])
    assert [n["name"] for n in known["known"][0]["names"]] == ["阿福", "谷立成"]
    vow = known["open"][0]["id"]
    paid = change(
        *("c1", "debt", "c3/p1", "谷立成把八十元全部还给陶宁"),
        **dict(who="fu", to="tao", op="clear", amount=80, unit="元"),
    )
    kept = change(
        "c2", "promise", "c3/p1", "兑现了那句话", who="fu", to="tao", what="还清", op="kept", ref=vow
    )
    memory.register(library, *twice(library, packets[2], reply(packets[2], [], [paid, kept])))
    now = memory.state(library, "b")
    assert (now["debts"][0]["balance"], now["promises"][0]["status"], now["clean"]) == (0, "kept", True)
    before = memory.state(library, "b", through="c2")
    assert (before["debts"][0]["balance"], before["promises"][0]["status"]) == (80, "open")


def test_later_names_do_not_reach_earlier_chapters(serial):
    library, packets = serial
    assert "谷立成" not in memory.render_brief(library, packets[0])
    early = memory.state(library, "b", through="c1")
    assert [n["name"] for n in early["entities"]["fu"]["names"]] == ["阿福"]
    assert memory.brief(library, "b", ["c2"])[0] == packets[1]  # 后来登记的内容不改变这一章的材料


def test_time_point_inside_a_scene(loan):
    library, packet = loan
    memory.register(library, *twice(library, packet, reply(packet, PEOPLE, [BORROW, REPAY, LIE])))
    balances = [
        memory.state(library, "b", through="c1", until=p)["debts"][0]["balance"] for p in ("p1", "p2")
    ]
    assert balances == [200, 150]
    with pytest.raises(NotFound):
        memory.state(library, "b", through="c1", until="p9")


def test_a_claim_changes_nothing(loan):
    library, packet = loan
    memory.register(library, *twice(library, packet, reply(packet, PEOPLE, [BORROW, REPAY, LIE])))
    now = memory.state(library, "b")
    assert (now["debts"][0]["balance"], now["events"], now["claims"][0]["by"]) == (150, [], "lin")


def test_visibility_becomes_labels_only_when_both_agree(loan):
    library, packet = loan
    marks = [{"at": f"c1/p{n}", "audience": ["lin", "tao"]} for n in (1, 2, 3)]
    extract = send(library, packet, reply(packet, PEOPLE, [BORROW], marks))
    marks[2] = {"at": "c1/p3", "audience": ["lin"]}
    audit = send(library, packet, reply(packet, PEOPLE, [BORROW], marks), "audit")
    set_id, _ = memory.register(library, extract, audit)
    labels = memory.labels(library, set_id, "c1")
    assert labels == [["lin", "reader", "tao"], ["lin", "reader", "tao"], None]
    assert library.viewers("b") == ["reader"]  # 导出不会改动书稿
    save(library, "c1", LOAN, 1, base="r1", labels=labels)
    assert library.knows_viewer("b", "tao")
