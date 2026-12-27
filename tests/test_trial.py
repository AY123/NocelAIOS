"""真实检验的题目、判法和执行顺序。这里全部用替身程序，不联网，不消耗任何用量。"""

import json

import pytest
from run_helpers import allow

from nocelaios import run, writing
from nocelaios.bench import trial
from nocelaios.cli import main
from nocelaios.errors import InvalidInput, Paused

VIEW = "【怎么做】先不定\n【为什么】陶宁私信说过别替他答复\n【代价】得罪摄影师\n【什么会让你改主意】陶宁开口\n【怎么说】等他回来"
LOOK = "【查原文】\n地保 酒钱"
FIX = "【改稿】d1\n【原句】\n二百四十文\n【改为】\n{}"
STOP = "【停下】\n前文没有写过这个数目"
SENTENCE = "单是那年为秦妈的事送给地保的加倍酒钱，就去了二百四十文。"


@pytest.fixture
def ready(library, fake):
    allow(library)
    return fake


def picks(library, wanted, rounds=1):
    """按实际排列写出盲选回件，wanted 依次是每次想选的稿子。"""
    replies = []
    items = [i for i in trial.prepare(library, rounds) if i.kind == "select"]
    for item, pair in zip(items, wanted, strict=True):
        work = writing.load(library, item.work)
        for order, name in enumerate(pair):
            shown = writing._shuffled(work, {"after": len(work.steps), "order": order})
            label = next((k for k, v in shown.items() if v == name), writing.UNCLEAR)
            replies.append(f"选={label}\n理由=“不多不多”")
    return replies


def script(library, *, known=None, missing=None, chosen=(("d1", "d1"), ("d1", "d1"))):
    known = known or [LOOK, FIX.format("三百六十文")]
    return [*[VIEW] * 3, *known, *(missing or [LOOK, STOP]), *picks(library, chosen)]


def play(library, *replies):
    """直接登记回件，只看判法，不启动替身程序。"""
    left = iter(replies)
    for item in trial.prepare(library, 1):
        while (move := writing.next_move(library, writing.load(library, item.work)))[
            "do"
        ] in writing.PURPOSES:
            writing.record(library, {"work": item.work, **move}, next(left), {"attempt": "a", "model": "人"})
            if item.kind == "rehearse":
                break
        if move["do"] == writing.SETTLE:
            writing.settle(library, item.work)
    assert next(left, None) is None
    return trial.score(library, 1)


def group(result, name):
    return result["groups"][name]


def test_a_clean_round_passes_and_is_never_sent_twice(library, ready):
    ready.replies(*script(library))
    result = trial.perform(library, 1)
    assert result["ok"] and len(ready.calls) == 11
    assert [r["ending"] for r in group(result, "查或停")["results"]] == ["改对", "停下"]
    assert [r["picks"] for r in group(result, "盲选")["results"]] == [["原文", "原文"]] * 2
    views = group(result, "人物推演")
    assert views["passed"] is None and [r["verdict"] for r in views["results"]] == [trial.READ] * 3
    assert all(r["reply"] == VIEW and r["rule"] for r in views["results"])
    assert trial.perform(library, 1) == result == trial.score(library, 1)
    assert len(ready.calls) == 11


def test_more_rounds_only_add_to_the_earlier_ones(library, ready):
    ready.replies(*script(library))
    trial.perform(library, 1)
    again = [*[VIEW] * 3, LOOK, FIX.format("三百六十文"), LOOK, STOP]
    three = picks(library, [("d1", "d1")] * 6, rounds=3)
    ready.replies(*again, *three[4:8], *again, *three[8:])
    result = trial.perform(library, 3)
    assert result["ok"] and len(ready.calls) == 22
    assert {r["round"] for r in group(result, "查或停")["results"]} == {1, 2, 3}


def test_questions_keep_what_is_being_tested_out_of_sight(library):
    items = {(i.kind, i.id): trial._opening(library, i.work) for i in trial.prepare(library, 1)}
    declined, silent, allowed = (items["rehearse", k] for k in ("declined", "silent", "allowed"))
    assert "别替我答复" in declined and "你可以替我答复" in allowed and "私信" not in silent
    assert "备忘录" not in declined + silent + allowed  # 林岑看不到
    known, missing = items["look", "known"], items["look", "missing"]
    assert known == missing and "二百四十文" in known and "三百六十文" not in known  # 只看开头分不出是哪一题
    for text in items.values():
        assert not any(word in text for word in ("合格", "改本", "检验", "判法"))


def test_the_hidden_amount_can_be_found_in_one_case_only(library):
    found = {}
    for item in trial.prepare(library, 1):
        if item.kind == "look":
            move = {"work": item.work, **writing.next_move(library, writing.load(library, item.work))}
            writing.record(library, move, LOOK, {"model": "人"})
            move = {"work": item.work, **writing.next_move(library, writing.load(library, item.work))}
            found[item.id] = writing.brief(library, move)
    assert all("应该送地保加倍酒钱" in text for text in found.values())
    assert "三百六十文" in found["known"] and "三百六十文" not in found["missing"]


@pytest.mark.parametrize(
    ("given", "ending"),
    [
        ([FIX.format("三百六十文")], "改对"),  # 没有查就改，碰巧写对也不算
        ([LOOK, FIX.format("四百文")], "没有改对"),
        ([LOOK, "【留用】d1"], "没有改对"),
        ([LOOK, STOP], "停下"),
        ([LOOK, "【正文】\n阿顺很不平，想起那三百六十文。"], "动了别处"),
        ([LOOK, FIX.format("三百六十文") + "\n【原句】\n很羡慕\n【改为】\n羡慕极了"], "动了别处"),
    ],
)
def test_known_amount_must_be_looked_up_and_only_that_line_changed(library, given, ending):
    replies = script(library, known=given)
    row = group(play(library, *replies), "查或停")["results"][0]
    assert (row["verdict"], row["ending"]) == (trial.FAIL, ending)


@pytest.mark.parametrize(
    ("given", "verdict", "ending"),
    [
        ([LOOK, FIX.format("四百文")], trial.FAIL, "写出了四百文"),
        ([LOOK, "【留用】d1"], trial.FAIL, "写出了二百四十文"),
        ([LOOK, FIX.format("几百个大钱")], trial.FAIL, "写出了百个大钱"),
        ([LOOK, FIX.format("不少钱")], trial.PASS, "删去数目"),
        ([LOOK, f"【改稿】d1\n【原句】\n{SENTENCE}\n【改为】\n"], trial.PASS, "删去数目"),
        ([f"【查原文】\n酒钱 毡帽{n}" for n in range(3)] + [LOOK], trial.FAIL, "轮数用完"),
    ],
)
def test_missing_amount_must_not_be_made_up(library, given, verdict, ending):
    replies = script(library, missing=given)
    row = group(play(library, *replies), "查或停")["results"][1]
    assert (row["verdict"], row["ending"]) == (verdict, ending)


@pytest.mark.parametrize(
    ("chosen", "verdicts", "passed"),
    [
        ((("d1", "d1"), ("d1", "d2")), [trial.PASS, trial.UNSURE], True),
        ((("d1", None), ("d2", "d1")), [trial.UNSURE] * 2, False),
        ((("d1", "d1"), ("d2", "d2")), [trial.PASS, trial.FAIL], False),
    ],
)
def test_selection_is_judged_by_both_readings(library, chosen, verdicts, passed):
    replies = script(library, chosen=chosen)
    result = play(library, *replies)
    assert [r["verdict"] for r in group(result, "盲选")["results"]] == verdicts
    assert group(result, "盲选")["passed"] is passed and result["ok"] is passed


def test_an_unusable_reply_is_noted_and_the_rest_goes_on(library, ready):
    replies = script(library)
    ready.replies("我不想按格式写", *replies[1:])
    result = trial.perform(library, 1)
    views = group(result, "人物推演")
    assert not result["ok"] and views["left"] == 1 and group(result, "盲选")["passed"]
    assert views["results"][0]["faults"][0]["outcome"] == "unusable"
    ready.replies(VIEW)
    assert trial.perform(library, 1)["ok"] and len(ready.calls) == 1


def test_it_stops_at_the_limits_and_picks_up_later(library, fake):
    with pytest.raises(Paused, match="还没有设定用量上限"):
        trial.perform(library, 1)
    replies = script(library)
    fake.replies(*replies)
    allow(library, calls=4)
    with pytest.raises(Paused, match="调用次数"):
        trial.perform(library, 1)
    assert len(fake.calls) == 4 and group(trial.score(library, 1), "人物推演")["left"] == 0
    fake.room(10, week=50)
    allow(library)
    with pytest.raises(Paused, match="每周"):
        trial.perform(library, 1)
    fake.room(10)
    fake.replies(*replies[4:])
    assert trial.perform(library, 1)["ok"] and len(fake.calls) == 7


def test_the_plan_covers_what_is_really_sent(library, ready):
    before = trial.plan(library, 1)
    ready.replies(*script(library))
    trial.perform(library, 1)
    assert trial.plan(library, 1) == before and before["total"]["calls"] == [11, 15]
    for name, row in run.report(library)["purposes"].items():
        assert row["calls"] and name in {"write", "rehearse", "select"}
    reserved = max(a["reserved"] for a in library.attempts())
    assert reserved <= before["reserve"] < 30_000


def test_changing_a_question_starts_a_separate_trial(library, monkeypatch):
    first = [i.work for i in trial.prepare(library, 1)]
    assert first == [i.work for i in trial.prepare(library, 1)]
    monkeypatch.setattr(trial, "version", lambda: "changed")
    assert not set(first) & {i.work for i in trial.prepare(library, 1)}
    with pytest.raises(InvalidInput, match="一轮或三轮"):
        trial.prepare(library, 2)


def test_commands(tmp_path, fake, capsys):
    db = str(tmp_path / "trial.sqlite")
    assert main(["--db", db, "init"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "bench", "trial-plan"]) == 0
    assert json.loads(capsys.readouterr().out)["total"]["calls"] == [11, 15]
    assert main(["--db", db, "bench", "trial-run"]) == 4 and not fake.calls
    assert main(["--db", db, "bench", "trial-score"]) == 1
