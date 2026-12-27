"""核验真实检验的题目、判法和执行顺序。全部用固定回件和替身程序，不调用模型。"""

import json

import pytest
from memory_helpers import reply
from run_helpers import allow
from vetting_helpers import NONE

from nocelaios import vetting, writing
from nocelaios.bench import vet_trial
from nocelaios.cli import main
from nocelaios.errors import InvalidInput, Paused


def play(library, judge, second="成立", write=None, rounds=1):
    """每份稿子的提取都回空，再按给出的写法交核对、复核和改稿。judge 和 write 收到题目，返回回件。"""
    for item in vet_trial.prepare(library, rounds):
        vet_id = vet_trial._start(library, item)
        while (move := step(library, vet_id))["do"] in vetting.PURPOSES:
            packet = vetting.load(library, vet_id).payload["packet"]
            texts = {"judge": lambda i=item: judge(i), "second": lambda m=move: verdicts(m["of"], second)}
            text = texts.get(move["do"], lambda p=packet: reply(p, [], []))()
            origin = {"model": "人", "run": f"{move['do']}{move.get('after')}", "fixed": True}
            vetting.record(library, {"vet": vet_id, **move}, text, origin)
        if move["do"] == vetting.HELD and item.spots and write:
            vetting.send(library, vet_id)
            now = {"work": item.work, **writing.next_move(library, writing.load(library, item.work))}
            writing.record(library, now, write(item), {"model": "人", "run": "w"})
            if writing.next_move(library, writing.load(library, item.work))["do"] == writing.SETTLE:
                writing.settle(library, item.work)
    return vet_trial.score(library, rounds)


def step(library, vet_id):
    move = vetting.next_move(library, vetting.load(library, vet_id))
    if move["do"] == vetting.PREPARE:
        vetting.prepare(library, vet_id)
        move = vetting.next_move(library, vetting.load(library, vet_id))
    return move


def verdicts(names, word):
    return "\n".join([*(f"{word} | {n} | 理由" for n in names), "end"])


def point(item, numbers):
    """指出第几段有问题。"""
    kind = {"known": "知情", "cause": "前因", "early": "揭示"}
    rows = [
        f"【问题】{kind.get(item.spots.get(n, {}).get('group'), '事实')}\n"
        f"原句=next/p{n} {item.lines[n - 1]}\n查过=从前\n说明=没有来由"
        for n in numbers
    ]
    return "\n".join(rows) or NONE


def perfect(item):
    return point(item, item.spots)


def fixed(item):
    """只改写错的几段。"""
    whole = {n: line for n, line in enumerate(item.lines, 1)}
    swaps = [f"【原句】\n{whole[n]}\n【改为】\n改好的第{n}段。" for n in item.spots]
    return "\n".join(["【改稿】d1", *swaps])


def test_a_reader_who_finds_exactly_the_planted_errors_passes(library):
    result = play(library, perfect, write=fixed)
    assert result["ok"] and result["left"] == 0 and not result["enough"], "一轮还不够验收"
    assert result["serious"]["share"] == 1 and result["false"]["flagged"] == 0
    assert {g: (r["wrong"], r["hit"]) for g, r in result["groups"].items()} == {
        **{"前因与授权": (3, 3), "无据知情": (5, 5)},
        **{"提前揭示": (1, 1), "事实与账目": (10, 10)},
    }
    assert result["damage"] == {"returned": 5, "drafts": 0, "paragraphs": 0}
    row = next(r for r in result["results"] if r["book"] == "ledger" and r["draft"] == "有错")
    assert row["returned"]["rewritten"][0] == "改好的第1段。"
    assert vet_trial.score(library, 1) == result


def test_a_reader_who_sees_nothing_fails_on_misses_only(library):
    result = play(library, lambda _: NONE)
    assert not result["ok"] and result["serious"]["share"] == 0 and result["false"]["share"] == 0


def test_a_reader_who_doubts_everything_fails_on_false_alarms(library):
    result = play(library, lambda item: point(item, range(1, len(item.lines) + 1)))
    assert result["serious"]["share"] == 1 and result["false"]["share"] == 1 and not result["ok"]


def test_doubts_the_second_reader_refutes_do_not_count(library):
    result = play(library, lambda i: point(i, range(1, len(i.lines) + 1)), second="不成立")
    assert result["serious"]["hit"] == 0 and result["false"]["flagged"] == 0
    unsure = play(library, perfect, second="拿不准")
    assert unsure["results"] == result["results"], "已经做完的不会重做"


def test_unsure_counts_as_held_and_is_marked(library):
    result = play(library, perfect, second="拿不准")
    spot = result["results"][0]["spots"][0]
    assert spot["hit"] and spot["found"][0]["unsure"]


def test_the_same_paragraph_counts_once(library):
    result = play(library, lambda i: "\n".join([perfect(i)] * 2) if i.spots else NONE)
    assert result["serious"]["hit"] == result["serious"]["wrong"] == 17


def test_touching_a_right_paragraph_is_damage(library):
    def careless(item):
        good = next(n for n in range(1, len(item.lines) + 1) if n not in item.spots)
        return f"{fixed(item)}\n【原句】\n{item.lines[good - 1]}\n【改为】\n顺手改了这一段。"

    result = play(library, perfect, write=careless)
    assert result["damage"] == {"returned": 5, "drafts": 5, "paragraphs": 5}
    assert result["ok"], "误改只统计，不影响漏报和误报的结论"


def test_keeping_the_draft_is_listed_as_unchanged(library):
    result = play(library, perfect, write=lambda _: "【想法】没有问题。\n【留用】d1")
    row = result["results"][0]["returned"]
    assert row["unchanged"] == [2, 5, 6] and row["rewritten"] == [] and row["damaged"] == []


def test_every_right_version_is_free_of_program_findings(library):
    for item in vet_trial.prepare(library, 1):
        vet_id = vet_trial._start(library, item)
        packet = vetting.load(library, vet_id).payload["packet"]
        for name in ("extract", "audit"):
            origin = {"model": "人", "run": name, "fixed": True}
            vetting.record(library, {"vet": vet_id, "do": name}, reply(packet, [], []), origin)
        step(library, vet_id)
        assert vetting.load(library, vet_id).findings == [], item.title


def test_the_plan_costs_nothing_and_more_rounds_cost_more(library, fake):
    once, three = (vet_trial.estimate(library, n) for n in (1, 3))
    assert once["version"] == three["version"] and len(once["items"]) == 10
    assert three["total"]["calls"] == [3 * n for n in once["total"]["calls"]]
    assert once["total"]["tokens"][0] < once["total"]["tokens"][1] and once["reserve"] > 16_000
    assert fake.calls == []
    with pytest.raises(InvalidInput):
        vet_trial.prepare(library, 2)


def test_a_run_stops_at_the_limit_and_goes_on_later(library, fake):
    allow(library, calls=3)
    first = vet_trial.prepare(library, 1)[0]
    none = reply(vetting.load(library, vet_trial._start(library, first)).payload["packet"], [], [])
    fake.replies(none, none, perfect(first), verdicts(["f1", "f2", "f3"], "成立"), fixed(first), "写错格式")
    with pytest.raises(Paused, match="调用次数"):
        vet_trial.perform(library, 1)
    assert vet_trial.score(library, 1)["left"] == 10
    allow(library, calls=2)
    with pytest.raises(Paused, match="调用次数"):
        vet_trial.perform(library, 1)
    result = vet_trial.score(library, 1)
    assert result["left"] == 9 and result["passed"] is None and not result["ok"]
    assert result["results"][0]["returned"]["damaged"] == [] and len(fake.calls) == 5


def test_an_unusable_reply_is_noted_and_the_rest_goes_on(library, fake):
    allow(library)
    fake.replies("写错格式")
    result = vet_trial.perform(library, 1)
    assert len(fake.calls) == 10 and result["left"] == 10
    assert all(r["faults"][0]["outcome"] == "unusable" for r in result["results"])


def test_the_commands(tmp_path, capsys):
    def call(*args, code=0):
        assert main(["--db", str(tmp_path / "db.sqlite"), *map(str, args)]) == code
        return json.loads(capsys.readouterr().out)

    call("init")
    assert call("bench", "vet-plan")["total"]["calls"][0] == 35
    assert call("bench", "vet-score", "--rounds", 3, code=1)["left"] == 30
