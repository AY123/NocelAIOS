"""用套餐自动核验和盲读。由替身程序回话，不调用模型。"""

import json

import pytest
from memory_helpers import reply
from plan_helpers import QUIET, tell
from run_helpers import allow
from vetting_helpers import LETTER, NONE, UNTOLD, draft

from nocelaios import Library, memory, run, vetting, writing
from nocelaios.cli import main
from nocelaios.errors import Paused


@pytest.fixture
def book(library):
    return tell(library)


# ---- 用套餐自动做完 ----


def empty(library, work):
    """这份稿子没有要登记的变化时，提取该回什么。"""
    packet = memory.compose(
        vetting.Preview(library, "b", {"c6": writing.load(library, work).chosen["revision"]}), "b", ["c6"]
    )
    return reply(library.save_entry("packet", "b", packet)[0], [], [])


def test_a_whole_run_and_a_second_one_that_costs_nothing(book, fake):
    allow(book)
    work = draft(book, f"{LETTER}\n{QUIET}")
    none = empty(book, work)
    fake.replies(none, none, "【查原文】\n信 林岑", UNTOLD, "不成立 | f1 | 他当时在场\nend")
    done = run.vet(book, work)
    assert done["ok"] and [s["purpose"] for s in done["steps"]] == [
        *("extract", "audit", "judge", "judge", "second")
    ]
    assert len({c["prompt"] for c in fake.calls}) == 4, "两次提取看到同样的文字，其余各不相同"
    assert run.vet(book, work)["steps"] == [] and len(fake.calls) == 5
    assert book.verify()["ok"]


def test_a_stop_in_the_middle_goes_on_from_the_same_step(book, fake):
    allow(book)
    work = draft(book, f"{LETTER}\n{QUIET}")
    none = empty(book, work)
    fake.script(("ok", none), ("ok", none), ("ok", "写得很好"), "overloaded", ("ok", NONE))
    outcomes = []
    for _ in range(2):
        with pytest.raises(Paused) as stopped:
            run.vet(book, work)
        outcomes.append(stopped.value.details["outcome"])
    assert outcomes == ["unusable", "unavailable"]
    assert run.vet(book, work)["ok"]
    prompts = [c["prompt"] for c in fake.calls]
    assert len(prompts) == 5 and prompts[2] == prompts[3] == prompts[4]


def test_findings_go_back_and_the_new_draft_passes(book, fake):
    allow(book)
    work = draft(book, f"{LETTER}\n{QUIET}")
    none = empty(book, work)
    changed = f"【改稿】d1\n【原句】\n{LETTER}\n【改为】\n林岑没有说话。"
    held = [none, none, UNTOLD, "成立 | f1 | 没有人告诉过他\nend"]
    fake.replies(*held)
    stopped = run.vet(book, work)
    assert (stopped["ok"], stopped["open"], len(fake.calls)) == (False, ["f1"], 4)
    fake.replies(changed)
    with pytest.raises(Paused):  # 新稿的材料编号还不知道，提取的回件对不上
        run.vet(book, work, fix=1)
    assert writing.load(book, work).chosen["draft"] == "d2"
    fresh = empty(book, work)
    fake.replies(fresh, fresh, NONE)
    done = run.vet(book, work, fix=1)
    assert done["ok"] and done["vet"] != stopped["vet"]
    kept = book.revision("b", "c6", done["parts"][0]["revision"]).text
    assert kept == f"林岑没有说话。\n{QUIET}", "没有点名的地方原样保留"


def test_keeping_the_draft_ends_with_a_person_not_a_loop(book, fake):
    allow(book)
    work = draft(book, f"{LETTER}\n{QUIET}")
    none = empty(book, work)
    stand = "成立 | f1 | 那一段只有陶宁在\nend"
    fake.replies(none, none, UNTOLD, stand, "【想法】第二章写过，见 c2/p1。\n【留用】d1", stand)
    done = run.vet(book, work, fix=5)
    assert (done["ok"], done["open"], len(fake.calls)) == (False, ["f1"], 6)
    assert run.vet(book, work, fix=5)["steps"] == [] and len(fake.calls) == 6, "没有新的进展就不再花用量"
    vetting.rule(book, done["vet"], "f1", "wilson", "他前世就知道")
    assert run.vet(book, work)["ok"]


def test_a_writer_who_stops_leaves_the_chapter_unvetted(book, fake):
    allow(book)
    work = draft(book, f"{LETTER}\n{QUIET}")
    none = empty(book, work)
    fake.replies(none, none, UNTOLD, "成立 | f1 | 理由\nend", "【停下】\n不知道该由谁告诉他。")
    for _ in range(2):
        done = run.vet(book, work, fix=2)
        assert not done["ok"] and "还没有处理完" in done["stopped"]
    assert len(fake.calls) == 5


def test_an_earlier_scene_to_rewrite_stops_the_run(book, fake):
    allow(book)
    first = draft(book, LETTER, chapter=6)
    second = draft(book, QUIET, scene="c6b", after=first, chapter=6)
    vet = vetting.start(book, second)
    none = reply(vetting.load(book, vet).payload["packet"], [], [])
    fake.replies(none, none, UNTOLD, "成立 | f1 | 理由\nend")
    done = run.vet(book, second, fix=3)
    assert (done["ok"], done["rewrite"], len(fake.calls)) == (False, [first], 4)


def test_each_step_uses_the_model_set_when_the_vet_began(book, fake):
    allow(book)
    run.configure(book, "b", "judge", {"model": "claude-sonnet-5-6"}, "wilson")
    work = draft(book, f"{LETTER}\n{QUIET}")
    none = empty(book, work)
    fake.replies(none, none, UNTOLD, "不成立 | f1 | 理由\nend")
    run.vet(book, work)
    used = [c["arguments"][c["arguments"].index("--model") + 1] for c in fake.calls]
    assert used == ["claude-opus-5-6", "claude-opus-5-6", "claude-sonnet-5-6", "claude-opus-5-6"]


def test_a_request_without_the_required_material_does_not_count(book, fake, monkeypatch):
    allow(book)
    work = draft(book, f"{LETTER}\n{QUIET}")
    none = empty(book, work)
    fake.replies(none, none, NONE)
    whole = vetting._material
    monkeypatch.setattr(vetting, "_material", lambda *given: whole(*given)[1:])
    with pytest.raises(Paused) as stopped:
        run.vet(book, work)
    assert (stopped.value.details["outcome"], len(fake.calls)) == ("unusable", 3)
    assert "缺少必需项" in stopped.value.details["reason"]


# ---- 命令 ----


def test_the_commands_from_start_to_ruling(tmp_path, fake, capsys):
    def call(*args, code=0):
        assert main(["--db", str(tmp_path / "db.sqlite"), *map(str, args)]) == code
        output = capsys.readouterr()
        return json.loads(output.err if code > 1 else output.out)

    def file(name, text):
        (tmp_path / name).write_text(text, encoding="utf-8")
        return tmp_path / name

    call("init")
    call("save-text", "b", "c1", file("c1.txt", "抽屉里有一封信。"), "--chapter", 1, "--activate")
    ask = file("ask.json", json.dumps({"book": "b", "goal": "第二天。", "through": "c1"}))
    ready = call("context", "build", ask, "--out", tmp_path / "built")["context"]
    work = call("write", "start", ready, "--scene", "c2")["work"]
    call("write", "draft", work, file("d.txt", "他说起了那封信。"), "--source", "旧稿")
    call("vet", "start", work, code=2)
    call("write", "choose", work, "d1", "--by", "wilson", "--why", "先核验")
    vet = call("vet", "start", work)["vet"]
    assert call("vet", "show", vet, "--full")["steps"] == []
    with Library.open(tmp_path / "db.sqlite") as library:
        none = file("none.json", reply(vetting.load(library, vet).payload["packet"], [], []))
    for number in range(2):
        assert call("vet", "brief", vet, "--out", tmp_path / "next")["tokens"] > 0
        given = ("--model", "m", "--run", number, "--fixed")
        shown = call("vet", "submit", vet, none, *given)
    assert shown["next"]["do"] == "prepare"
    call("vet", "submit", vet, none, "--model", "m", "--run", 3, code=2)
    assert call("vet", "brief", vet, "--out", tmp_path / "next")["next"]["do"] == "judge"
    found = "【问题】知情\n原句=c2/p1 他说起了那封信\n查过=信\n说明=没有人告诉过他"
    call("vet", "submit", vet, file("j.txt", found), "--model", "m", "--run", 3, "--fixed")
    held = call(
        "vet", "submit", vet, file("s.txt", "拿不准 | f1 | 说不准\nend"), *("--model", "m", "--run", 4)
    )
    assert (held["next"]["do"], held["open"]) == ("held", ["f1"])
    assert call("run", "vet", work, code=1)["open"] == ["f1"]
    assert call("vet", "check", vet, code=2)["error"] == "conflict"
    call("vet", "answer", vet, "f1", "--by", "主创", "--why", "见第一章", "--at", "c1/p1")
    call("vet", "submit", vet, file("s.txt", "成立 | f1 | 只写有信\nend"), *("--model", "m", "--run", 5))
    assert call("vet", "rule", vet, "f1", "--by", "wilson", "--why", "他就住在那里")["next"]["do"] == "passed"
    assert call("vet", "check", vet)["passed"] and call("run", "vet", work)["ok"]
    call("vet", "send", vet, code=2)
    assert call("vet", "listen", vet)["answered"] == 0
