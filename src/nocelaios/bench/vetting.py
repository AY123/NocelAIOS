"""用合成长卷检验程序硬检查：在全书末尾接一章候选稿，对的和错的混在一起，看哪些被指出。

- 每件旧事各写一句对的和一句错的，放进几份稿子：全对的，每类只取一句的，另两份各有一半是错的，交错排列。
- 提取的回件由程序照稿子写成，只检验接在长篇状态后面的推算，不检验 AI 能否读懂正文，也不检验通读核对。
- 对的不能被指出，错的都要指出，种类要对。另外记下长篇里做一次检查要多久、核稿材料有多大。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import context, memory, plan, vetting, writing
from ..library import READER, Library
from ..text import tokens
from . import replay
from .longform import BOOK

Json = dict[str, Any]

SCENE = "candidate"
FIXED = {"model": "固定回件", "fixed": True}
_KINDS = {"money": "账目", "balance": "账目", "item": "归属", "promise": "承诺"}
_KINDS |= {"known": "知情", "hidden": "揭示"}


@dataclass(frozen=True)
class Case:
    """一件旧事的两种写法。每种写法是一句话，加上提取应当登记的变化。"""

    group: str
    right: tuple[str, Json]
    wrong: tuple[str, Json]


def exercise(directory: Path, library: Library) -> Json:
    started = time.perf_counter()
    replay.load(directory, library)
    loaded = time.perf_counter() - started
    result = examine(library)
    return {**result, "seconds": {"load": round(loaded, 1)}}


def examine(library: Library) -> Json:
    """在已经登记好的全书末尾接候选稿。"""
    last = library.scenes(BOOK)[-1]
    chapter = last.chapter + 1
    story = memory.history(library, BOOK)[1]
    _hide(library, story, last.id, chapter)
    cases = list(_cases(story))
    one = [next(c for c in cases if c.group == group) for group in _KINDS]  # 每类一句，接近平常一章
    rows = [(cases, [False] * len(cases)), (one, [False] * len(one))]
    rows += [(cases, [(i + turn) % 2 == 0 for i in range(len(cases))]) for turn in range(2)]
    drafts = [
        _vet(library, chapter, last.id, chosen, wrong, number) for number, (chosen, wrong) in enumerate(rows)
    ]
    counts = {k: sum(d[k] for d in drafts) for k in ("right", "wrong", "missed", "false", "mistaken")}
    return {
        "ok": not any(counts[k] for k in ("missed", "false", "mistaken")) and library.verify()["ok"],
        **{"chapters": last.chapter, "sentences": counts},
        "groups": {g: sum(c.group == g for c in cases) for g in _KINDS},
        "drafts": drafts,
    }


def _hide(library: Library, story: memory.Story, through: str, chapter: int) -> None:
    """定一条计划：偶数号的密码，本章还不能让两个局外人知道。"""
    edits = []
    for index, (what, _, outsiders) in enumerate(_secrets(story)):
        hide = {"until": chapter + 20, "from": outsiders[:1], "what": f"{what}的密码", "terms": [[what]]}
        fields = {"id": f"hide-{index}", "kind": "line", "text": f"{what}的事以后再说开"}
        edits.append({"op": "set", **fields, "due": [chapter + 20, chapter + 30], "hide": hide})
    value = {"book": BOOK, "by": "测试台", "why": "检验提前揭示", "through": through, "base": None}
    plan.choose(library, plan.propose(library, {**value, "edits": edits})[0], "测试台")


def _secrets(story: memory.Story) -> list[tuple[str, str, list[str]]]:
    """每个密码：叫什么，谁知道，哪几个人不知道。"""
    knowing: dict[str, list[str]] = {}
    for person, facts in story.summary["knowledge"].items():
        for fact in facts:
            knowing.setdefault(fact["what"], []).append(person)
    people = sorted(e["id"] for e in story.entities.values() if e["kind"] == "person")
    return [
        (what, known[0], [p for p in people if p not in known and p != READER][-3:])
        for what, known in sorted(knowing.items())
    ]


def _cases(story: memory.Story) -> Iterator[Case]:
    people = sorted(e["id"] for e in story.entities.values() if e["kind"] == "person")
    debts = [d for d in story.summary["debts"] if d["balance"]]
    for debt in debts[::2]:
        who, to, left = debt["who"], debt["to"], debt["balance"]
        pay = [
            (f"{who}还给{to}{n}元。", _debt(who, to, "repay", n))
            for n in (max(10, left // 20 * 10), left + 10)
        ]
        yield Case("money", *pay)
    for debt in debts[1::2]:
        who, to, left = debt["who"], debt["to"], debt["balance"]
        say = [(f"到这一天，{who}还欠{to}{n}元。", _debt(who, to, "balance", n)) for n in (left, left - 10)]
        yield Case("balance", *say)
    for item, now in story.holders.items():
        others = [p for p in people if p != now["holder"]]
        give = [
            (
                f"{a}把{item}交给了{others[0]}。",
                {"kind": "hold", "item": item, "from": a, "to": others[0], "how": "give"},
            )
            for a in (now["holder"], others[1])
        ]
        yield Case("item", *give)
    openings = [o for o in story.openings.values() if o["kind"] == "promise"]
    waiting = [o for o in openings if o["status"] == "open"]
    settled = [o for o in openings if o["status"] == "kept"]
    for a, b in zip(waiting, settled, strict=False):
        yield Case("promise", *(_kept(o) for o in (a, b)))
    for what, knows, outsiders in _secrets(story):
        shown = {"kind": "know", "who": outsiders[1], "what": what, "stance": "knows"}
        told = (f"{knows}把{what}的密码告诉了{outsiders[1]}。", {**shown, "via": "told", "from": knows})
        yield Case("known", told, (f"{outsiders[1]}随口报出了{what}的密码。", {**shown, "via": "unknown"}))
    for what, knows, outsiders in _secrets(story):
        pair = [
            (
                f"{knows}又把{what}的密码告诉了{who}。",
                {"kind": "know", "who": who, "what": what, "stance": "knows", "via": "told", "from": knows},
            )
            for who in (outsiders[2], outsiders[0])
        ]
        yield Case("hidden", *pair)


def _debt(who: str, to: str, op: str, amount: int) -> Json:
    return {"kind": "debt", "who": who, "to": to, "op": op, "amount": amount, "unit": "元"}


def _kept(opening: Json) -> tuple[str, Json]:
    """没了结的能指明是哪一件。已经办成的不在材料里，只能不指明。"""
    who, to, what = opening["who"], opening["to"], opening["what"]
    ref = {"ref": opening["id"]} if opening["status"] == "open" else {}
    return (
        f"{who}把答应{to}的那件事（{what}）办成了。",
        {"kind": "promise", "who": who, "to": to, "what": what, "op": "kept", **ref},
    )


def _vet(
    library: Library, chapter: int, through: str, cases: Sequence[Case], wrong: Sequence[bool], number: int
) -> Json:
    written = [case.wrong if bad else case.right for case, bad in zip(cases, wrong, strict=True)]
    request = context.ContextRequest(BOOK, "检验程序硬检查。", through=through, chapter=chapter)
    package = context.compile_context(library, request)
    work = writing.start(library, package.id, SCENE, again=number)
    writing.give(library, work, "\n".join(text for text, _ in written), "测试台按状态写成")
    writing.choose(library, work, "d1", "测试台", "直接核验")

    clock = [time.perf_counter()]
    vet_id = vetting.start(library, work, limit=vetting.LIMIT if len(cases) == len(_KINDS) else 200_000)
    vet = vetting.load(library, vet_id)
    packet, revision = vet.payload["packet"], library.revision(BOOK, SCENE, vet.parts[0]["revision"])
    order = [f"{SCENE}/{r.id}" for r in revision.records]
    changes = [
        {"id": f"c{i}", "at": at, "quote": text, "basis": "shown", **fields}
        for i, (at, (text, fields)) in enumerate(zip(order, written, strict=True), 1)
    ]
    raw = json.dumps({"packet": packet, "entities": [], "changes": changes}, ensure_ascii=False)
    for name in (vetting.EXTRACT, vetting.AUDIT):
        vetting.record(library, {"vet": vet_id, "do": name}, raw, {**FIXED, "run": name})
    move = vetting.next_move(library, vetting.load(library, vet_id))
    if move["do"] == vetting.REVIEW:  # 没有指明了结的是哪一件，复核时照稿子接受
        found = [
            {"id": i, "decision": "accept"}
            for i in re.findall(r"^(i-\w+) \|", vetting.brief(library, {"vet": vet_id, **move}), re.M)
        ]
        answer = json.dumps({"packet": packet, "decisions": found})
        vetting.record(library, {"vet": vet_id, **move}, answer, {**FIXED, "run": move["do"]})
    clock.append(time.perf_counter())
    vetting.prepare(library, vet_id)
    clock.append(time.perf_counter())
    text = vetting.brief(
        library, {"vet": vet_id, **vetting.next_move(library, vetting.load(library, vet_id))}
    )
    clock.append(time.perf_counter())

    found: dict[str, set[str]] = {}
    for finding in vetting.load(library, vet_id).findings:
        found.setdefault(str(finding["at"]), set()).add(finding["kind"])
    places = dict(zip(order, zip(cases, wrong, strict=True), strict=True))
    missed = [at for at, (_, bad) in places.items() if bad and at not in found]
    false = [at for at in found if at not in places or not places[at][1]]
    mistaken = [
        at for at, (case, bad) in places.items() if bad and at in found and found[at] != {_KINDS[case.group]}
    ]
    shown = {at: text for at, (text, _) in zip(order, written, strict=True)}
    steps = [round(b - a, 2) for a, b in zip(clock, clock[1:], strict=False)]
    return {
        **{"right": len(cases) - sum(wrong), "wrong": sum(wrong)},
        **{"missed": len(missed), "false": len(false), "mistaken": len(mistaken)},
        "details": [
            {"at": at, "text": shown.get(at), "found": sorted(found.get(at, ()))}
            for at in [*missed, *false, *mistaken]
        ],
        "brief": tokens(text),
        "seconds": dict(zip(("extract", "check", "brief"), steps, strict=True)),
    }
