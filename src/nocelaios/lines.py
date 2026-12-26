"""回件的逐行写法：一行一条，用竖线分隔，省掉 JSON 里反复出现的字段名、括号和引号。

读入后还原成与 JSON 回件相同的结构，再走同一套核对。写错的行原样保留，由核对环节拒绝并列出。
最后一行必须是 end，否则视为没有写完，整份不用。
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from .errors import InvalidInput

Json = dict[str, Any]

_PLACE = re.compile(r"@(\S+)\s+(.+)", re.S)
_NAME = re.compile(r"(.+)@(\S+)")
_BASIS = ("said", "thought")


def _rows(raw: str) -> list[str]:
    text = re.sub(r"^\s*```\w*\s*\n|\n\s*```\s*$", "", raw.strip().removeprefix("\ufeff"))
    rows = [line.strip() for line in text.splitlines() if line.strip()]
    if not rows or not rows[0].startswith("packet"):
        raise InvalidInput("回件既不是 JSON，也没有以 packet 开头")
    if rows[-1] != "end":
        raise InvalidInput("回件没有以 end 结束，可能没有写完")
    return rows[:-1]


def _cells(row: str) -> list[str]:
    return [cell.strip() for cell in row.split("|")]


def parse_extract(raw: str, numeric: Mapping[str, Collection[str]]) -> Json:
    """numeric 给出各类变化里要读成数目的字段。写不成数目的保留原文，由格式核对决定。"""
    value: Json = {"packet": None, "entities": [], "changes": [], "visibility": []}
    for row in _rows(raw):
        head, *cells = _cells(row)
        if head == "packet" and len(cells) == 1:
            value["packet"] = cells[0]
        elif head == "entity" and len(cells) >= 2:
            names = [_NAME.fullmatch(cell) for cell in cells[2:]]
            found = [
                {"name": m[1].strip(), "at": m[2]} if m else cell
                for m, cell in zip(names, cells[2:], strict=True)
            ]
            value["entities"].append({"id": cells[0], "kind": cells[1], "names": found})
        elif head == "see" and len(cells) in {1, 2}:
            value["visibility"].append({"at": cells[0], "audience": _list(cells[1]) if cells[1:] else []})
        else:
            value["changes"].append(_change(head, cells, numeric.get(head, ())) or row)
    return value


def _change(kind: str, cells: list[str], numeric: Collection[str]) -> Json | None:
    change: Json = {"kind": kind}
    places: list[Json] = []
    for cell in cells:
        place = _PLACE.fullmatch(cell)
        name, equals, text = cell.partition("=")
        name, text = name.strip(), text.strip()
        if place:
            places.append({"at": place[1], "quote": place[2].strip()})
        elif cell == "past":
            change["past"] = True
        elif not equals or not name.isascii() or name in change:
            return None
        elif name in _BASIS:
            change.update(basis=name, by=text)
        elif name == "inferred":
            change.update(basis=name, note=text)
        elif text == "-":
            change[name] = None
        elif name == "who" and kind == "event":
            change[name] = _list(text)
        else:
            change[name] = _number(text) if name in numeric else text
    if not places:
        return None
    if kind != "thread":
        change.setdefault("basis", "shown")
    return {**change, **places[0], **({"also": places[1:]} if places[1:] else {})}


def _list(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _number(text: str) -> Decimal | str:
    try:
        number = Decimal(text)
    except InvalidOperation:
        return text
    return number if number.is_finite() else text


def parse_review(raw: str) -> Json:
    value: Json = {"packet": None, "decisions": []}
    for row in _rows(raw):
        head, *cells = _cells(row)
        if head == "packet" and len(cells) == 1:
            value["packet"] = cells[0]
        elif cells:
            reason = {"reason": " | ".join(cells[1:])} if cells[1:] else {}
            value["decisions"].append({"id": cells[0], "decision": head, **reason})
        else:
            value["decisions"].append(row)
    return value


# ---- 写出 ----


def write_change(change: Mapping[str, Any], *, skip: Collection[str] = ()) -> str:
    """把一条变化写成一行，用来给复核者看，也用来核对两种写法是否等价。"""
    cells = [str(change["kind"])]
    hidden = {"kind", "basis", "by", "note", "past", "at", "quote", "also", "evidence", *skip}
    for name, content in change.items():
        if name in hidden:
            continue
        text = "-" if content is None else ",".join(content) if isinstance(content, list) else str(content)
        cells.append(f"{name}={text}")
    basis = change.get("basis", "shown")
    if basis in _BASIS:
        cells.append(f"{basis}={change['by']}")
    elif basis == "inferred":
        cells.append(f"inferred={change.get('note') or '没有写理由'}")
    if change.get("past"):
        cells.append("past")
    places = change.get("evidence") or [change, *change.get("also", [])]
    return " | ".join([*cells, *(f"@{p['at']} {p['quote']}" for p in places)])
