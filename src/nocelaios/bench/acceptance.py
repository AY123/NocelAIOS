"""N01 验收：逐项执行 docs/06 的 T01～T20。

预期值依据 docs/06 人工写成，不由被测程序算出。样例三份 JSON 与该文档逐字一致。
每一项在独立的临时书稿库中运行，结束时核对原始修订没有被改动。
"""

from __future__ import annotations

import json
import socket
import tempfile
from collections.abc import Callable, Mapping
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field
from importlib.resources import files
from pathlib import Path
from typing import Any
from unittest import mock

from ..errors import CrossBook, NocelError, StaleSource
from ..library import Library
from ..materials import (
    Handoff,
    Request,
    check_handoff,
    compile_handoff,
    load,
    render,
    require_usable,
    write_outputs,
)

Json = dict[str, Any]

# 用于 T09 的另一套姓名和编号。编号顺序故意打乱，防止程序按编号排序。
RENAMED = {
    "names": {"林岑": "顾遥", "陶宁": "贺川", "摄影师": "灯光师", "实习班": "夜校班"},
    "ids": {
        "campus-photo": "night-school",
        "booking": "sc-44",
        "next-order": "sc-02",
        "lin": "u17",
        "tao": "a03",
        "photographer": "x9",
        **{"s1": "z1", "s2": "a9", "s3": "m5", "s4": "b2", "s5": "q7", "s6": "c0"},
        **{"r1": "v-old", "r2": "v-mid", "r3": "k3", "r4": "k1", "r5": "k2", "r6": "k0", "r7": "k9"},
    },
}

GOAL = "与陶宁商量下次怎样确认各班时间"
NEUTRAL_GOAL = "商量下次怎样确认各班时间"

S1 = "陶宁在群里说，夜班名单明天才到，先别替我们定早场。"
S2_R1 = "林岑私下回复摄影师，实习班早场我替他们定了。"
S2_R2 = "林岑私下回复摄影师，实习班还没定，请先空着。"
S3 = "摄影师在群里把实习班列进了早场，后来改到傍晚，陶宁确认了新时间。"
S4 = "陶宁在私人备忘录里写，下次先拿到排班再答复。"
S5 = "陶宁在群里说，别催林岑了，实习班这边我来解释。"
S6_R3 = "陶宁私信林岑，下次实习班的时间别替我答复。"
S6_R5 = "陶宁私信林岑，下次实习班的时间你可以替我答复。"
S6_R6 = "摄影师私信林岑，下次实习班的时间别替我答复。"


def _read(name: str) -> Any:
    return json.loads((files(__package__) / "samples" / name).read_text(encoding="utf-8"))


@dataclass
class Check:
    name: str
    expected: Any
    actual: Any

    @property
    def passed(self) -> bool:
        return bool(self.expected == self.actual)


@dataclass
class CaseResult:
    id: str
    title: str
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(check.passed for check in self.checks)

    def as_dict(self) -> Json:
        return {
            "id": self.id,
            "title": self.title,
            "passed": self.passed,
            "checks": [
                {"name": c.name, "passed": c.passed, "expected": c.expected, "actual": c.actual}
                for c in self.checks
            ],
        }


class Sample:
    """一套公开样例。renaming 给出时，姓名和全部编号一并替换，对应关系不变。"""

    def __init__(self, renaming: Mapping[str, Mapping[str, str]] | None = None) -> None:
        self._names = dict(renaming["names"]) if renaming else {}
        self._ids = dict(renaming["ids"]) if renaming else {}
        self.bundle: Json = self(_read("campus-photo.json"))
        self.bundle["revisions"] += self._extended()
        self.annotations: list[Json] = [
            self._bind(item, item["revision"]) for item in _read("campus-photo-annotations.json")
        ]
        extension = _read("campus-photo-extension.json")
        held = next(
            a for a in _read("campus-photo-annotations.json") if a["revision"] == extension["base_revision"]
        )
        self.annotations += [self._bind(held, r) for r in extension["append"]]
        self.annotations += [self._bind(a, r) for a in extension["annotations"] for r in a["revisions"]]

    def __call__(self, value: Any) -> Any:
        """把按基准样例写成的内容换成本套姓名和编号。"""
        if isinstance(value, str):
            if value in self._ids:
                return self._ids[value]
            for old, new in self._names.items():
                value = value.replace(old, new)
            return value
        if isinstance(value, (list, tuple)):
            return [self(item) for item in value]
        if isinstance(value, dict):
            return {key: self(item) for key, item in value.items()}
        return value

    def _extended(self) -> list[Json]:
        extension = _read("campus-photo-extension.json")
        base = next(
            r for r in _read("campus-photo.json")["revisions"] if r["id"] == extension["base_revision"]
        )
        built = []
        for revision_id, names in extension["append"].items():
            records = deepcopy(base["records"]) + [deepcopy(extension["records"][name]) for name in names]
            built.append({"id": revision_id, "parent": base["id"], "records": records})
        return list(self(built))

    def _bind(self, item: Json, revision: str) -> Json:
        bound = {k: v for k, v in item.items() if k not in {"revision", "revisions"}}
        return dict(self({"book": "campus-photo", "scene": "booking", "revision": revision, **bound}))

    def annotations_of(self, *revisions: str) -> list[Json]:
        wanted = {self(r) for r in revisions}
        return [a for a in self.annotations if a["revision"] in wanted]

    def derive(self, base: str, new: str, change: Callable[[list[Json]], None]) -> Json:
        """从已有修订复制出一个新修订，改动后作为新内容返回。"""
        source = next(r for r in self.bundle["revisions"] if r["id"] == self(base))
        records = deepcopy(source["records"])
        change(records)
        return {"id": self(new), "parent": source["id"], "records": records}


class Bench:
    """一项验收的运行环境，记录每个检查点的预期与实际。"""

    def __init__(self, sample: Sample, directory: Path) -> None:
        self.s = sample
        self.library = Library.create(directory / "acceptance.sqlite")
        self.library.import_scene(sample.bundle, 1)
        self.originals = deepcopy(sample.bundle["revisions"])
        self.checks: list[Check] = []

    def expect(self, name: str, expected: Any, actual: Any) -> None:
        """expected 用基准样例的姓名和编号书写，自动换成当前这套。"""
        self.checks.append(Check(name, self.s(expected), json.loads(json.dumps(actual))))

    def add(self, revision: Json) -> None:
        self.library.import_scene({**self.s.bundle, "revisions": [revision]}, 1)
        self.originals.append(deepcopy(revision))

    def activate(self, revision: str) -> None:
        self.library.activate(self.s("campus-photo"), self.s("booking"), self.s(revision))

    def request(self, viewpoint: str = "lin", **options: Any) -> Request:
        values: Json = {
            "book": self.s("campus-photo"),
            "scenes": [self.s("booking")],
            "viewpoint": self.s(viewpoint),
            "goal": self.s(NEUTRAL_GOAL),
            "next_scene": self.s("next-order"),
        }
        return Request(**{**values, **options})

    def compile(self, revision: str | None = None, viewpoint: str = "lin", **options: Any) -> Handoff:
        if revision is not None:
            self.activate(revision)
        return compile_handoff(self.library, self.request(viewpoint, **options))

    def reasons(self, handoff: Handoff, request: Request | None = None) -> list[str]:
        """经由写作前的唯一取用入口判断。能用时返回空列表。"""
        try:
            require_usable(self.library, handoff.id, request)
        except StaleSource as error:
            return [reason["kind"] for reason in error.details["reasons"]]
        return []

    def check_originals(self) -> None:
        intact = True
        for item in self.originals:
            stored = self.library.revision(self.s("campus-photo"), self.s("booking"), item["id"])
            found = [
                {"id": r.id, "visible_to": sorted(r.visible_to), "text": stored.text_of(r)}
                for r in stored.records
            ]
            wanted = [{**r, "visible_to": sorted(r["visible_to"])} for r in item["records"]]
            intact = intact and found == wanted and stored.parent == item["parent"]
        self.expect("原始修订未被改动", True, intact and self.library.verify()["ok"])


def texts(handoff: Handoff) -> list[str]:
    """直接阅读材料里的全部原文，按原序。"""
    return [text for group in handoff.direct["originals"] for text in group]


def handoff_texts(handoff: Handoff) -> list[str]:
    """写作交接里的全部原文，按原序。"""
    found = [text for group in handoff.writing["earlier"] for text in group]
    return found if handoff.writing["latest"] is None else [*found, handoff.writing["latest"]]


def visible_output(handoff: Handoff) -> str:
    """人物材料的全部字节，含两种格式。"""
    materials = (handoff.direct, handoff.writing)
    return "\n".join([json.dumps(m, ensure_ascii=False) for m in materials] + [render(m) for m in materials])


def marks(handoff: Handoff) -> list[tuple[str, str, str | None]]:
    return [(a["record"], a["status"], a["attribution"]) for a in handoff.audit["annotations"]]


# ---- T01～T20 ----


def t01(b: Bench) -> None:
    result = b.compile("r1", annotations=b.s.annotations_of("r1"))
    b.expect("林岑可见原文", [S1, S2_R1, S3], texts(result))
    b.expect("两份材料原文一致", texts(result), handoff_texts(result))
    located = result.audit["annotations"][0]
    b.expect(
        "定位到声称代定的原句",
        ["r1", "s2", "located", [10, 21]],
        [located[k] for k in ("revision", "record", "status", "span")],
    )
    b.expect("代定标签未被当作事实", False, located["action_verified"])
    b.expect("人物材料不含动作标签", False, "confirmed_for_class" in visible_output(result))


def t02(b: Bench) -> None:
    first, second = b.compile("r1"), b.compile("r2")
    b.expect("私聊改为请求留空，群内通知和傍晚确认仍在", [S1, S2_R2, S3], texts(second))
    b.expect("写作交接同步变化", [S1, S2_R2, S3], handoff_texts(second))
    b.expect(
        "两份材料都有实质变化", [True, True], [first.direct != second.direct, first.writing != second.writing]
    )


def t03(b: Bench) -> None:
    old = b.compile("r1")
    b.activate("r2")
    b.expect("拒绝旧交接，指出来源已变", ["revision_changed"], b.reasons(old))
    b.expect("历史交接仍可读", [S1, S2_R1, S3], texts(load(b.library, old.id)))
    revision = b.library.revision(b.s("campus-photo"), b.s("booking"), b.s("r1"))
    b.expect("历史 r1 仍可读", "\n".join([S1, S2_R1, S3, S4]), revision.text)


def t04(b: Bench) -> None:
    lin = b.compile("r2")
    tao = b.compile(viewpoint="tao")
    again = b.compile()
    b.expect("陶宁可见本人备忘录，看不到林岑私聊", [S1, S3, S4], texts(tao))
    b.expect("陶宁的写作交接同样隔离", [S1, S3, S4], handoff_texts(tao))
    b.expect(
        "切回林岑后与原来相同", [lin.id, lin.direct, lin.writing], [again.id, again.direct, again.writing]
    )
    b.expect("林岑的交接不能给陶宁用", ["viewpoint_differs"], b.reasons(lin, b.request("tao")))


def t05(b: Bench) -> None:
    other = deepcopy(b.s.bundle)
    other["book_id"] = "another-book"
    b.library.import_scene(other, 1)
    old = b.compile("r2")
    annotation = b.s.annotations_of("r2")
    try:
        b.compile(book="another-book", annotations=annotation)
        outcome = "accepted"
    except CrossBook as error:
        outcome = error.code
    b.expect("拒绝引用另一本书的原句", "cross_book", outcome)
    b.expect("拒绝把交接用于另一本书", True, "book_differs" in b.reasons(old, b.request(book="another-book")))
    b.expect(
        "本书自己的引用不受影响", [("s2", "located", "pending")], marks(b.compile(annotations=annotation))
    )


def t06(b: Bench) -> None:
    def remove(records: list[Json]) -> None:
        del records[1]

    def rewrite(records: list[Json]) -> None:
        records[1]["text"] = b.s("林岑私下回复摄影师，这件事晚点再说。")

    for new, name, change, status in (
        ("r6", "删除 s2", remove, "record_missing"),
        ("r7", "改写 s2", rewrite, "quote_not_found"),
    ):
        b.add(b.s.derive("r2", new, change))
        bound = b.s.annotations_of("r2")
        stale = b.compile(new, annotations=bound)
        rebound = b.compile(annotations=[{**bound[0], "revision": b.s(new)}])
        b.expect(f"{name}后原标注失效", [("s2", "stale", "pending")], marks(stale))
        b.expect(f"{name}后重新绑定也找不到依据", [("s2", status, "pending")], marks(rebound))
        b.expect(f"{name}后返回待核", ["annotation"], [p["kind"] for p in rebound.audit["pending"]])
        b.expect(f"{name}后动作仍未核实", False, rebound.audit["annotations"][0]["action_verified"])


def t07(b: Bench) -> None:
    def repeat(records: list[Json]) -> None:
        records[1]["text"] = b.s("林岑私下回复摄影师，请先空着，真的请先空着。")

    b.add(b.s.derive("r2", "r7", repeat))
    bound = {**b.s.annotations_of("r2")[0], "revision": b.s("r7"), "quote": "请先空着"}
    vague = b.compile("r7", annotations=[bound]).audit["annotations"][0]
    b.expect(
        "没有位置时报告歧义并列出全部位置",
        ["ambiguous", None, [[10, 14], [17, 21]]],
        [vague["status"], vague["span"], vague.get("candidates")],
    )
    exact = b.compile(annotations=[{**bound, "span": [17, 21]}]).audit["annotations"][0]
    b.expect("给出位置后可以定位", ["located", [17, 21]], [exact["status"], exact["span"]])
    wrong = b.compile(annotations=[{**bound, "span": [16, 20]}]).audit["annotations"][0]
    b.expect("位置错误时不改用别处", ["quote_not_found", None], [wrong["status"], wrong["span"]])


def t08(b: Bench) -> None:
    def history() -> Json:
        return b.library.history(b.s("campus-photo"), b.s("booking"))

    annotations = b.s.annotations_of("r2")
    first = b.compile("r2", annotations=annotations)
    before = history()
    with mock.patch.object(socket, "socket", side_effect=AssertionError("不应联网")) as network:
        second = b.compile(annotations=annotations)
    b.expect("可见内容相同", [first.direct, first.writing], [second.direct, second.writing])
    b.expect("来源映射相同", [first.id, first.audit], [second.id, second.audit])
    b.expect("没有新增修订或切换", before, history())
    b.expect("没有联网或调用模型", 0, network.call_count)


def t10(b: Bench) -> None:
    before = b.compile("r2")
    b.library.add_proposal(b.s("campus-photo"), "future-1", "plan", b.s("陶宁同意林岑下一次代订。"))
    after = b.compile()
    b.expect("林岑可见历史不变", [S1, S2_R2, S3], texts(after))
    b.expect(
        "材料与依据均不变",
        [before.id, before.direct, before.writing],
        [after.id, after.direct, after.writing],
    )
    b.expect("人物材料不含未采纳方案", False, b.s("同意林岑下一次代订") in visible_output(after))


def t11(b: Bench) -> None:
    result = b.compile("r3", annotations=b.s.annotations_of("r3"), speakers=_speakers(b, "r3"))
    b.expect("林岑可见原文", [S1, S2_R2, S3, S5, S6_R3], texts(result))
    b.expect(
        "公开解释和私下拒绝各有出处",
        [("s2", "located", "matches"), ("s5", "located", "matches"), ("s6", "located", "matches")],
        marks(result),
    )
    b.expect("动作标签均未当作事实", [False] * 3, [a["action_verified"] for a in result.audit["annotations"]])
    b.expect(
        "人物材料只有目标和原文",
        [["goal", "originals"], ["earlier", "goal", "latest"]],
        [sorted(result.direct), sorted(result.writing)],
    )


def t12(b: Bench) -> None:
    old = b.compile("r3")
    new = b.compile("r4")
    b.expect("公开支持仍在，代答意见无记录", [S1, S2_R2, S3, S5], texts(new))
    b.expect("旧交接被拒绝", ["revision_changed"], b.reasons(old))
    b.expect("旧记录仍能单独查阅", S6_R3, _record(b, "r3", "s6"))


def t13(b: Bench) -> None:
    b.activate("r4")
    quote = next(a for a in b.s.annotations_of("r3") if a["record"] == b.s("s6"))
    result = b.compile("r5", annotations=[quote, {**quote, "revision": b.s("r5")}])
    b.expect(
        "旧引文不能借同编号重用",
        [("s6", "stale", "pending"), ("s6", "quote_not_found", "pending")],
        marks(result),
    )
    b.expect("只多出一次限定代答的原句", [S1, S2_R2, S3, S5, S6_R5], texts(result))
    allowed = next(a for a in b.s.annotations_of("r5") if a["record"] == b.s("s6"))
    check = b.compile(annotations=[allowed]).audit["annotations"][0]
    b.expect(
        "新引文可定位，但不确认已经答复", ["located", False], [check["status"], check["action_verified"]]
    )


def t14(b: Bench) -> None:
    results = [b.compile(r, "photographer", annotations=b.s.annotations_of(r)) for r in ("r3", "r4", "r5")]
    b.expect("摄影师三版可见原文", [[S1, S2_R2, S3, S5]] * 3, [texts(r) for r in results])
    b.expect("两份可见输出逐字节相同", 1, len({visible_output(r) for r in results}))
    leaked = [
        word
        for word in ("私信", "替我答复", "s6", "r3", "r4", "r5", "visible_to")
        if b.s(word) in visible_output(results[0])
    ]
    b.expect("没有私信、编号或版本提示", [], leaked)
    b.expect("版本留在后台", ["r3", "r4", "r5"], [r.audit["sources"][0]["revision"] for r in results])


def t15(b: Bench) -> None:
    def change(records: list[Json]) -> None:
        records[-1]["text"] = b.s(S6_R6)
        records[-1]["visible_to"] = b.s(["lin", "photographer", "reader"])

    b.add(b.s.derive("r3", "r6", change))
    quote = {**next(a for a in b.s.annotations_of("r3") if a["record"] == b.s("s6")), "revision": b.s("r6")}
    speakers = [{**s, "revision": b.s("r6")} for s in _speakers(b, "r3")]
    speakers[-1]["speaker"] = b.s("photographer")
    base = next(a for a in b.s.annotations_of("r3") if a["record"] == b.s("s6"))
    b.expect(
        "基准 r3 归属相符",
        [("s6", "located", "matches")],
        marks(b.compile("r3", annotations=[base], speakers=_speakers(b, "r3"))),
    )
    for name, actor, given, expected in (
        ("标为陶宁时归属不符", "tao", speakers, "mismatch"),
        ("标为摄影师时只证明说过", "photographer", speakers, "matches"),
        ("缺少说话人清单时待核", "tao", [], "pending"),
        ("沿用 r3 的清单时待核", "tao", _speakers(b, "r3"), "pending"),
    ):
        result = b.compile("r6", annotations=[{**quote, "actor": b.s(actor)}], speakers=given)
        b.expect(name, [("s6", "located", expected)], marks(result))
        b.expect(f"{name}，动作未核实", False, result.audit["annotations"][0]["action_verified"])


def t16(b: Bench) -> None:
    first = b.compile("r3")
    before = b.compile("r4")
    b.library.add_proposal(b.s("campus-photo"), "guess-1", "guess", "两人相恋。")
    after = b.compile()
    b.expect("可见历史没有多出恋情或授权", [S1, S2_R2, S3, S5], texts(after))
    b.expect("材料与依据均不变", before.id, after.id)
    b.expect(
        "猜测只留在方案区",
        [{"id": "guess-1", "kind": "guess", "text": "两人相恋。"}],
        b.library.proposals(b.s("campus-photo")),
    )
    again = b.compile("r3")
    b.expect(
        "切回 r3 按原证据复现",
        [first.id, first.direct, first.writing],
        [again.id, again.direct, again.writing],
    )


def t17(b: Bench) -> None:
    changed = "陶宁在私人备忘录里写，下次先问清楚人数再答复。"

    def change(records: list[Json]) -> None:
        records[3]["text"] = b.s(changed)

    b.add(b.s.derive("r2", "r7", change))
    before = {v: b.compile("r2", v) for v in ("lin", "tao", "reader")}
    after = {v: b.compile("r7", v) for v in ("lin", "tao", "reader")}
    b.expect(
        "林岑两份可见内容不变",
        [before["lin"].direct, before["lin"].writing],
        [after["lin"].direct, after["lin"].writing],
    )
    b.expect(
        "林岑的最近一段仍是 s3",
        [S3, "s3"],
        [after["lin"].writing["latest"], after["lin"].audit["latest"]["record"]],
    )
    b.expect(
        "陶宁和读者能看到变化", [changed, changed], [after[v].writing["latest"] for v in ("tao", "reader")]
    )
    b.expect(
        "原交接都不能直接当新版用",
        [["revision_changed"]] * 3,
        [b.reasons(before[v]) for v in ("lin", "tao", "reader")],
    )


def t18(b: Bench) -> None:
    lin, photographer = b.compile("r4"), b.compile("r4", "photographer")
    after = b.compile("r5")
    b.expect("原交接过期", ["revision_changed"], b.reasons(lin))
    b.expect("林岑材料多出 s6", [*texts(lin), S6_R5], texts(after))
    b.expect("摄影师可见内容不变", photographer.direct, b.compile(viewpoint="photographer").direct)
    b.expect(
        "旧交接记有当时查证的版本",
        [("booking", "r4")],
        [(s["scene"], s["revision"]) for s in lin.audit["sources"]],
    )
    reason = check_handoff(b.library, lin.id)["reasons"][0]
    b.expect(
        "后台指出新依据",
        ["r4", "r5", [{"record": "s6", "change": "added", "visible_to_viewpoint": True}]],
        [reason["from"], reason["to"], reason["records"]],
    )


def t19(b: Bench) -> None:
    wrong = {**b.s.annotations_of("r2")[0], "action": "confirmed_for_class"}
    result = b.compile("r2", annotations=[wrong], speakers=_speakers(b, "r2"))
    b.expect(
        "位置和说话人匹配，标签不作已核事实",
        ["located", "matches", False],
        [result.audit["annotations"][0][k] for k in ("status", "attribution", "action_verified")],
    )
    b.expect(
        "两份材料均保留请求留空的原句",
        [True, True],
        [b.s(S2_R2) in texts(result), b.s(S2_R2) in handoff_texts(result)],
    )
    b.expect("错误标签没有泄漏", False, "confirmed_for_class" in visible_output(result))


def t20(b: Bench) -> None:
    identity = {
        **{
            "book": b.s("campus-photo"),
            "scene": b.s("booking"),
            "revision": b.s("r2"),
            "character": b.s("lin"),
        },
        **{"text": b.s("林岑，男，召集人"), "source": "作者设定", "visible_to": b.s(["lin", "reader"])},
    }
    bare = b.compile("r2")
    b.expect("未提供时不补身份", [False, False], ["identities" in bare.direct, "identities" in bare.writing])
    given = b.compile(identities=[identity])
    b.expect(
        "提供后两份材料同时更新",
        [["林岑，男，召集人"]] * 2,
        [given.direct.get("identities"), given.writing.get("identities")],
    )
    b.expect("原文没有因此改变", texts(bare), texts(given))
    b.expect(
        "后台保留来源",
        [("lin", "作者设定", "used")],
        [(i["character"], i["source"], i["status"]) for i in given.audit["identities"]],
    )
    removed = b.compile()
    b.expect(
        "删除后不从先前结果恢复",
        [bare.id, bare.direct, bare.writing],
        [removed.id, removed.direct, removed.writing],
    )
    b.expect("带身份的旧交接不再可用", ["identities_differs"], b.reasons(given, b.request()))
    for name, change, status in (
        ("该视角不可见的身份", {"visible_to": b.s(["tao"])}, "not_visible"),
        ("绑定旧修订的身份", {"revision": b.s("r1")}, "stale"),
        ("没有来源的身份", {"source": ""}, "no_source"),
    ):
        result = b.compile(identities=[{**identity, **change}])
        b.expect(
            f"{name}不采用",
            [status, bare.direct, bare.writing],
            [result.audit["identities"][0]["status"], result.direct, result.writing],
        )


def _speakers(b: Bench, revision: str) -> list[Json]:
    """单独提供的说话人清单，按 docs/06 的正文人工列出。"""
    spoken = {"s2": "lin", "s5": "tao", "s6": "tao"}
    revision_id = b.s(revision)
    records = next(r["records"] for r in b.s.bundle["revisions"] if r["id"] == revision_id)
    present = {r["id"] for r in records}
    where = {"book": b.s("campus-photo"), "scene": b.s("booking"), "revision": revision_id}
    return [
        {**where, "record": b.s(record), "speaker": b.s(speaker), "source": "测试清单"}
        for record, speaker in spoken.items()
        if b.s(record) in present
    ]


def _record(b: Bench, revision: str, record: str) -> str | None:
    stored = b.library.revision(b.s("campus-photo"), b.s("booking"), b.s(revision))
    found = stored.record(b.s(record))
    return stored.text_of(found) if found else None


def boundary(b: Bench) -> None:
    """docs/06 的完成边界：两版两视角的双输入，以及只留最后一条的反例。"""
    lin1, tao1 = b.compile("r1"), b.compile("r1", "tao")
    lin2, tao2 = b.compile("r2"), b.compile("r2", "tao")
    b.expect(
        "只留最后一条时两版没有差别，会丢掉 s2 的变化", True, lin1.writing["latest"] == lin2.writing["latest"]
    )
    b.expect("完整材料能看出 s2 的变化", True, lin1.writing != lin2.writing)
    b.expect("两版陶宁可见原文相同", tao1.direct, tao2.direct)
    b.expect("陶宁的旧交接仍须失效", ["revision_changed"], b.reasons(tao1))


CASES: dict[str, tuple[str, Callable[[Bench], None]]] = {
    "T01": ("r1 的林岑视角能定位代定原句，不判定班级已同意", t01),
    "T02": ("切到 r2 后私聊改为请求留空", t02),
    "T03": ("r2 下拒绝 r1 的交接，历史可读", t03),
    "T04": ("换成陶宁视角再切回，材料不串用", t04),
    "T05": ("拒绝跨书引用", t05),
    "T06": ("删除或改写 s2 后依据不足，返回待核", t06),
    "T07": ("重复引文没有位置时报告歧义", t07),
    "T08": ("相同输入可复现，不新增修订，不调用模型", t08),
    "T10": ("未采纳的未来方案不改变既成事实", t10),
    "T11": ("r3 同时定位公开解释与私下拒绝", t11),
    "T12": ("r3 换到 r4，代答意见回到未知", t12),
    "T13": ("r4 换到 r5，旧引文不可借同编号重用", t13),
    "T14": ("摄影师三版材料一致，不泄露私信", t14),
    "T15": ("换掉说话人后不能沿用旧归属", t15),
    "T16": ("未采纳的猜测不进入已发生事实", t16),
    "T17": ("只改备忘录，按视角呈现变化，旧交接一律失效", t17),
    "T18": ("新增私信后旧的无答复交接过期", t18),
    "T19": ("错误的动作标签不作事实，也不泄漏", t19),
    "T20": ("身份只来自明确提供的记录", t20),
    "边界": ("双输入对照与只留最后一条的反例", boundary),
}


def run_case(case_id: str, sample: Sample | None = None) -> CaseResult:
    if case_id == "T09":
        return _renamed()
    title, action = CASES[case_id]
    with ExitStack() as stack:
        directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        bench = Bench(sample or Sample(), directory)
        stack.callback(bench.library.close)
        try:
            action(bench)
            bench.check_originals()
        except NocelError as error:
            bench.checks.append(Check("运行中没有意外拒绝", None, error.as_dict()))
    return CaseResult(case_id, title, bench.checks)


def _renamed() -> CaseResult:
    """用另一套姓名、书号和记录号重跑其余各项。"""
    result = CaseResult("T09", "更换姓名、书号和记录号后，全部规则仍成立")
    sample = Sample(RENAMED)
    old = [name for name in RENAMED["names"] if name in json.dumps(sample.bundle, ensure_ascii=False)]
    result.checks.append(Check("样例中已没有原来的姓名", [], old))
    for case_id in CASES:
        inner = run_case(case_id, sample)
        failed = [check.name for check in inner.checks if not check.passed]
        result.checks.append(Check(f"{case_id} 换名后重跑", [], failed))
    return result


def run_all() -> list[CaseResult]:
    order = sorted([*(c for c in CASES if c.startswith("T")), "T09"]) + ["边界"]
    return [run_case(case_id) for case_id in order]


def report(results: list[CaseResult]) -> str:
    lines = ["| 编号 | 内容 | 检查点 | 结果 |", "| --- | --- | --- | --- |"]
    for result in results:
        good = sum(check.passed for check in result.checks)
        lines.append(
            f"| {result.id} | {result.title} | {good}/{len(result.checks)} | {'通过' if result.passed else '失败'} |"
        )
    for result in results:
        for check in result.checks:
            if not check.passed:
                lines += [
                    "",
                    f"**{result.id} {check.name}**",
                    f"- 预期：{check.expected}",
                    f"- 实际：{check.actual}",
                ]
    return "\n".join(lines) + "\n"


def write_dual_inputs(directory: Path) -> list[str]:
    """留存 r1、r2 在林岑和陶宁视角的双输入，以及分开存放的后台对照。"""
    written = []
    with tempfile.TemporaryDirectory() as temporary:
        bench = Bench(Sample(), Path(temporary))
        for revision in ("r1", "r2"):
            for viewpoint in ("lin", "tao"):
                result = bench.compile(revision, viewpoint, annotations=bench.s.annotations_of(revision))
                written.append(str(write_outputs(result, directory / f"{revision}-{viewpoint}")))
        bench.library.close()
    return written
