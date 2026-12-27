"""改稿以后，请 AI 另查程序没有登记到的牵连。

- 改了什么由程序逐段列出。AI 先写要查的词，程序到后文里找，AI 再看查到的原文，指出哪几句站不住了。
- 只查改动以后、还没有在复核的章。每处都要逐字引出原句，对不上的不采用。
- 指出来的先暂停，等复核的一方判断。是误报就写明理由保留，不因为 AI 说了就改稿。
- 查过没有发现，不等于没有牵连：词没有想到、没有放进材料的都看不见，所以写明有几处没有列出。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from . import commit, lookups, memory
from .errors import InvalidInput, NotFound
from .library import Library
from .plan import matches
from .search import Passages, passages
from .standing import paused, standings
from .text import tokens

Json = dict[str, Any]

BY = "AI 查漏"
AROUND = 300  # 查到一处时，前后共给多少字
ROOM = 40_000  # 后文最多附多少 token
NONE = "没有牵连"
_HEAD = re.compile(rf"【(查原文|牵连|{NONE})】\s*(.*)")
_FIELD = re.compile(r"\s*(原句|说明)\s*[=＝]\s*(.*)")


# ---- 发给 AI 的材料 ----


def brief(library: Library, book: str, change: str, lines: Sequence[str] | None = None) -> str:
    """没有 lines 时只给改动，请 AI 写要查的词。有 lines 时附上查到的后文。"""
    with library.transaction(write=False):
        parts = [memory.guide("impact"), "# 改动", *_changed(library, book, change)]
        if lines is None:
            parts += ["# 现在请写", "写出要在后文里查的词，或写没有牵连。"]
        else:
            text = passages(library, book, library.scenes(book)[-1].id)
            shown, rows = _found(library, text, book, change, lines)
            parts += ["# 查到的后文", *_show(text, shown), "# 查过的词", "\n".join(rows)]
            parts += ["# 现在请写", "写出站不住的句子，或写没有牵连。"]
        return "\n\n".join(p.strip("\n") for p in parts) + "\n"


def _entry(library: Library, book: str, change: str) -> Json:
    entry = next((e for e in library.commits(book) if e["commit"] == change), None)
    if entry is None:
        raise NotFound("没有这条生效记录", commit=change)
    return entry


def _changed(library: Library, book: str, change: str) -> list[str]:
    """逐场列出改动前后的原文。"""
    chapters = {s.id: s.chapter for s in library.scenes(book)}
    found = []
    for part in _entry(library, book, change).get("parts", ()):
        if not part["from"] or part["from"] == part["to"]:
            continue
        old, new = (library.revision(book, part["scene"], part[k]) for k in ("from", "to"))
        blocks = commit.compare(old, new)
        if blocks:
            found.append(f"## 第 {chapters[part['scene']]} 章　{part['scene']}")
        for block in blocks:
            for title, rows in (("改动前", block["before"]), ("改动后", block["after"])):
                text = "\n".join(r["text"].strip() for r in rows) or "（没有这一段）"
                found.append(f"{title}：\n{text}")
    if not found:
        raise InvalidInput("这次提交没有改动已有的正文，不用查牵连", commit=change)
    return found


def _found(
    library: Library, text: Passages, book: str, change: str, lines: Sequence[str]
) -> tuple[set[int], list[str]]:
    """后文里查到的段落，以及每一行查到多少、列出多少。各行轮流取最相关的，到装不下为止。"""
    parts = {p["scene"] for p in _entry(library, book, change)["parts"]}
    last = max(text.spans[s][1] for s in parts if s in text.spans)
    skip = {*paused(library, book), *parts} | (set(text.spans) - set(standings(library, book)))
    queues = []
    for line in lines:
        groups = lookups.words(line)
        near = {i: text.window(i, AROUND) for _, i in text.rank(groups) if i >= last}
        queues.append(
            [
                i
                for i, span in near.items()
                if text.places[i].info.id not in skip
                and matches(groups, "\n".join(text.places[j].text for j in span))
            ]
        )
    shown: set[int] = set()
    listed, room = [0] * len(lines), ROOM
    for turn in range(max(map(len, queues), default=0)):
        for number, queue in enumerate(queues):
            if turn >= len(queue):
                continue
            fresh = set(text.window(queue[turn], AROUND)) - shown
            size = sum(tokens(text.places[i].text) + 10 for i in fresh)
            if size <= room:
                room, listed[number] = room - size, listed[number] + 1
                shown |= fresh
    rows = []
    for line, queue, count in zip(lines, queues, listed, strict=True):
        more = f"，还有 {len(queue) - count} 处放不下，没有列出" if count < len(queue) else ""
        rows.append(f"- {line}：{f'查到 {len(queue)} 处{more}' if queue else '后文里没有查到'}")
    return shown, rows


def _show(text: Passages, shown: set[int]) -> list[str]:
    found, before = [], None
    for index in sorted(shown):
        place = text.places[index]
        if place.info.id != before:
            found.append(f"## 第 {place.info.chapter} 章　{place.info.id}")
        found.append(f"[{place.at}] {place.text.strip()}")
        before = place.info.id
    return found or ["后文里没有查到。"]


# ---- 读回件 ----


def read(library: Library, book: str, change: str, lines: Sequence[str] | None, reply: str) -> Json:
    """第一步读出要查的词，第二步读出站不住的句子。"""
    blocks: list[tuple[str, list[str]]] = []
    for line in re.sub(r"^\s*(```|~~~)\w*\s*$", "", reply, flags=re.M).splitlines():
        head = _HEAD.fullmatch(line.strip())
        if head:
            blocks.append((head[1], [head[2]]))
        elif blocks:
            blocks[-1][1].append(line)
    names = {name for name, _ in blocks}
    wanted = "查原文" if lines is None else "牵连"
    if names == {NONE}:
        return {"lines": []} if lines is None else {"found": []}
    if names != {wanted}:
        raise InvalidInput(f"回件须只写{wanted}或{NONE}", reason=reply.strip()[:80])
    if lines is None:
        asked = [s.strip() for _, rest in blocks for s in rest if lookups.words(s)]
        if not asked:
            raise InvalidInput("没有写要查什么")
        return {"lines": list(dict.fromkeys(asked))}
    text = passages(library, book, library.scenes(book)[-1].id)
    given = {text.places[i].at: text.places[i].text for i in _found(library, text, book, change, lines)[0]}
    found, dropped = [], []
    for _, rest in blocks:
        fields = {m[1]: m[2].strip() for m in map(_FIELD.fullmatch, rest) if m}
        at, _, quote = fields.get("原句", "").partition(" ")
        at, quote = at.strip("[]〔〕"), quote.strip()
        if not quote or not fields.get("说明"):
            raise InvalidInput("每处须写原句和说明", reason="\n".join(rest).strip()[:80])
        if quote not in given.get(at, ""):  # 编号数错了、而这句话只在一处出现时，由程序改正
            places = [a for a, shown in given.items() if quote in shown]
            if len(places) != 1:
                dropped.append(quote[:40])
                continue
            at = places[0]
        found.append({"scene": at.rpartition("/")[0], "at": at, "quote": quote, "why": fields["说明"]})
    if dropped and not found:
        raise InvalidInput("引用的原句须从后文里逐字复制", reason="；".join(dropped)[:200])
    return {"found": found, **({"dropped": dropped} if dropped else {})}
