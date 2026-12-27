"""检验长线：逐章更新计划，把每章的提醒与另行算出或事先写好的预期逐条比较。

- exercise 用合成长卷。预期直接按事件表和排好的日程算出，不调用被检验的计划与提醒程序。
- novel 用《三国演义》的十条真实长线。事件、计划和预期由 Claude 读原文后写成，看提醒是否有用、是否太吵。

故事记忆用固定回件登记，因此只检验追踪和提醒，不检验 AI 能否读懂正文，也不检验计划写得好不好。
"""

from __future__ import annotations

import json
import random
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import longline, memory, plan
from ..errors import InvalidInput
from ..library import Library
from ..text import digest
from . import replay
from .capacity import scene_id
from .context import SAMPLES, load_novel
from .longform import BOOK, read_json

Json = dict[str, Any]
Marks = set[tuple[str, str]]

# 逐条比较的提醒。其余提醒只跟当前写法有关，由固定场景的测试检验
COMPARED = {"due", "overdue", "idle", "unplanned", "confirm", "leaked", "paused", "repeated"}
_TROUBLES = ("{who}压价{sum}元", "{who}抢走客户", "合伙人要散伙", "货没有按时到", "家里不同意")
_MOVES = ("当众拿出凭据", "请{who}说和", "让出{sum}元", "连夜赶工", "另找一家")
_RESULTS = ("对方认错", "各让一步", "丢了单子", "多了一个帮手", "欠下人情")


@dataclass
class _Line:
    """日程中的一条长线。made 是写完哪一章后立下的，fixes 是后来复核的章。"""

    id: str
    fields: Json
    made: int
    chain: str = ""
    planted: int | None = None  # 原文里立下的章
    ended: int | None = None  # 原文里了结的章
    facts: dict[int, Any] = field(default_factory=dict)  # 所依赖的事在哪一章变成什么样
    fixes: dict[int, Json] = field(default_factory=dict)
    on: str | None = None
    due: tuple[int, int] | None = None


class _Schedule:
    """按事件表排出立哪些长线、何时立、何时复核，并独立算出每章应有的提醒。"""

    def __init__(self, events: dict[str, list[Json]], total: int, seed: int) -> None:
        self.rng = random.Random(seed)
        self.total = total
        self.events = events
        self.lines: list[_Line] = []
        self.left: dict[int, list[str]] = defaultdict(list)
        self.loose: dict[str, tuple[int, int | None, int | None]] = {}  # 没立长线的承诺：立下、了结、放下
        self.rounds: list[tuple[int, str, tuple[str, ...], Json]] = []  # 章、编号、哪一种局面、写法
        for chain in sorted(events):
            getattr(self, "_" + chain.partition("-")[0])(chain, events[chain])
        self._situations()

    def _window(self, after: int) -> tuple[int, int]:
        start = after + self.rng.randint(3, 70)
        return start, start + self.rng.randint(0, 40)

    def _promise(self, chain: str, events: list[Json]) -> None:
        planted = events[0]["chapter"]
        ended = events[1]["chapter"] if len(events) > 1 else None
        number = int(chain.partition("-")[2])
        if number % 4 == 3:
            dropped = planted + 5 if number % 8 == 7 and (ended is None or ended > planted + 5) else None
            self.loose[chain] = (planted, ended, dropped)
            if dropped:
                self.left[dropped].append(chain)
            return
        due = self._window(planted)
        fields = {"due": list(due), "who": events[0]["who"]}
        self.lines.append(_Line(f"line-{chain}", fields, planted, chain, planted, ended, due=due))

    def _rests_on(self, name: str, need: Json, facts: dict[int, Any], again: Json | None = None) -> None:
        """一条直接依赖事实的长线，下面再接两层。依据变了以后，有的过几章复核，有的一直没有复核。"""
        made, *breaks = sorted(facts)
        line = _Line(f"line-{name}", {"needs": [need]}, made, facts=facts)
        for chapter in breaks:
            if self.rng.random() < 0.7:
                line.fixes[chapter + self.rng.randint(1, 12)] = again or {"op": "keep", "why": "仍然成立"}
        self.lines.append(line)
        above = line.id
        for depth in ("second", "third"):
            self.lines.append(_Line(f"{line.id}-{depth}", {"needs": [{"on": above}]}, made, on=above))
            above = f"{line.id}-{depth}"

    def _item(self, chain: str, events: list[Json]) -> None:
        moves = {e["chapter"]: e["data"]["to"] for e in events if e["kind"] == "transfer"}
        item = events[0]["text"].partition("把")[2].partition("交给")[0]
        self._rests_on(chain, {"holder": item}, moves)
        wrong = [e["chapter"] for e in events if e["kind"] == "mistake"]
        if wrong:
            facts = {max(moves): "没有查到", wrong[0]: "查到了"}
            again = {"op": "set", "needs": [{"holder": item}]}
            self._rests_on(f"absent-{chain}", {"absent": [[item], ["记错了"]]}, facts, again)

    def _money(self, chain: str, events: list[Json]) -> None:
        """余额变过又回到原数，依据就仍然成立，所以比较数目，不比较有没有动过。"""
        balance, facts = 0, {}
        for event in events:
            if event["kind"] in {"borrow", "repay"}:
                balance += event["data"]["amount"] * (1 if event["kind"] == "borrow" else -1)
                facts[event["chapter"]] = balance
        self._rests_on(chain, {"debt": events[0]["who"]}, facts)

    def _secret(self, chain: str, events: list[Json]) -> None:
        told = [e for e in events if e["kind"] == "tell"]
        asked = [e["who"][1] for e in events if e["kind"] == "refuse"]
        place = events[0]["text"].partition("，")[2].partition("的密码")[0]
        until = self.rng.randint(told[0]["chapter"], self.total)
        people = [e["data"]["to"] for e in told] + asked
        hide = {"from": people, "what": f"{place}的密码", "terms": [[place], ["密码"]], "until": until}
        self.lines.append(_Line(f"line-{chain}", {"hide": hide}, 1, chain))

    def _situations(self) -> None:
        """每隔几章登记一次实际写成的局面。人名、金额和标点每次不同，种类相同才算重复。"""
        for number, chapter in enumerate(range(4, self.total, 7)):
            kind = tuple(self.rng.choice(parts) for parts in (_TROUBLES, _MOVES, _RESULTS))
            who = self.rng.choice([e["who"][0] for events in self.events.values() for e in events])
            filled = [
                part.format(who=who, sum=self.rng.choice([30, "五百", 1200]))
                + self.rng.choice(["", "。", " "])
                for part in kind
            ]
            fields = dict(zip(("trouble", "move", "result"), filled, strict=True))
            self.rounds.append((chapter, f"round-{number}", kind, fields))

    # ---- 每章的改动 ----

    def edits(self, written: int, library: Library, refs: Callable[[str], str]) -> list[Json]:
        found: list[Json] = []
        if written < self.total:
            chapters = [written + 1, written + 1]
            goal = f"写第 {written + 1} 章"
            found.append(
                {"op": "set", "id": f"n{written + 1}", "kind": "chapter", "text": goal, "chapters": chapters}
            )
        for line in self.lines:
            if line.made == written:
                extra = {"refs": [refs(line.chain)]} if line.planted else {}
                found.append(
                    {"op": "set", "id": line.id, "kind": "line", "text": line.id, **line.fields, **extra}
                )
            if written in line.fixes:
                found.append({**line.fixes[written], "id": line.id})
        found += [{"op": "leave", "refs": [refs(c)], "why": "不必追"} for c in self.left.get(written, ())]
        for chapter, identifier, _, fields in self.rounds:
            if chapter == written:
                quote = _first_words(library, chapter)
                entry = {
                    "op": "set",
                    "id": identifier,
                    "kind": "round",
                    "text": identifier,
                    "evidence": [quote],
                }
                found.append({**entry, "chapters": [chapter, chapter], **fields})
        return found

    # ---- 每章应有的提醒 ----

    def expected(self, written: int, refs: Callable[[str], str]) -> Marks:
        """写完第 written 章、下一章动笔前应有的提醒。"""
        found: Marks = set()
        following = written + 1
        for line in self.lines:
            if line.made > written:
                continue
            if line.planted is not None and line.due is not None:
                last = max(c for c in (line.planted, line.ended or 0) if c <= written)
                if line.ended is not None and line.ended <= written:
                    found.add(("confirm", line.id))
                elif following > line.due[1]:
                    found.add(("overdue", line.id))
                elif following >= line.due[0]:
                    found.add(("due", line.id))
                elif following - last >= longline.IDLE:
                    found.add(("idle", line.id))
            if "hide" in line.fields:
                hide = line.fields["hide"]
                told = [e for e in self.events[line.chain] if e["kind"] == "tell"]
                early = any(e["chapter"] <= written and e["chapter"] < hide["until"] for e in told)
                if early and following <= hide["until"]:
                    found.add(("leaked", line.id))
        found |= {("paused", i) for i in self.broken(written)}
        for chain, (planted, ended, dropped) in self.loose.items():
            if (
                planted <= written
                and (ended is None or ended > written)
                and (dropped is None or dropped > written)
            ):
                found.add(("unplanned", refs(chain)))
        return found | self._repeated(written)

    def broken(self, written: int) -> set[str]:
        """依据变了、还没有复核的长线，和经它们间接依赖的。"""
        found: set[str] = set()
        stale: set[str] = set()  # 上游改写过内容，自己还没有复核
        for line in self.lines:
            if line.made > written:
                continue
            if line.on is None:
                if line.facts and _at(line.facts, written) != _at(line.facts, self._reviewed(line, written)):
                    found.add(line.id)
                if any(f <= written and edit["op"] == "set" for f, edit in line.fixes.items()):
                    stale.add(line.id)
            elif line.on in found or line.on in stale:
                found.add(line.id)
        return found

    @staticmethod
    def _reviewed(line: _Line, written: int) -> int:
        """最近一次立下或复核是在哪一章。"""
        return max([line.made, *(f for f in line.fixes if f <= written)])

    def _repeated(self, written: int) -> Marks:
        found: Marks = set()
        known = [r for r in self.rounds if r[0] <= written]
        for index, (chapter, identifier, kind, _) in enumerate(known):
            if chapter < written + 1 - longline.REVIEW:
                continue
            near = [r[2] for r in known[:index] if r[0] >= chapter - longline.RECENT]
            twice = any(
                sum((other[a], other[b]) == (kind[a], kind[b]) for other in near) >= 2
                for a, b in ((0, 1), (0, 2), (1, 2))
            )
            if any(r[2] == kind for r in known[:index]) or twice:
                found.add(("repeated", identifier))
        return found


def exercise(directory: Path, library: Library, seed: int = 1) -> Json:
    """逐章更新计划并核对提醒，再检验历史不变、早先时点看不到后来的计划，以及改稿的影响范围。"""
    started = time.perf_counter()
    replay.load(directory, library)
    chapters = [s.chapter for s in library.scenes(BOOK)]
    events: dict[str, list[Json]] = defaultdict(list)
    for event in sorted(read_json(directory / "hidden" / "events.json"), key=lambda e: e["chapter"]):
        events[event["chain"]].append(event)
    schedule = _Schedule(dict(events), len(chapters), seed)
    promised = {p["what"]: p["id"] for p in memory.state(library, BOOK)["promises"]}
    before = _past(library)
    prepared = time.perf_counter()

    totals: dict[str, Json] = {
        k: {"expected": 0, "reported": 0, "missing": 0, "extra": 0} for k in sorted(COMPARED)
    }
    failures: list[Json] = []
    seen: dict[int, Marks] = {}
    current = None
    for written in chapters:
        edits = schedule.edits(written, library, promised.__getitem__)
        if edits:
            value = {
                "book": BOOK,
                "base": current,
                "through": scene_id(written),
                "by": "程序",
                "why": "逐章更新",
            }
            made, _ = plan.propose(library, {**value, "edits": edits})
            plan.choose(library, made, "程序")
            current = made
        given, wanted = _marks(library, written), schedule.expected(written, promised.__getitem__)
        seen[written] = given
        for kind, tally in totals.items():
            ours = {m for m in given if m[0] == kind}
            theirs = {m for m in wanted if m[0] == kind}
            tally["expected"] += len(theirs)
            tally["reported"] += len(ours)
            tally["missing"] += len(theirs - ours)
            tally["extra"] += len(ours - theirs)
        if given != wanted:
            failures.append(
                {"written": written, "missing": sorted(wanted - given), "extra": sorted(given - wanted)}
            )
    walked = time.perf_counter()

    sample = chapters[:: max(1, len(chapters) // 20)]
    drifted = [n for n in sample if _marks(library, n) != seen[n]]
    untouched = _past(library) == before
    edited = _edit(library, schedule, chapters[-1])
    checks = {
        "逐章提醒与预期完全一致": not failures,
        "更新计划没有改动原文和故事记忆": untouched,
        "回看早先的章，提醒与当时相同": not drifted,
        "改动旧章后，直接和间接依赖全部找到，无关的不受影响": edited["ok"],
    }
    return {
        **{"ok": all(checks.values()), "checks": checks, "chapters": len(chapters)},
        **{
            "versions": len(library.plans(BOOK)),
            "lines": len(schedule.lines),
            "rounds": len(schedule.rounds),
        },
        **{"reminders": totals, "failures": failures[:5], "edited": edited},
        "seconds": {
            "prepare": round(prepared - started, 1),
            "per_chapter": round((walked - prepared) / len(chapters), 2),
        },
    }


def _at(facts: dict[int, Any], chapter: int) -> Any:
    return facts[max(c for c in facts if c <= chapter)]


def _marks(library: Library, written: int) -> Marks:
    result = longline.remind(library, BOOK, through=scene_id(written))
    return {(r["kind"], r.get("id") or r["ref"]) for r in result["reminders"] if r["kind"] in COMPARED}


def _past(library: Library) -> str:
    """原文、当前修订和故事记忆的标识，不含计划。"""
    scenes = library.scenes(BOOK)
    texts = [[s.id, s.active, library.revision(BOOK, s.id).digest] for s in scenes]
    return digest([texts, library.memory_sets(BOOK), memory.state(library, BOOK)])


def _edit(library: Library, schedule: _Schedule, last: int) -> Json:
    """改掉一件东西最后一次转手的去向，看哪些长线因此暂停。那一章只有这一件事，不牵动别的记录。"""
    busy: dict[int, int] = defaultdict(int)
    for events in schedule.events.values():
        for event in events:
            busy[event["chapter"]] += 1
    already = schedule.broken(last)
    for chain, events in schedule.events.items():
        moves = [e for e in events if e["kind"] == "transfer"]
        if not chain.startswith("item") or busy[moves[-1]["chapter"]] > 1 or f"line-{chain}" in already:
            continue
        event = moves[-1]
        giver, taker = event["who"]
        other = next(p for e in events for p in e["who"] if p not in (giver, taker))
        scene = scene_id(event["chapter"])
        revision, quoted = library.revision(BOOK, scene), _first_words(library, event["chapter"])
        changed = event["text"].replace(taker, other)
        library.save_text(
            BOOK, scene, revision.text.replace(event["text"], changed), base=revision.id, activate=True
        )
        replay.register(library, event["chapter"], [{**event, "text": changed, "who": [giver, other]}])
        now = {i for kind, i in _marks(library, last) if kind == "paused"}
        wanted = _family(schedule, f"line-{chain}")
        absent = next((line for line in schedule.lines if line.id == f"line-absent-{chain}"), None)
        if absent is not None and any(f <= last for f in absent.fixes):
            wanted |= _family(schedule, absent.id)  # 复核后改为依赖同一件东西的归属
        if _first_words(library, event["chapter"]) != quoted:  # 局面引用的正好是改掉的那一句
            wanted |= {
                identifier for chapter, identifier, _, _ in schedule.rounds if chapter == event["chapter"]
            }
        return {
            **{"ok": now - already == wanted - already and already <= now, "chapter": event["chapter"]},
            **{"affected": sorted(now - already), "unaffected": len(schedule.lines) - len(now)},
        }
    return {"ok": False, "reason": "没有合适的章可改"}


def _first_words(library: Library, chapter: int) -> Json:
    revision = library.revision(BOOK, scene_id(chapter))
    first = revision.records[0]
    return {"at": f"{scene_id(chapter)}/{first.id}", "quote": revision.text_of(first)[:20]}


def _family(schedule: _Schedule, top: str) -> set[str]:
    """一条长线和依赖它的两层。"""
    return {line.id for line in schedule.lines if line.id in {top, f"{top}-second", f"{top}-third"}}


# ---- 真实长篇 ----

# 随长线状态出现的提醒，逐章核对。旧物重现要看语义，只列出来供人判断
_MANAGED = {"review", "reappeared"}


def novel(source: Path, library: Library, sample: Json | None = None) -> Json:
    """source 是 PyPI 上 harvesttext 包里的 sanguo_docs.json。逐章走完，核对每章的提醒。"""
    sample = sample or read_json(SAMPLES / "sanguo-lines.json")
    book = "sanguo"
    load_novel(source, library, book, sample["source"])
    known = _remember(library, book, sample)
    steps = {step["after"]: step["edits"] for step in sample["plan"]}
    wanted: dict[int, Marks] = defaultdict(set)
    for entry in sample["expect"]:
        about = known[entry["ref"]] if "ref" in entry else entry["id"]
        for written in range(entry["written"][0], entry["written"][1] + 1):
            wanted[written].add((entry["kind"], about))

    current = None
    counts: dict[str, int] = defaultdict(int)
    load: list[int] = []
    missing, extra, mentions = [], [], {}
    for scene in library.scenes(book):
        written = scene.chapter
        if written in steps:
            edits = [_located(library, book, edit, known) for edit in steps[written]]
            value = {"book": book, "base": current, "through": scene.id, "by": "主创", "why": "写完这一章"}
            current, _ = plan.propose(library, {**value, "edits": edits})
            plan.choose(library, current, "主创")
        if current is None:
            continue
        found = longline.remind(library, book, through=scene.id)["reminders"]
        for entry in found:
            counts[entry["kind"]] += 1
            for place in entry.get("mentions", ()) if entry["kind"] == "reappeared" else ():
                mentions[(entry["id"], place["at"])] = {"id": entry["id"], **place}
        load.append(sum(e["kind"] not in _MANAGED for e in found))
        given = {(e["kind"], e.get("id") or e["ref"]) for e in found if e["kind"] not in _MANAGED}
        missing += [[written, *mark] for mark in sorted(wanted[written] - given)]
        extra += [[written, *mark] for mark in sorted(given - wanted[written])]
    return {
        **{"ok": not missing and not extra, "chapters": len(library.scenes(book))},
        **{"lines": sum(e.get("kind") == "line" and "text" in e for s in sample["plan"] for e in s["edits"])},
        **{"events": len(sample["events"]), "expected": sum(map(len, wanted.values()))},
        **{"missing": missing, "extra": extra, "counts": dict(sorted(counts.items()))},
        "per_chapter": {"average": round(sum(load) / len(load), 1), "most": max(load)},
        "mentions": list(mentions.values()),
    }


def _remember(library: Library, book: str, sample: Json) -> dict[str, str]:
    """按事先写好的事件逐章登记故事记忆，返回各条承诺和线索的编号。没有事件的章记为已读。"""
    by_chapter: dict[int, list[Json]] = defaultdict(list)
    for event in sample["events"]:
        by_chapter[event["chapter"]].append(event)
    for chapter, events in sorted(by_chapter.items()):
        packet_id, _ = memory.brief(library, book, [scene_id(chapter)], tasks=["changes"])
        packet = library.load_entry("packet", packet_id)
        known = {e["id"] for e in packet["known"]}
        unfinished = {o["what"]: o["id"] for o in packet["open"]}
        entities: dict[str, Json] = {}
        changes = []
        for number, event in enumerate(events):
            fields = {k: v for k, v in event.items() if k not in {"chapter", "quote"}}
            at = _place(library, book, event)
            if fields["kind"] in {"thread", "promise"} and fields["op"] not in {"planted", "made"}:
                fields["ref"] = unfinished.get(fields["what"]) or next(
                    f"c{n}" for n, earlier in enumerate(events) if earlier.get("what") == fields["what"]
                )
            changes.append(
                {"id": f"c{number}", "at": at, "quote": event["quote"], "basis": "shown", **fields}
            )
            for name in {fields.get(k) for k in ("who", "to", "from", "item")} - {None} - known:
                text = library.revision(book, scene_id(chapter)).text
                shown = next(n for n in sample["names"][name] if n in text)
                where = _place(library, book, {"chapter": chapter, "quote": shown}, first=True)
                kind = "item" if name in sample["items"] else "person"
                entities[name] = {"id": name, "kind": kind, "names": [{"name": shown, "at": where}]}
        _accept(library, packet_id, {"entities": list(entities.values()), "changes": changes})
    quiet = [s.id for s in library.scenes(book) if s.chapter not in by_chapter]
    packet_id, _ = memory.brief(library, book, quiet, tasks=["changes"])
    _accept(library, packet_id, {"entities": [], "changes": []})
    return {
        o["what"]: i
        for i, o in plan.World.at(library, book, longline.last_scene(library, book)).openings.items()
    }


def _accept(library: Library, packet_id: str, reply: Json) -> None:
    """两份相同的提取，加一份全部接受的复核。对话里的话等疑点在写事件时已看过原文。"""

    def send(role: str, value: Json, **extra: Any) -> str:
        raw = json.dumps({"packet": packet_id, **value}, ensure_ascii=False)
        scope = {"role": role, "model": "固定回件", "run": role, "fixed": True}
        return memory.submit(library, packet_id, raw, **scope, **extra)[0]

    pair = send("extract", reply), send("audit", reply)
    doubts = [i["id"] for i in memory.assess(library, *pair)["items"] if i["status"] == "pending"]
    if doubts:
        decisions = [{"id": i, "decision": "accept"} for i in doubts]
        memory.register(library, *pair, send("review", {"decisions": decisions}, reviews=pair))
    else:
        memory.register(library, *pair)


def _place(library: Library, book: str, piece: Mapping[str, Any], *, first: bool = False) -> str:
    """原句在哪一段。只写了章号和原句，须恰好对上一段。"""
    scene = scene_id(piece["chapter"])
    revision = library.revision(book, scene)
    places = [f"{scene}/{r.id}" for r in revision.records if piece["quote"] in revision.text_of(r)]
    if not places or len(places) > 1 and not first:
        raise InvalidInput("原句没有恰好对上一段", piece=dict(piece), places=places)
    return places[0]


def _located(library: Library, book: str, edit: Json, known: Mapping[str, str]) -> Json:
    """把样例里的章号加原句换成位置，把承诺和线索的名字换成编号。"""
    value = dict(edit)
    for name in ("evidence", "changed"):
        if name in value:
            value[name] = [
                {**{k: v for k, v in p.items() if k != "chapter"}, "at": _place(library, book, p)}
                for p in value[name]
            ]
    if "refs" in value:
        value["refs"] = [known[r] for r in value["refs"]]
    return value
