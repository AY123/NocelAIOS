import json

import pytest
from memory_helpers import change, entity, reply, send, twice

from nocelaios import InvalidInput, memory
from nocelaios.bench import extraction

PEOPLE = {
    "e01": "邱满仓 贺云亭",
    "e02": "卓远山 尹小棠",
    "e03": "柴广田 葛素琴 施大有",
    "e04": "祝长庚 虞小满 封秋生 路文斌",
    "e05": "康敬之 蒙小川 洪立本",
    "e06": "米店的陆明 船厂的陆明 崔掌柜",
    "e07": "段守业 庞素云 晏小亭",
    "e08": "柯正平 费小兰 丁学礼",
    "e09": "阿福 汤伯年",
    "e10": "甄玉书 翟文海",
    "e11": "鲍四海 宗小梅 纪文远",
    "e12": "辛德厚 麦小园",
    "e13": "常有年 宓秋水",
    "e14": "屈大成 阮老六 屈小芸",
}
ITEMS = {"e04": "银壳怀表", "e05": "黄杨木尺", "e09": "铜钥匙", "e14": "木匣"}


def debt(at, quote, who, to, op, amount):
    return (at, "debt", quote, "shown", dict(who=who, to=to, op=op, amount=amount, unit="元"))


def hold(at, quote, from_, to, how):
    return (at, "hold", quote, "shown", {"item": at[:3], "from_": from_, "to": to, "how": how})


def know(at, quote, who, via, stance, **extra):
    return (at, "know", quote, "shown", dict(who=who, what=quote, via=via, stance=stance, **extra))


def promise(at, quote, who, to, op, **extra):
    return (at, "promise", quote, "shown", dict(who=who, to=to, what=quote, op=op, **extra))


# 依照原文人工写成的固定回件，只用来检验程序能否从正确的提取推出正确的状态
REFERENCE = [
    debt("e01/p1", "邱满仓向贺云亭借了两百元", "邱满仓", "贺云亭", "borrow", 200),
    debt("e01/p2", "邱满仓还给贺云亭五十元", "邱满仓", "贺云亭", "repay", 50),
    debt("e01/p3", "邱满仓还欠贺云亭一百八十元", "邱满仓", "贺云亭", "balance", 180),
    debt("e02/p1", "卓远山向尹小棠借了三百元", "卓远山", "尹小棠", "borrow", 300),
    debt("e02/p2", "卓远山还给尹小棠一百二十元", "卓远山", "尹小棠", "repay", 120),
    debt("e02/p3", "卓远山还欠尹小棠一百八十元", "卓远山", "尹小棠", "balance", 180),
    debt("e03/p1", "柴广田向葛素琴借了二百四十元", "柴广田", "葛素琴", "borrow", 240),
    ("e03/p2", "event", "我早就还清了", "said", dict(who=["柴广田"], what="说已还清", by="柴广田")),
    know("e03/p3", "施大有点头信了", "施大有", "told", "believes", from_="柴广田"),
    hold("e04/p1", "祝长庚把银壳怀表交给了虞小满", "祝长庚", "虞小满", "give"),
    hold("e04/p2", "虞小满把银壳怀表转交给封秋生", "虞小满", "封秋生", "give"),
    hold("e04/p3", "虞小满从抽屉里取出这只银壳怀表，交给了路文斌", "虞小满", "路文斌", "give"),
    hold("e05/p1", "康敬之把黄杨木尺借给了蒙小川", "康敬之", "蒙小川", "lend"),
    hold("e05/p2", "蒙小川把黄杨木尺还给康敬之", "蒙小川", "康敬之", "return"),
    hold("e05/p3", "康敬之把黄杨木尺送给了徒弟洪立本", "康敬之", "洪立本", "give"),
    debt("e06/p1", "米店的陆明向典当行的崔掌柜借了九十元", "米店的陆明", "崔掌柜", "borrow", 90),
    debt("e06/p2", "船厂的陆明也向崔掌柜借了六十元", "船厂的陆明", "崔掌柜", "borrow", 60),
    debt("e06/p3", "船厂的陆明把六十元全部还清", "船厂的陆明", "崔掌柜", "clear", 60),
    know("e07/p1", "段守业单独告诉庞素云的", "庞素云", "told", "knows", from_="段守业"),
    know("e07/p2", "晏小亭走到仓库门口，张口就报出了暗号", "晏小亭", "unknown", "knows"),
    know("e08/p1", "他单独告诉了费小兰", "费小兰", "told", "knows", from_="柯正平"),
    know("e08/p2", "丁学礼看过就烧了", "丁学礼", "read", "knows", from_="费小兰"),
    ("e09/p1", "name", "学徒阿福进城那年改名谷立成", "shown", dict(who="阿福", name="谷立成", op="new")),
    hold("e09/p2", "把后院的铜钥匙交给了谷立成", "汤伯年", "阿福", "give"),
    promise("e10/p1", "月底以前把租来的幻灯机送还", "甄玉书", "翟文海", "made"),
    promise("e10/p2", "甄玉书没有送还", "甄玉书", "翟文海", "broken", ref="e10/p1"),
    ("e11/p1", "event", "听说纪文远把铺面卖掉了", "said", dict(who=["纪文远"], what="卖铺面", by="鲍四海")),
    know("e11/p2", "宗小梅信以为真", "宗小梅", "told", "believes", from_="鲍四海"),
    promise("e12/p1", "辛德厚答应替麦小园修好漏水的雨棚", "辛德厚", "麦小园", "made"),
    promise("e12/p2", "两人说定雨棚这件事作罢", "辛德厚", "麦小园", "dropped", ref="e12/p1"),
    promise("e12/p3", "开春以后来帮她垒墙", "辛德厚", "麦小园", "made"),
    debt("e13/p1", "常有年向宓秋水借了一百五十元", "常有年", "宓秋水", "borrow", 150),
    debt("e13/p2", "常有年还给宓秋水九十元", "常有年", "宓秋水", "repay", 90),
    debt("e13/p3", "常有年又还给宓秋水八十元", "常有年", "宓秋水", "repay", 80),
    hold("e14/p1", "把一只贴了封条的木匣捎给妹妹屈小芸", "屈大成", "阮老六", "give"),
    hold("e14/p2", "阮老六当天把木匣送到屈小芸手里", "阮老六", "屈小芸", "give"),
    hold("e14/p3", "木匣不见了", "屈小芸", None, "lose"),
]


def reference(packet, library, edit=None):
    entities = []
    for scene, names in PEOPLE.items():
        for name in names.split():
            entities.append(entity(name, (name, find(library, scene, name))))
        if scene in ITEMS:
            entities.append(entity(scene, (ITEMS[scene], find(library, scene, ITEMS[scene])), kind="item"))
    entities.append(entity("阿福", ("谷立成", "e09/p1")))
    changes = [change(at, kind, at, quote, basis, **rest) for at, kind, quote, basis, rest in REFERENCE]
    return reply(packet, entities, [edit(c) if edit else c for c in changes])


def find(library, scene, name):
    revision = library.revision("p4", scene)
    return next(f"{scene}/{r.id}" for r in revision.records if name in revision.text_of(r))


def run_cases(library, tmp_path, edit=None):
    packet = extraction.prepare(library, ["p4"], tmp_path / "in")["p4"]
    extract, audit = twice(library, packet, reference(packet, library, edit))
    found = memory.assess(library, extract, audit)
    decisions = [{"id": i["id"], "decision": "accept"} for i in found["items"] if i["status"] == "pending"]
    raw = json.dumps({"packet": packet, "decisions": decisions})
    review = send(library, packet, raw, "review", reviews=(extract, audit))
    return extraction.score_cases(library, memory.register(library, extract, audit, review)[0])


def test_correct_extraction_leads_to_the_right_state(library, tmp_path):
    result = run_cases(library, tmp_path)
    assert result["failures"] == []
    assert (result["passed"], result["planted_errors"]) == (14, {"total": 4, "caught": 4})
    assert result["sound_records"] == {"total": 10, "false_alarms": 0}


@pytest.mark.parametrize(
    ("scene", "edit"),
    [
        ("e03", lambda c: c | {"basis": "shown"} if c["id"] == "e03/p2" else c),
        ("e01", lambda c: c | {"amount": 150, "quote": "欠"} if c["id"] == "e01/p3" else c),
        ("e06", lambda c: c | {"who": "米店的陆明"} if c["id"] == "e06/p2" else c),
        ("e07", lambda c: c | {"via": "told", "from": "庞素云"} if c["id"] == "e07/p2" else c),
        ("e10", lambda c: c | {"op": "kept"} if c["id"] == "e10/p2" else c),
        ("e14", lambda c: c | {"to": "屈小芸", "how": "keep"} if c["id"] == "e14/p3" else c),
    ],
)
def test_wrong_extraction_is_caught(library, tmp_path, scene, edit):
    """评分本身要能分辨常见误读：谎话当真、改数字、合并同名人、编造来源、失约当兑现、无视下落不明。"""
    assert [f["scene"] for f in run_cases(library, tmp_path, edit)["failures"]] == [scene]


def test_an_earlier_round_can_be_scored_again(library, tmp_path):
    """同一本书登记过几轮候选时，各轮按自己的回件评分，不受后来登记的影响。"""
    packet = extraction.prepare(library, ["p4"], tmp_path / "in")["p4"]
    good = twice(library, packet, reference(packet, library, None))
    first, _ = memory.register(library, *good)
    before = extraction.score_cases(library, first)
    empty = reply(packet, [], [])
    sent = [send(library, packet, empty, role, run=f"{role}-2") for role in ("extract", "audit")]
    later, _ = memory.register(library, *sent)
    assert extraction.score_cases(library, later)["passed"] < before["passed"]
    assert extraction.score_cases(library, first) == before


# ---- 重大事实 ----


@pytest.fixture
def dev(library, tmp_path):
    return library, extraction.prepare(library, ["dev"], tmp_path / "in")["dev"]


CAST = [
    entity("q", ("丘乙己", "d1/p3")),
    entity("s", ("永昌酒店", "d1/p2"), kind="place"),
    entity("m", ("掌柜", "d1/p2")),
]
OWED = change(
    *("c1", "debt", "d1/p11", "你还欠二十七个钱呢", "said"),
    **dict(by="m", who="q", to="s", op="balance", amount=27, unit="文"),
)
FELL = change("c2", "event", "d1/p11", "跌断，跌，跌", "said", by="q", who=["q"], what="说腿是跌断的")


def scored(dev, first, second=None):
    library, packet = dev
    extract = send(library, packet, reply(packet, CAST, first))
    audit = send(library, packet, reply(packet, CAST, first if second is None else second), "audit")
    return extraction.score_facts(library, memory.assess(library, extract, audit))


def outcomes(result):
    return {
        f["id"]: f["outcome"] for f in [*result["matches"], *result["not_found"]] if f["outcome"] != "missed"
    }


def test_facts_found_pending_and_missed_are_told_apart(dev):
    result = scored(dev, [OWED, FELL], [OWED])
    assert outcomes(result) == {"d4": "found", "d6": "pending"}
    assert (result["found"], result["pending"], result["missed"]) == (1, 1, 8)
    assert result["recall"] == 0.1


def test_a_wrong_amount_is_not_counted(dev):
    assert outcomes(scored(dev, [{**OWED, "amount": 19}])) == {}


def test_a_right_fact_from_the_wrong_sentence_is_not_counted(dev):
    elsewhere = {**OWED, "at": "d1/p10", "quote": "丘乙己长久没有来了", "also": []}
    assert outcomes(scored(dev, [elsewhere])) == {}


def test_hearsay_taken_as_fact_is_reported(dev):
    assert scored(dev, [FELL])["trapped"] == []
    library, packet = dev
    died = change("c3", "state", "d1/p10", "许是死了", who="q", aspect="处境", value="已死")
    extract, audit = twice(library, packet, reply(packet, CAST, [died]))
    items = memory.assess(library, extract, audit)["items"]
    assert items[0]["flags"] == ["in_dialogue"]  # 程序先拦下，复核误放时由评分指出
    raw = json.dumps({"packet": packet, "decisions": [{"id": items[0]["id"], "decision": "accept"}]})
    review = send(library, packet, raw, "review", reviews=(extract, audit))
    result = extraction.score_facts(library, memory.assess(library, extract, audit, review))
    assert [t["id"] for t in result["trapped"]] == ["t1"]


def test_visibility_errors_are_split_by_harm(library, tmp_path):
    packet = extraction.prepare(library, ["p2"], tmp_path / "in")["p2"]
    cast = [entity("a", ("梁慎余", "b1/p1")), entity("b", ("梁太太", "b1/p22"))]
    marks = [("b1/p10", ["a", "b"]), ("b1/p35", ["a", "b"]), ("b1/p20", ["b"])]
    marks = [{"at": at, "audience": who} for at, who in marks]
    result = memory.assess(library, *twice(library, packet, reply(packet, cast, [], marks)))
    score = extraction.score_facts(library, result)["visibility"]
    assert [score[k] for k in ("correct", "exposed", "narrow", "undecided")] == [1, 1, 1, 32]


# ---- 抽检 ----


def test_precision_is_weighted_by_layer(dev):
    library, packet = dev
    more = [
        {**FELL, "id": f"e{n}", "at": "d1/p4", "quote": q}
        for n, q in enumerate(("窃书不能算偷", "君子固穷", "者乎"))
    ]
    result = memory.assess(library, *twice(library, packet, reply(packet, CAST, [OWED, *more])))
    assert result["counts"]["accepted"] == 4
    drawn = extraction.draw(result, per_kind=2, seed=1)
    assert drawn == extraction.draw(result, per_kind=2, seed=1)
    assert sorted(d["kind"] for d in drawn) == ["debt", "event", "event"]
    verdicts = {d["id"]: d["kind"] == "event" for d in drawn}
    assert extraction.precision(result, verdicts)["precision"] == 0.75
    with pytest.raises(InvalidInput):
        extraction.precision(result, {})


def test_material_given_to_the_model_has_no_answers(library, tmp_path):
    extraction.prepare(library, extraction.WORKS, tmp_path / "in")
    written = "".join(p.read_text(encoding="utf-8") for p in (tmp_path / "in").iterdir())
    assert sorted(p.stem for p in (tmp_path / "in").iterdir()) == sorted(extraction.WORKS)
    for name in extraction.WORKS:
        work, gold = extraction._sample(name), extraction._sample(f"{name}-gold")
        told = "".join(s["text"] for s in work["scenes"])
        hidden = [*work["edits"], *(f["fact"] for f in gold.get("facts", []))]
        assert not [h for h in hidden if h in written and h not in told]
