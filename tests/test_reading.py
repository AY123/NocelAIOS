"""文学盲读：默认不做，只作观察时不影响任何一步，回传要先开审稿意见。"""

import pytest
from plan_helpers import QUIET, adopt, put, tell
from run_helpers import allow
from test_writing import FIXED, packed
from vetting_helpers import draft, following, move

from nocelaios import reading, run, vetting, writing
from nocelaios.errors import InvalidInput, NotFound, Paused, StaleSource

TEXT = f"陶宁把灯关了。\n{QUIET}"
SAID = "【停在】陶宁把灯关了。\n【因为】不知道是哪一盏灯\n【惦记】没有\n【别动】“街上的人来来往往”\n【想说】开头可以慢一点"
CALM = SAID.replace("陶宁把灯关了。", "没有").replace("开头可以慢一点", "不用改")


@pytest.fixture
def book(library):
    return tell(library)


def opened(library, text=TEXT, opinions=True):
    """开了审稿意见的一项创作，已选定一稿。"""
    work = writing.start(library, _package(library), "c6", opinions=opinions)
    writing.record(library, following(library, work), f"【正文】\n{text}", FIXED)
    writing.settle(library, work)
    return work


def _package(library):
    return packed(library, goal="写他们不再提那封信。", rules=["不能下雨"])


# ---- 只给读者看得到的文字 ----


def test_the_reader_sees_only_the_story(book):
    adopt(book, put("a", "line", "最后才说开信里写了什么", due=[9, 12]))
    work = opened(book)
    sent = reading.material(book, work, "d1")
    assert (
        sent.index("陶宁在铺子里记账。") < sent.index("雨伞还靠在林岑门后。") < sent.index("陶宁把灯关了。")
    )
    for hidden in ("不再提那封信", "不能下雨", "最后才说开", "c5", "d1", "tao"):
        assert hidden not in sent.replace("新的一段里逐字复制", ""), hidden


def test_what_readers_cannot_see_yet_is_left_out(book):
    said = [("街上起了风。", ["reader"]), ("风是伏笔。", ["tao"])]
    records = [{"id": f"p{n}", "text": t, "visible_to": who} for n, (t, who) in enumerate(said, 1)]
    revision = {"id": "r1", "parent": None, "records": records}
    bundle = {"book_id": "b", "scene_id": "c5b", "revisions": [revision], "active_revision": "r1"}
    book.import_scene(bundle, 5)
    work = writing.start(book, packed(book, through="c5b"), "c6")
    writing.give(book, work, TEXT, "现成的稿子")
    sent = reading.material(book, work, "d1")
    assert "街上起了风。" in sent and "风是伏笔" not in sent


def test_the_nearest_text_is_kept_when_there_is_too_much(book, monkeypatch):
    monkeypatch.setattr(reading, "ROOM", 40)
    sent = reading.material(book, opened(book), "d1")
    assert "雨伞还靠在林岑门后。" in sent and "陶宁在铺子里记账。" not in sent


def test_earlier_scenes_of_the_chapter_come_first(book):
    first = draft(book, "他们约好了时间。", chapter=6)
    second = draft(book, TEXT, scene="c6b", after=first, chapter=6)
    sent = reading.material(book, second, "d1")
    assert sent.index("雨伞还靠在林岑门后。") < sent.index("他们约好了时间。") < sent.index("陶宁把灯关了。")


# ---- 仅观察 ----


def everything(library, work, vet):
    """创作和核验的下一步，以及要发出的全部文字。"""
    now = following(library, work)
    return (
        *(now, writing.load(library, work).chosen, move(library, vet)),
        *(vetting.brief(library, move(library, vet)), vetting.show(library, vet)),
    )


def test_an_observation_changes_nothing_else(book, fake):
    allow(book)
    work = opened(book)
    vet = vetting.start(book, work)
    before = everything(book, work, vet)
    steps = writing.load(book, work).steps
    fake.replies(SAID)
    seen = run.read(book, work)
    assert (seen["stop"], seen["keep"], seen["told"]) == ("陶宁把灯关了。", "街上的人来来往往", False)
    assert everything(book, work, vet) == before and writing.load(book, work).steps == steps
    writing.note(book, work, "author", "wilson", "写短一点。")
    sent = writing.brief(book, following(book, work))
    assert "不知道是哪一盏灯" not in sent and "开头可以慢一点" not in sent, "以后的提示也不带"
    assert run.read(book, work, draft="d1")["step"]["reused"] and len(fake.calls) == 1
    assert [r["draft"] for r in reading.show(book, work)] == ["d1"]
    assert book.verify()["ok"]


# ---- 回传 ----


def test_a_report_reaches_the_writer_who_may_keep_the_draft(book, fake):
    allow(book)
    work = opened(book)
    fake.replies(SAID)
    assert run.read(book, work, report=True)["told"]
    now = following(book, work)
    sent = writing.brief(book, now)
    assert "审稿意见，可以不采纳" in sent and "停在：陶宁把灯关了。" in sent
    writing.record(book, now, "【留用】d1", FIXED)
    writing.settle(book, work)
    assert run.read(book, work, report=True)["told"]
    assert following(book, work)["do"] == "done", "同一次盲读只回传一次"


def test_a_reader_with_nothing_to_say_does_not_bother_the_writer(book, fake):
    allow(book)
    work = opened(book)
    fake.replies(CALM)
    assert not run.read(book, work, report=True)["told"]
    assert following(book, work)["do"] == "done"


def test_a_report_needs_opinions_switched_on(book, fake):
    allow(book)
    work = opened(book, opinions=False)
    with pytest.raises(InvalidInput, match="没有开审稿意见"):
        run.read(book, work, report=True)
    assert fake.calls == [], "先核对再调用"
    fake.replies(SAID)
    seen = run.read(book, work)
    with pytest.raises(InvalidInput, match="没有开审稿意见"):
        reading.report(book, seen["reading"])


# ---- 回件 ----


@pytest.mark.parametrize(
    "text",
    [
        "读得很顺。",
        SAID.replace("【惦记】没有\n", ""),
        SAID.replace("【惦记】没有", "【惦记】"),
        SAID.replace("陶宁把灯关了。", "陶宁把门关了。"),
        SAID.replace("“街上的人来来往往”", "街上没有人"),
        f"{SAID}\n【想说】还有一件",
    ],
)
def test_a_reply_that_breaks_the_form_is_not_kept(book, fake, text):
    allow(book)
    work = opened(book)
    fake.replies(text)
    with pytest.raises(Paused) as stopped:
        run.read(book, work)
    assert stopped.value.details["outcome"] == "unusable" and reading.show(book, work) == []


def test_which_draft_must_be_clear(book):
    work = writing.start(book, _package(book), "c6")
    with pytest.raises(InvalidInput, match="读哪一稿"):
        run.read(book, work)
    with pytest.raises(NotFound):
        reading.material(book, work, "d3")
    writing.give(book, work, TEXT, "现成的稿子")
    adopt(book, put("r", "rule", "不写雨", source="author", approval="不写雨"))
    with pytest.raises(StaleSource):
        reading.material(book, work, "d1")
