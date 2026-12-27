"""长线检查：把计划、原文和故事记忆对在一起，找出要留意的地方。

- 到期、逾期、长期没有推进，以及原文里立下却没有长线接着的承诺。
- 依据变了的计划，连同直接和间接依赖它的，一律暂停，等主创复核。
- 旧物重现与真正改变分开列。提前揭示、重复回收和重复局面分别提醒。

提醒只说明事实和出处，兑现、留白还是改向由主创决定。安静的日常不会被提醒。
这里不调用模型，也不写入任何内容。没有登记过的承诺和变化查不出来。
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from itertools import combinations
from typing import Any

from . import memory, plan
from .errors import NotFound
from .extraction import participants
from .library import Library
from .plan import ACTIVE, DROPPED, LEVELS, PAID, READER, RESULTS, Plan, World, closed, timing

Json = dict[str, Any]

IDLE = 30  # 这么多章没有推进就提醒。起始值，计划里可用 rest 推后
REVIEW = 10  # 每这么多章回读一次，近期也按这个范围算
RECENT = 30  # 麻烦、办法、结果中有两样相同，在这个范围内出现三次就提醒

HIDDEN = "本章不能提前揭示"

NOW, CHECK = "now", "check"  # 本章动笔前要处理，与供主创判断

_PARTS = ("麻烦", "办法", "结果")
_CLOSING = {"kept", "broken", "dropped", "resolved"}
_NUMBER = re.compile(r"[0-9〇零一二两三四五六七八九十百千万亿]+")


# ---- 依据变动 ----


def paused(chosen: Plan, world: World) -> dict[str, list[Json]]:
    """依据不再成立的计划和原因，先因后果。间接依赖的也在内。"""
    found: dict[str, list[Json]] = {}
    for identifier, item in chosen.items.items():
        if item["status"] == DROPPED:
            continue
        reasons: list[Json] = [
            {"message": f"所引原句已经不在原文里：{p['quote'][:30]}", "at": p["at"]}
            for p in plan.lost(world, item)
        ]
        if _live(item, world):
            reasons += [_missing_ref(world, item, r) for r in item.get("refs", ()) if r not in world.openings]
            for ref in set(item.get("refs", ())) & world.openings.keys():
                held = world.waiting(step["at"] for step in world.openings[ref]["steps"])
                reasons += [{"message": f"所指的承诺或线索 {ref}：{held}", "ref": ref}] if held else []
            was = item["bound"].get("needs", [])
            for need, before in zip(item.get("needs", ()), was, strict=True):
                now, problem = plan.look(world, chosen.items, need)
                if problem or now != before:
                    reasons.append(_changed(need, before, now, problem))
        if reasons:
            found[identifier] = reasons
    dependents: dict[str, list[str]] = {}
    for identifier, item in chosen.items.items():
        if _live(item, world):
            for need in item.get("needs", ()):
                if "on" in need:
                    dependents.setdefault(need["on"], []).append(identifier)
    queue = list(found)
    for cause in queue:
        for identifier in dependents.get(cause, ()):
            if identifier not in found:
                queue.append(identifier)
            found.setdefault(identifier, []).append({"message": f"所依赖的 {cause} 要先复核", "via": cause})
    return _causes_first(found)


def _live(item: Mapping[str, Any], world: World) -> bool:
    return item["status"] == ACTIVE and not plan.is_written(item, world.chapter)


def _changed(need: Json, before: Any, now: Any, problem: str | None) -> Json:
    if problem:
        return {"need": need, "message": f"{plan.describe(need)}：{problem}"}
    if "on" in need:
        return {"need": need, "message": f"所依赖的计划 {need['on']} 改过了"}
    return {"need": need, "message": f"{plan.describe(need)} 变了", "before": before, "now": now}


def _missing_ref(world: World, item: Json, ref: str) -> Json:
    """改稿后重新提取会换编号。按当时留下的内容指出可能是哪一条。"""
    old = item["bound"].get("refs", {}).get(ref) or {}
    reason: Json = {"message": f"所指的承诺或线索 {ref} 不在记录里", "ref": ref, "was": old}
    scene = str(old.get("at", "")).rpartition("/")[0]
    if scene in world.missing:
        reason["message"] += f"，{scene} 改稿后还没有重新登记故事记忆"
    keys = ("kind", "who", "to")
    alike = [o["id"] for o in world.openings.values() if old and all(o.get(k) == old.get(k) for k in keys)]
    return {**reason, "maybe": alike} if alike else reason


def _causes_first(found: Mapping[str, list[Json]]) -> dict[str, list[Json]]:
    ordered: dict[str, list[Json]] = {}

    def visit(identifier: str) -> None:
        if identifier in ordered:
            return
        for reason in found[identifier]:
            if "via" in reason:
                visit(reason["via"])
        ordered[identifier] = found[identifier]

    for identifier in found:
        visit(identifier)
    return ordered


# ---- 每条长线走到哪里 ----


def progress(chosen: Plan, world: World) -> dict[str, Json]:
    """各条长线的现状。推进以故事记忆登记的变化为准，不以计划自己的说法为准。"""
    rows = {}
    for item in chosen.items.values():
        if item["kind"] != "line" or item["status"] == DROPPED:
            continue
        refs = item.get("refs", [])
        openings = [world.openings[r] for r in refs if r in world.openings]
        steps = sorted(world.passages.by_at[s["at"]].index for o in openings for s in o["steps"])
        row: Json = {"id": item["id"], "text": item["text"], "stage": _stage(item, refs, openings, world)}
        if steps:
            first, last = (world.passages.places[i] for i in (steps[0], steps[-1]))
            row |= {"planted": first.info.chapter, "last": last.info.chapter, "at": last.at}
            row["idle"] = world.chapter - last.info.chapter
        if "due" in item and row["stage"] in {"planned", "open"}:
            when, chapters = timing(item["due"], world.chapter)
            row |= {"due": item["due"], "timing": when, "chapters": chapters}
        rows[item["id"]] = row
    return rows


def _stage(item: Json, refs: Sequence[str], openings: Sequence[Json], world: World) -> str:
    """planned 还没埋下，open 原文里没有了结，closed 原文已了结但没有核对后果，其余是计划登记的结果。"""
    if item["status"] in RESULTS and not plan.lost(world, item):
        return str(item["status"])
    if not refs:
        return "planned"
    return "closed" if len(openings) == len(refs) and all(map(closed, openings)) else "open"


def _urgent(row: Mapping[str, Any]) -> bool:
    return row.get("timing") in {"due", "overdue"}


def _in_play(item: Json, row: Mapping[str, Any] | None, chapter: int) -> bool:
    """这一章动笔就要用到。"""
    if row is not None:
        return _urgent(row)
    return covers(item, chapter)


def covers(item: Mapping[str, Any], chapter: int) -> bool:
    return (
        item["kind"] in LEVELS
        and "chapters" in item
        and item["chapters"][0] <= chapter <= item["chapters"][1]
    )


# ---- 提醒 ----


def remind(
    library: Library,
    book: str,
    *,
    through: str | None = None,
    chapter: int | None = None,
    plan_id: str | None = None,
) -> Json:
    """按某一时点检查一版计划，默认写到最后一场、用当时选定的计划。没选用的版本也可以先检查。"""
    with library.transaction(write=False):
        through = through or last_scene(library, book)
        world = World.at(library, book, through, chapter)
        chosen = plan.load(library, plan_id) if plan_id else plan.current(library, book, through)
        if chosen is None:
            raise NotFound("这个时点还没有选定的计划", book=book, through=through)
        if chosen.book != book:
            raise NotFound("这一版计划不属于这本书", book=book, plan=chosen.id)
    found = reminders(chosen, world)
    counts: dict[str, int] = {}
    for entry in found:
        counts[entry["kind"]] = counts.get(entry["kind"], 0) + 1
    return {
        **{"book": book, "through": through, "chapter": world.chapter, "plan": chosen.id},
        **{"counts": counts, "reminders": found, "lines": list(progress(chosen, world).values())},
    }


def last_scene(library: Library, book: str) -> str | None:
    if book not in library.books():
        raise NotFound("书不存在", book=book)
    return next((s.id for s in reversed(library.scenes(book)) if s.active), None)


def reminders(chosen: Plan, world: World) -> list[Json]:
    held, rows = paused(chosen, world), progress(chosen, world)
    found: list[Json] = []

    def add(kind: str, level: str, message: str, **details: Any) -> None:
        found.append({"kind": kind, "level": level, "message": message, **details})

    for identifier, reasons in held.items():
        item = chosen.items[identifier]
        level = NOW if _in_play(item, rows.get(identifier), world.chapter) else CHECK
        add("paused", level, "依据变了，复核后用 keep 确认或用 set 改写", id=identifier, reasons=reasons)
    for identifier, row in rows.items():
        _line(chosen, world, chosen.items[identifier], row, rows, add)
    _twice(chosen, world, add)
    _uncovered(chosen, world, add)
    for item in chosen.items.values():
        above = chosen.items.get(item.get("in", ""))
        if above is None or item["status"] != ACTIVE or not _live(item, world):
            continue
        if above["status"] == DROPPED:
            add("parent_dropped", CHECK, f"所属的 {above['id']} 已经放弃", id=item["id"])
        elif item["bound"].get("in") != plan.stamp(above):
            add("parent_changed", CHECK, f"上一级 {above['id']} 改过，核对是否仍然成立", id=item["id"])
    _repeats(chosen, world, held, add)
    _checkpoints(chosen, world, add)
    return sorted(found, key=lambda e: e["level"] != NOW)


def _line(chosen: Plan, world: World, item: Json, row: Json, rows: Mapping[str, Json], add: Any) -> None:
    identifier, stage = item["id"], row["stage"]
    for leak in leaks(world, item):
        about = f"计划第 {item['hide']['until']} 章才揭示的事，{_told(leak)}"
        add("leaked", NOW, about, id=identifier, **leak)
    if stage in RESULTS:
        return
    if stage == "closed":
        paid = [
            other["id"]
            for other in chosen.items.values()
            if other["status"] == PAID and set(other.get("refs", ())) & set(item["refs"])
        ]
        if paid:
            add("paid_twice", CHECK, f"这件事已经在 {'、'.join(paid)} 兑现过，不要再收一次", id=identifier)
        else:
            text = "原文已经了结，还没有登记谁因此改变了什么"
            add("confirm", CHECK, text, id=identifier, at=row["at"], changes=_after(world, item))
        return
    if _urgent(row):
        first, last = item["due"]
        overdue = row["timing"] == "overdue"
        text = (
            f"已逾期 {row['chapters']} 章，原定第 {first}～{last} 章"
            if overdue
            else f"到期，最迟第 {last} 章"
        )
        if stage == "planned":
            text += "。原文里还没有对应的承诺或线索"
        add(row["timing"], NOW, text, id=identifier, text=item["text"], due=item["due"])
    needed = [rows[n["on"]] for n in item.get("needs", ()) if n.get("on") in rows]
    if _urgent(row):
        for other in needed:
            if other["stage"] in {"planned", "open"}:
                add("waiting", NOW, f"所依赖的 {other['id']} 还没有了结", id=identifier, on=other["id"])
    if "due" in item:
        for other in needed:
            if "due" in other and other["due"][0] > item["due"][1]:
                text = f"所依赖的 {other['id']} 预计第 {other['due'][0]} 章起才兑现，比这条还晚"
                add("order", CHECK, text, id=identifier, on=other["id"])
        if "hide" in item and item["due"][1] < item["hide"]["until"]:
            text = f"预计第 {item['due'][1]} 章前兑现，却要瞒到第 {item['hide']['until']} 章"
            add("order", CHECK, text, id=identifier)
        above = chosen.items.get(item.get("in", "")) or _whole(chosen)
        if above and "chapters" in above and item["due"][1] > above["chapters"][1]:
            text = f"预计区间超出{LEVELS[above['kind']]} {above['id']} 的第 {above['chapters'][1]} 章"
            add("outside", CHECK, text, id=identifier)
    elif stage == "open" and "rest" not in item:
        add("no_window", CHECK, "已经埋下，还没有预计兑现的区间", id=identifier)
    if (
        stage == "open"
        and not _urgent(row)
        and world.chapter >= item.get("rest", 0)
        and row.get("idle", 0) >= IDLE
    ):
        add("idle", CHECK, f"{row['idle']} 章没有推进", id=identifier, at=row["at"])
    mentions = _mentions(world, item, row)
    if mentions:
        plain = all(not m["changes"] for m in mentions)
        text = (
            "旧物再次出现，没有登记到任何人因此改变"
            if plain
            else "旧物再次出现，同一段有变化，是否算推进由主创判断"
        )
        add("reappeared", CHECK, text, id=identifier, mentions=mentions)
    if world.story is not None:
        named = item.get("hide", {}).get("from", [])
        unknown = [p for p in named if p != READER and p not in world.story.entities]
        if unknown:
            add("unknown_person", CHECK, "要瞒着的人还没有登记过，核对编号", id=identifier, who=unknown)


def _whole(chosen: Plan) -> Json | None:
    return next((i for i in chosen.items.values() if i["kind"] == "book" and i["status"] == ACTIVE), None)


def _after(world: World, item: Json) -> list[Json]:
    """了结当时和之后十章，与此事相关的人有过的变化，供主创挑选。"""
    openings = [world.openings[r] for r in item["refs"]]
    people = {*item.get("who", ())} | {o[k] for o in openings for k in ("who", "to") if o.get(k)}
    skip = {s["source"] for o in openings for s in o["steps"]}
    start = max(world.passages.by_at[o["steps"][-1]["at"]].index for o in openings)
    until = world.passages.places[start].info.chapter + REVIEW
    found = []
    for change in world.story.items if world.story else ():
        place = world.passages.by_at[change["evidence"][0]["at"]]
        if place.index < start or place.info.chapter > until or change["id"] in skip:
            continue
        who = [p for p in participants(change) if p in people]
        if who and plan.is_change(change):
            quote = change["evidence"][0]["quote"]
            found.append({"who": who, "kind": change["kind"], "at": place.at, "quote": quote})
    return found[:8]


def _mentions(world: World, item: Json, row: Mapping[str, Any]) -> list[Json]:
    """近十章里又提到这条线的旧物，却没有推进的地方。"""
    if "at" not in row or "props" not in item:
        return []
    words = [w for prop in item["props"] for w in (world.names(prop) or [prop])]
    start = world.passages.by_at[row["at"]].index
    openings = [world.openings[ref] for ref in item.get("refs", ()) if ref in world.openings]
    people = {*item.get("who", ())} | {o[k] for o in openings for k in ("who", "to") if o.get(k)}
    found = []
    for index in world.find([words]):
        place = world.passages.places[index]
        if index <= start or place.info.chapter < world.chapter - REVIEW:
            continue
        kinds = {c["kind"] for p in {*people, *item["props"]} for c in world.changes_at(place.at, p)}
        if not people:  # 没有写明牵涉谁，就看这一段登记过的全部变化
            kinds |= {c["kind"] for c in world.changes_at(place.at)}
        found.append({"at": place.at, "chapter": place.info.chapter, "changes": sorted(kinds)})
    return found


def leaks(world: World, item: Mapping[str, Any]) -> list[Json]:
    """应当瞒着的人在揭示之前已经得知的地方。人物以知情记录为准，读者以原文为准。

    写过了原定揭示的那一章就不再提醒，这时已经不必瞒。
    """
    hide = item.get("hide")
    if hide is None or world.chapter > hide["until"]:
        return []
    found = []
    for person in hide["from"]:
        if person == READER:
            places = [world.passages.places[i].at for i in world.find(hide["terms"])]
        else:
            facts = world.story.summary["knowledge"].get(person, []) if world.story else []
            places = [
                f["at"]
                for f in facts
                if f["stance"] != "doubts"
                and plan.matches(hide["terms"], f"{f['what']}\n{_quotes(world, f)}")
            ]
        early = [at for at in places if world.chapter_of(at) < hide["until"]]
        if early:
            name = "读者" if person == READER else (world.names(person) or [person])[0]
            found.append({"who": person, "name": name, "at": early[0], "chapter": world.chapter_of(early[0])})
    return found


def _told(leak: Mapping[str, Any]) -> str:
    """对读者只能查到词，是否真的说破要看原文。"""
    if leak["who"] == READER:
        return f"第 {leak['chapter']} 章的原文已经同时写到这些词，核对读者是否已经看破"
    return f"{leak['name']}在第 {leak['chapter']} 章已经知道"


def _quotes(world: World, fact: Mapping[str, Any]) -> str:
    items = world.story.items if world.story else []
    return "\n".join(e["quote"] for i in items if i["id"] == fact["source"] for e in i["evidence"])


def _twice(chosen: Plan, world: World, add: Any) -> None:
    """原文里收了两次的承诺。

    提取材料只列出还没了结的编号，已经了结的再收一次，会登记成一件没有开头的了结。
    这也可能是当初漏记了开头，所以两种可能一并说明，由主创查原文。
    """
    if world.story is None:
        return
    items = {i["id"]: i for i in world.story.items}
    for issue in world.story.summary["issues"]:
        if issue["kind"] == "closed_twice":
            first, again = (items[s] for s in issue["sources"])
            ref = again["ref"]
            lines = [i["id"] for i in chosen.items.values() if ref in i.get("refs", ())]
            places = [x["evidence"][0]["at"] for x in (first, again)]
            add("paid_twice", CHECK, "同一件事在原文里了结了两次", ref=ref, lines=lines, places=places)
    order = world.passages.by_at
    for ref, opening in world.openings.items():
        first = opening["steps"][0]
        if first["op"] not in _CLOSING or world.chapter_of(first["at"]) < world.chapter - REVIEW:
            continue
        sides = {opening.get("who"), opening.get("to")}
        earlier = [
            o
            for o in world.openings.values()
            if o["kind"] == opening["kind"] and closed(o) and {o.get("who"), o.get("to")} == sides
            if order[o["steps"][-1]["at"]].index < order[first["at"]].index
        ]
        known = [{"ref": o["id"], "what": o["what"], "at": o["steps"][-1]["at"]} for o in earlier[-5:]]
        text = "了结了一件没有登记开头的事，可能是重复回收，也可能当初漏记"
        add("no_beginning", CHECK, text, ref=ref, what=opening["what"], at=first["at"], maybe=known)


def _uncovered(chosen: Plan, world: World, add: Any) -> None:
    """原文里立下、还没了结，也没有长线接着的承诺和悬念。主创说过随它去的，有了新变化才再提醒。"""
    covered = {r for i in chosen.items.values() if i["status"] != DROPPED for r in i.get("refs", ())}
    dropped = {r for i in chosen.items.values() if i["status"] == DROPPED for r in i.get("refs", ())}
    for ref, opening in world.openings.items():
        last = opening["steps"][-1]
        if closed(opening) or ref in covered or chosen.left.get(ref, {}).get("step") == last["source"]:
            continue
        text = "原来的长线已经放弃，读者可能还在等" if ref in dropped else "原文里立下了，还没有长线接着"
        shown = {k: opening[k] for k in ("who", "to", "what", "due") if opening.get(k)}
        chapters = world.chapter - world.chapter_of(last["at"])
        add("unplanned", CHECK, text, ref=ref, at=opening["steps"][0]["at"], chapters=chapters, **shown)


def _repeats(chosen: Plan, world: World, held: Mapping[str, Any], add: Any) -> None:
    """同样的麻烦、办法和结果又来一次，或近期三次有两样相同。

    人名和数目不算差别，只换对手或金额仍是同一个局面。
    """
    rounds = _in_order(chosen, world, held)
    names = _all_names(world)
    labels = {r["id"]: [label(r[k], names) for k in ("trouble", "move", "result")] for r in rounds}
    for index, item in enumerate(rounds):
        if item["chapters"][1] < world.chapter - REVIEW:
            continue
        excused = set(item.get("differs", {}).get("from", ()))
        earlier = [r for r in rounds[:index] if r["id"] not in excused]
        own = labels[item["id"]]
        same = [r for r in earlier if labels[r["id"]] == own]
        if same:
            text = f"麻烦、办法和结果都与此前 {len(same)} 次相同"
            changed = [k for k in ("against", "shift") if item.get(k) != same[-1].get(k)]
            add("repeated", CHECK, text, id=item["id"], same=_where(same), changed=changed)
            continue
        for left, right in combinations(range(3), 2):
            near = [
                r
                for r in earlier
                if r["chapters"][1] >= item["chapters"][0] - RECENT
                if all(labels[r["id"]][k] == own[k] for k in (left, right))
            ]
            if len(near) >= 2:
                text = f"{_PARTS[left]}和{_PARTS[right]}相同，{RECENT} 章内第 {len(near) + 1} 次"
                changed = [("trouble", "move", "result")[3 - left - right]]
                add("repeated", CHECK, text, id=item["id"], same=_where(near), changed=changed)
                break


def _in_order(chosen: Plan, world: World, held: Mapping[str, Any]) -> list[Json]:
    """局面的先后。同一章里有几个时按原句的先后，还没写的按登记的先后。"""

    def order(item: Json) -> tuple[list[int], float]:
        places = [world.passages.by_at[e["at"]].index for e in item.get("evidence", ())]
        return item["chapters"], min(places, default=float("inf"))

    found = [i for i in chosen.items.values() if i["kind"] == "round" and i["status"] == ACTIVE]
    return sorted((i for i in found if i["id"] not in held), key=order)


def _where(rounds: Iterable[Json]) -> list[Json]:
    return [{"id": r["id"], "chapters": r["chapters"], "text": r["text"]} for r in rounds]


def _all_names(world: World) -> list[str]:
    entities = world.story.entities.values() if world.story else ()
    return sorted(
        {n["name"] for e in entities for n in e["names"] if len(n["name"]) > 1}, key=lambda n: -len(n)
    )


def label(text: str, names: Sequence[str]) -> str:
    """归并写法：去掉标点空格，人名、物名和数目换成记号。"""
    text = unicodedata.normalize("NFKC", text)
    for name in names:
        text = text.replace(name, "\x01")
    return re.sub(r"[\W_]+", "", _NUMBER.sub("#", text).replace("#", "数").replace("\x01", "某"))


def _checkpoints(chosen: Plan, world: World, add: Any) -> None:
    written = world.chapter - 1
    if world.missing:
        text = "这些场还没有登记故事记忆，提醒可能不全"
        add("memory_missing", CHECK, text, scenes=list(world.missing))
    read = [
        i["chapters"][1]
        for i in chosen.items.values()
        if i["kind"] == "round" and i["status"] == ACTIVE and i.get("evidence")
    ]
    if written - max(read, default=0) >= REVIEW:
        text = f"最近 {written - max(read, default=0)} 章还没有回读原文、登记实际写成的局面"
        add("review", CHECK, text)
    for item in chosen.items.values():
        if (
            item["kind"] == "volume"
            and item["status"] == ACTIVE
            and item.get("chapters", [0, 0])[1] == written
        ):
            text = "这一卷刚写完，先从原文重建人物与承诺，与记录对照后再规划下一卷"
            add("volume_end", CHECK, text, id=item["id"])


# ---- 交给写作前的上下文 ----


def agenda(chosen: Plan, world: World) -> tuple[list[Json], list[Json], list[Json]]:
    """本章要送达的计划，缺了就不能动笔的，以及需要留意的。

    依据已变的计划不送。这一章用得上的算缺口，其余只作提示。
    """
    held, rows = paused(chosen, world), progress(chosen, world)
    entries: list[Json] = []
    gaps: list[Json] = []
    notes: list[Json] = []

    def add(item: Json, text: str, lead: str | None = None, *, must: bool = False, **extra: Any) -> None:
        mark = {"author": "（作者硬要求）", "wish": "（作者偏好）"}.get(item.get("source", ""), "")
        entry = {"id": item["id"], "text": mark + text, "lead": lead, "must": must}
        entries.append({**entry, "version": item["version"], **extra})

    for item in chosen.items.values():
        if item["kind"] == "rule" and item["status"] == ACTIVE:
            add(item, item["text"], "rule", must=True)
        elif item["kind"] == "line" and item["status"] != DROPPED and "hide" in item:
            hide = item["hide"]
            if world.chapter < hide["until"]:
                people = "、".join(
                    "读者" if p == READER else (world.names(p) or [p])[0] for p in hide["from"]
                )
                text = f"第 {hide['until']} 章前不能让{people}得知：{hide['what']}"
                for leak in leaks(world, item):
                    text += f"。{_told(leak)}〔{leak['at']}〕，先判断怎样处理"
                add(item, text, HIDDEN, must=True)
    for item in sorted(chosen.items.values(), key=_by_level):
        row = rows.get(item["id"])
        if not _live(item, world) and not (row and row["stage"] in {"planned", "open"}):
            continue
        if item["kind"] in {"rule", "round"} or row and row["stage"] == "closed":
            continue
        near = "chapters" in item and world.chapter < item["chapters"][0] <= world.chapter + REVIEW
        if row is None and not covers(item, world.chapter) and not near:
            continue
        play = _in_play(item, row, world.chapter)
        if item["id"] in held:
            entry = {"plan": item["id"], "reasons": [r["message"] for r in held[item["id"]]]}
            message = "计划的依据变了，复核并保存新版后才能用"
            (gaps if play else notes).append({"kind": "plan_paused", "message": message, **entry})
        elif row is None:
            title = LEVELS[item["kind"]]
            if "chapters" in item:
                first, last = item["chapters"]
                title += f"，第 {first} 章" if first == last else f"，第 {first}～{last} 章"
            lead = "本章在计划中的位置" if play else "后续计划，只是设想"
            add(item, f"{title}：{item['text']}", lead, must=play)
        else:
            text = item["text"] + (f"。预想兑现以后：{item['after']}" if "after" in item else "")
            quotes = [n["at"] for n in item.get("needs", ()) if "at" in n] if play else []
            add(item, text, due=item.get("due"), refs=item.get("refs", []), places=quotes)
    return entries, gaps, notes


def _by_level(item: Mapping[str, Any]) -> int:
    return [*LEVELS, "line", "round", "rule"].index(item["kind"])


# ---- 交给主创规划用的材料 ----


def brief(library: Library, book: str, *, through: str | None = None, chapter: int | None = None) -> str:
    """现行计划、提醒、没了结的事和近期局面，附计划的写法。原文由主创自己查。"""
    with library.transaction(write=False):
        through = through or last_scene(library, book)
        world = World.at(library, book, through, chapter)
        chosen = plan.current(library, book, through)
    written = f"已写到场 `{through}`" if through else "还没有正文"
    lines = [
        memory.guide("plan"),
        "# 这份材料",
        "",
        f"书 `{book}`，{written}，接下来写第 {world.chapter} 章。",
    ]
    lines += [f"现行计划 `{chosen.id}`，改动时写进 `base`。" if chosen else "还没有选定的计划。", ""]
    if chosen:
        lines += _render(chosen, world)
    if world.openings:
        lines += ["## 原文里没有了结的承诺与线索", ""]
        lines += [_opening_line(world, o) for o in world.openings.values() if not closed(o)] + [""]
    people = _people(chosen, world)
    if people:
        lines += ["## 用得上的编号", ""]
        lines += [f"- `{p}` {'、'.join(world.names(p))}" for p in people] + [""]
    return "\n".join(lines)


def _render(chosen: Plan, world: World) -> list[str]:
    rows = progress(chosen, world)
    lines = ["## 现行计划", ""]
    shown = [
        i for i in sorted(chosen.items.values(), key=_by_level) if i["kind"] != "round" and _live(i, world)
    ]
    for item in shown:
        extra = [f"上级 {item['in']}"] if "in" in item else []
        for name, title in (("chapters", "第"), ("due", "预计第")):
            if name in item:
                extra.append(f"{title} {item[name][0]}～{item[name][1]} 章")
        row = rows.get(item["id"])
        if row:
            extra.append({"planned": "还没埋下", "open": "没有了结", "closed": "原文已了结"}[row["stage"]])
            extra += [f"上次推进在第 {row['last']} 章"] if "last" in row else []
        if item.get("source") in {"author", "wish"}:
            extra.append(plan.SOURCES[item["source"]])
        note = f"（{'，'.join(extra)}）" if extra else ""
        lines.append(f"- `{item['id']}` {plan.KINDS[item['kind']]}{note}：{item['text']}")
    done = [r for r in rows.values() if r["stage"] in RESULTS]
    lines += [f"- `{r['id']}` 长线，{RESULTS[r['stage']]}：{r['text']}" for r in done] + [""]
    rounds = sorted(
        (i for i in chosen.items.values() if i["kind"] == "round" and i["status"] == ACTIVE),
        key=lambda i: i["chapters"],
    )
    if rounds:
        lines += ["## 用过和排好的局面", "", "同一种情形沿用同一个说法，程序才数得出重复。", ""]
        lines += [
            f"- `{r['id']}` 第 {r['chapters'][0]}～{r['chapters'][1]} 章：{r['trouble']}，{r['move']}，{r['result']}"
            for r in rounds
        ]
        lines.append("")
    lines += ["## 提醒", ""]
    found = [e for e in reminders(chosen, world) if e["kind"] != "unplanned"]
    lines += [_reminder_line(e) for e in found] or ["没有。"]
    return [*lines, ""]


def _reminder_line(entry: Json) -> str:
    about = f"`{entry['id']}` " if "id" in entry else f"`{entry['ref']}` " if "ref" in entry else ""
    text = f"- {'先处理，' if entry['level'] == NOW else ''}{about}{entry['message']}"
    text += "".join(f"。{r['message']}" for r in entry.get("reasons", ()))
    places = [entry["at"]] if "at" in entry else []
    places += [p["at"] for name in ("mentions", "changes") for p in entry.get(name, ())]
    places += [f"{s['id']} 第 {s['chapters'][0]}～{s['chapters'][1]} 章" for s in entry.get("same", ())]
    return text + (f"〔{'，'.join(dict.fromkeys(places))}〕" if places else "")


def _opening_line(world: World, opening: Json) -> str:
    sides = " 对 ".join(f"`{opening[k]}`" for k in ("who", "to") if opening.get(k))
    last = opening["steps"][-1]
    due = f"，期限 {opening['due']}" if opening.get("due") else ""
    idle = world.chapter - world.chapter_of(last["at"])
    return f"- `{opening['id']}` {sides} {opening['what']}{due}〔{opening['steps'][0]['at']}〕，{idle} 章没有变化".replace(
        "  ", " "
    )


def _people(chosen: Plan | None, world: World) -> list[str]:
    """计划、没了结的事和近十章涉及的人与物。"""
    if world.story is None:
        return []
    found: list[str] = []
    for item in chosen.items.values() if chosen else ():
        if item["status"] == ACTIVE:
            found += [*item.get("who", ()), *item.get("props", ()), *item.get("against", ())]
    for opening in world.openings.values():
        if not closed(opening):
            found += [opening[k] for k in ("who", "to") if opening.get(k)]
    for change in world.story.items:
        if world.chapter_of(change["evidence"][0]["at"]) >= world.chapter - REVIEW:
            found += participants(change)
    return [p for p in dict.fromkeys(found) if p in world.story.entities]
