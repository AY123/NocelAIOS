"""逐行补查原文，执笔和核稿共用。

一行查一处：写出处打开那一段的前后文，写场编号打开整场，写词查同时提到它们的地方。
只查材料的时点之内。查过的不重复查，放不下的整条拒绝，没查到的也记下来，以后重查时能看出变化。
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from . import context
from .errors import NocelError, StaleSource
from .library import Library
from .search import Passages, passages
from .text import canonical, tokens

Json = dict[str, Any]

AROUND = 1500  # 打开一处原文时前后共取这么多字


def fetch(
    library: Library,
    package: context.Package,
    lines: Sequence[str],
    *,
    earlier: Iterable[Mapping[str, Any]],
    room: int,
) -> list[Json]:
    """逐条查，放得下才收。查不了的写明原因，下一轮告诉提问的一方。"""
    request = package.request
    text = passages(library, request.book, request.through, request.until)
    done = {canonical(look["query"]) for look in earlier if "found" in look}
    looks = []
    for line in lines:
        look: Json = {"line": line}
        looks.append(look)
        if not text.places:
            look["refused"] = "这是第一章，前面没有正文可查。"
            continue
        look["query"] = parse(text, line)
        if canonical(look["query"]) in done:
            look["refused"] = "已经查过，结果在前面。"
            continue
        try:
            result, found = context.fetch(library, package, look["query"])
        except StaleSource:
            look["refused"] = "这一场因前文改动正在复核，暂时不能作依据。"
            continue
        except NocelError:
            look["refused"] = "前文里没有这一处，请核对出处。"
            continue
        size = tokens(f"## 查原文：{line}\n\n{render(result)}\n")
        if size > room:
            look["refused"] = f"结果约 {size} token，只剩 {max(0, room)}，放不下。请缩小范围。"
            continue
        room -= size
        done.add(canonical(look["query"]))
        look["found"] = found
    return looks


def parse(text: Passages, line: str) -> Json:
    if line in text.spans:
        return {"at": text.places[text.spans[line][0]].at}
    if re.fullmatch(r"[^\s|]+/[^\s|/]+", line):
        return {"at": line, "characters": AROUND}
    return {"terms": words(line) or [[line]]}


def words(line: str) -> list[list[str]]:
    """空格隔开几个词，竖线隔开同一个词的几种说法。"""
    groups = [[w for w in group.split("|") if w] for group in line.replace("｜", "|").split()]
    return [g for g in groups if g]


def same(library: Library, package: context.Package, look: Mapping[str, Any]) -> bool:
    """现在再查一次，结果是否还和当时一样。"""
    try:
        return bool(context.fetch(library, package, look["query"])[1] == look["found"])
    except NocelError:
        return False


def show(library: Library, package: context.Package, look: Mapping[str, Any]) -> str:
    if "refused" in look:
        return str(look["refused"])
    result, found = context.fetch(library, package, look["query"])
    if found != look["found"]:
        raise StaleSource("补查的结果已经不同", query=look["query"])
    return render(result)


def render(result: Mapping[str, Any]) -> str:
    if "hits" not in result:
        return f"〔第{result['chapter']}章 {result['first']} 至 {result['last']}〕\n{result['text']}"
    held = result.get("held", ())
    held = [f"{'、'.join(held)} 里也有，但正在复核，暂时不能作依据。"] if held else []
    if not result["hits"]:
        nothing = "前文里没有查到。只说明这个范围里没有写，不说明事情没有发生过。"
        return "\n\n".join([nothing, *held])
    shown = [f"〔第{h['chapter']}章 {h['at']} 前后〕\n{h['text']}" for h in result["hits"]]
    more = [f"另有 {result['more']} 段没有列出。"] if result["more"] else []
    none = [w for w, count in result["counts"].items() if not count]
    return "\n\n".join([*shown, *more, *held, *([f"没有查到：{'、'.join(none)}"] if none else [])])
