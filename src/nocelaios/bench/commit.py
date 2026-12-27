"""用合成长卷演练改稿：接管全书，改掉前面的一处，看后文哪些暂停、哪些照旧，再逐项复核和撤回。

- 另外种下一件事：第 12 章问过没有答复，第 13 章据此答应值班，第 14 章改期，第 300 章照约兑现。
  同样的两个人另有一桩无关的合作，长卷里还有几十条别的账目、归属和承诺。
- 每走一步都把当时的稿子、登记和裁决交给一份空的书稿库，从头重算状态、依据和暂停，与逐次累积的对照。
- 改稿和核验的回件由程序写成，只检验登记过的关联，不检验 AI 能否读懂正文，也查不出没有登记的牵连。
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .. import basis, commit, context, memory, vetting, writing
from ..library import Library, Revision
from ..standing import standings
from . import replay
from .capacity import scene_id
from .longform import BOOK, read_chapters

Json = dict[str, Any]

BY = "测试台"
FIXED = {"model": "固定回件", "fixed": True}
A, B, C = "顾眠", "程既白", "罗老师"
SILENT = f"{A}托人问{C}，这一次能不能替他答话，{C}一直没有回音。"
AGREED = f"{A}托人问{C}，这一次能不能替他答话，{C}同意了，说只限这一次。"
QUESTION = {"absent": [[C], ["同意", "答应"]]}


def _planted(total: int) -> dict[int, list[Json]]:
    """种下的两桩事。前一桩环环相扣，后一桩与它无关。"""
    late = min(300, total - 1)
    both, duty = {"who": A, "to": B}, "留下值班"

    def event(text: str, chain: str, kind: str, change: Json, of: str | None = None) -> Json:
        return {"text": text, "chain": chain, "kind": kind, "change": change, **({"of": of} if of else {})}

    def promised(text: str, op: str, what: str, of: str | None = None) -> Json:
        change = {"kind": "promise", **both, "what": what, "op": op}
        return event(text, "duty", "promise" if op == "made" else op, change, of)

    def told(text: str, chain: str, who: list[str], what: str) -> Json:
        return event(text, chain, "event", {"kind": "event", "who": who, "what": what})

    def moved(text: str, giver: str, taker: str, how: str) -> Json:
        change = {"kind": "hold", "item": "备用钥匙", "from": giver, "to": taker, "how": how}
        return event(text, "key", "transfer", change)

    return {
        11: [told(f"{A}和{B}约好一起布展。", "show", [A, B], "约好一起布展")],
        12: [told(SILENT, "duty", [A, C], "问过能不能代答，没有回音")],
        13: [promised(f"{A}没有等到答复，答应{B}自己留下值班。", "made", duty)],
        14: [promised(f"{A}跟{B}说好，把值班改到周五。", "changed", "周五值班", duty)],
        15: [moved(f"{B}把备用钥匙交给了{A}。", B, A, "give")],
        late - 1: [moved(f"{A}把备用钥匙还给了{B}。", A, B, "return")],
        late: [promised(f"{B}又提起那个周五，{A}照约值完了班。", "kept", "周五值班", "周五值班")],
    }


def exercise(directory: Path, library: Library) -> Json:
    """在新的书稿库上完整走一遍。"""
    clock = time.perf_counter()
    total = len(read_chapters(directory))
    planted = _planted(total)
    by_chapter = replay.load(directory, library, planted)
    late = max(planted)
    seconds = {"load": time.perf_counter() - clock}
    checks: list[Json] = []

    def check(name: str, passed: bool, detail: Any = None) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    def same(name: str) -> None:
        """此刻逐次累积的结果，与从头重算的是否一致。"""
        found = _differences(library)
        check(f"{name}：累积的与从头重算的一致", not found, found[:5])

    def held() -> list[int]:
        return [row["chapter"] for row in commit.status(library, BOOK)["review"]]

    def timed(name: str, action: Any) -> Any:
        clock = time.perf_counter()
        result = action()
        seconds[name] = time.perf_counter() - clock
        return result

    before = memory.state(library, BOOK)
    needs = {scene_id(13): [QUESTION]}
    timed("takeover", lambda: commit.takeover(library, BOOK, BY, "演练改稿", needs=needs))
    check("接管不改变推算出的状态", _plain(memory.state(library, BOOK)) == _plain(before))
    same("接管后")

    # 补上第 12 章的答复
    chain = sorted({13, *_reached(by_chapter, [(13, i) for i in range(len(by_chapter[13]))])})
    answered = timed("answer", lambda: _revise(library, 12, SILENT, AGREED))
    check("补上答复，第 13、14 章和末尾兑现的一章都暂停", {13, 14, late} <= set(held()), held())
    check(
        "暂停的恰好是直接和间接用到第 13 章的，其余不动", held() == chain, {"held": held(), "wanted": chain}
    )
    same("补上答复")
    ready = [row["chapter"] for row in commit.status(library, BOOK)["review"] if row["ready"]]
    check("要从第 13 章复核起", ready == [13], ready)
    commit.withdraw(library, BOOK, answered["commit"], BY, "先不改")
    check("撤回以后依据恢复原样，自动解除", held() == [], held())
    check("撤回以后状态与原先相同", _plain(memory.state(library, BOOK)) == _plain(before))
    same("撤回")
    _revise(library, 12, SILENT, AGREED, again=1)
    evidence = [{"at": _place(library, 12, AGREED), "quote": "说只限这一次"}]
    commit.keep(library, BOOK, scene_id(13), BY, "只答应代答，值班照旧", evidence)
    check("第 13 章另有依据，保留后后面两章随之解除", held() == [], held())
    same("复核完")
    settled = memory.state(library, BOOK)

    # 改一处闲笔，同一章里登记过的事照旧
    quiet, line = _aside(library, by_chapter)
    _revise(library, quiet, line, line + "谁也没有放在心上。")
    check("改闲笔不影响任何一章", held() == [], held())
    check("改闲笔以后状态照旧", _told(_plain(memory.state(library, BOOK))) == _told(_plain(settled)), quiet)
    same("改闲笔")

    # 改一笔借款的数目
    loans = [e for e in _events(by_chapter, "money-0") if e["kind"] in {"borrow", "repay"}]
    first, amount = loans[0], loans[0]["data"]["amount"]
    pair = first["who"]
    owed = _balance(library, pair)
    changed = (first["chapter"], by_chapter[first["chapter"]].index(first))
    wanted = sorted({*_reached(by_chapter, [changed]), *([changed[0] + 1] if _last(library, first) else [])})
    more = first["text"].replace(f"{amount}元", f"{amount + 50}元")
    fixed = timed(
        "amount", lambda: _revise(library, first["chapter"], first["text"], more, amount=amount + 50)
    )
    check("改了借款数目，直接和间接用到这笔账的都暂停", held() == wanted, {"held": held(), "wanted": wanted})
    check("余额按新数目重算，没有重复记账", _balance(library, pair) == owed + 50, _balance(library, pair))
    same("改数目")
    timed("withdraw", lambda: commit.withdraw(library, BOOK, fixed["commit"], BY, "数目不改了"))
    check("撤回以后余额复原，暂停全部解除", held() == [] and _balance(library, pair) == owed, held())
    same("撤回改数目")

    integrity = library.verify()
    check("内容标识与数据库自检通过", integrity["ok"], integrity["problems"])
    return {
        "ok": all(c["passed"] for c in checks),
        **{"chapters": total, "commits": len(library.commits(BOOK))},
        "needs": sum(len(library.load_entry("basis", s.basis)["needs"]) for s in _now(library)),
        "seconds": {k: round(v, 1) for k, v in seconds.items()},
        "checks": checks,
    }


def _now(library: Library) -> list[Any]:
    return list(standings(library, BOOK).values())


def _plain(state: Json) -> Json:
    """只比推算出的内容，不比说明范围的字段。"""
    return {k: v for k, v in state.items() if k not in {"notice", "through", "covered", "missing", "stale"}}


def _told(value: Any) -> Any:
    """去掉登记的编号和称呼首次出现的位置。重新提取以后它们会换，说的事应当一样。"""
    if isinstance(value, dict):
        return {k: _told(v) for k, v in value.items() if k not in {"source", "order"}}
    return [_told(v) for v in value] if isinstance(value, list) else value


def _events(by_chapter: Mapping[int, Sequence[Json]], chain: str) -> list[Json]:
    return [e for n in sorted(by_chapter) for e in by_chapter[n] if e.get("chain") == chain]


_BORROWED, _MOVED, _MADE = {"borrow", "repay"}, {"transfer"}, {"promise", "changed"}
_USES = {
    **dict.fromkeys(_BORROWED, _BORROWED),
    **dict.fromkeys(_MOVED, _MOVED),
    **dict.fromkeys(("changed", "kept", "dropped"), _MADE),
}


def _reached(by_chapter: Mapping[int, Sequence[Json]], start: Iterable[tuple[int, int]]) -> list[int]:
    """照生成长卷时的事件清单推出该暂停的章，不看书稿库里登记的依据。start 是改动的事，写作章和章内第几件。

    同一条线里，后一次借还接着前面每一次，后一次转手接着上一次，兑现和改期接着当初的约定。
    """
    doubtful, held = set(start), set()
    for number in sorted(by_chapter):
        for index, event in enumerate(by_chapter[number]):
            uses = _USES.get(event["kind"], set())
            earlier = [
                (n, i)
                for n in sorted(by_chapter)
                if n < number
                for i, e in enumerate(by_chapter[n])
                if e["chain"] == event["chain"] and e["kind"] in uses
            ]
            if doubtful & set(earlier[-1:] if uses is _MOVED else earlier):
                doubtful.add((number, index))
                held.add(number)
    return sorted(held)


def _aside(library: Library, by_chapter: Mapping[int, Sequence[Json]]) -> tuple[int, str]:
    """许下承诺、后文还要兑现的一章里，与登记过的事无关、也不在末尾的一段。"""
    for number in sorted(by_chapter):
        told = [e["text"] for e in by_chapter[number]]
        made = [(number, i) for i, e in enumerate(by_chapter[number]) if e["kind"] == "promise"]
        if number == 13 or not made or not _reached(by_chapter, made):
            continue
        revision = library.revision(BOOK, scene_id(number))
        for record in revision.records[:-1]:
            line = revision.text_of(record)
            if not any(text in line for text in told):
                return number, line
    raise AssertionError("长卷里没有可以改的闲笔")


def _last(library: Library, event: Json) -> bool:
    """这件事是不是写在一章的最后一段，下一章正是接着它写的。"""
    revision = library.revision(BOOK, scene_id(event["chapter"]))
    return event["text"] in revision.text_of(revision.records[-1])


def _balance(library: Library, pair: Sequence[str]) -> Any:
    debts = memory.state(library, BOOK)["debts"]
    return next(d["balance"] for d in debts if [d["who"], d["to"]] == list(pair))


def _place(library: Library, chapter: int, text: str) -> str:
    revision = library.revision(BOOK, scene_id(chapter))
    return next(f"{revision.scene}/{r.id}" for r in revision.records if text in revision.text_of(r))


def _revise(
    library: Library, chapter: int, old: str, new: str, *, amount: int | None = None, again: int = 0
) -> Json:
    """把一章里的一句换掉，走完创作、核验和提交。其余登记照原来的写回。"""
    scene, before = scene_id(chapter), scene_id(chapter - 1) if chapter > 1 else None
    earlier = standings(library, BOOK)[scene]
    known = memory.recall(library, str(earlier.set), pinned=True)
    request = context.ContextRequest(BOOK, "演练改稿。", through=before, chapter=chapter)
    package = context.compile_context(library, request)
    if package.status != context.COMPLETE:
        raise AssertionError(package.payload["gaps"])
    text = library.revision(BOOK, scene).text
    if text.count(old) != 1:
        raise AssertionError(f"第 {chapter} 章里要换的那句不是恰好一处")
    work = writing.start(library, package.id, scene, again=again)
    draft = writing.give(library, work, text.replace(old, new), "测试台改写")
    writing.choose(library, work, draft, BY, "直接核验")
    vet_id = vetting.start(library, work, limit=200_000)
    vet = vetting.load(library, vet_id)
    packet = vet.payload["packet"]
    raw = _reply(
        library, packet, known, library.revision(BOOK, scene, vet.parts[0]["revision"]), old, new, amount
    )
    while (move := vetting.next_move(library, vetting.load(library, vet_id)))["do"] != vetting.PASSED:
        if move["do"] == vetting.PREPARE:
            vetting.prepare(library, vet_id)
        else:
            reply = "【没有问题】" if move["do"] == vetting.JUDGE else raw
            vetting.record(library, {"vet": vet_id, **move}, reply, {**FIXED, "run": move["do"]})
    return commit.accept(library, vet_id, BY, request=f"第 {chapter} 章，改稿 {work}")


def _reply(
    library: Library, packet: str, known: Json, revision: Revision, old: str, new: str, amount: int | None
) -> str:
    """照原来的登记写回件，编号全部换新，换掉的那句改用新的引文和数目。"""
    listed = {e["id"] for e in library.load_entry("packet", packet)["known"]}
    scene = revision.scene
    changes, entities = [], {}
    for item in known["items"]:
        place = item["evidence"][0]
        if place["at"].rpartition("/")[0] != scene:
            continue
        skip = {"id", "status", "flags", "evidence", "agreed", "review"}
        fields = {k: v for k, v in item.items() if k not in skip}
        quote = place["quote"].replace(old, new)
        if amount is not None and quote != place["quote"]:
            fields["amount"] = amount
        text = revision.text_of(next(r for r in revision.records if quote in revision.text_of(r)))
        at = next(f"{scene}/{r.id}" for r in revision.records if revision.text_of(r) == text)
        changes.append({"id": f"n{len(changes)}", "at": at, "quote": quote, **fields})
        for name in ("who", "to", "from", "by", "item"):
            value = fields.get(name)
            for entity in value if isinstance(value, list) else [value] if value else []:
                if entity not in listed:
                    kind = "item" if name == "item" else "person"
                    names = [{"name": entity, "at": at}]
                    entities.setdefault(entity, {"id": entity, "kind": kind, "names": names})
    given = {"packet": packet, "entities": list(entities.values()), "changes": changes}
    return json.dumps(given, ensure_ascii=False)


# ---- 从头重算 ----


def _differences(library: Library) -> list[Json]:
    """只把现在的稿子、回件和裁决搬进一份空的书稿库，重新推算，列出与逐次累积不同的地方。"""
    now = standings(library, BOOK)
    bases = {s.scene: library.load_entry("basis", s.basis) for s in now.values()}
    with TemporaryDirectory() as folder, Library.create(Path(folder) / "fresh.sqlite") as fresh:
        with fresh.transaction():
            _carry(library, fresh)
        alone = {scene: replace(held, causes=()) for scene, held in now.items()}
        asked = {scene: [e["need"] for e in bound["needs"]] for scene, bound in bases.items()}
        reading = basis.Reading.of(fresh, BOOK, asked, now=alone)
        causes = basis.affected(reading, alone, bases)
        found: list[Json] = []
        if _plain(memory.state(library, BOOK)) != _plain(memory.state(fresh, BOOK)):
            found.append({"what": "推算出的状态不同"})
        for scene, held in now.items():
            if list(held.causes) != causes.get(scene, []):
                found.append({"what": "暂停的原因不同", "scene": scene})
            if not held.paused:
                again = basis.bind(reading, scene, basis.wanted(bases[scene]))
                if again != {k: bases[scene][k] for k in ("needs", "issues")}:
                    found.append({"what": "依据不同", "scene": scene})
    return found


def _carry(library: Library, fresh: Library) -> None:
    now = standings(library, BOOK)
    sets = dict.fromkeys(str(s.set) for s in now.values())
    payloads = {i: library.load_entry("set", i) for i in sets}
    packets = {p["packet"]: library.load_entry("packet", p["packet"]) for p in payloads.values()}
    bound: dict[str, set[str]] = {}
    for packet in packets.values():
        for source in packet["sources"]:
            bound.setdefault(source["scene"], set()).add(source["revision"])
    for info in library.scenes(BOOK):
        fresh.add_scene(BOOK, info.id, info.chapter, ordinal=info.ordinal)
        for revision_id in sorted(bound.get(info.id, set()) | {str(info.active)}):
            revision = library.revision(BOOK, info.id, revision_id)
            fresh.add_revision(BOOK, info.id, revision_id, revision.text, revision.records, None)
        fresh.activate(BOOK, info.id, str(info.active))
    for packet in packets.values():
        fresh.save_entry("packet", BOOK, packet)
    for payload in payloads.values():
        for reply in payload["replies"]:
            fresh.save_entry("reply", payload["packet"], library.load_entry("reply", reply))
        fresh.save_entry("set", payload["packet"], payload)
