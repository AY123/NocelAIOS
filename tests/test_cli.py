import json
import subprocess
from pathlib import Path

import pytest

from nocelaios.cli import main

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = str(ROOT / "src/nocelaios/bench/samples/campus-photo.json")


@pytest.fixture
def run(tmp_path, capsys):
    def call(*args, code=0, db=True):
        prefix = ["--db", str(tmp_path / "db.sqlite")] if db else []
        assert main([*prefix, *map(str, args)]) == code
        output = capsys.readouterr()
        return json.loads(output.err if code in (2, 3, 4) else output.out)

    return call


def test_from_import_to_stale_handoff(run, tmp_path):
    run("init")
    assert run("import", SAMPLE, "--chapter", 1)["active"] == "r2"
    made = run(
        *("compile", "campus-photo", "--scene", "booking", "--viewpoint", "lin"),
        *("--goal", "商量下次怎样确认各班时间", "--out", tmp_path / "out"),
    )
    assert "请先空着" in Path(made["character"], "direct.txt").read_text(encoding="utf-8")
    assert run("check", made["handoff"])["usable"] is True
    assert (
        run("check", made["handoff"], "--viewpoint", "tao", code=3)["reasons"][0]["kind"]
        == "viewpoint_differs"
    )
    run("activate", "campus-photo", "booking", "r1", "--expect", "r2")
    refused = run("check", made["handoff"], code=3)
    assert (refused["error"], refused["reasons"][0]["to"]) == ("stale_source", "r1")
    assert run("show", "campus-photo", "booking", "--revision", "r2")["active"] is False
    assert run("verify")["ok"] is True


def test_plain_text_edit_and_export(run, tmp_path):
    source = tmp_path / "chapter.txt"
    source.write_bytes("\ufeff　　头一段。\r\n　　第二段。\r\n".encode())
    run("init")
    run("save-text", "book", "c1", source, "--chapter", 1, "--title", "开张", "--activate")
    source.write_bytes("　　头一段。\r\n　　第二段改。\r\n".encode())
    assert run("save-text", "book", "c1", source, code=2)["error"] == "conflict"
    assert run("save-text", "book", "c1", source, "--base", "r1", "--activate")["active"] == "r2"
    run("export", "book", "--out", tmp_path / "text")
    manifest = json.loads((tmp_path / "text/manifest.json").read_text(encoding="utf-8"))
    content = (tmp_path / "text/0001.txt").read_bytes().decode()
    start, end = manifest["scenes"][0]["span"]
    assert content.startswith("开张\n\n")
    assert content[start:end] == source.read_bytes().decode()
    assert run("find", "book", "第二段")["count"] == 1
    assert run("backup", tmp_path / "copy.sqlite")["ok"] is True


def test_errors_are_reported_as_json(run, tmp_path):
    assert run("list", code=2)["error"] == "not_found"
    assert run("list", code=2, db=False)["error"] == "invalid_input"
    run("init")
    assert run("init", code=2)["error"] == "conflict"
    (tmp_path / "bad.json").write_text("{", encoding="utf-8")
    assert run("import", tmp_path / "bad.json", "--chapter", 1, code=2)["error"] == "invalid_input"
    (tmp_path / "gbk.txt").write_bytes("中文".encode("gbk"))
    assert (
        run("save-text", "b", "s", tmp_path / "gbk.txt", "--chapter", 1, code=2)["error"] == "invalid_input"
    )


def test_manuscripts_cannot_land_in_a_tracked_place(tmp_path, capsys):
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    (repository / ".gitignore").write_text("private/\n", encoding="utf-8")
    assert main(["--db", str(repository / "book.db"), "init"]) == 2
    assert not (repository / "book.db").exists()
    assert main(["--db", str(repository / "private/book.db"), "init"]) == 0
    db = ["--db", str(repository / "private/book.db")]
    assert main([*db, "import", SAMPLE, "--chapter", "1"]) == 0
    assert main([*db, "export", "campus-photo", "--out", str(repository / "text")]) == 2
    assert not (repository / "text").exists()
    assert main([*db, "export", "campus-photo", "--out", str(repository / "private")]) == 2  # 非空
    assert main([*db, "export", "campus-photo", "--out", str(repository / "private/text")]) == 0
    capsys.readouterr()


def test_acceptance_report(run, tmp_path):
    result = run("bench", "accept", "--out", tmp_path / "report", db=False)
    assert result["ok"] is True
    assert (tmp_path / "report/report.md").read_text(encoding="utf-8").count("| 通过 |") == 21
    assert len(json.loads((tmp_path / "report/report.json").read_text(encoding="utf-8"))) == 21


def test_story_memory_from_brief_to_state(run, tmp_path):
    source = tmp_path / "c1.txt"
    source.write_text("林岑向陶宁借了二百元。\n林岑还给陶宁五十元。\n", encoding="utf-8")
    run("init")
    run("save-text", "book", "c1", source, "--chapter", 1, "--activate")
    made = run("memory", "brief", "book", "--scene", "c1", "--out", tmp_path / "in")
    assert "[c1/p1] 林岑向陶宁借了二百元。" in Path(made["file"]).read_text(encoding="utf-8")
    people = [{"id": n, "kind": "person", "names": [{"name": n, "at": "c1/p1"}]} for n in ("林岑", "陶宁")]
    debt = {"kind": "debt", "who": "林岑", "to": "陶宁", "unit": "元", "basis": "shown"}
    changes = [
        {**debt, "id": "a", "op": "borrow", "amount": 200, "at": "c1/p1", "quote": "借了二百元"},
        {**debt, "id": "b", "op": "repay", "amount": 50, "at": "c1/p2", "quote": "还给陶宁五十元"},
    ]
    marks = [{"at": f"c1/p{n}", "audience": ["林岑", "陶宁"]} for n in (1, 2)]
    ids = []
    for role, found in (("extract", changes), ("audit", changes[:1])):
        value = {"packet": made["packet"], "entities": people, "changes": found, "visibility": marks}
        (tmp_path / "r.json").write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        actor = ("--role", role, "--model", "固定", "--run", role, "--fixed")
        ids.append(run("memory", "submit", made["packet"], tmp_path / "r.json", *actor)["reply"])
    pair = (ids[0], "--audit", ids[1])
    assert run("memory", "assess", *pair)["counts"] == {"accepted": 1, "pending": 1, "rejected": 0}
    listed = Path(run("memory", "review", *pair, "--out", tmp_path / "in")["file"]).read_text(
        encoding="utf-8"
    )
    item = listed.strip().splitlines()[-1].split(" | ")[0]
    decisions = {"packet": made["packet"], "decisions": [{"id": item, "decision": "accept"}]}
    (tmp_path / "r.json").write_text(json.dumps(decisions), encoding="utf-8")
    actor = ("--role", "review", "--model", "固定", "--run", "review", "--of", ids[0], "--of", ids[1])
    ids.append(run("memory", "submit", made["packet"], tmp_path / "r.json", *actor)["reply"])
    set_id = run("memory", "register", *pair, "--review", ids[2])["set"]
    assert run("memory", "state", "book")["debts"][0]["balance"] == 150
    assert run("memory", "state", "book", "--through", "c1", "--until", "p1")["debts"][0]["balance"] == 200
    labels = run("memory", "labels", set_id, "c1", "--out", tmp_path / "out")
    assert (labels["labelled"], labels["paragraphs"]) == (2, 2)
    run("save-text", "book", "c1", source, "--base", "r1", "--labels", labels["file"])


def test_make_and_score(run, tmp_path):
    made = run("bench", "make", "--out", tmp_path / "v", "--chapters", 24, "--chains", 3, db=False)
    assert made["ok"] is True
    remembered = run("bench", "replay", tmp_path / "v", "--workspace", tmp_path / "w", db=False)
    assert remembered["correct"] == remembered["questions"] == made["questions"]
    (tmp_path / "r.json").write_text("{}", encoding="utf-8")
    scored = run("bench", "score", tmp_path / "v", tmp_path / "r.json", db=False)
    assert scored["answerable"]["unanswered"] + scored["expected_unknown"]["unanswered"] == made["questions"]


def test_context_from_request_to_lookup(run, tmp_path):
    source, request = tmp_path / "chapter.txt", tmp_path / "request.json"
    run("init")
    for number, text in enumerate(("林岑把伞借给了陶宁。", "天晴了。"), 1):
        source.write_text(text, encoding="utf-8")
        run("save-text", "book", f"c{number}", source, "--chapter", number, "--activate")
    assert run("search", "book", "雨伞|伞", "--through", "c1")["hits"][0]["at"] == "c1/p1"
    assert run("open", "book", "c2/p1")["text"] == "天晴了。"
    value = {
        "book": "book",
        "goal": "陶宁来还伞。",
        "through": "c2",
        "terms": [["雨伞", "伞"]],
        "memory": False,
    }
    request.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    made = run("context", "build", request, "--out", tmp_path / "out")
    sent = Path(made["directory"], "context.md")
    assert made["status"] == "complete" and "林岑把伞借给了陶宁。" in sent.read_text(encoding="utf-8")
    assert run("context", "search", made["context"], "雨伞|伞")["counts"] == {"雨伞": 1}
    assert run("context", "open", made["context"], "c1/p1")["left"] > 0
    assert run("context", "usage", made["context"])["lookups"] == 2
    assert run("context", "delivered", made["context"], sent)["complete"] is True
    assert run("context", "delivered", made["context"], source, code=1)["missing"]
    assert run("context", "check", made["context"])["usable"] is True
    source.write_text("林岑把伞弄丢了。", encoding="utf-8")
    run("save-text", "book", "c1", source, "--base", "r1", "--activate")
    assert run("context", "check", made["context"], code=3)["reasons"][0]["scene"] == "c1"
    request.write_text(json.dumps({**value, "limit": 10}), encoding="utf-8")
    refused = run("context", "build", request, "--out", tmp_path / "out", code=1)
    assert refused["status"] == "refused" and refused["over"] > 0
    assert not Path(refused["directory"], "context.md").exists()


def test_plan_from_material_to_reminders(run, tmp_path):
    source, edits = tmp_path / "chapter.txt", tmp_path / "plan.json"
    run("init")

    def write(number, text):
        source.write_text(text, encoding="utf-8")
        run("save-text", "book", f"c{number}", source, "--chapter", number, "--activate")

    def propose(value, **extra):
        value = {"book": "book", "by": "主创", "why": "测试", "through": "c1", "edits": value}
        edits.write_text(json.dumps({**value, **extra}, ensure_ascii=False), encoding="utf-8")
        return run("plan", "propose", edits)

    write(1, "陶宁抽屉里压着一封没拆的信。")
    line = {"op": "set", "id": "letter", "kind": "line", "text": "信里写了什么", "due": [3, 4]}
    first = propose([line])["plan"]
    assert run("plan", "remind", "book", code=2)["error"] == "not_found", "保存不等于选用"
    run("plan", "choose", first, "--by", "wilson")
    other = propose([{**line, "due": [30, 40]}])["plan"]
    assert run("plan", "choose", other, "--by", "wilson", code=2)["error"] == "conflict"
    write(2, "傍晚起了风。")
    assert run("plan", "remind", "book")["counts"]["due"] == 1
    assert run("plan", "remind", "book", "--chapter", 6)["counts"]["overdue"] == 1
    assert "due" not in run("plan", "remind", "book", "--plan", other)["counts"]
    asked = Path(run("plan", "brief", "book", "--out", tmp_path / "in")["file"]).read_text(encoding="utf-8")
    assert first in asked and "信里写了什么" in asked
    second = propose([{"op": "drop", "id": "letter", "why": "改走别的方向"}], base=first, through="c2")[
        "plan"
    ]
    run("plan", "choose", second, "--by", "wilson")
    assert run("plan", "show", "book")["items"][0]["status"] == "dropped"
    assert run("plan", "show", "book", "--through", "c1")["items"][0]["status"] == "active"
    versions = run("plan", "list", "book")["plans"]
    assert [(v["plan"], v["current"]) for v in versions] == [(first, False), (other, False), (second, True)]
    assert [c["edit"]["op"] for c in run("plan", "trace", second, "letter")["changes"]] == ["set", "drop"]
