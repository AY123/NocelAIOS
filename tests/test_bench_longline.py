import hashlib
import json

import pytest

from nocelaios import InvalidInput, Library, longline
from nocelaios.bench import longform
from nocelaios.bench import longline as bench

HANDOVER = "陶宁把铺子的钥匙交给林岑"


@pytest.fixture(scope="module")
def volume(tmp_path_factory):
    directory = tmp_path_factory.mktemp("volume")
    longform.write(longform.generate(1, 60, 5, 60), directory, seed=1)
    return directory


def test_every_chapter_reminds_exactly_what_the_events_call_for(volume, tmp_path):
    with Library.create(tmp_path / "b.sqlite") as library:
        result = bench.exercise(volume, library, seed=1)
    assert result["failures"] == [] and result["ok"], result
    totals = result["reminders"]
    assert all(t["missing"] == t["extra"] == 0 for t in totals.values())
    assert all(totals[k]["expected"] for k in ("due", "overdue", "idle", "paused", "confirm", "leaked"))
    assert result["edited"]["affected"] and result["edited"]["unaffected"] > len(result["edited"]["affected"])


@pytest.mark.parametrize("lost", ["overdue", "paused"])
def test_a_lost_reminder_fails_the_check(volume, tmp_path, monkeypatch, lost):
    whole = longline.reminders
    monkeypatch.setattr(longline, "reminders", lambda *a: [r for r in whole(*a) if r["kind"] != lost])
    with Library.create(tmp_path / "b.sqlite") as library:
        result = bench.exercise(volume, library, seed=1)
    assert not result["ok"] and result["reminders"][lost]["missing"] > 0


def test_a_natural_book_is_walked_chapter_by_chapter(library, tmp_path):
    chapters = [
        "林岑答应陶宁，天晴就把雨伞送回来。",
        "街上照旧热闹。",
        "陶宁又提起那把雨伞。",
        "林岑还了雨伞。\n陶宁把铺子的钥匙交给林岑。",
        "两个人坐着喝茶。",
    ]
    source = tmp_path / "docs.json"
    source.write_text(json.dumps(chapters, ensure_ascii=False), encoding="utf-8")
    vow = {"kind": "promise", "who": "林岑", "to": "陶宁", "what": "送回雨伞"}
    key = {"kind": "hold", "item": "钥匙", "from": "陶宁", "to": "林岑", "how": "give"}
    payoff = {
        **{"op": "settle", "id": "伞", "result": "paid", "why": "还了"},
        "evidence": [{"chapter": 4, "quote": "林岑还了雨伞"}],
        "changed": [{"who": "陶宁", "what": "肯托付铺子", "chapter": 4, "quote": HANDOVER}],
    }
    line = {"kind": "line", "text": "伞还不还", "refs": ["送回雨伞"], "props": ["雨伞"], "due": [3, 3]}
    sample = {
        "source": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
        "names": {"林岑": ["林岑"], "陶宁": ["陶宁"], "钥匙": ["钥匙"]},
        "items": ["钥匙"],
        "events": [
            {"chapter": 1, "quote": "天晴就把雨伞送回来", **vow, "op": "made"},
            {"chapter": 4, "quote": "林岑还了雨伞", **vow, "op": "kept"},
            {"chapter": 4, "quote": HANDOVER, **key},
        ],
        "plan": [{"after": 1, "edits": [{"op": "set", "id": "伞", **line}]}, {"after": 5, "edits": [payoff]}],
        "expect": [
            {"kind": "due", "id": "伞", "written": [2, 2]},
            {"kind": "overdue", "id": "伞", "written": [3, 3]},
            {"kind": "confirm", "id": "伞", "written": [4, 4]},
        ],
    }
    result = bench.novel(source, library, sample)
    assert result["ok"], result
    assert [(m["id"], m["chapter"], m["changes"]) for m in result["mentions"]] == [("伞", 3, [])]


def test_another_edition_is_refused(library, tmp_path):
    (tmp_path / "docs.json").write_text('["别的版本"]', encoding="utf-8")
    with pytest.raises(InvalidInput, match="不是测试所用的版本"):
        bench.novel(tmp_path / "docs.json", library)


def test_the_sample_refers_only_to_what_it_records():
    sample = longform.read_json(bench.SAMPLES / "sanguo-lines.json")
    threads = {e["what"] for e in sample["events"] if "what" in e}
    edits = [e for step in sample["plan"] for e in step["edits"]]
    assert {r for e in edits for r in e.get("refs", ())} <= threads
    assert {e.get("id") for e in sample["expect"]} - {None} <= {e.get("id") for e in edits}
    people = {e[k] for e in sample["events"] for k in ("who", "to", "from", "item") if k in e}
    assert people <= set(sample["names"])
