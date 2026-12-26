import pytest

from nocelaios import InvalidInput, Library
from nocelaios.bench import context as bench
from nocelaios.bench import longform


def test_the_engine_finds_every_answerable_fact_in_a_small_volume(tmp_path):
    longform.write(longform.generate(3, 24, 3, 400), tmp_path / "v", seed=3)
    with Library.create(tmp_path / "b.sqlite") as library:
        result = bench.synthetic(tmp_path / "v", library, limit=8000)
    row = result["by_distance"]["10"]
    assert row["engine"] == row["questions"] > 0
    assert row["tokens"]["engine"] <= 8000
    assert result["ok"] is False, "没有相隔 100 章的题，不能算通过"


@pytest.mark.parametrize(
    ("summary", "search", "engine", "passed"),
    [(5, 9, 9, True), (10, 10, 10, True), (9, 9, 9, False), (5, 9, 8, False), (10, 9, 9, False)],
)
def test_the_stage_two_rule(summary, search, engine, passed):
    row = {"questions": 10, "summary": summary, "search": search, "engine": engine}
    assert bench._passes(row) is passed


def test_another_edition_of_the_novel_is_refused(library, tmp_path):
    (tmp_path / "docs.json").write_text('["别的版本"]', encoding="utf-8")
    with pytest.raises(InvalidInput, match="不是测试所用的版本"):
        bench.novel(tmp_path / "docs.json", library)


def test_questions_are_answerable_and_far_from_their_evidence():
    first, held_out = (longform.read_json(bench.SAMPLES / f"{n}.json") for n in ("sanguo", "sanguo-held-out"))
    questions = [*first["questions"], *held_out["questions"]]
    names = {**first["names"], **held_out["names"]}
    assert len({q["id"] for q in questions}) == len(questions) == 60
    for question in questions:
        assert set(question["people"]) <= set(names)
        gap = question["ask_after_chapter"] - max(e["chapter"] for e in question["evidence"])
        assert gap == question["distance"] >= 50
    lines = (bench.SAMPLES / "sanguo-summary.txt").read_text(encoding="utf-8").splitlines()
    assert [int(line.split(" ", 1)[0]) for line in lines] == list(range(1, 121))
