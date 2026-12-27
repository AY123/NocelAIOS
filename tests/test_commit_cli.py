"""生效与定稿的命令，从接管到撤回走一遍。不调用模型。"""

import json

from commit_helpers import BY, passed, promise, written
from memory_helpers import person
from plan_helpers import QUIET, tell
from test_commit import AGREED, SILENT

from nocelaios import Library
from nocelaios.cli import main


def test_the_commands_from_takeover_to_withdrawal(tmp_path, capsys):
    database = tmp_path / "book.sqlite"

    def call(*args, code=0):
        assert main(["--db", str(database), "commit", *map(str, args)]) == code, capsys.readouterr()
        shown = capsys.readouterr()
        return json.loads(shown.out or shown.err)

    def hand_in(*args, **fields):
        """写好并核验通过一章，返回核验编号。"""
        with Library.open(database) as library:
            work = written(library, *args, looks=fields.pop("looks", ()))
            return passed(library, work, *fields.pop("changes", ()), **fields)

    with Library.create(database) as library:
        tell(library)
    early = call("status", "b")
    assert early["commits"] == 0 and early["unmanaged"] == ["c1", "c2", "c3", "c4", "c5"]
    needs = tmp_path / "needs.json"
    needs.write_text(json.dumps({"c4": [{"at": "c2/p1", "quote": "没拆的信"}]}, ensure_ascii=False))
    taken = call("takeover", "b", "--needs", needs, "--by", BY, "--why", "由程序管理")
    assert taken["scenes"] == 5 and "parts" not in taken

    zhou = [person("zhou", "周老师", "c6/p1")]
    call("accept", hand_in("c6", SILENT, "c5", entities=zhou), "--by", BY)
    duty = promise("a", "c7/p1", "答应林岑自己去值这个班", "tao", "lin", "自己去值班")
    text = f"陶宁没有等到答复，答应林岑自己去值这个班。\n{QUIET}"
    vet = hand_in("c7", text, "c6", changes=[duty], looks=["周老师 同意|答应"])
    first = call("accept", vet, "--by", BY, "--request", "第七章")
    assert call("accept", vet, "--by", BY, "--request", "第七章") == {**first, "repeated": True}

    # 真人读过原文再确认
    out = tmp_path / "read"
    sheet = call("sheet", "b", "--chapters", "6-7", "--out", out)
    assert sheet["scenes"] == 2 and "周老师那边都没有消息" in (out / "confirm.md").read_text(encoding="utf-8")
    done = call("confirm", "b", sheet["sheet"], "--chapters", "7", "--by", BY)
    assert [c["scene"] for c in done["confirmed"]] == ["c7"]
    assert call("status", "b")["counts"] == {"导入": 5, "暂定": 1, "定稿": 1}

    # 改第六章，先看会牵连什么
    vet = hand_in("c6", AGREED, "c5", entities=zhou)
    seen = call("preview", vet)
    assert list(seen["paused"]) == ["c7"] and call("status", "b")["commits"] == 4
    change = call("accept", vet, "--by", BY)
    assert list(change["paused"]) == ["c7"]
    refused = call("confirm", "b", sheet["sheet"], "--by", BY, code=1)
    assert [r["scene"] for r in refused["refused"]] == ["c6", "c7"]
    assert call("diff", "b", "c6")["changes"][0]["after"][0]["text"].startswith("散场前周老师同意了")
    call("keep", "b", "c7", "--by", BY, "--why", "照旧", code=2)
    wrong = call("keep", "b", "c7", "--by", BY, "--why", "照旧", "--evidence", "没有写出处", code=2)
    assert "场/段 原句" in str(wrong)
    kept = call(
        *("keep", "b", "c7", "--by", BY, "--why", "只答应代答，值班照旧"),
        *("--evidence", "c6/p2 说只限这一次代答"),
    )
    assert kept["released"] == ["c7"]

    # 撤回以后，保留时引用的那句话没有了，又要复核
    back = call("withdraw", "b", change["commit"], "--by", BY, "--why", "还是不给答复")
    assert list(back["paused"]) == ["c7"]
    assert call("recheck", "b", "c7", "--by", BY)["scene"] == "c7"
    call("suspect", "b", "c5", "--at", "c5/p1", "--quote", "林岑门后", "--by", BY, "--why", "伞的位置要核对")
    status = call("status", "b")
    assert [r["scene"] for r in status["review"]] == ["c5", "c7"]
    steps = call("trail", "b", "c7")["steps"]
    assert [s["what"] for s in steps] == ["生效", "定稿", "暂停", "复核后保留", "解除暂停", "暂停"]
    audit = call("audit", "b")
    assert audit["ok"] and audit["scenes"] == 7
    call("confirm", "b", needs, "--by", BY, code=2)

    # 真人改过的字当作新的候选稿，核验以后才换上
    edited = tmp_path / "c5.txt"
    edited.write_text(f"雨伞收进了林岑的柜子。\n{QUIET}", encoding="utf-8")
    work = call("revise", "b", "c5", edited, "--by", BY)["work"]
    with Library.open(database) as library:
        assert library.scene("b", "c5").active == "r1"
        vet = passed(library, work)
    call("accept", vet, "--by", BY)
    assert call("diff", "b", "c5")["changes"][0]["after"][0]["text"] == "雨伞收进了林岑的柜子。"
    call("sheet", "b", "--chapters", "六到七", "--out", out, code=2)
