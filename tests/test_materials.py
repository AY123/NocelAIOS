import json
import random
import sqlite3

import pytest

from nocelaios import (
    CrossBook,
    InvalidInput,
    NotFound,
    Request,
    StaleSource,
    build,
    check_handoff,
    compile_handoff,
    require_usable,
)
from nocelaios.materials import render

ALL = ["a", "b", "reader"]


def add(library, scene, chapter, *items, book="book"):
    labels = [viewers for _, viewers in items]
    library.save_text(
        book, scene, "\n".join(t for t, _ in items), chapter=chapter, labels=labels, activate=True
    )


def request(*scenes, viewpoint="a", **options):
    return Request("book", scenes, viewpoint, "接着写", **options)


@pytest.fixture
def story(library):
    add(library, "one", 1, ("甲乙见面。", ALL), ("甲的私事。", ["a", "reader"]))
    add(library, "two", 2, ("乙的私事。", ["b", "reader"]))
    add(library, "three", 3, ("甲乙再见。", ALL), ("甲先走。", ALL), ("乙留下。", ["b", "reader"]))
    return library


def test_order_follows_the_book_not_the_request(story):
    result = build(story, request("three", "one"))
    assert result.direct["originals"] == [["甲乙见面。", "甲的私事。"], ["甲乙再见。", "甲先走。"]]
    assert result.writing["earlier"] == [["甲乙见面。", "甲的私事。"], ["甲乙再见。"]]
    assert result.writing["latest"] == "甲先走。"


def test_time_point_hides_everything_after_it(story):
    result = build(story, request("two", through=True, viewpoint="b"))
    assert result.direct["originals"] == [["甲乙见面。"], ["乙的私事。"]]
    result = build(story, request("three", viewpoint="b", until="p1"))
    assert result.direct["originals"] == [["甲乙再见。"]]
    assert [(o["record"], o["reason"]) for o in result.audit["omitted"]] == [
        ("p2", "after_time_point"),
        ("p3", "after_time_point"),
    ]


def test_annotation_after_the_time_point_is_not_used(story):
    note = {"book": "book", "scene": "three", "revision": "r1", "record": "p2", "quote": "甲先走"}
    result = build(story, request("three", until="p1", annotations=[note]))
    assert result.audit["annotations"][0]["status"] == "out_of_scope"


def test_nothing_visible_gives_no_hint(story):
    result = build(story, request("two"))
    assert result.direct == {"goal": "接着写", "originals": []}
    assert result.writing == {"goal": "接着写", "earlier": [], "latest": None}
    assert render(result.direct) == render(result.writing) == "【目标】\n接着写\n"
    assert result.audit["pending"][0]["kind"] == "nothing_visible"


def test_hidden_scene_leaves_no_gap(story):
    with_hidden = build(story, request("one", "two", "three"))
    without = build(story, request("one", "three"))
    assert with_hidden.direct == without.direct
    assert with_hidden.id != without.id


def test_unlabelled_text_is_withheld_and_reported(library):
    library.save_text("book", "one", "没标注。\n已标注。", chapter=1, labels=[None, ["a"]], activate=True)
    result = build(library, request("one"))
    assert result.direct["originals"] == [["已标注。"]]
    assert result.audit["pending"][0]["records"] == ["p1"]
    assert "没标注" not in render(result.direct)


def test_labels_carried_over_an_edit_are_reported(story):
    text = story.revision("book", "one").text
    story.save_text("book", "one", "两人躲进里屋。\n" + text, base="r1", activate=True)
    result = build(story, request("one", viewpoint="b"))
    assert result.direct["originals"] == [["甲乙见面。"]]
    assert {p["kind"]: p["records"] for p in result.audit["pending"]} == {
        "visibility_unlabelled": ["p3"],
        "visibility_carried": ["p1", "p2"],
    }


def test_wrong_choices_are_refused(story):
    for bad in (request("one", viewpoint="typo"), request("nowhere"), request("three", until="p9")):
        with pytest.raises(NotFound):
            build(story, bad)
    for options in (
        {"scenes": []},
        {"scenes": ["one", "one"]},
        {"scenes": ["one", "two"], "through": True},
        {"goal": " "},
    ):
        with pytest.raises(InvalidInput):
            Request(**{"book": "book", "scenes": ["one"], "viewpoint": "a", "goal": "写", **options})


def test_scene_without_active_revision_is_refused(library):
    library.save_text("book", "one", "候选。", chapter=1, labels=[["a"]])
    with pytest.raises(NotFound):
        build(library, request("one"))


def test_change_outside_the_scope_keeps_the_handoff(story):
    old = compile_handoff(story, request("one"))
    story.save_text("book", "three", "全改了。", base="r1", activate=True)
    assert require_usable(story, old.id).direct == old.direct


def test_new_earlier_scene_expires_a_whole_book_handoff(story):
    old = compile_handoff(story, request("three", through=True))
    add(story, "four", 4, ("后来的事。", ALL))
    assert check_handoff(story, old.id)["usable"]
    add(story, "one-b", 1, ("补写的旧事。", ["b"]))
    result = check_handoff(story, old.id)
    assert [(r["kind"], r["scene"]) for r in result["reasons"]] == [("scene_added", "one-b")]
    assert result["replacement"] == compile_handoff(story, request("three", through=True)).id


def test_switching_back_restores_the_old_handoff(story):
    old = compile_handoff(story, request("one"))
    story.save_text("book", "one", "改了。", base="r1", activate=True)
    with pytest.raises(StaleSource):
        require_usable(story, old.id)
    story.activate("book", "one", "r1")
    assert require_usable(story, old.id).direct == old.direct


def test_missing_time_point_after_a_revision_is_refused(story):
    old = compile_handoff(story, request("three", until="p2"))
    story.save_text("book", "three", "甲乙再见。", base="r1", activate=True)
    kinds = [r["kind"] for r in check_handoff(story, old.id)["reasons"]]
    assert kinds == ["cannot_rebuild", "revision_changed"]


def test_handoff_is_only_for_the_request_it_was_made_for(story):
    old = compile_handoff(story, request("one"))
    other = Request("book", ("one",), "a", "换个目标")
    assert [r["kind"] for r in check_handoff(story, old.id, other)["reasons"]] == ["goal_differs"]


def test_evidence_from_another_book_is_refused(story):
    base = {"book": "other", "scene": "one", "revision": "r1"}
    for options in (
        {"annotations": [{**base, "record": "p1", "quote": "甲乙见面"}]},
        {"speakers": [{**base, "record": "p1", "speaker": "a"}]},
        {"identities": [{**base, "character": "a", "text": "甲，男", "source": "作者", "visible_to": ["a"]}]},
    ):
        with pytest.raises(CrossBook):
            build(story, request("one", annotations=options.pop("annotations", ()), **options))


def test_contradicting_speakers_are_refused(story):
    where = {"book": "book", "scene": "one", "revision": "r1", "record": "p1"}
    with pytest.raises(InvalidInput):
        build(story, request("one", speakers=[{**where, "speaker": "a"}, {**where, "speaker": "b"}]))


@pytest.mark.parametrize(
    "change", [{"span": [0]}, {"span": "01"}, {"quote": 3}, {"scene": ["one"]}, {"note": "x"}]
)
def test_malformed_annotations_are_refused(story, change):
    note = {"book": "book", "scene": "one", "revision": "r1", "record": "p1", "quote": "甲乙", **change}
    with pytest.raises(InvalidInput):
        build(story, request("one", annotations=[note]))


def test_tampered_handoff_is_refused(story):
    old = compile_handoff(story, request("one"))
    raw = sqlite3.connect(story.path)
    raw.execute("DROP TRIGGER handoffs_no_update")
    raw.execute("UPDATE handoffs SET payload = replace(payload, '甲乙见面', '甲乙吵架')")
    raw.commit()
    raw.close()
    with pytest.raises(Exception, match="不一致"):
        require_usable(story, old.id)


def test_random_books_never_show_hidden_text(library):
    """随机可见范围和改稿顺序下，两份材料恒等于按标注直接筛出的原文。"""
    rng = random.Random(20261226)
    viewers = ["a", "b", "c", "reader"]
    current = {}
    for step in range(60):
        scene = f"s{rng.randint(1, 8)}"
        items = [
            (f"第{step}步第{i}句。", rng.sample(viewers, rng.randint(1, 4))) for i in range(rng.randint(1, 6))
        ]
        base = library.scene("book", scene).active if scene in current else None
        labels = [seen for _, seen in items]
        text = "\n".join(t for t, _ in items)
        library.save_text(
            "book", scene, text, chapter=int(scene[1:]), base=base, labels=labels, activate=True
        )
        current[scene] = items
        last = max(current, key=lambda s: int(s[1:]))
        for viewer in viewers:
            if not library.knows_viewer("book", viewer):
                continue
            result = build(library, request(last, through=True, viewpoint=viewer))
            ordered = [current[s] for s in sorted(current, key=lambda s: int(s[1:]))]
            expected = [[t for t, seen in group if viewer in seen] for group in ordered]
            assert result.direct["originals"] == [group for group in expected if group]
            shown = json.dumps([result.direct, result.writing], ensure_ascii=False)
            assert not [t for group in ordered for t, seen in group if viewer not in seen and t in shown]
