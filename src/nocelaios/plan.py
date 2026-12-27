"""计划库：分版保存主创对未来的设想。

- 五级计划（全书、卷、单元、章、场）、长线、局面和作者硬要求放在同一份计划里，用编号互相引用。
- 每版只记对上一版的改动和理由。旧版、没选用的版本和放弃的方案一直可读。
- 保存不等于选用。选定要单独进行，并记下是谁选的。
- 计划只改未来。已写成的章不能再改计划，保存计划也不改原文和故事记忆。
- 每版绑定“写到哪里”。回看较早的时点只能看到当时已有的计划。
- 所依赖的事实在保存时记下当时的样子，以后逐项对照。

到期、逾期、依据变动和重复局面的检查在 longline.py。
"""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from . import memory
from .errors import Conflict, InvalidInput, NotFound
from .extraction import ASPECTS, SHOWN, participants
from .library import _ID, Library
from .search import Passages, passages
from .text import canonical, digest

Json = dict[str, Any]

FORMAT = "n12-1"
LEVELS = {"book": "全书", "volume": "卷", "unit": "单元", "chapter": "章", "scene": "场"}
KINDS = {**LEVELS, "line": "长线", "round": "局面", "rule": "硬要求"}
SOURCES = {"author": "作者硬要求", "wish": "作者偏好", "lead": "主创建议"}
READER = "reader"

ACTIVE, DROPPED, PAID, BLANK = "active", "dropped", "paid", "blank"
RESULTS = {PAID: "兑现", BLANK: "留白"}

# 每类内容可写的字段。common 各类都有
_COMMON = {"text": "text", "source": "source", "needs": "needs"}
_FIELDS: dict[str, dict[str, str]] = {
    **{level: {"in": "id", "chapters": "range"} for level in LEVELS},
    "line": {
        **{"in": "id", "who": "ids", "due": "range", "refs": "ids", "props": "texts"},
        **{"after": "text", "rest": "chapter", "hide": "hide"},
    },
    "round": {
        **{"in": "id", "chapters": "range", "against": "ids"},
        **{"trouble": "text", "move": "text", "result": "text", "shift": "text"},
        **{"evidence": "quotes", "differs": "differs"},
    },
    "rule": {},
}
_REQUIRED = {
    "chapter": ("text", "chapters"),
    "scene": ("text", "chapters"),
    "round": ("text", "chapters", "trouble", "move", "result"),
}
_FACTS = {"holder": 1, "debt": 2, "state": 2, "relation": 2, "number": 2, "opening": 1}  # 各需几个编号
_BINDING = ("text", "source", "chapters", "due", "after", "hide")  # 作者定下以后不能自行改的
_BOOKKEEPING = ("status", "settled", "reason", "version", "bound")
_EDIT_FIELDS = {
    "drop": ({"id", "why"}, {"approval"}),
    "keep": ({"id", "why"}, set[str]()),
    "settle": ({"id", "result", "evidence", "why"}, {"changed", "approval"}),
    "leave": ({"refs", "why"}, set[str]()),
}


# ---- 某一时点看得到的过去 ----


@dataclass(frozen=True)
class World:
    """截至某一时点的原文和故事状态，以及接下来要写第几章。"""

    passages: Passages
    story: memory.Story | None
    missing: tuple[str, ...]  # 还没有故事记忆的场，提醒可能不全
    chapter: int

    @classmethod
    def at(cls, library: Library, book: str, through: str | None, chapter: int | None = None) -> World:
        text = passages(library, book, through)
        story, missing = None, tuple(text.revisions)
        if through is not None and library.memory_sets(book):
            header, story = memory.history(library, book, through=through)
            missing = tuple(header["missing"])
        written = text.chapters()
        return cls(text, story, missing, chapter or (written[-1] + 1 if written else 1))

    @property
    def openings(self) -> dict[str, Json]:
        return self.story.openings if self.story else {}

    def names(self, identifier: str) -> list[str]:
        entity = self.story.entities.get(identifier) if self.story else None
        return [n["name"] for n in entity["names"]] if entity else []

    def chapter_of(self, at: str) -> int:
        return self.passages.by_at[at].info.chapter

    def has(self, piece: Mapping[str, str]) -> bool:
        place = self.passages.by_at.get(piece["at"])
        return place is not None and piece["quote"] in place.text

    def find(self, groups: Sequence[Sequence[str]]) -> list[int]:
        """同一段里每组词都至少出现一个的段落。"""
        return [p.index for p in self.passages.places if matches(groups, p.text)]

    def changes_at(self, at: str, who: str | None = None, skip: Sequence[str] = ()) -> list[Json]:
        """故事记忆在这一段登记过的实际变化，可只看与某人有关的。说过、想过和悬念不算。"""
        return [
            item
            for item in (self.story.items if self.story else ())
            if item["id"] not in skip and is_change(item)
            if who is None or who in participants(item)
            if any(e["at"] == at for e in item["evidence"])
        ]


def is_change(item: Mapping[str, Any]) -> bool:
    return item["kind"] != "thread" and item.get("basis") == SHOWN


def matches(groups: Sequence[Sequence[str]], text: str) -> bool:
    return all(any(word in text for word in group) for group in groups)


def closed(opening: Mapping[str, Any]) -> bool:
    return opening["status"] != "open"


def timing(due: Sequence[int], chapter: int) -> tuple[str, int]:
    """离预计区间还差几章、到期后还剩几章，或已经逾期几章。"""
    if chapter > due[1]:
        return "overdue", chapter - due[1]
    if chapter >= due[0]:
        return "due", due[1] - chapter
    return "early", due[0] - chapter


# ---- 依据 ----


def look(world: World, items: Mapping[str, Json], need: Mapping[str, Any]) -> tuple[Any, str | None]:
    """一条依据现在的样子。取不到时说明原因。"""
    if "at" in need:
        return None, None if world.has(need) else "原文里已经没有这句话"
    if "absent" in need:
        found = world.find(need["absent"])
        places = [world.passages.places[i].at for i in found[:3]]
        return None, f"当时没有查到，现在有了：{'、'.join(places)}" if found else None
    if "on" in need:
        target = items.get(need["on"])
        if target is None or target["status"] == DROPPED:
            return None, "所依赖的计划已经放弃"
        return stamp(target), None
    if world.story is None:
        return None, "没有故事记忆可查"
    name = next(k for k in _FACTS if k in need)
    keys = need[name] if isinstance(need[name], list) else [need[name]]
    facts = world.story.summary
    if name == "opening":
        opening = world.openings.get(keys[0])
        if opening is None:
            return None, "所指的承诺或线索不在记录里"
        return [opening["status"], opening["what"], opening.get("due")], None
    people = keys[:1] if name in {"holder", "state", "number"} else keys
    unknown = [k for k in people if k not in world.story.entities]
    if unknown:
        return None, f"时点之前没有登记过 {'、'.join(unknown)}"
    if name == "holder":
        entry = facts["holders"].get(keys[0], {})
        return entry.get("disputed") or entry.get("holder"), None
    if name == "debt":
        owed = [[d["unit"], d["balance"]] for d in facts["debts"] if [d["who"], d["to"]] == keys]
        return sorted(owed, key=canonical), None
    if name == "state":
        return facts["states"].get(keys[0], {}).get(keys[1], {}).get("value"), None
    if name == "relation":
        steps = facts["relations"].get("→".join(keys))
        return steps[-1]["value"] if steps else None, None
    found = [n for n in facts["numbers"] if [n["who"], n["measure"]] == keys]
    return [found[0]["value"], found[0].get("unit")] if found else None, None


def content(item: Mapping[str, Any]) -> Json:
    return {k: v for k, v in item.items() if k not in _BOOKKEEPING}


def stamp(item: Mapping[str, Any]) -> str:
    """内容标识。只有内容改了才变，重新确认依据不算改。"""
    return digest(canonical(content(item)))[:16]


# ---- 读取 ----


@dataclass(frozen=True)
class Plan:
    """逐版改动合起来的结果。items 含已放弃和已兑现的，left 是主创决定随它去的承诺。"""

    id: str
    book: str
    through: str | None
    chapter: int
    items: dict[str, Json]
    left: dict[str, Json]
    versions: tuple[str, ...]

    def written(self, item: Mapping[str, Any]) -> bool:
        return is_written(item, self.chapter)


def is_written(item: Mapping[str, Any], chapter: int) -> bool:
    """这一级计划所管的章是否都已写完。"""
    return item["kind"] in LEVELS and "chapters" in item and bool(item["chapters"][1] < chapter)


def load(library: Library, plan_id: str) -> Plan:
    chain: list[tuple[str, Json]] = []
    wanted: str | None = plan_id
    while wanted is not None:
        payload = library.load_entry("plan", wanted)
        chain.append((wanted, payload))
        wanted = payload["base"]
    items: dict[str, Json] = {}
    left: dict[str, Json] = {}
    for version, payload in reversed(chain):
        for edit in payload["edits"]:
            _apply(items, left, edit, version)
        _attach(items, left, payload["bound"])
    last = chain[0][1]
    return Plan(
        **{"id": plan_id, "book": last["book"], "through": last["through"], "chapter": last["chapter"]},
        **{"items": items, "left": left, "versions": tuple(v for v, _ in reversed(chain))},
    )


def _apply(items: dict[str, Json], left: dict[str, Json], edit: Mapping[str, Any], version: str) -> None:
    op = edit["op"]
    if op == "leave":
        left.update({ref: {"why": edit["why"]} for ref in edit["refs"]})
        return
    old = items.get(edit["id"], {})
    if op == "set":
        fields = {k: v for k, v in edit.items() if k not in {"op", "why", "approval"}}
        new = {k: v for k, v in {**content(old), **fields}.items() if v is not None}
        same = bool(old) and content(old) == new
        items[edit["id"]] = {
            **new,
            "status": ACTIVE,
            "version": old["version"] if same else version,
            "bound": old.get("bound", {}),
        }
    elif op == "drop":
        for identifier in [edit["id"], *_below(items, edit["id"])]:
            items[identifier] = {**items[identifier], "status": DROPPED, "reason": edit["why"]}
    elif op == "settle":
        settled = {k: edit[k] for k in ("evidence", "changed", "why") if k in edit}
        items[edit["id"]] = {**old, "status": edit["result"], "settled": settled}


def _attach(items: dict[str, Json], left: dict[str, Json], bound: Mapping[str, Any]) -> None:
    for identifier, value in bound["items"].items():
        items[identifier]["bound"] = value
    for ref, value in bound["left"].items():
        left[ref].update(value)


def _below(items: Mapping[str, Json], identifier: str) -> list[str]:
    """仍在用的下级计划，长线和局面不随上级一起放弃。"""
    found = []
    for item in items.values():
        if item.get("in") == identifier and item["kind"] in LEVELS and item["status"] == ACTIVE:
            found += [item["id"], *_below(items, item["id"])]
    return found


def current(library: Library, book: str, through: str | None = None, until: str | None = None) -> Plan | None:
    """截至某一时点选定的计划。后来才定的计划看不到，它可能已经知道后文。"""
    if book not in library.books():
        return None
    order = {s.id: (s.chapter, s.ordinal) for s in library.scenes(book)}
    limit = _position(order, through)
    for choice in reversed(library.plan_choices(book)):
        payload = library.load_entry("plan", choice["plan"])
        position = _position(order, payload["through"])
        if position < limit or (position == limit and until is None):
            return load(library, choice["plan"])
    return None


def _position(order: Mapping[str, tuple[int, int]], scene: str | None) -> tuple[int, int]:
    if scene is None:
        return (0, 0)
    if scene not in order:
        raise NotFound("场不存在", scene=scene)
    return order[scene]


def listing(library: Library, book: str) -> list[Json]:
    """全部版本，包括没有选用的。"""
    choices = library.plan_choices(book)
    chosen = {c["plan"]: c for c in choices}
    found = []
    for row in library.plans(book):
        payload = library.load_entry("plan", row["plan"])
        entry = {**row, **{k: payload[k] for k in ("base", "through", "chapter", "by", "why")}}
        if row["plan"] in chosen:
            entry["chosen_by"] = chosen[row["plan"]]["by"]
        found.append({**entry, "current": bool(choices) and row["plan"] == choices[-1]["plan"]})
    return found


def trace(library: Library, plan_id: str, item_id: str) -> list[Json]:
    """一项内容从最初到这一版的历次改动，含理由和作者原话。"""
    found = []
    for version in load(library, plan_id).versions:
        payload = library.load_entry("plan", version)
        for edit in payload["edits"]:
            if edit.get("id") == item_id or item_id in edit.get("refs", ()) and edit["op"] == "leave":
                scope = {k: payload[k] for k in ("through", "chapter", "by")}
                found.append({"plan": version, **scope, "reason": payload["why"], "edit": edit})
    if not found:
        raise NotFound("计划里没有这一项", id=item_id)
    return found


# ---- 选定 ----


def choose(library: Library, plan_id: str, by: str, *, expect: str | None = None) -> Json:
    """选定一版。接着当前版本往下改的可以直接选，改走另一条方向时须说明看到的当前版本。"""
    if not isinstance(by, str) or not by.strip():
        raise InvalidInput("须写明由谁选定")
    with library.transaction():
        plan = load(library, plan_id)
        choices = library.plan_choices(plan.book)
        now = choices[-1]["plan"] if choices else None
        if expect is None and now is not None and now not in plan.versions:
            raise Conflict(
                "这一版不是从当前计划改来的，选用会放弃当前计划。确认后用 expect 写明当前版本",
                chosen=now,
                plan=plan_id,
            )
        changed = library.choose_plan(plan.book, plan_id, by, expect=now if expect is None else expect)
    return {"book": plan.book, "previous": now, "chosen": plan_id, "changed": changed}


# ---- 保存新版 ----


def propose(library: Library, value: Mapping[str, Any]) -> tuple[str, bool]:
    """保存一版计划，不会自动选用。不合要求时一次列出全部问题，什么都不保存。"""
    given = _submission(value)
    book = given["book"]
    with library.transaction():
        library.add_book(book)
        base = load(library, given["base"]) if given.get("base") else None
        through = given.get("through")
        scenes = library.scenes(book)
        order = {s.id: (s.chapter, s.ordinal) for s in scenes}
        if through is None and any(s.active for s in scenes):
            raise InvalidInput("书里已有正文，须用 through 写明写到哪一场")
        world = World.at(library, book, through, given.get("chapter"))
        if through is not None and world.chapter < order[through][0]:
            raise InvalidInput("chapter 是接下来要写的章，不能早于已写到的章", chapter=world.chapter)
        if base is not None:
            if base.book != book:
                raise InvalidInput("所依据的计划属于另一本书", base=base.id)
            if _position(order, base.through) > _position(order, through) or base.chapter > world.chapter:
                raise InvalidInput(
                    "所依据的计划写于更晚的时点，已经知道后文", base=base.id, through=base.through
                )
        draft = _Draft(world, base)
        for number, edit in enumerate(given["edits"], 1):
            draft.edit(number, edit)
        bound = draft.finish()
        payload = {
            **{"format": FORMAT, "book": book, "base": base.id if base else None},
            **{"through": through, "chapter": world.chapter, "by": given["by"], "why": given["why"]},
            **{"edits": given["edits"], "bound": bound},
        }
        return library.save_entry("plan", book, payload)


def _submission(value: Any) -> Json:
    required, optional = {"book", "by", "why", "edits"}, {"base", "through", "chapter"}
    if not isinstance(value, Mapping):
        raise InvalidInput("计划须为 JSON 对象")
    missing, unknown = sorted(required - set(value)), sorted(set(value) - required - optional)
    if missing or unknown:
        raise InvalidInput("计划的字段不符合格式", missing=missing, unknown=unknown)
    given: Json = json.loads(canonical(dict(value)))
    wrong = [k for k in ("book", "by", "why") if _wrong("text", given[k])]
    wrong += [k for k in ("base", "through") if given.get(k) is not None and _wrong("text", given[k])]
    wrong += ["chapter"] if given.get("chapter") is not None and _wrong("chapter", given["chapter"]) else []
    wrong += ["edits"] if not isinstance(given["edits"], list) or not given["edits"] else []
    if wrong:
        raise InvalidInput("计划的字段类型不对", fields=wrong)
    return given


class _Draft:
    """在上一版的副本上逐处改动并核对。"""

    def __init__(self, world: World, base: Plan | None) -> None:
        self.world = world
        self.items = copy.deepcopy(base.items) if base else {}
        self.left = copy.deepcopy(base.left) if base else {}
        self.existing = set(self.items)
        self.problems: list[str] = []
        self.fresh: dict[str, set[str]] = {}  # 这次要重新绑定依据的项，以及涉及哪些字段
        self.passed: list[str] = []

    def edit(self, number: int, edit: Any) -> None:
        op = edit.get("op") if isinstance(edit, dict) else None
        check = {"set": self._set, "drop": self._drop, "keep": self._keep}
        check |= {"settle": self._settle, "leave": self._leave}
        if op not in check:
            self.problems.append(f"第 {number} 处改动：op 须为 {'、'.join(check)}")
            return
        found = self._form(edit) if op != "set" else []
        if not found:
            found = check[op](edit)
        if found:
            about = edit.get("id") or "、".join(map(str, edit.get("refs") or [])) or op
            self.problems += [f"第 {number} 处改动（{about}）：{problem}" for problem in found]
        else:
            _apply(self.items, self.left, edit, "")

    def _form(self, edit: Json) -> list[str]:
        required, optional = _EDIT_FIELDS[edit["op"]]
        given = set(edit) - {"op"}
        found = [f"缺少 {k}" for k in sorted(required - given)]
        found += [f"不认识的字段 {k}" for k in sorted(given - required - optional)]
        if found:
            return found
        found += [f"{k} 须为文字" for k in ("why", "approval") if k in edit and _wrong("text", edit[k])]
        if "id" in edit and (not isinstance(edit["id"], str) or edit["id"] not in self.items):
            found.append("计划里没有这一项")
        elif "id" in edit and self.items[edit["id"]]["status"] == DROPPED:
            found.append("这一项已经放弃，要恢复请用 set 重新写出")
        return found

    def _approved(self, edit: Json, old: Json | None, new: Json | None = None) -> list[str]:
        """作者定的事和全书承诺，改动时须附作者原话。new 为空表示放弃或留白。"""
        if edit.get("approval"):
            return []
        if old is not None and old["status"] != DROPPED:
            binding = ("text", "source") if old["kind"] == "book" else _BINDING
            fixed = old["kind"] == "book" or old.get("source") == "author"
            if fixed and (new is None or any(old.get(k) != new.get(k) for k in binding)):
                return ["这是作者的硬要求或全书承诺，改动须在 approval 附上作者原话"]
        source = (new or {}).get("source")
        if source in {"author", "wish"} and (old or {}).get("source") != source:
            return ["标为作者的要求或偏好时，须在 approval 附上作者原话"]
        return []

    def _set(self, edit: Json) -> list[str]:
        identifier = edit.get("id")
        if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or identifier == READER:
            return ["id 须为 1 至 120 个字符，不含空白和斜杠，也不能是 reader"]
        old = self.items.get(identifier)
        kind = edit.get("kind") or (old or {}).get("kind")
        if kind not in KINDS or (old and kind != old["kind"]):
            return ["kind 不能改" if old else f"kind 须为 {'、'.join(KINDS)}"]
        fields = {k: v for k, v in edit.items() if k not in {"op", "why", "approval"}}
        new = {k: v for k, v in {**content(old or {}), **fields}.items() if v is not None}
        found = _shape(new)
        found += [f"{k} 须为文字" for k in ("why", "approval") if k in edit and _wrong("text", edit[k])]
        if found:
            return found
        found += self._approved(edit, old, new)
        if kind in LEVELS:
            found += self._only_future(old, new)
        elif kind == "line":
            found += self._line(old, new, edit)
        elif kind == "round":
            found += self._round(new)
        found += [f"{ref} 不在这个时点的记录里" for ref in edit.get("refs") or () if not self._known(ref)]
        changed = set(edit) if old is None or old["status"] == DROPPED else {k for k in edit if k != "id"}
        self.fresh[identifier] = self.fresh.get(identifier, set()) | changed | {"in"}
        return found

    def _known(self, ref: str) -> bool:
        return ref in self.world.openings

    def _only_future(self, old: Json | None, new: Json) -> list[str]:
        """已写成的章不能补计划或改计划。写到一半的只能改后面。"""
        chapter = self.world.chapter
        if old is not None and is_written(old, chapter):
            return [f"第 {old['chapters'][1]} 章以前已经写成，计划不能再改"]
        started = old["chapters"][0] if old is not None and "chapters" in old else chapter
        if started < chapter and new.get("chapters", [0])[0] != started:
            return ["这一级已经动笔，起始章不能再改"]
        if "chapters" not in new:
            return []
        first, last = new["chapters"]
        if last < (chapter - 1 if started < chapter else chapter):
            return [f"第 {last} 章已经写过，计划只能写第 {chapter} 章起的事"]
        if new["kind"] in {"chapter", "scene"} and first != last:
            return ["章和场的 chapters 起止须相同"]
        return []

    def _line(self, old: Json | None, new: Json, edit: Json) -> list[str]:
        found = []
        if old is not None and old["status"] in RESULTS and not lost(self.world, old):
            return ["这条线已经兑现或留白，要写新的后续请另立一条"]
        if new.get("due") and new["due"] != (old or {}).get("due") and new["due"][1] < self.world.chapter:
            found.append(f"兑现区间已经过去，接下来要写第 {self.world.chapter} 章")
        return found

    def _round(self, new: Json) -> list[str]:
        evidence = new.get("evidence", [])
        found = self._quoted(evidence)
        if not found:
            first, last = new["chapters"]
            outside = [e["at"] for e in evidence if not first <= self.world.chapter_of(e["at"]) <= last]
            found += [f"{at} 不在所写的章里" for at in outside]
        if not evidence and new["chapters"][1] < self.world.chapter:
            found.append("已经写过的局面须附 evidence")
        others = new.get("differs", {}).get("from", [])
        found += [
            f"differs 所指的 {i} 不是局面" for i in others if self.items.get(i, {}).get("kind") != "round"
        ]
        return found

    def _quoted(self, pieces: Sequence[Json]) -> list[str]:
        return [f"{p['at']} 里没有这句原文：{p['quote'][:30]}" for p in pieces if not self.world.has(p)]

    def _drop(self, edit: Json) -> list[str]:
        old = self.items[edit["id"]]
        if old["status"] in RESULTS:
            return ["这条线已经兑现或留白，不能再放弃"]
        chapter = self.world.chapter
        if is_written(old, chapter):
            return ["这部分已经写成，不能放弃"]
        if old["kind"] in LEVELS and "chapters" in old and old["chapters"][0] < chapter:
            return ["这一级已经动笔，只能用 set 改掉后面的部分"]
        return self._approved(edit, old)

    def _keep(self, edit: Json) -> list[str]:
        if is_written(self.items[edit["id"]], self.world.chapter):
            return ["这部分已经写成，不必再确认"]
        self.fresh[edit["id"]] = {"needs", "refs", "in", "keep"}
        return []

    def _settle(self, edit: Json) -> list[str]:
        """兑现要有原文，还要有人因此改变。旧物重现、再提一次都不算。"""
        line = self.items[edit["id"]]
        if line["kind"] != "line":
            return ["只有长线可以了结"]
        if line["status"] in RESULTS and not lost(self.world, line):
            return ["这条线已经了结过，不能重复回收"]
        if edit["result"] not in RESULTS:
            return [f"result 须为 {'、'.join(RESULTS)}"]
        found = [f"evidence {p}" for p in [_wrong("quotes", edit["evidence"])] if p]
        changed = edit.get("changed", [])
        if not isinstance(changed, list) or any(_wrong("change", c) for c in changed):
            found.append("changed 的每一项须写 who、what、at、quote")
        if found:
            return found
        found = self._quoted([*edit["evidence"], *changed])
        if found:
            return found
        if edit["result"] == BLANK:
            return self._approved(edit, line)
        openings = [self.world.openings[r] for r in line.get("refs", ()) if self._known(r)]
        found += [f"原文里这件事还没有了结：{o['what']}（{o['id']}）" for o in openings if not closed(o)]
        found += [f"{r} 不在这个时点的记录里" for r in line.get("refs", ()) if not self._known(r)]
        if not changed:
            found.append("没有写谁因此改变了什么。只是旧物重现或再次提到，不算兑现")
        start = min(self.world.passages.by_at[e["at"]].index for e in edit["evidence"])
        steps = [step["source"] for o in openings for step in o["steps"]]
        for piece in changed:
            place = self.world.passages.by_at[piece["at"]]
            if place.index < start:
                found.append(f"{piece['at']} 在兑现之前，不能算后果")
            elif place.info.id in self.world.missing:
                found.append(f"{place.info.id} 还没有登记故事记忆，无法核对 {piece['who']} 的变化")
            elif not self.world.changes_at(piece["at"], piece["who"], steps):
                found.append(f"故事记忆在 {piece['at']} 没有登记到 {piece['who']} 的变化")
        return found

    def _leave(self, edit: Json) -> list[str]:
        if _wrong("ids", edit["refs"]):
            return ["refs 须为编号列表"]
        found = [f"{r} 不在这个时点的记录里" for r in edit["refs"] if not self._known(r)]
        return found or [f"{r} 已经了结" for r in edit["refs"] if closed(self.world.openings[r])]

    # ---- 整体核对与绑定依据 ----

    def finish(self) -> Json:
        if not self.problems:
            self.problems += self._tree()
        bound = self._bind() if not self.problems else {}
        if self.problems:
            raise InvalidInput("计划没有保存，请改正后重新提交", problems=self.problems)
        return bound

    def _tree(self) -> list[str]:
        """上下级、章号范围和相互依赖。写成的部分不再核对。"""
        chapter = self.world.chapter
        live = {
            i: item
            for i, item in self.items.items()
            if item["status"] == ACTIVE and not is_written(item, chapter)
        }
        found = []
        if sum(i["kind"] == "book" for i in live.values()) > 1:
            found.append("全书计划只能有一份")
        ranks = list(LEVELS)
        for identifier, item in live.items():
            above = self.items.get(item["in"]) if "in" in item else None
            if "in" in item and (above is None or above["kind"] not in LEVELS):
                found.append(f"{identifier} 的上级 {item['in']} 不是计划里的一级")
            elif above is not None and item["kind"] in LEVELS:
                if above["status"] != ACTIVE:
                    found.append(f"{identifier} 的上级 {above['id']} 已经放弃")
                if ranks.index(above["kind"]) >= ranks.index(item["kind"]):
                    found.append(f"{identifier} 的上级 {above['id']} 须是更高的一级")
                outer, inner = above.get("chapters"), item.get("chapters")
                if outer and inner and not outer[0] <= inner[0] <= inner[1] <= outer[1]:
                    found.append(f"{identifier} 的章号超出上级 {above['id']} 的第 {outer[0]}～{outer[1]} 章")
            targets = [n["on"] for n in item.get("needs", ()) if "on" in n]
            found += [f"{identifier} 依赖的 {t} 不在计划里" for t in targets if t not in self.items]
        return found or self._cycles(live)

    def _cycles(self, live: Mapping[str, Json]) -> list[str]:
        state: dict[str, bool] = {}  # False 表示正在查，True 表示查完

        def visit(identifier: str, path: tuple[str, ...]) -> list[str]:
            if state.get(identifier):
                return []
            if identifier in path:
                loop = [*path[path.index(identifier) :], identifier]
                return [f"相互依赖成了环：{' → '.join(loop)}"]
            found = []
            for need in live.get(identifier, {}).get("needs", ()):
                if "on" in need and not found:
                    found = visit(need["on"], (*path, identifier))
            state[identifier] = True
            return found

        for identifier in live:
            found = visit(identifier, ())
            if found:
                return found
        return []

    def _bind(self) -> Json:
        """记下所依赖的事实当时的样子。没有重写也没有确认的项，仍按原来记下的对照。"""
        items: Json = {}
        for identifier, fields in self.fresh.items():
            item = self.items[identifier]
            old = item.get("bound", {})
            bound = {"needs": old.get("needs", []), "refs": dict(old.get("refs", {}))}
            if "needs" in fields:
                bound["needs"] = []
                for need in item.get("needs", ()):
                    value, problem = look(self.world, self.items, need)
                    if problem:
                        self.problems.append(f"{identifier} 的依据不成立（{describe(need)}）：{problem}")
                    bound["needs"].append(value)
            if "keep" in fields:
                gone = [r for r in item.get("refs", ()) if not self._known(r)]
                self.problems += [f"{identifier} 所指的 {r} 不在记录里，请用 set 改 refs" for r in gone]
                self.problems += [f"{identifier}：{p}" for p in self._quoted(item.get("evidence", ()))]
            bound["refs"] = {
                r: self._snapshot(r) if self._known(r) else bound["refs"].get(r) for r in item.get("refs", ())
            }
            if "in" in item and item["in"] in self.items:
                bound["in"] = stamp(self.items[item["in"]])
            items[identifier] = bound
        left = {
            ref: {"step": self.world.openings[ref]["steps"][-1]["source"]}
            for ref, entry in self.left.items()
            if "step" not in entry
        }
        return {"items": items, "left": left}

    def _snapshot(self, ref: str) -> Json:
        """改稿后编号可能换掉，留下这些内容才认得出原来指的是哪一件。"""
        opening = self.world.openings[ref]
        shown = {k: opening[k] for k in ("kind", "who", "to", "what") if k in opening}
        return {**shown, "at": opening["steps"][0]["at"]}


def lost(world: World, item: Mapping[str, Any]) -> list[Json]:
    """已兑现或留白的长线、已写成的局面，所引原句如今找不到的。"""
    settled = item.get("settled", {}) if item["status"] in RESULTS else {}
    pieces = [*settled.get("evidence", ()), *settled.get("changed", ()), *item.get("evidence", ())]
    return [p for p in pieces if not world.has(p)]


def describe(need: Mapping[str, Any]) -> str:
    if "at" in need:
        return f"{need['at']}“{need['quote'][:20]}”"
    if "on" in need:
        return f"计划 {need['on']}"
    if "absent" in need:
        return "没有查到 " + " 与 ".join("或".join(group) for group in need["absent"])
    name = next(k for k in _FACTS if k in need)
    title = {"holder": "归属", "debt": "欠款", "state": "情况", "relation": "关系", "number": "数目"}
    keys = need[name] if isinstance(need[name], list) else [need[name]]
    return f"{title.get(name, '承诺或线索')} {'→'.join(keys)}"


# ---- 格式 ----


def _shape(item: Json) -> list[str]:
    """一项内容的字段和类型。"""
    kind = item["kind"]
    fields = {**_COMMON, **_FIELDS[kind]}
    required = _REQUIRED.get(kind, ("text",))
    found = [f"缺少 {k}" for k in required if k not in item]
    for name, value in item.items():
        if name in {"id", "kind"}:
            continue
        if name not in fields:
            found.append(f"{KINDS[kind]}不能写 {name}")
        elif problem := _wrong(fields[name], value):
            found.append(f"{name} {problem}")
    if kind == "book" and "in" in item:
        found.append("全书计划没有上级")
    return found


def _wrong(rule: str, value: Any) -> str | None:
    """返回不合要求的说明。"""

    def words(given: Any) -> bool:
        return isinstance(given, list) and bool(given) and all(_text(v) for v in given)

    if rule == "text":
        return None if _text(value) else "须为文字"
    if rule == "source":
        return None if value in SOURCES else f"须为 {'、'.join(SOURCES)}"
    if rule == "id":
        return None if isinstance(value, str) and _ID.fullmatch(value) else "须为编号"
    if rule in {"ids", "texts"}:
        return None if words(value) else "须为非空文字列表"
    if rule == "chapter":
        return None if type(value) is int and value >= 1 else "须为正整数"
    if rule == "range":
        good = isinstance(value, list) and len(value) == 2 and all(type(n) is int for n in value)
        return None if good and 1 <= value[0] <= value[1] else "须为起止两个章号"
    if rule == "quotes":
        good = isinstance(value, list) and bool(value) and all(_exact(v, {"at", "quote"}) for v in value)
        return None if good else "的每一项须写 at 和 quote"
    if rule == "change":
        return None if _exact(value, {"who", "what", "at", "quote"}) else "格式不对"
    if rule == "differs":
        good = isinstance(value, dict) and set(value) == {"from", "why"}
        return None if good and words(value["from"]) and _text(value["why"]) else "须写 from 和 why"
    if rule == "hide":
        good = isinstance(value, dict) and set(value) == {"from", "what", "terms", "until"}
        good = good and words(value["from"]) and _text(value["what"]) and type(value["until"]) is int
        return None if good and _groups(value["terms"]) else "须写 from、what、terms 和 until"
    assert rule == "needs"
    if not isinstance(value, list) or not value:
        return "须为非空列表"
    return next((p for p in map(_need, value) if p), None)


def _need(need: Any) -> str | None:
    forms = "at 加 quote、on、absent 或 " + "、".join(_FACTS)
    if not isinstance(need, dict):
        return f"的每一项须为对象，写 {forms}"
    if _exact(need, {"at", "quote"}) or _exact(need, {"on"}):
        return None
    if set(need) == {"absent"}:
        return None if _groups(need["absent"]) else "的 absent 须为几组词，每组是同一件事的几种说法"
    if len(need) != 1 or next(iter(need)) not in _FACTS:
        return f"的每一项只能写 {forms}"
    name, value = next(iter(need.items()))
    keys = value if isinstance(value, list) else [value]
    if len(keys) != _FACTS[name] or not all(_text(k) for k in keys):
        return f"的 {name} 须写 {_FACTS[name]} 个编号"
    if name == "state" and keys[1] not in ASPECTS:
        return f"的 state 第二项须为 {'、'.join(sorted(ASPECTS))}"
    return None


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _exact(value: Any, names: set[str]) -> bool:
    return isinstance(value, dict) and set(value) == names and all(_text(v) for v in value.values())


def _groups(value: Any) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(g, list) and bool(g) and all(_text(w) for w in g) for g in value)
    )
