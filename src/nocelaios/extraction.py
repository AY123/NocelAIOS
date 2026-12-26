"""核对 AI 提取的回件，得出候选变化。

分工：AI 读懂原文并提出变化，这里只做能确定判断的事。
- 核对每条变化的位置、原句、编号和数目。
- 对齐两次独立提取，一致的接受，只有一方提到或说法不同的留待复核。
- 按复核决定处理疑点。推断永远不会被接受为事实。

这里不写入任何内容。结果只说明“原文有没有这样写”，不改变有效历史。
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from .errors import InvalidInput
from .library import Revision, SceneInfo
from .lines import parse_extract, parse_review
from .text import digest, numbers, occurrences

Json = dict[str, Any]
Order = tuple[int, int, int, int]

FORMAT = "n02-2"

SHOWN, SAID, THOUGHT, INFERRED = "shown", "said", "thought", "inferred"
ACCEPTED, PENDING, REJECTED = "accepted", "pending", "rejected"

ENTITY_KINDS = {"person", "group", "place", "item", "other"}
ASPECTS = {"身份", "处境", "目标", "底线", "性格", "身体", "声口"}
HOW = {"give", "sell", "lend", "return", "pawn", "deposit", "steal", "take", "lose", "keep"}

# 字段类型：entity 为编号，people 为编号列表，text 为文字，number 为数目，集合为可选值。
# measured 为数目，或日期、“五斤六两”这类照抄原文的写法。带 ? 的可省略，带 0 的可为 null
_FIELDS: dict[str, dict[str, Any]] = {
    "name": {"who": "entity", "name": "text", "op": {"new", "drop"}},
    "state": {"who": "entity", "aspect": ASPECTS, "value": "text"},
    "relation": {"who": "entity", "to": "entity", "value": "text"},
    "event": {"who": "people", "what": "text"},
    "know": {
        **{"who": "entity", "what": "text", "from": "entity?"},
        "via": {"witnessed", "told", "read", "overheard", "self", "unknown"},
        "stance": {"knows", "believes", "doubts"},
    },
    "hold": {"item": "entity", "to": "entity0", "from": "entity?", "how": HOW},
    "debt": {
        **{"who": "entity", "to": "entity", "amount": "number0", "unit": "text0"},
        "op": {"borrow", "repay", "clear", "balance"},
    },
    "number": {"who": "entity", "measure": "text", "value": "measured", "unit": "text?"},
    "promise": {
        **{"who": "entity", "to": "entity?", "what": "text", "ref": "ref?", "due": "text?"},
        "op": {"made", "changed", "kept", "broken", "dropped"},
    },
    "thread": {"what": "text", "op": {"planted", "advanced", "resolved", "dropped"}, "ref": "ref?"},
}
_OPENING = {"promise": "made", "thread": "planted"}
_AMOUNTS = {"debt": "amount", "number": "value"}
_NUMERIC = {kind: {name} for kind, name in _AMOUNTS.items()}
_REFERENCES = ("who", "to", "from", "item", "by")

# 一出现就不采用，不再送复核
FATAL = {
    "malformed": "格式不符合约定",
    "duplicate_id": "编号重复",
    "unknown_entity": "用到了没有登记的人或物",
    "bad_location": "段落不在这份材料里",
    "quote_not_found": "段落里没有这句原文",
    "review_rejected": "复核认为不成立",
    "rival_chosen": "复核接受了另一种说法",
}
# 两次独立提取一致即可消除
MINOR = {
    "unnamed": "所引段落没有点名，核对说的是谁",
    "shared_name": "这个称呼对应不止一人，核对是哪一位",
}
# 须经复核才能消除
DOUBTS = {
    "quote_ambiguous": "这句话在段内出现多次",
    "number_not_quoted": "原句里没有这个数",
    "in_dialogue": "原句在对话里，核对是实际发生还是有人这样说",
    "unplaced_entity": "登记的名字在原文里找不到",
    "no_ref": "没有指明对应的是哪一条承诺或线索",
    "found_once": "核对原文是否真的这样写",
    "maybe_repeat": "可能与 same_as 是同一件事，是则拒绝，以免重复记账",
    "disagree": "两种读法不同，核对哪一种成立",
    "review_conflict": "互相矛盾的两条都被接受",
}
# 永远不能作为事实
BARRED = {"inferred": "这是推断，不能当作事实"}
MESSAGES = {**FATAL, **MINOR, **DOUBTS, **BARRED}


class Passage:
    """一份材料涉及的原文，按“场/记录”定位。"""

    def __init__(self, sources: Iterable[tuple[SceneInfo, Revision]]) -> None:
        self.places: dict[str, tuple[Order, str]] = {}
        for info, revision in sources:
            for index, record in enumerate(revision.records):
                order = (info.chapter, info.ordinal, index, 0)
                self.places[f"{info.id}/{record.id}"] = (order, revision.text_of(record))

    def text(self, at: str) -> str:
        return self.places[at][1]

    def order(self, at: str, start: int = 0) -> Order:
        return (*self.places[at][0][:3], start)


@dataclass
class Reply:
    """核对过格式和出处的一份提取回件。"""

    entities: dict[str, Json]
    items: list[Json]
    visibility: dict[str, list[str]]
    problems: list[str] = field(default_factory=list)


# ---- 读取与逐条核对 ----


def read_raw(raw: str, *, review: bool = False) -> Json:
    """读入回件。逐行写法和 JSON 都认，得到相同的结构。"""
    text = re.sub(r"^\s*```\w*\s*\n|\n\s*```\s*$", "", raw.strip().removeprefix("\ufeff"))
    if text.startswith("packet"):
        return parse_review(raw) if review else parse_extract(raw, _NUMERIC)
    try:
        value = json.loads(text, parse_float=Decimal)
    except ValueError as error:
        raise InvalidInput("回件不是有效的 JSON", reason=str(error)) from None
    if not isinstance(value, dict):
        raise InvalidInput("回件须为一个 JSON 对象")
    return value


def read_reply(raw: str, reply_id: str, packet_id: str, packet: Json, passage: Passage) -> Reply:
    value = read_raw(raw)
    if value.get("packet") != packet_id:
        raise InvalidInput("回件对应的不是这份材料", expected=packet_id, found=value.get("packet"))
    for name in ("entities", "changes", "visibility"):
        if not isinstance(value.get(name, []), list):
            raise InvalidInput(f"回件的 {name} 须为列表")
    _avoid_reserved(value, set(packet.get("reserved", ())), packet_id)
    reply = Reply({}, [], {})
    for known in packet["known"]:
        names = [{"name": n["name"], "order": n["order"]} for n in known["names"]]
        reply.entities[known["id"]] = {
            **{"id": known["id"], "kind": known["kind"], "names": names, "known": True}
        }
    for raw_entity in value.get("entities", []):
        _read_entity(raw_entity, reply, passage)
    owners = _owners(reply.entities)
    openings = {o["id"] for o in packet["open"]}
    local: dict[str, str] = {}
    for index, change in enumerate(value.get("changes", [])):
        name = change.get("id") if isinstance(change, dict) else None
        key = name if isinstance(name, str) and name else f"#{index + 1}"
        item_id = "i-" + digest([reply_id, key, index if key in local else 0])[:10]
        item = _read_item(change, item_id, reply.entities, owners, passage)
        if key in local:
            item["flags"].append("duplicate_id")
        local.setdefault(key, item_id)
        reply.items.append(item)
    for item in reply.items:
        if "ref" in item:
            target = local.get(item["ref"], item["ref"])
            opening = target in openings or any(
                other["id"] == target and other["kind"] == item["kind"] for other in reply.items
            )
            item["ref"] = target if opening and target != item["id"] else None
        if item["kind"] in _OPENING and item.get("op") != _OPENING[item["kind"]] and not item.get("ref"):
            item["flags"].append("no_ref")
        _settle(item)
    _read_visibility(value.get("visibility", []), reply, passage)
    return reply


def _avoid_reserved(value: Json, reserved: set[str], packet_id: str) -> None:
    """新编号碰巧与没有列给 AI 的旧编号相同时，换一个编号，不让两个人并成一个。"""
    clash = {
        e["id"]: f"{e['id']}~{packet_id[2:8]}"
        for e in value.get("entities", [])
        if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] in reserved
    }
    if clash:
        value["entities"] = [
            {**e, "id": clash.get(e["id"], e["id"])}
            if isinstance(e, dict) and isinstance(e.get("id"), str)
            else e
            for e in value["entities"]
        ]
        value["changes"] = [
            translate(c, clash) if isinstance(c, dict) else c for c in value.get("changes", [])
        ]
        for mark in value.get("visibility", []):
            if isinstance(mark, dict) and isinstance(mark.get("audience"), list):
                mark["audience"] = [clash.get(p, p) if isinstance(p, str) else p for p in mark["audience"]]


def _read_entity(raw: Any, reply: Reply, passage: Passage) -> None:
    if (
        not isinstance(raw, dict)
        or not isinstance(raw.get("id"), str)
        or not re.fullmatch(r"[^\s/\\\x00-\x1f]{1,120}", raw["id"])
        or raw.get("kind") not in ENTITY_KINDS
        or not isinstance(raw.get("names"), list)
    ):
        reply.problems.append(f"登记的人或物格式不对：{_brief(raw)}")
        return
    entity = reply.entities.setdefault(
        raw["id"], {"id": raw["id"], "kind": raw["kind"], "names": [], "known": False}
    )
    if entity["kind"] != raw["kind"]:
        reply.problems.append(f"{raw['id']} 登记了两种类型，保留 {entity['kind']}")
    for name in raw["names"]:
        given = name if isinstance(name, dict) else {}
        text, at = given.get("name"), given.get("at")
        if not isinstance(text, str) or not text.strip():
            reply.problems.append(f"{raw['id']} 的名字格式不对：{_brief(name)}")
        elif not isinstance(at, str) or at not in passage.places or text not in passage.text(at):
            reply.problems.append(f"{raw['id']} 的名字“{text}”不在所指段落里，未采用")
        elif text not in {n["name"] for n in entity["names"]}:
            entity["names"].append({"name": text, "order": list(passage.order(at))})


def _owners(entities: Mapping[str, Json]) -> dict[str, set[str]]:
    owners: dict[str, set[str]] = defaultdict(set)
    for entity in entities.values():
        for name in entity["names"]:
            owners[name["name"]].add(entity["id"])
    return owners


def _read_item(
    raw: Any, item_id: str, entities: Mapping[str, Json], owners: Mapping[str, set[str]], passage: Passage
) -> Json:
    item: Json = {"id": item_id, "kind": None, "status": ACCEPTED, "flags": [], "evidence": []}
    problem = _shape(raw)
    if problem:
        return {**item, "flags": ["malformed"], "detail": problem, "raw": _brief(raw)}
    rules = _FIELDS[raw["kind"]]
    fields = [*rules, "basis", "by", "past", "note"]
    nullable = {k for k, rule in rules.items() if isinstance(rule, str) and rule.endswith("0")}
    item["kind"] = raw["kind"]
    item.update({k: raw[k] for k in fields if raw.get(k) is not None or k in nullable})
    for name in ("amount", "value"):
        if isinstance(item.get(name), (int, Decimal)):
            item[name] = plain(item[name])
    flags = item["flags"]
    item.setdefault("basis", SHOWN)
    if item["basis"] == INFERRED:
        flags.append("inferred")
    people = participants(item)
    if any(p not in entities for p in people):
        flags.append("unknown_entity")
    for piece in [raw, *raw.get("also", [])]:
        at, quote = piece["at"], piece["quote"]
        if at not in passage.places:
            flags.append("bad_location")
            continue
        spans = occurrences(passage.text(at), quote)
        if not spans:
            flags.append("quote_not_found")
            item["evidence"].append({"at": at, "quote": quote, "span": None})
            continue
        if len(spans) > 1:
            flags.append("quote_ambiguous")
        start, end = spans[0]
        item["evidence"].append(
            {"at": at, "quote": quote, "span": [start, end], "order": list(passage.order(at, start))}
        )
    if _is_fatal(flags):
        return item
    paragraphs = [passage.text(e["at"]) for e in item["evidence"]]
    for person in people:
        names = {n["name"] for n in entities[person]["names"]}
        used = {n for n in names if any(n in p for p in paragraphs)}
        if not names:
            flags.append("unplaced_entity")
        elif not used:
            flags.append("unnamed")
        elif all(len(owners[n]) > 1 for n in used):
            flags.append("shared_name")
    amount = item.get(_AMOUNTS.get(item["kind"], ""))
    if amount is not None and not any(_states(e["quote"], amount) for e in item["evidence"]):
        flags.append("number_not_quoted")
    if item["kind"] in {"event", "state", "hold", "debt", "relation"} and item["basis"] == SHOWN:
        first = item["evidence"][0]
        if _in_dialogue(paragraphs[0], *first["span"]):
            flags.append("in_dialogue")
    return item


def _states(quote: str, amount: int | float | str) -> bool:
    """原句里有没有这个数。照抄原文的日期和数量按文字核对。"""
    if isinstance(amount, str):
        return _bare(amount) in _bare(quote)
    return Decimal(str(amount)) in numbers(quote)


def _bare(text: str) -> str:
    return re.sub(r"\s", "", text)


def _shape(raw: Any) -> str | None:
    """返回第一处不合格式的地方。"""
    if not isinstance(raw, dict):
        return "变化须为对象"
    fields = _FIELDS.get(raw.get("kind", ""))
    if fields is None:
        return f"不认识的 kind：{raw.get('kind')}"
    for name, rule in fields.items():
        value = raw.get(name)
        optional = isinstance(rule, str) and rule[-1] in "?0"
        if value is None:
            if optional and (rule[-1] == "?" or name in raw):
                continue
            return f"缺少 {name}"
        if isinstance(rule, set):
            good = isinstance(value, str) and value in rule
        elif isinstance(value, (int, Decimal)) and rule.startswith(("number", "measured")):
            good = not isinstance(value, bool) and value >= 0
        elif rule.startswith("number"):
            good = False
        elif rule == "people":
            good = isinstance(value, list) and bool(value) and all(isinstance(v, str) for v in value)
        else:
            good = isinstance(value, str) and bool(value.strip())
        if not good:
            return f"{name} 的取值不对：{_brief(value)}"
    if raw["kind"] == "debt" and raw["amount"] is not None and raw["unit"] is None:
        return "写了金额就要写 unit"
    basis = raw.get("basis", SHOWN if raw["kind"] == "thread" else None)
    if basis not in {SHOWN, SAID, THOUGHT, INFERRED}:
        return "basis 须为 shown、said、thought 或 inferred"
    if basis in {SAID, THOUGHT} and not isinstance(raw.get("by"), str):
        return "said 和 thought 须用 by 写明是谁"
    if not isinstance(raw.get("past", False), bool):
        return "past 须为 true 或 false"
    also = raw.get("also", [])
    if not isinstance(also, list):
        return "also 须为列表"
    for piece in [raw, *also]:
        if not isinstance(piece, dict) or not all(
            isinstance(piece.get(k), str) and piece[k].strip() for k in ("at", "quote")
        ):
            return "每处依据都须有 at 和 quote"
    return None


def _in_dialogue(text: str, start: int, end: int) -> bool:
    """整句都在同一段引号里。"""
    depth = 0
    for index, c in enumerate(text[:end]):
        if index == start and depth == 0:
            return False
        if c in "“「":
            depth += 1
        elif c in "”」":
            depth = max(0, depth - 1)
            if index >= start and depth == 0 and index < end - 1:
                return False
    return True


def _spread(raw: Iterable[Any], passage: Passage) -> Iterable[Any]:
    """把“首段..末段”展开成逐段。写法不对的原样交给后面报告。"""
    places = list(passage.places)
    for mark in raw:
        at = mark.get("at") if isinstance(mark, dict) else None
        first, dots, last = at.partition("..") if isinstance(at, str) else ("", "", "")
        if dots and first in passage.places and last in passage.places:
            run = places[places.index(first) : places.index(last) + 1]
            if run and first.rpartition("/")[0] == last.rpartition("/")[0]:
                yield from ({**mark, "at": place} for place in run)
                continue
        yield mark


def _read_visibility(raw: list[Any], reply: Reply, passage: Passage) -> None:
    for mark in _spread(raw, passage):
        at = mark.get("at") if isinstance(mark, dict) else None
        audience = mark.get("audience") if isinstance(mark, dict) else None
        if at not in passage.places or not isinstance(audience, list):
            reply.problems.append(f"可见范围格式不对或段落不存在：{_brief(mark)}")
        elif any(reply.entities.get(p, {}).get("kind") not in {"person", "group"} for p in audience):
            reply.problems.append(f"{at} 的可见范围用到了没有登记的人")
        elif at in reply.visibility:
            reply.problems.append(f"{at} 标注了两次可见范围，保留第一次")
        else:
            reply.visibility[at] = sorted(set(audience))


# ---- 对齐人和物 ----


def align(left: Mapping[str, Json], right: Mapping[str, Json]) -> dict[str, str]:
    """按名字把 right 的编号对应到 left。同名而分不清时不对应，留给复核。"""
    owners = (_owners(left), _owners(right))
    scores: list[tuple[float, str, str]] = []
    for b in right.values():
        for a in left.values():
            if (a["kind"] == "person") != (b["kind"] == "person"):
                continue
            if a["known"] and b["known"]:
                score = 1000.0 if a["id"] == b["id"] else 0.0
            else:
                score = _name_score(a, b, owners)
            if score:
                scores.append((score, a["id"], b["id"]))
    matched: dict[str, str] = {}
    taken: set[str] = set()
    for score, a_id, b_id in sorted(scores, key=lambda s: (-s[0], s[1], s[2])):
        if a_id in taken or b_id in matched:
            continue
        rivals = [
            s
            for s in scores
            if s[0] == score
            and ((s[1] == a_id) != (s[2] == b_id))
            and s[1] not in taken
            and s[2] not in matched
        ]
        if not rivals:
            matched[b_id] = a_id
            taken.add(a_id)
    return matched


def _name_score(a: Json, b: Json, owners: tuple[Mapping[str, set[str]], Mapping[str, set[str]]]) -> float:
    ours, theirs = ({n["name"] for n in x["names"]} for x in (a, b))
    score = sum(2.0 / max(len(owners[0][n]), len(owners[1][n])) for n in ours & theirs)
    if not score:
        pairs = [(x, y) for x in ours for y in theirs if min(len(x), len(y)) >= 2 and (x in y or y in x)]
        score = max((min(len(x), len(y)) / max(len(x), len(y)) for x, y in pairs), default=0.0)
    return score


def translate(item: Json, mapping: Mapping[str, str]) -> Json:
    """换用另一套编号。"""
    changed = dict(item)
    for name in _REFERENCES:
        value = item.get(name)
        if isinstance(value, list):
            changed[name] = [mapping.get(v, v) if isinstance(v, str) else v for v in value]
        elif isinstance(value, str):
            changed[name] = mapping.get(value, value)
    return changed


def participants(item: Json) -> list[str]:
    found: list[str] = []
    for name in _REFERENCES:
        value = item.get(name)
        found += value if isinstance(value, list) else [value] if value is not None else []
    return list(dict.fromkeys(found))


# ---- 比较两条变化 ----

_SAME_UNIT = {"文": "文", "大钱": "文", "铜钱": "文", "元": "元", "块": "元", "洋钱": "元", "银元": "元"}


def unit_of(text: str) -> str:
    """只统一同一币种的写法，不换算。"""
    text = re.sub(r"^个", "", text.strip())
    return _SAME_UNIT.get(text) or _SAME_UNIT.get(text.removesuffix("钱")) or text


# 哪些字段决定说的是同一件事，哪些字段不同就算说法冲突
_IDENTITY = {
    **{"name": ("name",), "state": ("who",), "relation": ("who", "to"), "event": (), "know": ("who",)},
    **{"hold": ("item",), "debt": (), "number": ("value",), "promise": ("who",), "thread": ("op",)},
}
_CONTENT = {
    **{"name": ("who", "op"), "know": ("stance",), "hold": ("to",)},
    **{"debt": ("who", "to", "op", "amount", "unit"), "promise": ("op", "to")},
}
_LOOSE = {"name", "hold", "debt", "number"}  # 字段足以辨认，内容全同时依据落在同一段即可


def compare(a: Json, b: Json) -> tuple[float, list[str]] | None:
    """两条变化说的是不是同一件事。是则返回贴合程度和互相冲突的字段。"""
    if a["kind"] != b["kind"] or a["kind"] is None:
        return None
    if any(not same_value(a.get(n), b.get(n), n) for n in _IDENTITY[a["kind"]]):
        return None
    if a["kind"] == "event" and not set(a["who"]) & set(b["who"]):
        return None
    overlap = _overlap(a, b)
    places = ({e["at"] for e in x["evidence"]} for x in (a, b))
    if not overlap and (a["kind"] not in _LOOSE or not set.intersection(*places)):
        return None
    differing = [n for n in _CONTENT.get(a["kind"], ()) if _value(a, n) != _value(b, n)]
    if a["kind"] == "promise" and "to" in differing and None in (a.get("to"), b.get("to")):
        differing.remove("to")
    if a["kind"] != "thread":
        if a["basis"] != b["basis"]:
            differing.append("basis")
        elif a["basis"] in {SAID, THOUGHT} and a["by"] != b["by"]:
            differing.append("by")
    if differing and not overlap:
        return None  # 同一段里先后发生的两件事，不是同一件事的两种说法
    return overlap - len(differing), differing


def same_value(a: Any, b: Any, name: str = "value") -> bool:
    """照抄的日期一方多抄了年月，仍算同一个。编号、名字和数目必须完全相同。"""
    if name == "value" and isinstance(a, str) and isinstance(b, str):
        return _bare(a) in _bare(b) or _bare(b) in _bare(a)
    return bool(a == b)


def _value(item: Json, name: str) -> Any:
    if name == "unit" and item["kind"] == "debt" and item["amount"] is None:
        return None  # 没写数目时，单位只是提取者随手填的
    value = item.get(name)
    return unit_of(value) if name == "unit" and value is not None else value


def _overlap(a: Json, b: Json) -> float:
    """原句重合的比例，以较短的一句为准。"""
    best = 0.0
    for x in a["evidence"]:
        for y in b["evidence"]:
            if x["at"] == y["at"] and x["span"] and y["span"]:
                shared = min(x["span"][1], y["span"][1]) - max(x["span"][0], y["span"][0])
                shortest = min(len(x["quote"]), len(y["quote"]))
                best = max(best, shared / shortest)
    return best


def pair(left: Sequence[Json], right: Sequence[Json]) -> list[tuple[Json, Json, list[str]]]:
    """一一配对，先配最贴合的。"""
    candidates = []
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            result = compare(a, b)
            if result is not None:
                candidates.append((-result[0], i, j, result[1]))
    pairs, used_left, used_right = [], set(), set()
    for _, i, j, differing in sorted(candidates, key=lambda c: c[:3]):
        if i not in used_left and j not in used_right:
            used_left.add(i)
            used_right.add(j)
            pairs.append((left[i], right[j], differing))
    return pairs


# ---- 合并两次独立提取 ----


def reconcile(first: Reply, second: Reply | None, passage: Passage) -> Json:
    """没有第二份回件时，全部留待独立查漏。"""
    entities = {k: {**v, "names": list(v["names"])} for k, v in first.entities.items()}
    second = second or Reply({}, [], {})
    mapping = align(first.entities, second.entities)
    for entity in second.entities.values():
        target = mapping.get(entity["id"])
        if target is None:
            target = entity["id"] if entity["id"] not in entities else entity["id"] + "~2"
            mapping[entity["id"]] = target
            entities[target] = {**entity, "id": target, "names": []}
        have = {n["name"] for n in entities[target]["names"]}
        entities[target]["names"] += [n for n in entity["names"] if n["name"] not in have]

    ours = [i for i in first.items if i["status"] != REJECTED]
    theirs = [translate(i, mapping) for i in second.items if i["status"] != REJECTED]
    items = [i for i in first.items if i["status"] == REJECTED]
    items += [translate(i, mapping) for i in second.items if i["status"] == REJECTED]
    replaced: dict[str, str] = {}
    paired: set[str] = set()
    for a, b, differing in pair(ours, theirs):
        paired |= {a["id"], b["id"]}
        if differing:
            for one, other in ((a, b), (b, a)):
                doubt = {"rival": other["id"], "differs": differing}
                items.append({**one, "flags": [*one["flags"], "disagree"], **doubt})
        else:
            kept, dropped = (a, b) if _weight(a) <= _weight(b) else (b, a)
            replaced[dropped["id"]] = kept["id"]
            remaining = [f for f in kept["flags"] if f not in MINOR]
            items.append({**kept, "flags": remaining, "agreed": True})
    alone = [[i for i in side if i["id"] not in paired] for side in (ours, theirs)]
    agreed = [[i for i in side if i["id"] in {*replaced, *replaced.values()}] for side in (ours, theirs)]
    # 两条都没有配对时只提醒后一份回件的那条，否则两条都可能被当成重复而拒绝
    for side, counted, unpaired in ((alone[0], agreed[1], []), (alone[1], agreed[0], alone[0])):
        for item in side:
            twin = _twin(item, counted, unpaired)
            item["flags"].append("maybe_repeat" if twin else "found_once")
            if twin:
                item["same_as"] = replaced.get(twin, twin)
            items.append(item)
    for item in items:
        if item.get("ref") in replaced:
            item["ref"] = replaced[item["ref"]]
        _settle(item)

    visibility = {}
    for at in passage.places:
        a = first.visibility.get(at)
        b = second.visibility.get(at)
        b = None if b is None else sorted(mapping[p] for p in b)
        if a is not None or b is not None:
            visibility[at] = {"audience": a if a == b else None, "agreed": a == b, "versions": [a, b]}
    problems = [*first.problems, *second.problems]
    items.sort(key=_position)
    return {"entities": entities, "items": items, "visibility": visibility, "problems": problems}


def _twin(item: Json, counted: Sequence[Json], unpaired: Sequence[Json]) -> str | None:
    """两份回件从不同段落引出同一笔账或同一个承诺时会各成一条。从另一份回件中找出可能的那一条。"""
    if item["kind"] == "debt" and item["op"] != "balance":
        fields, pool = ("kind", "who", "to", "op", "amount", "unit"), [*counted, *unpaired]
    elif item["kind"] == "promise" and item["op"] == "made":
        fields, pool = ("kind", "who", "op"), unpaired
    else:
        return None
    return next((o["id"] for o in pool if all(_value(o, f) == _value(item, f) for f in fields)), None)


def _weight(item: Json) -> int:
    return sum(f not in MINOR for f in item["flags"])


def _position(item: Json) -> tuple[Any, ...]:
    orders = [e["order"] for e in item["evidence"] if e.get("order")]
    return (0, *orders[0], item["id"]) if orders else (1, item["id"])


def _is_fatal(flags: Iterable[str]) -> bool:
    return any(f in FATAL for f in flags)


def _settle(item: Json) -> None:
    item["flags"] = list(dict.fromkeys(item["flags"]))
    if _is_fatal(item["flags"]):
        item["status"] = REJECTED
    else:
        item["status"] = PENDING if item["flags"] else ACCEPTED


# ---- 复核 ----


def apply_review(result: Json, raw: str, packet_id: str) -> None:
    """按复核决定处理待核项。复核不能推翻格式、位置和原句的核对结果，也不能把推断变成事实。"""
    value = read_raw(raw, review=True)
    if value.get("packet") != packet_id or not isinstance(value.get("decisions"), list):
        raise InvalidInput("复核回件须含同一材料编号和 decisions 列表", expected=packet_id)
    items = {i["id"]: i for i in result["items"] if i["status"] == PENDING}
    decided: dict[str, str] = {}
    for decision in value["decisions"]:
        given = decision if isinstance(decision, dict) else {}
        item = items.get(str(given.get("id")))
        if item is None or given.get("decision") not in {"accept", "reject", "unsure"}:
            result["problems"].append(f"复核决定格式不对，或所指条目不在待核之列：{_brief(decision)}")
            continue
        if item["id"] in decided:
            result["problems"].append(f"{item['id']} 有两个复核决定，保留第一个")
            continue
        decided[item["id"]] = given["decision"]
        item["review"] = {k: given[k] for k in ("decision", "reason") if isinstance(given.get(k), str)}
    for item_id, decision in decided.items():
        item = items[item_id]
        rival = item.get("rival")
        if decision == "reject":
            item["flags"].append("review_rejected")
        elif decision == "accept":
            if decided.get(rival) == "accept":
                item["flags"] = ["review_conflict"]
            else:
                item["flags"] = [f for f in item["flags"] if f in BARRED]
                if rival in items:
                    items[rival]["flags"].append("rival_chosen")
    for item in items.values():
        _settle(item)


# ---- 工具 ----


def plain(value: int | Decimal) -> int | float:
    """整数存成整数，避免 20 和 20.0 被当成两个数。"""
    return int(value) if value == int(value) else float(value)


def describe(item: Json) -> Json:
    """去掉程序内部字段，只留给人或 AI 阅读的内容，不说明来自哪一份回件。"""
    hidden = {"status", "flags", "agreed", "review", "rival", "differs", "same_as"}
    shown = {k: v for k, v in item.items() if k not in hidden}
    return {**shown, "evidence": [{"at": e["at"], "quote": e["quote"]} for e in item["evidence"]]}


def _brief(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)[:200]
