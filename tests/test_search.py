import pytest
from memory_helpers import save

from nocelaios import InvalidInput, NotFound, context
from nocelaios.search import passages

PAD = "雨下了整整一夜。" * 10


@pytest.fixture
def book(library):
    save(library, "c1", f"钥匙在柜子里。\n{PAD * 10}\n钥匙丢了。{PAD * 10}柜子空着。", 1)
    save(library, "c2", "柜子上了锁，钥匙不见了。", 2)
    save(library, "c3", "林岑推开门。", 3)
    return library


def test_words_close_together_come_first_even_inside_a_long_paragraph(book):
    text = passages(book, "b", "c3")
    ranked = [text.places[i].at for _, i in text.rank([["钥匙"], ["柜子"]])]
    assert ranked == ["c2/p1", "c1/p1", "c1/p3"]


def test_the_end_of_one_scene_is_not_joined_to_the_next(library):
    save(library, "c1", "钥匙丢了。", 1)
    save(library, "c2", "柜子空着。", 2)
    text = passages(library, "b", "c2")
    scores = {text.places[i].at: score for score, i in text.rank([["钥匙"], ["柜子"]])}
    assert scores["c1/p1"] == scores["c2/p1"] == pytest.approx(1.0986, abs=1e-3)


def test_later_text_is_not_loaded(book):
    text = passages(book, "b", "c2")
    assert [p.at for p in text.places] == ["c1/p1", "c1/p2", "c1/p3", "c2/p1"]
    assert passages(book, "b", "c1", "p1").chapters() == [1]
    assert passages(book, "b", None).places == []
    with pytest.raises(NotFound):
        passages(book, "b", "c2", "p9")
    with pytest.raises(InvalidInput):
        passages(book, "b", None, "p1")


def test_windows_stay_inside_the_scene_and_the_size(book):
    text = passages(book, "b", "c3")
    assert text.window(0, 20) == range(0, 1)
    assert text.window(3, 10_000) == range(3, 4)
    assert text.window(1, 1000) == range(0, 2)


def test_search_reports_counts_even_without_a_hit(book):
    found = context.search(book, "b", [["钥匙"], ["雨伞", "伞"]], through="c1", limit=1)
    assert found["counts"] == {"钥匙": 2, "雨伞": 0}
    assert len(found["hits"]) == 1 and found["hits"][0]["matched"] == ["钥匙"] and found["more"] == 1
    assert context.search(book, "b", [["雨伞"]])["hits"] == []
    assert context.open_passage(book, "b", "c2/p1", characters=5)["text"] == "柜子上了锁，钥匙不见了。"
    for wrong in ({"terms": []}, {"terms": [[" "]]}, {"terms": [["伞"]], "limit": 0}):
        with pytest.raises(InvalidInput):
            context.search(book, "b", **wrong)


def test_an_edit_that_was_undone_is_forgotten(book):
    with pytest.raises(RuntimeError), book.transaction():
        save(book, "c2", "柜子开着。", 2, base="r1")
        assert passages(book, "b", "c3").by_at["c2/p1"].text == "柜子开着。"
        raise RuntimeError
    save(book, "c2", "柜子锁死了。", 2, base="r1")
    assert passages(book, "b", "c3").by_at["c2/p1"].text == "柜子锁死了。"
