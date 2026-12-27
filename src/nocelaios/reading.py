"""文学盲读：另找一个不知道计划和意图的读者，读完说说哪里想停、惦记什么、舍不得改什么。

- 默认不做，要做时单独运行。它不核对事实，也不决定稿子能不能用，和核验是两回事。
- 只给读者看得到的文字：前文结尾和这一稿。不给本章目标、计划、编号和主创的想法。
- 仅观察时，结果另存一处，创作和核验都不读它，选稿、重试和提示不会因此改变。
- 明确要求回传、创作时又开着审稿意见，才写成一条意见交给主创。主创可以不采纳，照样留用原稿。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from . import context, memory, writing
from .errors import InvalidInput, NotFound
from .library import READER, Library
from .search import passages

Json = dict[str, Any]

FORMAT = "n07-r1"
ROOM = 6000  # 前文最多附多少字
BY = "盲读"

FIELDS = {"停在": "stop", "因为": "why", "惦记": "hook", "别动": "keep", "想说": "say"}
NOTHING, FINE = "没有", "不用改"
_HEAD = re.compile(rf"【({'|'.join(FIELDS)})】\s*(.*)")


def material(library: Library, work_id: str, draft: str) -> str:
    """交给盲读的完整文字。依据变了就拒绝。"""
    with library.transaction(write=False):
        work = writing.load(library, work_id)
        package = writing.require(library, work)
        before = _before(library, work, package)
        parts = [memory.guide("read")]
        if before:
            parts += ["# 前文（节选）", before]
        return "\n\n".join(p.strip("\n") for p in [*parts, "# 新的一段", _draft(work, draft)]) + "\n"


def _draft(work: writing.Work, name: str) -> str:
    if name not in work.drafts:
        raise NotFound("没有这一稿", work=work.id, draft=name, known=list(work.drafts))
    return str(work.drafts[name]["text"])


def _before(library: Library, work: writing.Work, package: context.Package) -> str:
    """紧挨着这一稿的前文，由近到远装满为止。读者看不到的记录不给。"""
    earlier, after = [], work.payload["after"]
    while after:
        other = writing.load(library, after["work"])
        earlier.append(_draft(other, after["draft"]))
        after = other.payload["after"]
    past = passages(library, work.book, package.request.through)
    seen = [p.text.strip() for p in past.places if READER in p.record.visible_to]
    taken: list[str] = []
    for text in [*earlier, *reversed(seen)]:
        if taken and sum(map(len, taken)) + len(text) > ROOM:
            break
        taken.append(text)
    return "\n".join(reversed(taken))


def read(text: str, draft: str) -> Json:
    """读出五项。引的原句须在这一稿里找得到。"""
    found: dict[str, list[str]] = {}
    name = None
    for line in re.sub(r"^\s*(```|~~~)\w*\s*$", "", text, flags=re.M).splitlines():
        head = _HEAD.fullmatch(line.strip())
        if head:
            name = FIELDS[head[1]]
            if name in found:
                raise InvalidInput("同一项写了两次", reason=head[1])
            found[name] = [head[2]]
        elif name:
            found[name].append(line)
    values = {k: "\n".join(v).strip() for k, v in found.items()}
    missing = [title for title, k in FIELDS.items() if not values.get(k)]
    if missing:
        raise InvalidInput("五项都要写", reason="、".join(missing))
    for key in ("stop", "keep"):
        quote = values[key].rstrip("。") if values[key].rstrip("。") == NOTHING else values[key]
        if quote not in draft and quote[1:-1] in draft and quote[:1] in "“「":
            quote = quote[1:-1]
        if quote != NOTHING and quote not in draft:
            raise InvalidInput("引用的原句须从这一稿里逐字复制", reason=quote[:40])
        values[key] = quote
    return values


def record(library: Library, work_id: str, draft: str, text: str, origin: Mapping[str, Any]) -> str:
    """只存下来。创作和核验都不会读到。"""
    with library.transaction():
        work = writing.load(library, work_id)
        writing.require(library, work)
        payload = {"format": FORMAT, "work": work_id, "draft": draft, "origin": dict(origin)}
        payload |= {"said": read(text, _draft(work, draft)), "text": text}
        return library.save_entry("reading", work_id, payload)[0]


def report(library: Library, reading_id: str) -> Json:
    """把一次盲读写成审稿意见。没有哪里想停、也没有话要说时不打扰主创。"""
    with library.transaction():
        reading = library.load_entry("reading", reading_id)
        work, said = writing.load(library, reading["work"]), reading["said"]
        writing.require(library, work)
        if not work.help["opinions"]:
            raise InvalidInput("这项创作没有开审稿意见，盲读只作观察。要回传请另起一项并开启", work=work.id)
        quiet = said["stop"] == NOTHING and said["say"].rstrip("。") in {FINE, NOTHING}
        text = "\n".join(
            [
                f"读的是 {reading['draft']}。",
                f"停在：{said['stop']}",
                f"因为：{said['why']}",
                f"惦记：{said['hook']}",
                f"最舍不得改：{said['keep']}",
                f"想说：{said['say']}",
            ]
        )
        told = any(s["role"] == "opinion" and (s["by"], s["text"]) == (BY, text) for s in work.notes)
        if not quiet and not told:
            writing.note(library, work.id, "opinion", BY, text)
        return {"reading": reading_id, "told": not quiet}


def show(library: Library, work_id: str) -> list[Json]:
    """一项创作的全部盲读。"""
    found = [(i, library.load_entry("reading", i)) for i in library.readings(work_id)]
    return [{"reading": i, "draft": r["draft"], **r["said"], "origin": r["origin"]} for i, r in found]
