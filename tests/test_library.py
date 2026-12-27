import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from nocelaios import Conflict, Damaged, InvalidInput, Library, NotFound
from nocelaios.library import Preview, Record

ROOT = Path(__file__).resolve().parents[1]
TEXT = "　　第一段。\r\n\r\n　　第二段，“好”。\n第三段𠮷😀。  \n"


def save(library, text, scene="s", **options):
    options.setdefault("chapter", 1)
    options.setdefault("activate", True)
    return library.save_text("b", scene, text, **options)


def records(library, revision=None, scene="s"):
    stored = library.revision("b", scene, revision)
    return [(r.id, stored.text_of(r), sorted(r.visible_to), r.label) for r in stored.records]


# ---- 原文与版本 ----


def test_text_is_kept_exactly_and_split_by_code_points(library):
    save(library, TEXT)
    assert library.revision("b", "s").text == TEXT
    assert [r[1] for r in records(library)] == ["第一段。", "第二段，“好”。", "第三段𠮷😀。"]


def test_one_changed_character_makes_a_new_revision(library):
    first = save(library, "他答应了。\n她走了。")
    second = save(library, "他答应过。\n她走了。", base="r1")
    assert (first["revision"], second["revision"]) == ("r1", "r2")
    assert library.revision("b", "s", "r1").text == "他答应了。\n她走了。"
    assert library.revision("b", "s").text == "他答应过。\n她走了。"
    assert library.history("b", "s")["activations"][-1]["previous"] == "r1"


def test_same_text_is_not_a_new_revision(library):
    save(library, "一。")
    assert save(library, "一。") == {"revision": "r1", "created": False, "active": "r1"}
    assert len(library.history("b", "s")["revisions"]) == 1


def test_saving_does_not_switch_unless_asked(library):
    save(library, "一。")
    draft = save(library, "二。", base="r1", activate=False)
    assert draft == {"revision": "r2", "created": True, "active": "r1"}
    assert save(library, "二。", base="r1", activate=False)["created"] is False
    assert library.revision("b", "s").text == "一。"


def test_edit_based_on_an_old_revision_is_refused(library):
    save(library, "一。")
    save(library, "二。", base="r1")
    with pytest.raises(Conflict):
        save(library, "三。", base="r1")
    with pytest.raises(Conflict):
        save(library, "三。")
    assert library.revision("b", "s").text == "二。"


def test_activate_compares_before_switching(library):
    save(library, "一。")
    save(library, "二。", base="r1", activate=False)
    save(library, "三。", base="r1")
    with pytest.raises(Conflict):
        library.activate("b", "s", "r2", expect="r1")
    with pytest.raises(NotFound):
        library.activate("b", "s", "r9")
    assert library.activate("b", "s", "r2", expect="r3")["changed"] is True


def test_reusing_a_revision_id_for_other_content_is_refused(library):
    library.add_scene("b", "s", 1)
    one = [Record("x", 0, 2, frozenset({"reader"}))]
    assert library.add_revision("b", "s", "r1", "一。", one, None) is True
    assert library.add_revision("b", "s", "r1", "一。", one, None) is False
    with pytest.raises(Conflict):
        library.add_revision("b", "s", "r1", "二。", one, None)
    with pytest.raises(Conflict):
        library.add_revision("b", "s", "r1", "一。", [Record("x", 0, 2, frozenset({"reader", "a"}))], None)


@pytest.mark.parametrize(
    "spans",
    [[(0, 2)], [(0, 3), (2, 4)], [(2, 4), (0, 2)], [(0, 9)], [(0, 2), (2, 2)], []],
    ids=["漏掉原文", "重叠", "乱序", "越界", "空区间", "没有记录"],
)
def test_records_must_cover_the_text(library, spans):
    library.add_scene("b", "s", 1)
    given = [Record(f"p{i}", a, b, frozenset()) for i, (a, b) in enumerate(spans)]
    with pytest.raises(InvalidInput):
        library.add_revision("b", "s", "r1", "一。二。", given, None)
    assert library.history("b", "s")["revisions"] == []


@pytest.mark.parametrize("text", ["", " \n　", "有\x00空字符", "坏\ud800字符"])
def test_unusable_text_is_refused(library, text):
    with pytest.raises(InvalidInput):
        save(library, text)
    assert library.books() == []


def test_scene_order_and_position(library):
    for scene, chapter in (("c", 2), ("a", 10), ("b1", 2), ("z", 1)):
        save(library, "文。", scene, chapter=chapter)
    assert [(s.chapter, s.id) for s in library.scenes("b")] == [(1, "z"), (2, "c"), (2, "b1"), (10, "a")]
    with pytest.raises(Conflict):
        save(library, "文。", "a", chapter=3)


def test_chapter_title_can_be_filled_once(library):
    save(library, "文。")
    save(library, "文。", title="开张")
    assert library.chapter_titles("b") == {1: "开张"}
    with pytest.raises(Conflict):
        save(library, "文。", title="关门")


# ---- 可见范围随改稿延续 ----


def test_unlabelled_text_is_only_confirmed_for_the_reader(library):
    save(library, "一。\n二。")
    assert records(library) == [
        ("p1", "一。", ["reader"], "unlabelled"),
        ("p2", "二。", ["reader"], "unlabelled"),
    ]


def test_labels_make_a_new_revision_of_the_same_text(library):
    save(library, "一。\n二。")
    save(library, "一。\n二。", base="r1", labels=[["a", "reader"], None])
    assert records(library) == [
        ("p1", "一。", ["a", "reader"], "confirmed"),
        ("p2", "二。", ["reader"], "unlabelled"),
    ]
    assert records(library, "r1")[0][3] == "unlabelled"
    with pytest.raises(InvalidInput):
        save(library, "一。\n二。", base="r2", labels=[["a"]])


def test_edited_paragraphs_lose_labels_and_others_keep_them(library):
    save(library, "一。\n二。\n三。", labels=[["a", "reader"]] * 3)
    save(library, "新。\n一。\n二改。\n三。", base="r1")
    assert records(library) == [
        ("p4", "新。", ["reader"], "unlabelled"),
        ("p1", "一。", ["a", "reader"], "carried"),
        ("p2", "二改。", ["reader"], "unlabelled"),
        ("p3", "三。", ["a", "reader"], "carried"),
    ]


def test_carried_labels_are_confirmed_by_labelling_again(library):
    labels = [["a", "reader"]] * 2
    save(library, "一。\n二。", labels=labels)
    save(library, "一。\n二。\n三。", base="r1")
    assert [r[3] for r in records(library)] == ["carried", "carried", "unlabelled"]
    save(library, "一。\n二。\n三。", base="r2", labels=[*labels, ["reader"]])
    assert [r[3] for r in records(library)] == ["confirmed"] * 3


def test_repeated_sentence_heard_by_different_people_is_not_guessed(library):
    """两处同样的话分别只有甲、乙听到，删掉一处后不能猜剩下的是哪一处。"""
    save(library, "嗯。\n走了。\n嗯。", labels=[["a"], ["a", "b"], ["b"]])
    save(library, "走了。\n嗯。", base="r1")
    assert [r[1:] for r in records(library)] == [
        ("走了。", ["a", "b"], "carried"),
        ("嗯。", ["reader"], "unlabelled"),
    ]


@pytest.mark.parametrize("labels", ["ab", [1, 2], [["a b"], ["a"]], ["a", "b"]])
def test_malformed_labels_are_refused(library, labels):
    with pytest.raises(InvalidInput):
        save(library, "一。\n二。", labels=labels)
    assert library.books() == []


def test_removed_paragraph_id_is_never_reused(library):
    save(library, "一。\n二。")
    save(library, "一。", base="r1")
    save(library, "一。\n三。", base="r2")
    assert [r[0] for r in records(library)] == ["p1", "p3"]


# ---- 查找 ----


def test_find_reports_every_place(library):
    save(library, "他说好。\n好，好。", labels=[["a"], ["a"]])
    hits = library.find("b", "好")
    assert [(h["record"], h["span"], h["scene_span"]) for h in hits] == [
        ("p1", [2, 3], [2, 3]),
        ("p2", [0, 1], [5, 6]),
        ("p2", [2, 3], [7, 8]),
    ]
    assert library.find("b", "。\n好")[0]["record"] is None
    assert library.find("b", "没有") == []


def test_find_can_stop_at_a_scene(library):
    for number in (1, 2, 3):
        save(library, f"第{number}次见面。", f"s{number}", chapter=number)
    save(library, "同章的又一次见面。", "s2b", chapter=2)
    assert [h["scene"] for h in library.find("b", "见面", through="s2")] == ["s1", "s2"]
    assert len(library.find("b", "见面")) == 4
    with pytest.raises(NotFound):
        library.find("b", "见面", through="nowhere")


def test_find_only_searches_active_revisions(library):
    save(library, "旧事。")
    save(library, "新事。", base="r1")
    assert library.find("b", "旧事") == []


# ---- 保存失败与恢复 ----


def test_failed_import_leaves_nothing(library):
    good = {"id": "r1", "parent": None, "records": [{"id": "x", "visible_to": ["a"], "text": "一。"}]}
    bad = {"id": "r2", "parent": "missing", "records": good["records"]}
    with pytest.raises(NotFound):
        library.import_scene({"book_id": "b", "scene_id": "s", "revisions": [good, bad]}, 1)
    assert library.books() == []


@pytest.mark.parametrize(
    "change", [{"visible_too": []}, {"visible_to": "lin"}, {"text": ""}, {"id": "a b"}, {"id": None}]
)
def test_malformed_records_are_refused(library, change):
    item = {"id": "x", "visible_to": ["a"], "text": "一。", **change}
    bundle = {"book_id": "b", "scene_id": "s", "revisions": [{"id": "r1", "parent": None, "records": [item]}]}
    with pytest.raises(InvalidInput):
        library.import_scene(bundle, 1)
    assert library.books() == []


def test_import_does_not_change_an_existing_choice(library):
    def bundle(active, *revisions):
        items = [
            {"id": r, "parent": None, "records": [{"id": "x", "visible_to": ["a"], "text": r}]}
            for r in revisions
        ]
        return {"book_id": "b", "scene_id": "s", "active_revision": active, "revisions": items}

    library.import_scene(bundle("r1", "r1"), 1)
    assert library.import_scene(bundle("r2", "r1", "r2"), 1) == {
        "book": "b",
        "scene": "s",
        "added": ["r2"],
        "active": "r1",
    }


KILLED = """
import os, signal, sys
from nocelaios import Library
library = Library.open(sys.argv[1])
original = library.activate
def die(*args, **kwargs):
    os.kill(os.getpid(), signal.SIGKILL)
library.activate = die
library.save_text("b", "s", "新的一版。", base="r1", activate=True)
"""


def test_process_killed_inside_a_save_leaves_the_old_state(tmp_path):
    path = tmp_path / "killed.sqlite"
    with Library.create(path) as library:
        save(library, "旧的一版。")
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    done = subprocess.run([sys.executable, "-c", KILLED, str(path)], env=environment)
    assert done.returncode == -signal.SIGKILL
    with Library.open(path) as library:
        assert [r["id"] for r in library.history("b", "s")["revisions"]] == ["r1"]
        assert library.verify()["ok"]
        assert save(library, "新的一版。", base="r1") == {"revision": "r2", "created": True, "active": "r2"}


# ---- 历史保护与备份 ----


def test_history_cannot_be_rewritten(library):
    save(library, "一。")
    raw = sqlite3.connect(library.path)
    for statement in (
        "UPDATE revisions SET text = '二。'",
        "DELETE FROM revisions",
        "DELETE FROM activations",
    ):
        with pytest.raises(sqlite3.IntegrityError):
            raw.execute(statement)
    raw.close()


def test_damage_is_reported_not_returned(library):
    save(library, "一。")
    raw = sqlite3.connect(library.path)
    raw.execute("DROP TRIGGER revisions_no_update")
    raw.execute("UPDATE revisions SET text = '二。'")
    raw.commit()
    raw.close()
    with pytest.raises(Damaged):
        library.revision("b", "s")
    assert library.verify()["ok"] is False


def test_added_visibility_is_detected(library):
    save(library, "密谈。", labels=[["a"]])
    raw = sqlite3.connect(library.path)
    raw.execute("INSERT INTO visibility VALUES ('b', 's', 'r1', 'p1', 'outsider')")
    raw.commit()
    raw.close()
    with pytest.raises(Damaged):
        library.revision("b", "s")


def test_backup_holds_the_whole_history(library, tmp_path):
    save(library, "一。")
    save(library, "二。", base="r1")
    with Library.open(library.backup(tmp_path / "copies" / "one.sqlite")) as copy:
        assert copy.verify()["ok"]
        assert copy.revision("b", "s", "r1").text == "一。"
        assert copy.history("b", "s") == library.history("b", "s")
    with pytest.raises(Conflict):
        library.backup(tmp_path / "copies" / "one.sqlite")


def test_open_refuses_other_files(tmp_path):
    with pytest.raises(NotFound):
        Library.open(tmp_path / "none.sqlite")
    (tmp_path / "text.sqlite").write_text("不是数据库" * 100, encoding="utf-8")
    with pytest.raises(Damaged):
        Library.open(tmp_path / "text.sqlite")
    sqlite3.connect(tmp_path / "other.sqlite").execute("CREATE TABLE t(x)").connection.close()
    with pytest.raises(InvalidInput):
        Library.open(tmp_path / "other.sqlite")
    with pytest.raises(Conflict):
        Library.create(tmp_path / "text.sqlite")


def test_two_writers_do_not_overwrite_each_other(library):
    save(library, "一。")
    with Library.open(library.path) as other:
        save(other, "二。", base="r1")
        with pytest.raises(Conflict):
            save(library, "三。", base="r1")
    assert library.revision("b", "s").text == "二。"


# ---- 预览候选稿 ----


def test_a_preview_reads_a_draft_as_active_and_cannot_write(library):
    save(library, "一。")
    draft = save(library, "二。", base="r1", activate=False)["revision"]
    new = save(library, "三。", scene="t", activate=False)["revision"]
    view = Preview(library, "b", {"s": draft, "t": new})
    assert [(s.id, s.active) for s in view.scenes("b")] == [("s", "r2"), ("t", "r1")]
    assert (view.revision("b", "s").text, view.revision("b", "t").text) == ("二。", "三。")
    assert [(s.id, s.active) for s in library.scenes("b")] == [("s", "r1"), ("t", None)]
    for refused in (
        lambda: save(view, "四。", base="r2"),
        lambda: view.activate("b", "s", "r2", expect="r1"),
        lambda: view.find("b", "二"),
    ):
        with pytest.raises(Conflict, match="预览"):
            refused()
    view.close()
    assert library.revision("b", "s").text == "一。", "关掉预览不影响原来的书稿库"


def test_a_preview_needs_revisions_that_exist(library):
    save(library, "一。")
    with pytest.raises(NotFound):
        Preview(library, "b", {"s": "r9"})
