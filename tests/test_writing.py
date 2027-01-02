"""创作执行。回件都是预先写好的，稿子用公版原文和记录式短句，不调用模型。"""

import json
import re

import pytest
from memory_helpers import change, entity, person, remember, save
from plan_helpers import QUIET, adopt, give_back, put, tell
from run_helpers import ROOT, allow

from nocelaios import context, rehearsal, run, writing
from nocelaios.bench import longform
from nocelaios.cli import main
from nocelaios.context import ContextRequest, compile_context
from nocelaios.errors import Conflict, InvalidInput, NotFound, OverBudget, Paused, StaleSource

SAMPLES = ROOT / "src/nocelaios/bench/samples"
FIXED = {"model": "固定回件", "run": "r", "fixed": True}
VIEW = "【怎么做】先不答应\n【为什么】上次就误了事\n【代价】他会不高兴\n【什么会让你改主意】他肯先还伞\n【怎么说】再说吧"


def packed(library, goal="写陶宁和林岑再见面。", **fields):
    fields = {"book": "b", "through": "c5", "cast": ["lin", "tao"], **fields}
    package = compile_context(library, ContextRequest(goal=goal, **fields))
    assert package.status == "complete", package.payload["gaps"]
    return package.id


@pytest.fixture
def book(library):
    return tell(library)


def begin(library, scene="c6", ask=None, **options):
    return writing.start(library, packed(library, **(ask or {})), scene, **options)


def move(library, work):
    return writing.next_move(library, writing.load(library, work))


def prompt(library, work):
    return writing.brief(library, {"work": work, **move(library, work)})


def answer(library, work, *replies):
    """依次交回下一步的回件，返回每一步发出的文字。"""
    sent = []
    for text in replies:
        now = {"work": work, **move(library, work)}
        sent.append(writing.brief(library, now))
        writing.record(library, now, text, FIXED)
    return sent


def last(library, work):
    return writing.load(library, work).steps[-1]


def pick(library, work, wanted):
    """盲选回件。按稿子的文字找出它这次排在哪个字下面。"""
    shown = dict(re.findall(r"## 稿 (.)\n\n(.*?)(?=\n\n## 稿 |\n\Z)", prompt(library, work), re.S))
    label = next((k for k, text in shown.items() if text == wanted), "分不出")
    answer(library, work, f"选={label}\n理由=读着顺")


def finish(library, work):
    assert move(library, work)["do"] == "settle"
    return writing.settle(library, work)


# ---- 材料够用时直接写 ----


def test_enough_material_takes_one_call_and_changes_nothing_in_the_book(book):
    before = [(s.id, s.active) for s in book.scenes("b")]
    work = begin(book)
    sent = answer(book, work, "【想法】让他们先说闲话。\n【正文】\n　　雨停了。\n\n　　陶宁没有抬头。\n")
    assert context.render(book, context.load(book, packed(book))).strip() in sent[0]
    chosen = finish(book, work)
    assert (chosen["draft"], chosen["why"]) == ("d1", "只有一稿")
    kept = book.revision("b", "c6", chosen["revision"])
    assert kept.text == "　　雨停了。\n\n　　陶宁没有抬头。", "段首空格和空行照原样保存，想法不进正文"
    assert [(s.id, s.active) for s in book.scenes("b")] == [*before, ("c6", None)]
    assert move(book, work) == {"do": "done"}
    assert begin(book) == work, "设置相同就是同一项"
    assert book.verify()["ok"]


def test_a_draft_cannot_be_used_by_the_next_chapter(book):
    work = begin(book)
    answer(book, work, "【正文】\n雨停了。")
    finish(book, work)
    ask = ContextRequest(book="b", goal="再下一章", through="c6", cast=("lin",))
    refused = compile_context(book, ask)
    assert refused.status == "refused"
    assert "inactive_scene" in {g["kind"] for g in refused.payload["gaps"]}


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_a_fence_around_the_whole_reply_is_not_part_of_the_text(book, fence):
    work = begin(book)
    answer(book, work, f"{fence}text\n【正文】\n雨停了。\n{fence}\n")
    only = writing.load(book, work).drafts["d1"]
    assert only["text"] == "雨停了。" and "note" not in only


@pytest.mark.parametrize(
    "text",
    [
        "雨停了。",
        "【查原文】\n雨伞\n【正文】\n雨停了。",
        "【正文】\n",
        "【留用】d9",
        "【查原文】\n",
        "【停下】\n",
        "【改稿】d1\n把伞改成帽子",
        "【改稿】d1\n【原句】\n雨\n【原句】\n伞",
        "【改稿】d1\n【改为】\n伞",
    ],
)
def test_a_reply_that_breaks_the_form_leaves_no_trace(book, text):
    work = begin(book)
    with pytest.raises(InvalidInput):
        answer(book, work, text)
    assert writing.load(book, work).steps == ()


def test_place_marks_left_in_the_text_are_pointed_out(book):
    work = begin(book)
    answer(book, work, "【再改】\n【正文】\n他想起那把伞〔第1章 c1/p1〕。")
    assert writing.show(book, work)["drafts"][0]["marks"] == ["〔第1章 c1/p1〕"]
    assert "须去掉：〔第1章 c1/p1〕" in prompt(book, work)


# ---- 查原文，查不到就停 ----


def test_lookups_come_back_in_the_next_round(book):
    work = begin(book)
    asked = "【查原文】\n雨伞|伞 林岑\nc2/p1\nc4\n月亮\nc9/p1\nc2/p1"
    _, second = answer(book, work, asked, "【正文】\n雨停了。")
    looks = writing.load(book, work).turns[0]["looks"]
    assert ["found" in look for look in looks] == [True, True, True, True, False, False]
    assert (
        re.search("〔第1章 c1/p. 前后〕\n林岑向陶宁借走了雨伞", second)
        and "陶宁抽屉里压着一封没拆的信。" in second
    )
    assert "〔第4章 c4/p1 至 c4/p2〕" in second
    assert "没有查到。只说明这个范围里没有写" in second
    assert "请核对出处" in second and "已经查过" in second


def test_something_that_was_missing_and_now_exists_stops_the_work(book):
    work = begin(book)
    answer(book, work, "【查原文】\n月亮")
    save(book, "c3", f"{QUIET}\n傍晚起了风。\n月亮出来了。", 3, base="r1")
    kinds = {r["kind"]: r for r in writing.check(book, work)["reasons"]}
    assert "现在有了" in kinds["lookup_changed"]["message"]
    with pytest.raises(StaleSource):
        prompt(book, work)


def test_a_lookup_that_does_not_fit_is_refused_and_explained(book):
    save(book, "c5", f"雨伞还靠在林岑门后。\n{QUIET}\n" + "街上很静。" * 1600, 5, base="r1")
    remember(book, "c5", [])
    work = begin(book, ask={"through": "c5", "limit": 24_000, "output": 0})
    room = writing.left(book, writing.load(book, work))
    answer(book, work, "【查原文】\nc5\nc2/p1")
    big, small = writing.load(book, work).turns[0]["looks"]
    assert room < 12_000 and "放不下" in big["refused"] and "found" in small
    assert writing.left(book, writing.load(book, work)) < room


def test_the_first_chapter_has_nothing_to_look_up(library):
    ask = {"through": None, "cast": [{"id": "lin", "names": ["林岑"]}]}
    work = begin(library, "c1", ask)
    answer(library, work, "【查原文】\n林岑")
    assert "第一章" in last(library, work)["looks"][0]["refused"]
    answer(library, work, "【正文】\n街上没有人。")
    assert finish(library, work)["revision"] == "r1"


def test_a_missing_fact_stops_the_work_until_someone_answers(book):
    work = begin(book)
    answer(book, work, "【停下】\n不知道信是谁写的，写了就会定下来。")
    assert move(book, work) == {"do": "held", "why": "不知道信是谁写的，写了就会定下来。"}
    assert writing.load(book, work).drafts == {}
    writing.note(book, work, "author", "wilson", "信是她哥哥写的，这一章先不拆。")
    assert "信是她哥哥写的" in answer(book, work, "【正文】\n信还压着。")[0]
    finish(book, work)


def test_rounds_run_out_and_a_new_request_starts_them_again(book):
    work = begin(book, turns=2)
    first, second = answer(book, work, "【查原文】\n雨伞", "【查原文】\n陶宁")
    assert "这是最后一轮" not in first and "这是最后一轮" in second
    assert move(book, work)["why"] == "约定的轮数用完，还没有能用的稿子"
    writing.note(book, work, "author", "wilson", "不用再查，写吧。")
    assert "最后一轮没有交稿" in answer(book, work, "【正文】\n雨停了。")[0]
    finish(book, work)


def test_ten_drafts_are_enough(book):
    work = drafts(book, *(f"第{n}稿。" for n in range(1, 11)))
    with pytest.raises(InvalidInput):
        writing.give(book, work, "第十一稿。", "多出来的")
    assert move(book, work)["do"] == "select"
    writing.note(book, work, "author", "wilson", "都不对。")
    assert move(book, work) == {"do": "held", "why": "已经写满 10 稿，还没有能用的稿子"}


# ---- 改稿与留用 ----

BANTER = "雨停了。\n“你那伞，是打算传给儿子吧？”\n“传给你儿子。”\n陶宁笑了一下。"


def test_an_edit_leaves_everything_else_untouched(book):
    work = begin(book)
    answer(book, work, f"【再改】\n【正文】\n{BANTER}")
    answer(
        book,
        work,
        "【改稿】d1\n【原句】\n雨停了。\n【改为】\n雨小了些。\n【原句】\n笑了一下\n【改为】\n没忍住笑",
    )
    second = writing.load(book, work).drafts["d2"]
    assert second["text"] == BANTER.replace("雨停了", "雨小了些").replace("笑了一下", "没忍住笑")
    assert second["from"] == "d1"
    assert move(book, work)["do"] == "select", "改过的稿子不会自动取代原稿"


@pytest.mark.parametrize(
    ("edit", "why"),
    [
        ("d1\n【原句】\n雪停了\n【改为】\n雨停了", "找不到"),
        ("d1\n【原句】\n儿子\n【改为】\n孙子", "不止一处"),
        ("d1\n【原句】\n雨停了。\n【改为】\n晴了。\n【原句】\n停了\n【改为】\n住了", "重叠"),
        ("d7\n【原句】\n雨停了\n【改为】\n晴了", "没有 d7"),
    ],
)
def test_an_edit_that_does_not_match_is_dropped_whole_and_explained(book, edit, why):
    work = begin(book)
    answer(book, work, f"【再改】\n【正文】\n{BANTER}", f"【改稿】{edit}")
    assert list(writing.load(book, work).drafts) == ["d1"]
    assert why in prompt(book, work)
    answer(book, work, "【留用】d1")
    assert finish(book, work)["draft"] == "d1"


def test_rereading_may_be_asked_for_at_the_end_of_the_text_too(book):
    work = begin(book)
    answer(book, work, "【正文】\n雨停了。\n【再改】")
    assert writing.load(book, work).drafts["d1"]["text"] == "雨停了。"
    assert move(book, work)["do"] == "turn"


# ---- 选稿 ----


def drafts(library, *texts, **options):
    work = begin(library, **options)
    for text in texts:
        writing.give(library, work, text, "现成候选")
    return work


def test_existing_drafts_go_straight_to_a_blind_choice(book):
    work = drafts(book, BANTER, "雨停了。陶宁笑了一下。", "雨停了。")
    writing.give(book, work, BANTER, "同一份")
    first = prompt(book, work)
    pick(book, work, "雨停了。")
    second = prompt(book, work)
    order = [re.findall(r"## 稿 .\n\n(.*?)(?=\n\n## 稿 |\n\Z)", p, re.S) for p in (first, second)]
    assert order[0] == order[1][::-1] and len(order[0]) == 3
    assert not re.search(r"\bd\d|现成候选|原稿|先后写", first.partition("## 前文结尾")[2])
    assert "雨伞还靠在林岑门后" in first and "写陶宁和林岑再见面。" in first
    pick(book, work, "雨停了。")
    assert finish(book, work)["draft"] == "d3"


@pytest.mark.parametrize("picks", [("雨停了。", BANTER), ("雨停了。", None), (None, None)])
def test_the_first_draft_stays_unless_both_readings_agree(book, picks):
    work = drafts(book, BANTER, "雨停了。")
    for wanted in picks:
        pick(book, work, wanted)
    chosen = finish(book, work)
    assert (chosen["draft"], chosen["why"]) == ("d1", "两次盲选不一致或分不出，保留原稿")


def test_the_choice_sees_no_ideas_rehearsals_or_opinions(told):
    work = told
    answer(work.library, work.id, f"【想法】藏着的打算\n【正文】\n{BANTER}\n【再改】")
    answer(work.library, work.id, "【正文】\n雨停了。")
    sent = prompt(work.library, work.id)
    assert move(work.library, work.id)["do"] == "select"
    for secret in ("藏着的打算", "上次就误了事", "节奏太慢", "计划只是设想"):
        assert secret not in sent


def test_a_person_can_choose_without_waiting(book):
    work = drafts(book, BANTER, "雨停了。")
    chosen = writing.choose(book, work, "d2", "wilson", "更干净")
    assert move(book, work) == {"do": "done"} and chosen["by"] == "wilson"
    assert writing.choose(book, work, "d2", "wilson", "更干净") == chosen
    with pytest.raises(NotFound):
        writing.choose(book, work, "d5", "wilson", "写错了")
    with pytest.raises(Conflict):
        writing.settle(book, work)


def test_small_talk_and_jokes_in_a_public_domain_text_can_survive(library):
    """公版原文与删去玩笑的改本。删过的版本要两次都胜出才会换掉原文。"""
    scene = longform.read_json(SAMPLES / "memory/dev.json")["scenes"][0]["text"].split("\n")
    joke = next(p for p in scene if "多乎哉" in p)
    save(library, "c1", "\n".join(scene[:3]), 1)
    ask = {"through": "c1", "cast": [], "goal": "孩子们围住了喝酒的人。"}
    trimmed = joke.partition("直起身")[0]
    work = drafts(library, joke, trimmed, ask=ask, scene="c2")
    pick(library, work, trimmed)
    pick(library, work, joke)
    chosen = finish(library, work)
    assert library.revision("b", "c2", chosen["revision"]).text == joke


# ---- 改写已有的一场 ----


def test_an_existing_scene_competes_with_its_rewrite(book):
    give_back(book)
    old = book.revision("b", "c6").text
    work = begin(book)
    assert "这一场现在的稿子" in prompt(book, work)
    answer(book, work, "【正文】\n雨停了。")
    assert len(writing.load(book, work).candidates) == 2
    pick(book, work, old)
    pick(book, work, old)
    assert finish(book, work)["revision"] == "r1", "留用原稿时不产生新修订"
    assert book.scene("b", "c6").active == "r1"


def test_a_demand_from_the_author_is_not_answered_by_the_old_draft(book):
    work = drafts(book, BANTER)
    finish(book, work)
    writing.note(book, work, "check", "核验", "陶宁还不知道伞在林岑那里。")
    assert move(book, work)["do"] == "turn", "选定以后有新发现，要重新打开"
    answer(book, work, "【正文】\n雨停了。")
    assert finish(book, work)["draft"] == "d2"
    writing.note(book, work, "author", "wilson", "再想想。")
    answer(book, work, "【留用】d1")
    assert finish(book, work)["draft"] == "d1", "主创回应后仍可留用旧稿"


def test_the_work_stops_when_the_scene_is_changed_elsewhere(book):
    work = drafts(book, BANTER, "雨停了。")
    save(book, "c6", "别人先写了。", 6)
    assert writing.check(book, work)["reasons"][0]["kind"] == "base_changed"
    for call in (lambda: writing.choose(book, work, "d1", "wilson", "好"), lambda: prompt(book, work)):
        with pytest.raises(StaleSource):
            call()


def test_scenes_of_one_chapter_follow_each_other(book):
    first = begin(book, "c6-1", ask={"goal": "进门"})
    with pytest.raises(InvalidInput):
        begin(book, "c6-2", ask={"goal": "坐下"}, after=first)
    answer(book, first, "【正文】\n门没有锁。")
    finish(book, first)
    second = begin(book, "c6-2", ask={"goal": "坐下"}, after=first)
    third_ask = {"goal": "告辞"}
    assert "门没有锁。" in answer(book, second, "【正文】\n椅子还是湿的。")[0]
    finish(book, second)
    third = begin(book, "c6-3", ask=third_ask, after=second)
    sent = prompt(book, third)
    assert sent.index("门没有锁。") < sent.index("椅子还是湿的。")
    writing.give(book, first, "门锁着。", "改本")
    writing.choose(book, first, "d2", "wilson", "改了")
    assert [r["kind"] for r in writing.check(book, second)["reasons"]] == ["earlier_changed"]


# ---- 人物推演 ----

CAST = [{"id": "lin", "names": ["林岑"]}, {"id": "tao", "names": ["陶宁"]}]


def photo(library, revision):
    """公开样例：同一场的几个版本，差别只在有没有一条私信。"""
    bundle, extra = (longform.read_json(SAMPLES / f"campus-photo{n}.json") for n in ("", "-extension"))
    base = next(r for r in bundle["revisions"] if r["id"] == "r2")["records"]
    added = [extra["records"][k] for k in extra["append"].get(revision, [])]
    bundle["book_id"] = "b"
    bundle["revisions"] = [{"id": revision, "parent": None, "records": [*base, *added]}]
    bundle["active_revision"] = revision
    library.import_scene(bundle, 1)
    ask = {"through": "booking", "cast": CAST, "goal": "商量下次怎样确认各班时间"}
    return writing.start(library, packed(library, **ask), "next")


NOW = "陶宁当面问你，下次实习班的时间怎么定"


def rehearse(library, work, *lines):
    answer(library, work, "【推演】\n" + "\n".join(lines))
    return last(library, work)["asks"]


def test_a_reply_may_say_i_instead_of_you_in_the_headings(library):
    work = photo(library, "r3")
    rehearse(library, work, f"lin | 此刻={NOW}")
    with pytest.raises(InvalidInput):
        answer(library, work, VIEW.replace("【什么会让你改主意】", "【什么会让他改主意】"))
    said = VIEW.replace("【什么会让你改主意】", "【什么会让我改主意】")
    answer(library, work, said)
    assert last(library, work)["text"] == said


def test_each_person_only_gets_what_they_could_see(library):
    work = photo(library, "r3")
    rehearse(library, work, f"lin | 此刻={NOW}", "photographer | 此刻=林岑问你下次怎么定时间")
    lin = answer(library, work, VIEW)[0]
    other = answer(library, work, VIEW)[0]
    assert "你是林岑" in lin and "下次实习班的时间别替我答复" in lin and "请先空着" in lin
    assert "私人备忘录" not in lin and "私人备忘录" not in other and "别替我答复" not in other
    for sent in (lin, other):
        assert not re.search(
            r"booking|s\d\b|商量下次怎样确认各班时间|……|看不到|省略", sent.partition("# 你是谁")[2]
        )
    back = prompt(library, work)
    assert back.count("上次就误了事") == 2 and "不是已经发生的事" in back


def test_taking_away_one_message_changes_only_that_message(library):
    work = photo(library, "r3")
    rehearse(library, work, f"lin | 此刻={NOW}", f"lin | 此刻={NOW} | 没听说=booking/s6")
    same = VIEW.replace("上次就误了事", "他一向自己拿主意")
    told, untold = answer(library, work, VIEW, same)
    gone = "陶宁私信林岑，下次实习班的时间别替我答复。"
    assert gone in told and untold == told.replace("\n" + gone, "")
    views = [view["text"] for *_, view in writing.load(library, work).asks]
    assert views[0] != views[1] and all("先不答应" in v for v in views), "做法可以相同，理由要各自写明"
    assert "（假设没听说 booking/s6）" in prompt(library, work)


@pytest.mark.parametrize("name", rehearsal.SECTIONS)
def test_a_rehearsal_without_its_reasons_is_not_accepted(library, name):
    work = photo(library, "r3")
    rehearse(library, work, f"lin | 此刻={NOW}")
    with pytest.raises(InvalidInput):
        answer(library, work, re.sub(rf"【{name}】.*", f"【{name}】", VIEW))


def test_questions_that_cannot_be_asked_are_explained_without_a_call(library):
    work = photo(library, "r3")
    asks = rehearse(
        *(library, work, f"lin | 此刻={NOW}", f"lin | 此刻={NOW}", "tao", "tao | 想法=x"),
        *("stranger | 此刻=有人敲门", "lin | 此刻=x | 自述=你其实喜欢陶宁", "lin | 此刻=x | 没听说=s6"),
        "newcomer | 自述=你是新来的班长 | 此刻=有人问你时间",
    )
    refused = [a.get("refused", "") for a in asks]
    assert [bool(r) for r in refused] == [False, True, True, True, True, True, True, False]
    expected = ("已经推演过", "此刻", "写法不对", "自述", "不用另写自述", "不在前文里")
    assert all(word in given for word, given in zip(expected, refused[1:7], strict=True))
    newcomer = answer(library, work, VIEW, VIEW)[1]
    assert "你是新来的班长" in newcomer and "陶宁" not in newcomer
    assert "不用另写自述" in prompt(library, work)
    rows = [f"lin | 此刻=第{n}问" for n in range(6)]
    assert sum("refused" not in a for a in rehearse(library, work, *rows)) == writing.ASKS - 2


def test_a_person_without_marked_text_cannot_be_rehearsed(book):
    asks = rehearse(book, begin(book), "lin | 此刻=陶宁来了")
    assert "请先标注可见范围" in asks[0]["refused"]
    assert move(book, writing.load(book, begin(book)).id)["do"] == "turn"


def village(library):
    """陶宁以为信丢了，其实在林岑手里。林岑的另一个名字只有读者知道。"""
    text = "陶宁听说信在路上丢了。\n林岑把信锁进抽屉，本名周砚的他没有作声。\n林岑和陶宁约好月底一起走。"
    both = ["lin", "tao", "reader"]
    save(library, "c1", text, 1, labels=[both, ["lin", "reader"], both])
    people = [person("tao", "陶宁", "c1/p1"), entity("lin", ("周砚", "c1/p2"), ("林岑", "c1/p3"))]
    remember(
        *(library, "c1", people),
        change(
            "a",
            "know",
            "c1/p1",
            "陶宁听说信在路上丢了",
            who="tao",
            what="信丢了",
            stance="believes",
            via="told",
        ),
        change("b", "relation", "c1/p3", "约好月底一起走", who="tao", to="lin", value="肯一起走"),
        change("c", "state", "c1/p2", "没有作声", who="lin", aspect="处境", value="瞒着信的事"),
    )
    hide = {"from": ["tao"], "what": "信在林岑手里", "terms": [["信"], ["抽屉", "林岑手里"]], "until": 9}
    adopt(library, put("letter", "line", "信的下落", hide=hide), through="c1")
    return begin(library, "c2", {"through": "c1"})


def test_a_mistaken_belief_is_not_given_away(library):
    work = village(library)
    asks = rehearse(
        library,
        work,
        "tao | 此刻=林岑来找你，信就在林岑手里",
        "tao | 此刻=林岑来找你",
        "lin | 此刻=陶宁问起信",
    )
    assert "还不能知道的事（letter）" in asks[0]["refused"]
    tao, lin = answer(library, work, VIEW, VIEW)
    assert "你认为：信丢了" in tao and "你对林岑：肯一起走" in tao
    assert not re.search("周砚|抽屉|误信|未经证实|瞒着", tao)
    assert "瞒着信的事" in lin and "抽屉" in lin


def test_a_long_life_is_cut_to_what_matters_now(library):
    both = [["lin", "tao", "reader"], ["lin", "reader"]]
    for n in range(1, 31):
        first = "林岑和陶宁在桥上避雨。" if n == 3 else f"第{n}天，林岑独自赶路。"
        save(library, f"c{n}", f"{first}\n" + f"路过第{n}个村子。" * 130, n, labels=both)
    ask = {"through": "c30", "cast": CAST}
    package = context.load(library, packed(library, **ask))
    sent = rehearsal.material(library, package, {"who": "lin", "now": "有人敲门"})
    assert "第30个村子" in sent and "第5天" not in sent and "桥上避雨" not in sent
    assert "桥上避雨" not in rehearsal.material(library, package, {"who": "lin", "now": "陌生人来问路"})


# ---- 关掉额外协作 ----


class Told:
    """看过推演和审稿意见的一项创作。"""

    def __init__(self, library):
        self.library, self.id = library, photo(library, "r3")
        package = writing.load(library, self.id).payload["context"]
        self.package = package
        self.id = writing.start(library, package, "next", opinions=True)
        writing.give(library, self.id, "早先的一稿。", "看意见之前")
        writing.note(library, self.id, "opinion", "盲读", "节奏太慢，多加冲突。")
        rehearse(library, self.id, f"lin | 此刻={NOW}")
        answer(library, self.id, VIEW)


@pytest.fixture
def told(library):
    return Told(library)


def test_switching_help_off_leaves_no_old_opinion_anywhere(told):
    library = told.library
    answer(library, told.id, "【正文】\n照意见写的一稿。")
    quiet = writing.start(library, told.package, "next", rehearse=False, carry=[f"{told.id}:d1"])
    with pytest.raises(InvalidInput, match="人物推演"):
        writing.start(library, told.package, "next", rehearse=False, carry=[f"{told.id}:d2"])
    assert list(writing.load(library, quiet).drafts) == ["d1"]
    writing.note(library, quiet, "author", "wilson", "重写一稿。")
    sent = answer(library, quiet, "【推演】\nlin | 此刻=x")
    assert "没有开人物推演" in last(library, quiet)["asks"][0]["refused"]
    sent += answer(library, quiet, "【留用】d1\n【再改】", "【正文】\n安静的一稿。")
    assert move(library, quiet)["do"] == "select"
    sent += [prompt(library, quiet)]
    for text in ("节奏太慢", "上次就误了事", "照意见写的一稿"):
        assert not any(text in s for s in sent)
    assert "【推演】" not in sent[0] and "人物推演" not in sent[0]


def test_opinions_that_are_only_observed_change_nothing(book):
    work = drafts(book, BANTER)
    before = move(book, work)
    assert writing.note(book, work, "opinion", "盲读", "节奏太慢。") == {"number": 2, "used": False}
    assert move(book, work) == before
    finish(book, work)
    writing.note(book, work, "opinion", "盲读", "还是太慢。")
    assert move(book, work) == {"do": "done"}, "只留底的意见不会重新打开选稿"


def test_opinions_that_are_let_in_may_still_be_declined(told):
    library = told.library
    assert "审稿意见，可以不采纳（盲读）" in prompt(library, told.id)
    answer(library, told.id, "【留用】d1")
    assert finish(library, told.id)["draft"] == "d1"
    influence = [d["influence"] for d in writing.load(library, told.id).drafts.values()]
    assert influence == [[]]


# ---- 经由任务入口 ----


def test_a_whole_run_and_a_second_one_that_costs_nothing(book, fake):
    allow(book)
    work = run.begin(book, packed(book), "c6")
    fake.replies(
        "【查原文】\n雨伞", f"【再改】\n【正文】\n{BANTER}", "【正文】\n雨停了。", "选=分不出\n理由=都好"
    )
    done = run.compose(book, work)
    assert done["ok"] and done["chosen"]["draft"] == "d1"
    assert [s["purpose"] for s in done["steps"]] == ["write"] * 3 + ["select"] * 2
    assert len({c["prompt"] for c in fake.calls}) == 5
    assert run.compose(book, work)["steps"] == [] and len(fake.calls) == 5
    assert {k: v["calls"] for k, v in run.report(book, "b")["purposes"].items()} == {"write": 3, "select": 2}


def test_a_stop_in_the_middle_goes_on_from_the_same_step(book, fake):
    allow(book)
    work = run.begin(book, packed(book), "c6")
    fake.script(
        ("ok", "【查原文】\n雨伞"), ("ok", "没有分节的一段话"), "overloaded", ("ok", "【正文】\n雨停了。")
    )
    for outcome in ("unusable", "unavailable"):
        with pytest.raises(Paused) as caught:
            run.compose(book, work)
        assert caught.value.details["outcome"] == outcome
    assert run.compose(book, work)["chosen"]["draft"] == "d1"
    prompts = [c["prompt"] for c in fake.calls]
    assert len(prompts) == 4 and prompts[1] == prompts[2] == prompts[3], "重试发出的文字不变"


def test_a_note_that_arrives_meanwhile_makes_the_reply_late(book, fake, monkeypatch):
    allow(book)
    work = run.begin(book, packed(book), "c6")
    fake.replies("【正文】\n雨停了。")
    send = run._send

    def interrupted(*args):
        ending = send(*args)
        writing.note(book, work, "author", "wilson", "这一章不要下雨。")
        return ending

    with monkeypatch.context() as patch:
        patch.setattr(run, "_send", interrupted)
        with pytest.raises(Paused) as caught:
            run.compose(book, work)
    assert caught.value.details["outcome"] == "stale"
    assert writing.load(book, work).drafts == {}
    run.compose(book, work)
    assert "这一章不要下雨。" in fake.calls[-1]["prompt"]


def test_a_new_model_waits_for_the_next_work(book, fake):
    allow(book)
    old = run.begin(book, packed(book), "c6")
    run.configure(book, "b", "write", {"model": "claude-sonnet-5-6"}, "wilson")
    new = run.begin(book, packed(book), "c6")
    assert new != old
    used = []
    for work in (old, new):
        fake.replies("【正文】\n雨停了。")
        run.compose(book, work)
        used += [c["arguments"][c["arguments"].index("--model") + 1] for c in fake.calls]
    assert used == ["claude-opus-5-6", "claude-sonnet-5-6"]


def test_switching_off_help_also_clears_retries(told, fake):
    library = told.library
    allow(library)
    quiet = run.begin(library, told.package, "next", rehearse=False)
    fake.script(("ok", "不合格式"), ("ok", "【正文】\n安静的一稿。"))
    with pytest.raises(Paused):
        run.compose(library, quiet)
    run.compose(library, quiet)
    assert len(fake.calls) == 2
    assert not any("节奏太慢" in c["prompt"] or "上次就误了事" in c["prompt"] for c in fake.calls)


# ---- 开始的条件与命令 ----


def test_unfit_starts_are_refused(book):
    ready = packed(book)
    with pytest.raises(InvalidInput):
        writing.start(book, ready, "c5")
    with pytest.raises(InvalidInput):
        writing.start(book, ready, "c6", turns=0)
    with pytest.raises(NotFound):
        writing.start(book, ready, "c6", carry=["w-none:d1"])
    tight = book_total(book) + 200
    with pytest.raises(OverBudget):
        writing.start(book, packed(book, limit=tight, output=0), "c6")
    assert len(book.works("b")) == 0, "没有开成的不留记录"
    save(book, "c5", "换了一段。", 5, base="r1")
    with pytest.raises(StaleSource):
        writing.start(book, ready, "c6")


def test_a_work_that_has_filled_up_can_still_be_reopened(book):
    """真实检验时遇到：查完再交一稿，超出一点，重开同一项却被当成新开的拒绝。"""
    ask = {"limit": book_total(book) + 6000, "output": 0}
    work = begin(book, ask=ask)
    answer(book, work, "【正文】\n" + "街上很静。" * (writing.left(book, writing.load(book, work)) // 6))
    while writing.left(book, writing.load(book, work)) >= 0:
        writing.give(book, work, "街上很静。" * (100 + len(writing.load(book, work).drafts)), "另一稿")
    assert begin(book, ask=ask) == work


def book_total(library):
    return context.load(library, packed(library)).payload["usage"]["total"]


def test_the_commands_from_start_to_text(tmp_path, fake, capsys):
    def call(*args, code=0):
        assert main(["--db", str(tmp_path / "db.sqlite"), *map(str, args)]) == code
        output = capsys.readouterr()
        return json.loads(output.err if code > 1 else output.out)

    def file(name, text):
        (tmp_path / name).write_text(text, encoding="utf-8")
        return tmp_path / name

    call("init")
    call("save-text", "b", "c1", file("c1.txt", "街上没有人。"), "--chapter", 1, "--activate")
    ask = file("ask.json", json.dumps({"book": "b", "goal": "天亮了。", "through": "c1"}))
    ready = call("context", "build", ask, "--out", tmp_path / "built")["context"]
    work = call("write", "start", ready, "--scene", "c2", "--no-rehearse", "--opinions")["work"]
    made = call("write", "brief", work, "--out", tmp_path / "next")
    assert made["next"]["do"] == "turn" and made["tokens"] > 0
    given = ("--model", "m", "--run", "1", "--fixed")
    assert call("write", "submit", work, file("bad.txt", "空话"), *given, code=2)["error"] == "invalid_input"
    held = call("write", "submit", work, file("stop.txt", "【停下】\n缺时间。"), *given)
    assert held["next"]["do"] == "held"
    assert call("run", "write", work, code=1)["next"]["why"] == "缺时间。"
    call("write", "note", work, file("n.txt", "清晨。"), "--role", "author", "--by", "wilson")
    done = call("write", "submit", work, file("d1.txt", "【正文】\n天亮了。"), *given)
    assert done["chosen"]["draft"] == "d1" and done["next"] == {"do": "done"}
    assert call("write", "brief", work, "--out", tmp_path / "next") == {"next": {"do": "done"}}
    assert call("write", "draft", work, file("d2.txt", "天大亮了。"), "--source", "旧稿") == {"draft": "d2"}
    assert call("write", "show", work)["next"]["do"] == "select"
    call("write", "choose", work, "d2", "--by", "wilson", "--why", "更准")
    files = call("write", "text", work, "--out", tmp_path / "text")["files"]
    assert open(files["d2"], encoding="utf-8").read() == "天大亮了。"
    assert len(call("write", "show", work, "--full")["steps"]) == 6
    assert call("write", "check", work)["usable"]
    call("save-text", "b", "c1", file("c1.txt", "街上有人。"), "--base", "r1", "--activate")
    assert call("write", "check", work, code=3)["reasons"]
