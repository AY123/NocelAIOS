import json

import pytest

from nocelaios import Conflict, InvalidInput
from nocelaios.bench import capacity, longform


@pytest.fixture(scope="module")
def volume(tmp_path_factory):
    directory = tmp_path_factory.mktemp("volume") / "small"
    summary = longform.write(longform.generate(5, chapters=40, characters=400), directory, seed=5)
    assert summary["problems"] == []
    return directory


def answers(directory):
    return longform.read_json(directory / "hidden/answers.json")


def test_same_seed_gives_the_same_volume():
    one, two = (longform.generate(9, chapters=30, characters=300) for _ in range(2))
    assert one == two
    assert longform.generate(10, chapters=30, characters=300).chapters != one.chapters


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("chains", [1, 16])
def test_answers_can_be_derived_from_the_text_alone(tmp_path, seed, chains):
    made = longform.generate(seed, chapters=330, chains=chains, characters=60)
    summary = longform.write(made, tmp_path / "v", seed=seed)
    assert summary["problems"] == []
    assert set(summary["by_distance"]) == {"10", "100", "300"}


def test_full_size_reaches_a_million_characters():
    made = longform.generate(1)
    assert len(made.chapters) == 334
    assert sum(longform.count_characters(t) for t in made.chapters.values()) >= 1_000_000


def test_same_fact_is_asked_at_all_three_distances():
    made = longform.generate(1, characters=60)
    chains = {}
    for answer in made.answers:
        chains.setdefault(answer["chain"], {})[answer["distance"]] = answer["answer"]
    complete = [c for c in chains.values() if set(c) == {10, 100, 300}]
    assert len(complete) >= 20
    assert all(c[10] == c[100] == c[300] for c in complete)


def test_hidden_material_stays_out_of_the_model_input(volume):
    visible = volume / "input"
    assert sorted(p.name for p in visible.iterdir()) == ["chapters", "questions.json"]
    for question in longform.read_json(visible / "questions.json"):
        assert set(question) == {"id", "ask_after_chapter", "question", "answer_format"}


def _copy(volume, tmp_path):
    made = longform.generate(5, chapters=40, characters=400)
    longform.write(made, tmp_path / "copy", seed=5)
    return tmp_path / "copy"


def _edit(path, change):
    value = json.loads(path.read_text(encoding="utf-8"))
    change(value)
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def test_inspection_catches_a_wrong_answer(volume, tmp_path):
    copy = _copy(volume, tmp_path)
    money = next(i for i, a in enumerate(answers(copy)) if a["kind"] == "money")
    _edit(copy / "hidden/answers.json", lambda v: v[money].update(answer=v[money]["answer"] + 1))
    assert len(longform.inspect(copy)) == 1


def test_inspection_catches_leaks(volume, tmp_path):
    copy = _copy(volume, tmp_path)
    _edit(copy / "input/questions.json", lambda v: v[0].update(distance=10))
    (copy / "input/answers.json").write_text("[]", encoding="utf-8")
    assert len(longform.inspect(copy)) == 2


def test_inspection_catches_changed_text(volume, tmp_path):
    copy = _copy(volume, tmp_path)
    evidence = next(a for a in answers(copy) if a["kind"] == "money")["evidence"][-1]
    path = copy / f"input/chapters/{evidence['chapter']:04d}.txt"
    path.write_text(path.read_text(encoding="utf-8").replace(evidence["quote"], ""), encoding="utf-8")
    assert longform.inspect(copy)


def test_perfect_answers_score_full(volume):
    result = longform.score(volume, {a["id"]: a["answer"] for a in answers(volume)})
    assert result["answerable"]["accuracy"] == 1.0
    assert result["expected_unknown"]["correct"] == result["expected_unknown"]["questions"] > 0
    assert result["failures"] == []


def test_always_answering_unknown_scores_nothing(volume):
    """预期未知题不能抬高可答题的正确率。"""
    result = longform.score(volume, {a["id"]: "未知" for a in answers(volume)})
    assert result["answerable"]["accuracy"] == 0.0
    assert result["answerable"]["missed"] == result["answerable"]["questions"]


def test_matched_questions_compare_the_same_facts(tmp_path):
    longform.write(longform.generate(1, characters=60), tmp_path / "v", seed=1)
    made = answers(tmp_path / "v")
    far = {a["id"]: a["answer"] if a["distance"] < 300 else "不知道" for a in made}
    result = longform.score(tmp_path / "v", far)
    assert len({t["questions"] for t in result["matched"].values()}) == 1
    assert [result["matched"][d]["accuracy"] for d in ("10", "100", "300")] == [1.0, 1.0, 0.0]
    assert result["by_feature"]["several_evidence"]["questions"] > 0
    assert result["by_feature"]["misleading_restatement"]["questions"] > 0


def test_required_evidence_is_marked(volume):
    for answer in answers(volume):
        required = [e["required"] for e in answer["evidence"]]
        expected = {"money": 3, "secret": 2, "item": 1, "promise": 1, "unrecorded": 0}[answer["kind"]]
        assert sum(required) == expected
        assert answer["first_chapter"] == answer["evidence"][0]["chapter"]


def test_failures_are_told_apart(volume):
    by_kind = {}
    for answer in answers(volume):
        by_kind.setdefault(answer["kind"], answer)
    responses = {
        by_kind["money"]["id"]: by_kind["money"]["answer"] + 10,
        by_kind["item"]["id"]: "未知",
        by_kind["unrecorded"]["id"]: "1234",
        by_kind["promise"]["id"]: by_kind["promise"]["answer"] + "。",
        by_kind["secret"]["id"]: "、".join(reversed(by_kind["secret"]["answer"])),
    }
    result = longform.score(volume, responses)
    total = result["answerable"]
    assert [total[k] for k in ("correct", "wrong", "missed")] == [2, 1, 1]
    assert total["unanswered"] == total["questions"] - 4
    assert result["expected_unknown"]["invented"] == 1


@pytest.mark.parametrize(
    ("expected", "given", "result"),
    [
        (320, "320元", "correct"),
        (320, "３２０", "correct"),
        (320, "大约320", "wrong"),
        (1320, "1,320", "correct"),
        ("五金店的王明", "王明", "wrong"),
        (["甲一", "乙二"], "乙二，甲一", "correct"),
        (["甲一", "乙二"], "甲一", "wrong"),
        ("未知", "未知。", "correct"),
        (320, "  ", "unanswered"),
    ],
)
def test_judging(expected, given, result):
    assert longform._judge(expected, given) == result


def test_answers_to_unknown_questions_are_refused(volume):
    with pytest.raises(InvalidInput):
        longform.score(volume, {"q9999": "1"})


def test_existing_output_is_not_overwritten(volume):
    with pytest.raises(Conflict):
        longform.write(longform.generate(5, chapters=40, characters=400), volume, seed=5)


def test_small_volume_passes_the_whole_exercise(volume, tmp_path):
    result = capacity.exercise(volume, tmp_path)
    assert [c for c in result["checks"] if not c["passed"]] == []
    assert len(result["checks"]) == 12
