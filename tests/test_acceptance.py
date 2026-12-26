"""docs/06 的 T01～T20，以及验收本身能不能抓到错误。"""

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from nocelaios import materials
from nocelaios.bench import acceptance
from nocelaios.library import Library

ROOT = Path(__file__).resolve().parents[1]
IDS = [f"T{n:02d}" for n in range(1, 21)] + ["边界"]


@pytest.mark.parametrize("case_id", IDS)
def test_case(case_id):
    result = acceptance.run_case(case_id)
    assert result.checks
    assert [c for c in result.checks if not c.passed] == []


def test_run_all_covers_every_case_once():
    assert [r.id for r in acceptance.run_all()] == IDS


def test_samples_match_the_document():
    text = (ROOT / "docs/06-first-slice.md").read_text(encoding="utf-8")
    documented = [json.loads(block) for block in re.findall(r"~~~json\n(.*?)~~~", text, re.S)]
    names = ("campus-photo.json", "campus-photo-annotations.json", "campus-photo-extension.json")
    folder = ROOT / "src/nocelaios/bench/samples"
    assert documented == [json.loads((folder / name).read_text(encoding="utf-8")) for name in names]


def test_product_code_does_not_know_the_sample():
    for path in (ROOT / "src/nocelaios").glob("*.py"):
        assert not re.search(
            r"林岑|陶宁|摄影师|campus|booking|['\"](lin|tao)['\"]", path.read_text(encoding="utf-8")
        ), path


def _failing(case_ids):
    return {case_id for case_id in case_ids if not acceptance.run_case(case_id).passed}


def test_detects_leaked_visibility(monkeypatch):
    original = Library._load

    def leaky(self, *key):
        revision = original(self, *key)
        if revision is None:
            return None
        everyone = frozenset().union(*(r.visible_to for r in revision.records))
        return replace(revision, records=tuple(replace(r, visible_to=everyone) for r in revision.records))

    monkeypatch.setattr(Library, "_load", leaky)
    assert _failing(["T04", "T14", "T17"]) == {"T04", "T14", "T17"}


def test_detects_reuse_of_stale_handoffs(monkeypatch):
    monkeypatch.setattr(materials, "check_handoff", lambda *a, **k: {"usable": True, "reasons": []})
    stale = ["T03", "T04", "T05", "T12", "T17", "T18", "T20", "边界"]
    assert _failing(stale) == set(stale)


def test_detects_reuse_of_stale_quotes(monkeypatch):
    monkeypatch.setattr(materials, "_stale", lambda item, current: None)
    assert _failing(["T06", "T13", "T20"]) == {"T06", "T13", "T20"}


def test_detects_picking_the_first_occurrence(monkeypatch):
    monkeypatch.setattr(
        materials,
        "locate",
        lambda text, quote, span=None: (text.index(quote), text.index(quote) + len(quote)),
    )
    assert _failing(["T07"]) == {"T07"}


def test_dual_inputs_keep_backstage_separate(tmp_path):
    acceptance.write_dual_inputs(tmp_path)
    folders = sorted(p.name for p in tmp_path.iterdir())
    assert folders == ["r1-lin", "r1-tao", "r2-lin", "r2-tao"]
    for folder in tmp_path.iterdir():
        for path in (folder / "character").iterdir():
            assert not re.search(
                r"s\d|r\d|visible_to|reader|confirmed|requested", path.read_text(encoding="utf-8")
            )
        assert json.loads((folder / "backstage/audit.json").read_text(encoding="utf-8"))["selected"]
    same = [(tmp_path / f"{r}-tao/character/direct.txt").read_bytes() for r in ("r1", "r2")]
    assert same[0] == same[1]
