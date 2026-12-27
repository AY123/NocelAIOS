"""每一场依据了什么，以及前文改动以后哪些依据不再成立。

生效时逐场登记依据和它当时的样子：
- 登记里接着用的旧账：还的哪笔钱、东西先前在谁手里、兑现的哪条承诺；
- 动笔和核验时打开过的原文、查过的词，包括当时没有查到的；
- 核验结论引用的原句、本章计划所依赖的事实，以及作者或主创另外写明的。

前文一改，逐条对照。对不上的那一场要复核，依赖它的后文跟着暂停，先因后果。
只能找到登记过的关联。没有登记、只在意思上有牵连的，要由 AI 或真人另外提出。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any

from . import context, lookups, memory, vetting, writing
from . import plan as plans
from .errors import InvalidInput
from .extraction import ACCEPTED, SHOWN, participants
from .library import Library
from .search import Passages, passages
from .standing import Standing
from .text import canonical, digest

Json = dict[str, Any]

FORMAT = "n08-1"
FACTS = {"holder": 1, "debt": 2, "state": 2, "relation": 2, "number": 2, "opening": 1, "entity": 1}
AROUND = 240  # 查词时每处给出的前后文，与补查的默认值相同

# 只用来判断直接改动，不会因为前一场暂停就跟着暂停：人物是谁、上一场怎样结尾
_LOOSE = {"entity", "follows"}


# ---- 依据的写法 ----


def normal(need: Any) -> Json:
    """核对一条依据的写法。与计划里 needs 的写法相同，另可写 open 和 terms。"""
    given = {k: v for k, v in need.items() if k != "why"} if isinstance(need, Mapping) else {}
    names = set(given)
    if names == {"at", "quote"} and all(isinstance(v, str) and v for v in given.values()):
        return given
    if names == {"absent"}:
        given, names = {"terms": given["absent"], "characters": 0}, {"terms", "characters"}
    if names <= {"terms", "characters"} and "terms" in names:
        groups = [[g] if isinstance(g, str) else g for g in given["terms"] or ()]
        if groups and all(g and all(isinstance(w, str) and w.strip() for w in g) for g in groups):
            return {"terms": groups, "characters": int(given.get("characters", AROUND))}
    if names <= {"open", "characters"} and isinstance(given.get("open"), str):
        return given
    if len(names) == 1 and names <= set(FACTS):
        name = next(iter(names))
        keys = given[name] if isinstance(given[name], list) else [given[name]]
        if len(keys) == FACTS[name] and all(isinstance(k, str) and k for k in keys):
            return {name: keys if FACTS[name] > 1 else keys[0]}
    forms = f"at 加 quote、open、terms、absent 或 {'、'.join(FACTS)}"
    raise InvalidInput(f"依据只能写 {forms}", value=need)


def is_fact(need: Mapping[str, Any]) -> bool:
    return next(iter(need)) in FACTS


# ---- 量出现在的样子 ----


@dataclass
class Reading:
    """改动以后的全书原文和故事状态，以及各场开头之前的几项状态。"""

    text: Passages
    story: memory.Story
    order: dict[str, int]
    facts: dict[str, dict[str, tuple[Any, list[str]]]] = field(default_factory=dict)

    @classmethod
    def of(
        cls,
        library: Library,
        book: str,
        asked: Mapping[str, Iterable[Json]],
        *,
        extra: Sequence[Json] = (),
        now: Mapping[str, Standing] | None = None,
    ) -> Reading:
        """asked 是各场要看哪些依据。extra 和 now 是还没有写入的登记和效力，用来预先推算。"""
        scenes = [s.id for s in library.scenes(book) if s.active]
        wanted = {
            s: list({canonical(n): n for n in needs if is_fact(n)}.values()) for s, needs in asked.items()
        }
        story = memory.history(library, book, extra=extra, now=now, probes=wanted)[1]
        found = cls(passages(library, book, scenes[-1]), story, {s: i for i, s in enumerate(scenes)})
        for scene, needs in wanted.items():
            values = [(v, found._scenes(places)) for v, places in story.probed[scene]]
            found.facts[scene] = dict(zip(map(canonical, needs), values, strict=True))
        return found

    def _scenes(self, places: Iterable[str]) -> list[str]:
        return sorted({at.rpartition("/")[0] for at in places}, key=self.order.__getitem__)

    def measure(self, scene: str, need: Json) -> tuple[Any, list[str]]:
        """一条依据在这一场开头之前是什么样子，出自哪几场。取不到时为 None。"""
        if is_fact(need):
            return self.facts[scene][canonical(need)]
        start = self.text.spans[scene][0]
        if "terms" in need:
            found = [[s, self.told(s, need)] for s in self.text.spans if self.text.spans[s][0] < start]
            found = [[s, seen] for s, seen in found if seen]
            return found, [s for s, _ in found]
        if "follows" in need:
            last = self.text.places[start - 1] if start else None
            if last is None or last.info.id != need["follows"]:
                return None, [need["follows"]]
            return digest(last.text), [need["follows"]]
        at = need.get("open") or need["at"]
        place = self.text.by_at.get(at)
        if place is None or place.index >= start:
            return None, [at.rpartition("/")[0]]
        if "quote" in need:
            return True if need["quote"] in place.text else None, [place.info.id]
        span = self.text.scene(place.index)
        if "characters" in need:
            span = self.text.window(place.index, need["characters"])
        return self._digest(span), [place.info.id]

    def told(self, scene: str, need: Json) -> str | None:
        """这一场里几组词都在近处出现的段落，用内容标识表示。没有就是 None。"""
        found: set[int] = set()
        for index in self.text.scene(self.text.spans[scene][0]):
            if any(word in self.text.places[index].text for group in need["terms"] for word in group):
                span = self.text.window(index, need["characters"])
                if plans.matches(need["terms"], "\n".join(self.text.places[i].text for i in span)):
                    found.update(span)
        return self._digest(sorted(found)) if found else None

    def _digest(self, span: Iterable[int]) -> str:
        return digest("\n".join(self.text.places[i].text for i in span))[:16]

    def complaints(self, scene: str) -> dict[tuple[str, str], str]:
        """由这一场的登记引出的矛盾和疑问：种类、是哪一条引出的，以及说明。"""
        return {
            (issue["kind"], issue["sources"][-1]): issue["message"]
            for issue in self.story.issues
            if issue["sources"] and self.where.get(issue["sources"][-1]) == scene
        }

    @cached_property
    def where(self) -> dict[str, str]:
        return {i["id"]: i["evidence"][0]["at"].rpartition("/")[0] for i in self.story.items}


# ---- 登记 ----


def bind(reading: Reading, scene: str, wanted: Sequence[tuple[Json, str]]) -> Json:
    """把一场的依据和现在的样子记下来。先前没有记录的旧账不算依据，写明要的除外。"""
    needs: dict[str, Json] = {}
    for need, why in sorted(wanted, key=lambda w: next(iter(w[0])) in _LOOSE):  # 要紧的写在前面
        key = canonical(need)
        if key in needs:
            continue
        value, sources = reading.measure(scene, need)
        if is_fact(need) and not value and why not in {PLANNED, STATED}:
            continue
        needs[key] = {"need": need, "why": why, "value": value, "on": sources}
    return {"needs": list(needs.values()), "issues": sorted(map(list, reading.complaints(scene)))}


REGISTERED, PEOPLE, FOLLOWS = "登记", "人物", "接着上一场"
LOOKED, ASKED, JUDGED, CITED, PLANNED, STATED = (
    *("动笔时查过", "动笔时点名", "核验时查过", "核验的依据"),
    *("本章计划的依据", "另外写明"),
)


def registered(items: Iterable[Json], scene: str, before: str | None) -> list[tuple[Json, str]]:
    """从登记的变化里看出它接着用了哪些旧账。"""
    found: list[tuple[Json, str]] = [({"follows": before}, FOLLOWS)] if before else []
    for item in items:
        if item["status"] != ACCEPTED or item["evidence"][0]["at"].rpartition("/")[0] != scene:
            continue
        found += [({"entity": p}, PEOPLE) for p in participants(item)]
        kind = item["kind"]
        if kind in {"promise", "thread"}:
            found += [({"opening": item["ref"]}, REGISTERED)] if item.get("ref") else []
        elif item.get("basis") != SHOWN:
            continue
        elif kind == "hold":
            found.append(({"holder": item["item"]}, REGISTERED))
        elif kind == "debt":
            found.append(({"debt": [item["who"], item["to"]]}, REGISTERED))
        elif kind == "number":
            found.append(({"number": [item["who"], item["measure"]]}, REGISTERED))
    return found


def consulted(library: Library, vet: vetting.Vet, scene: str, chapter: int) -> list[tuple[Json, str]]:
    """动笔和核验这一场时用到的依据。核验管整章，它查过的记在每一场名下。"""
    work = writing.load(library, next(p["work"] for p in vet.parts if p["scene"] == scene))
    package = context.load(library, work.payload["context"])
    request = package.request
    text = passages(library, vet.book, request.through, request.until)
    found = [({"at": n["at"], "quote": n["quote"]}, ASKED) for n in request.needs]
    for item in request.focus:
        name = item if isinstance(item, str) else item["id"]
        found += [({"opening": name}, ASKED), ({"holder": name}, ASKED)]
    groups = [t if isinstance(t, list) else [t] for t in request.terms]
    found += [({"terms": [g], "characters": 0}, ASKED) for g in groups if not text.find(g)]
    looks = [look for turn in work.turns for look in turn.get("looks", ())]
    looks += [library.load_entry("lookup", i) for i in library.lookups(package.id)]
    found += _looked(text, looks, LOOKED)
    text = passages(library, vet.book, vet.payload["through"])
    found += _looked(text, vet.looks, JUDGED)
    for finding in vet.findings:
        cited = [*finding["evidence"], *finding.get("added", ())]
        found += [({"at": e["at"], "quote": e["quote"]}, CITED) for e in cited if e["at"] in text.by_at]
        for line in finding.get("searched", ()):
            found.append(({"terms": lookups.words(line), "characters": 0}, CITED))
    chosen = plans.current(library, vet.book, vet.payload["through"])
    return found + (planned(chosen, chapter) if chosen else [])


def _looked(text: Passages, looks: Iterable[Json], why: str) -> list[tuple[Json, str]]:
    """看过的几处都是依据。查词时全部列出过的，以后多一处或少一处也要重查，没有查到的尤其如此。"""
    found: list[tuple[Json, str]] = []
    for look in looks:
        if "found" not in look:
            continue
        query = look["query"]
        if "at" in query:
            size = {"characters": query["characters"]} if "characters" in query else {}
            found.append(({"open": query["at"], **size}, why))
            continue
        size = query.get("characters", AROUND)
        shown: set[int] = set()
        for hit in look["found"]:
            shown.update(text.window(text.by_at[hit["at"]].index, size))
        near = {p for group in query["terms"] for p in text.find(group)}
        together = [
            i
            for i in near
            if plans.matches(query["terms"], "\n".join(text.places[j].text for j in text.window(i, size)))
        ]
        if set(together) <= shown:
            found.append(({"terms": query["terms"], "characters": size}, why))
        found += [({"open": hit["at"], "characters": size}, why) for hit in look["found"]]
    return found


def planned(chosen: plans.Plan, chapter: int) -> list[tuple[Json, str]]:
    """管着这一章的章、场和局面计划依赖了哪些事实。计划依赖别的计划时一直追到事实为止。"""
    found: list[tuple[Json, str]] = []
    queue = [
        i["id"]
        for i in chosen.items.values()
        if i["kind"] in {"chapter", "scene", "round"} and i["status"] != plans.DROPPED
        if i["chapters"][0] <= chapter <= i["chapters"][1]
    ]
    for identifier in queue:
        for need in chosen.items[identifier].get("needs", ()):
            if "on" not in need:
                found.append((normal(need), PLANNED))
            elif need["on"] in chosen.items and need["on"] not in queue:
                queue.append(need["on"])
    return found


# ---- 对照 ----


def broken(
    reading: Reading, scene: str, bound: Json, touched: Collection[str] | None = None
) -> tuple[list[Json], list[str]]:
    """哪几条依据变了，以及这一场现在依赖哪几场。

    给出 touched 时只重看与这几场有关的原文，其余沿用登记时的结果。不给就全部重新量一遍。
    """
    causes: list[Json] = []
    leans: set[str] = set()
    for entry in bound["needs"]:
        need, was = entry["need"], entry["value"]
        if touched is None or is_fact(need):
            now, sources = reading.measure(scene, need)
        elif "terms" in need:
            now, sources = _again(reading, scene, need, was, touched)
        elif set(entry["on"]) & set(touched):
            now, sources = reading.measure(scene, need)
        else:
            now, sources = was, entry["on"]
        if next(iter(need)) not in _LOOSE:
            leans.update(sources)
            leans.update(entry["on"] if now != was else ())
        same = bool(set(was or ()) & set(now or ())) if "entity" in need else now == was
        if not same:
            causes.append({"kind": "changed", **entry, "now": now})
    for (kind, item), message in sorted(reading.complaints(scene).items()):
        if [kind, item] not in bound["issues"]:
            causes.append({"kind": "issue", "issue": kind, "item": item, "message": message})
    return causes, sorted(leans, key=lambda s: reading.order.get(s, -1))


def _again(
    reading: Reading, scene: str, need: Json, was: Sequence[Any], touched: Collection[str]
) -> tuple[Any, list[str]]:
    """只在改动过的几场里重查，其余沿用。"""
    here = reading.order[scene]
    seen = {s: value for s, value in was if s not in touched}
    for other in touched:
        if reading.order[other] < here:
            value = reading.told(other, need)
            if value:
                seen[other] = value
    found = [[s, seen[s]] for s in sorted(seen, key=reading.order.__getitem__)]
    return found, [s for s, _ in found]


def affected(
    reading: Reading,
    now: Mapping[str, Standing],
    bases: Mapping[str, Json],
    touched: Collection[str] | None = None,
) -> dict[str, list[Json]]:
    """改动以后要暂停的场和原因，先因后果。依赖暂停中的场，也要跟着暂停。

    给出 touched 时，它们之前的场不受影响，之后没有暂停过的场只看与它们有关的依据。
    """
    first = min((reading.order[s] for s in touched), default=0) if touched is not None else 0
    found: dict[str, list[Json]] = {}
    for scene in reading.order:
        if scene not in now:
            continue
        if reading.order[scene] < first:
            causes = list(now[scene].causes)
        else:
            # 正在暂停的，是因为先前别处的改动，不能只看这一次动了哪里
            whole = touched is None or scene in touched or now[scene].paused
            causes, leans = broken(reading, scene, bases[scene], None if whole else touched)
            causes += [{"kind": "suspect", **about} for about in now[scene].suspicions]
            causes += [{"kind": "upstream", "scene": s} for s in leans if s in found]
        if causes:
            found[scene] = causes
    return found
