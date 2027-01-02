"""核验：选定的候选稿能不能作为后文的依据。

- 一次核验绑定同一章里接连选定的几份稿子。换了稿子，或前文、故事记忆、计划有变，都要重新核验。
- 先在候选稿上提取变化并独立查漏。程序把这些变化接在以前的状态后面，查账目、归属、承诺、知情来源、
  不能提前揭示的事和作者定下的期限。
- 再另开上下文通读候选稿，找与前文冲突、没有来由的知情、缺了前因的决定和提前说破。材料按稿子里实际
  写到的人和事重新取，不沿用主创当时选的，也不附主创的想法。
- 每处发现都要引出稿子原句，所引前文由程序逐字核对，再换一个上下文复核。
- 程序算出的冲突，复核不能单凭判断驳回，要改稿、补上前文出处，或由真人裁决。
- 还有没解决的发现，这一章就停在待核，不能供后文使用。

这一项不能关闭。文学盲读是另一回事，见 reading.py。这里不调用模型，不改当前书稿，也不登记故事记忆，
生效由后面的环节负责。
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from typing import Any

from . import claude, context, lookups, memory, writing
from . import plan as plans
from .context import ContextRequest
from .errors import Conflict, InvalidInput, NotFound, OverBudget, StaleSource
from .extraction import ACCEPTED, MESSAGES, PENDING, REJECTED, describe, participants, translate
from .library import CONFIRMED, READER, Library, Preview
from .lines import write_change
from .longline import progress
from .search import Passages, passages
from .text import canonical, check_text, tokens

Json = dict[str, Any]

FORMAT = "n07-1"
BY = "核验"  # 交回主创时署的名
TURNS = 4  # 核稿的一方最多回几轮，含查原文
LIMIT = 40_000  # 一次核稿请求的参考输入上限，放不下必需项时可以调高
SEARCHED = 4  # 程序重查时每组词最多列几处
FRAME = 2000  # 标题、提示和待核各处占的位置

EXTRACT, AUDIT, REVIEW = "extract", "audit", "review"
PREPARE, JUDGE, SECOND = "prepare", "judge", "second"
PASSED, HELD = "passed", "held"
PURPOSES = {name: name for name in (EXTRACT, AUDIT, REVIEW, JUDGE, SECOND)}

# 发现的轻重。提示不妨碍通过，其余解决之前都停在待核
CONFLICT, MISSING, UNCLEAR, HINT = "conflict", "missing", "unclear", "hint"
LEVELS = {CONFLICT: "冲突", MISSING: "缺依据", UNCLEAR: "没写清", HINT: "提示"}
KINDS = ("事实", "知情", "前因", "揭示", "要求")
DECISIONS = {"成立": "stands", "不成立": "dismissed", "拿不准": "unsure"}

# 两次提取说法不同时必须弄清的变化。关系、处境和经过允许有几种读法
_NECESSARY = {
    "name": "称呼",
    "hold": "归属",
    "debt": "账目",
    "number": "数目",
    "promise": "承诺",
    "know": "知情",
}
# 推算状态时发现的矛盾归哪一类，怎样写明双方
_ISSUES = {
    "not_holder": ("归属", "按记录{item}在{recorded}手里，这里由{stated}交出"),
    "balance_mismatch": ("账目", "按逐笔推算{who}还欠{to}{computed}{unit}，这里写的是{stated}{unit}"),
    "over_repaid": ("账目", "{who}只欠{to}{owed}{unit}，这里还了{repaid}{unit}"),
    "cleared_over": ("账目", "{who}只欠{to}{owed}{unit}，这里写的是{repaid}{unit}"),
    "no_loan": ("账目", "没有{who}欠{to}钱的记录"),
    "number_changed": ("数目", "{who}的{measure}先后写成 {values[0]} 和 {values[1]}"),
    "closed_twice": ("承诺", ""),
    "ref_missing": ("承诺", ""),
    "no_source": ("知情", "没有写明{who}从哪里得知"),
    "entity_reused": ("称呼", "编号是{entity}"),
}
_NAMED = {"who", "to", "item", "recorded", "stated", "entity"}
_ASIDE = {"models", "replaces"}  # 判断是不是同一次核验时不看
_CLOSING = {"kept", "broken", "dropped", "resolved"}

_HEAD = re.compile(r"【(查原文|问题|没有问题)】\s*(.*)")
_FIELD = re.compile(r"\s*(原句|依据|查过|说明)\s*[=＝]\s*(.*)")
_PLACE = re.compile(r"[^\s/〔〕【】，。；：、（）()“”]+/[^\s/〔〕【】，。；：、（）()“”]+")


# ---- 一次核验 ----


@dataclass(frozen=True)
class Vet:
    """steps 按先后排列，只增不改。发现的现状由它推出。"""

    id: str
    payload: Json
    steps: tuple[Json, ...]

    @property
    def book(self) -> str:
        return str(self.payload["book"])

    @property
    def parts(self) -> list[Json]:
        return list(self.payload["parts"])

    @cached_property
    def replies(self) -> dict[str, str]:
        """提取、查漏和复核的回件编号。"""
        return {s["kind"]: s["reply"] for s in self.steps if "reply" in s}

    @cached_property
    def ready(self) -> Json | None:
        return next((s for s in self.steps if s["kind"] == PREPARE), None)

    @cached_property
    def judged(self) -> list[Json]:
        return [s for s in self.steps if s["kind"] == JUDGE]

    @cached_property
    def looks(self) -> list[Json]:
        return [look for step in self.judged for look in step.get("looks", ())]

    @cached_property
    def findings(self) -> list[Json]:
        """全部发现和各自的现状。先列程序算出的，再列核稿的一方提出的。"""
        given = [*(self.ready["found"] if self.ready else ())]
        given += [f for step in self.judged for f in step.get("found", ())]
        return [self._now({"id": f"f{n}", **f}) for n, f in enumerate(given, 1)]

    def _now(self, finding: Json) -> Json:
        """status 为 hint、new、open、dismissed、meant 或 ruled。new 表示还等着复核。"""
        status = {HINT: "hint", UNCLEAR: "open"}.get(finding["level"], "new")
        opinion: Json | None = None
        added: list[Json] = []
        for step in self.steps:
            if step["kind"] == SECOND and finding["id"] in step["decisions"]:
                opinion = step["decisions"][finding["id"]]
                firm = finding["by"] == "program" and finding["level"] == CONFLICT and not added
                refuted = opinion["decision"] == "dismissed" and not firm
                status = "dismissed" if refuted else "open"
            elif step["kind"] == "answer" and step["finding"] == finding["id"]:
                added += step["evidence"]
                status = "new" if step["evidence"] else "meant"
            elif step["kind"] == "ruling" and step["finding"] == finding["id"]:
                status = "ruled"
        extra = {"opinion": opinion} if opinion else {}
        return {**finding, "status": status, **extra, **({"added": added} if added else {})}

    @property
    def open(self) -> list[Json]:
        return [f for f in self.findings if f["status"] in {"new", "open"}]

    def finding(self, identifier: str) -> Json:
        found = next((f for f in self.findings if f["id"] == identifier), None)
        if found is None:
            raise NotFound("没有这处发现", finding=identifier, known=[f["id"] for f in self.findings])
        return found


def load(library: Library, vet_id: str) -> Vet:
    return Vet(vet_id, library.load_entry("check", vet_id), tuple(library.check_steps(vet_id)))


def start(
    library: Library,
    work_id: str,
    *,
    turns: int = TURNS,
    limit: int = LIMIT,
    models: Mapping[str, Any] | None = None,
    again: int = 0,
) -> str:
    """开始核验一章。work_id 是这一章最后一场的创作，前面几场沿 after 一并带上。

    稿子和依据都没变时就是同一次核验，会接着原来的进度，模型设置也沿用当时的。
    """
    if not 1 <= turns <= 10:
        raise InvalidInput("轮数须为 1 至 10", turns=turns)
    if limit < 10_000:
        raise InvalidInput("输入上限太小", limit=limit)
    with library.transaction():
        work = writing.load(library, work_id)
        parts = _chain(library, work)
        before, book = _before(library, work.book, parts), work.book
        view = Preview(library, book, {p["scene"]: p["revision"] for p in parts})
        scenes = [p["scene"] for p in parts]
        payload = {
            **{"format": FORMAT, "book": book, "chapter": work.payload["chapter"], "through": before},
            **{"parts": parts, "packet": memory.brief(view, book, scenes)[0]},
            **{"turns": turns, "limit": limit},
            **({"again": again} if again else {}),
        }
        earlier = [(i, library.load_entry("check", i)) for i in reversed(library.checks(book))]
        same = [i for i, old in earlier if {k: old[k] for k in old if k not in _ASIDE} == payload]
        usable = next((i for i in same if check(library, i)["usable"]), None)
        if usable:
            return usable
        settings = {"models": dict(models or {}), **({"replaces": same[0]} if same else {})}
        vet_id = library.save_entry("check", book, {**payload, **settings})[0]
        # 稿子和前文登记都没变时，提取的回件仍然可用，从程序检查重新做起
        near = [i for i, old in earlier if old["packet"] == payload["packet"] and not again]
        for step in library.check_steps((same or near)[0]) if same or near else ():
            if "reply" in step:
                kept = {k: step[k] for k in ("kind", "reply", "origin")}
                library.add_check_step(vet_id, {**kept, "from": step["check"]})
        return vet_id


def returned(library: Library, work_id: str) -> bool:
    """核验交回的发现，主创还没有处理完。"""
    work = writing.load(library, work_id)
    return work.chosen is None and any((s["role"], s["by"]) == ("check", BY) for s in work.notes)


def _chain(library: Library, work: writing.Work) -> list[Json]:
    """同一章里接连写成的几场，按先后排列。每一场都要已经选定。"""
    parts: list[Json] = []
    while True:
        writing.require(library, work)
        if work.chosen is None:
            raise InvalidInput("这一场还没有选定稿子，不能核验", work=work.id, scene=work.payload["scene"])
        scene = work.payload["scene"]
        if scene in {p["scene"] for p in parts}:
            raise InvalidInput("同一场在这一章里出现了两次", scene=scene)
        parts.insert(0, {"work": work.id, "scene": scene, "revision": work.chosen["revision"]})
        if work.payload["after"] is None:
            return parts
        work = writing.load(library, work.payload["after"]["work"])


def _before(library: Library, book: str, parts: Sequence[Json]) -> str | None:
    """这几场之前的最后一场。中间不能夹着别的场，前面也不能有没生效的场。"""
    order = [s.id for s in library.scenes(book)]
    places = [order.index(p["scene"]) for p in parts]
    if places != list(range(places[0], places[0] + len(places))):
        raise InvalidInput("这几场不相连，请把整章接连写完再核验", scenes=[p["scene"] for p in parts])
    waiting = [s.id for s in library.scenes(book)[: places[0]] if s.active is None]
    if waiting:
        raise InvalidInput("前面还有没生效的场，不能跳过它们核验", scenes=waiting)
    return order[places[0] - 1] if places[0] else None


def preview(library: Library, vet: Vet) -> Preview:
    return Preview(library, vet.book, {p["scene"]: p["revision"] for p in vet.parts})


def drafted(library: Library, vet: Vet) -> dict[str, str]:
    """候选稿的每一段，按“场/段”定位。"""
    found = {}
    for part in vet.parts:
        revision = library.revision(vet.book, part["scene"], part["revision"])
        found.update({f"{part['scene']}/{r.id}": revision.text_of(r) for r in revision.records})
    return found


def _past(library: Library, vet: Vet) -> Passages:
    return passages(library, vet.book, vet.payload["through"])


# ---- 依据还在不在 ----


def check(library: Library, vet_id: str) -> Json:
    """稿子、前文、故事记忆、计划和查过的结果，有一项变了就要重新核验。"""
    with library.transaction(write=False):
        vet, reasons = load(library, vet_id), []
        for part in vet.parts:
            work = writing.load(library, part["work"])
            reasons += [{**r, "work": work.id} for r in writing.check(library, work.id)["reasons"]]
            if (work.chosen or {}).get("revision") != part["revision"]:
                message = "这一场改选了别的稿子，或正在重新选"
                reasons.append({"kind": "draft_changed", "message": message, "work": work.id})
        if not reasons:
            packet = memory.compose(preview(library, vet), vet.book, [p["scene"] for p in vet.parts])
            if packet != library.load_entry("packet", vet.payload["packet"]):
                reasons.append({"kind": "memory_changed", "message": "前文登记的人和事变了"})
        if not reasons and vet.ready:
            package = context.load(library, vet.ready["context"])
            reasons += context.check(library, package.id)["reasons"]
            if not reasons and _found(library, vet) != (vet.ready["found"], vet.ready["watch"]):
                reasons.append({"kind": "state_changed", "message": "按现在的状态推算，结果已经不同"})
            for look in vet.looks:
                if "found" in look and not lookups.same(library, package, look):
                    message = "查过的结果已经不同"
                    reasons.append({"kind": "lookup_changed", "message": message, "query": look["query"]})
    return {"vet": vet_id, "usable": not reasons, "reasons": reasons}


def require(library: Library, vet: Vet) -> None:
    result = check(library, vet.id)
    if not result["usable"]:
        raise StaleSource("核验的依据变了，请重新开始核验", vet=vet.id, reasons=result["reasons"])


def require_passed(library: Library, vet_id: str) -> Vet:
    """生效之前的取用入口。没有核验完、还有待核或依据变了，都不能放行。"""
    with library.transaction(write=False):
        vet = load(library, vet_id)
        require(library, vet)
        move = next_move(library, vet)
        if move["do"] != PASSED:
            raise Conflict(
                "这一章还没有通过核验", vet=vet_id, next=move["do"], open=[f["id"] for f in vet.open]
            )
        return vet


# ---- 下一步 ----


def next_move(library: Library, vet: Vet) -> Json:
    """由已有的步骤推出下一步。"""
    for name in (EXTRACT, AUDIT):
        if name not in vet.replies:
            return {"do": name}
    if vet.ready is None:
        if REVIEW not in vet.replies and memory.doubtful(assessed(library, vet)):
            return {"do": REVIEW}
        return {"do": PREPARE}
    last = vet.judged[-1] if vet.judged else None
    if last is None or "found" not in last:
        return {"do": JUDGE, "after": len(vet.steps), "final": len(vet.judged) + 1 >= vet.payload["turns"]}
    fresh = [f["id"] for f in vet.findings if f["status"] == "new"]
    if fresh:
        return {"do": SECOND, "after": len(vet.steps), "of": fresh}
    return {"do": HELD if vet.open else PASSED}


def assessed(library: Library, vet: Vet) -> Json:
    names = (EXTRACT, AUDIT, REVIEW)
    return memory.assess(preview(library, vet), *(vet.replies.get(n) for n in names))


# ---- 程序检查 ----


def prepare(library: Library, vet_id: str) -> Json:
    """提取完成以后，由程序推算并编好核稿材料。不需要模型。"""
    with library.transaction():
        vet = load(library, vet_id)
        require(library, vet)
        if next_move(library, vet)["do"] != PREPARE:
            raise Conflict("现在不是由程序检查的时候", vet=vet_id)
        found, watch = _found(library, vet)
        package = context.compile_context(library, _request(library, vet))
        if package.status != context.COMPLETE:
            if package.payload["gaps"]:
                raise InvalidInput("核稿材料缺少必需项", gaps=package.payload["gaps"])
            message = "核稿材料放不下必需项，请调高 limit 或拆成几章"
            raise OverBudget(message, over=package.payload["over"], largest=package.payload["largest"])
        step = {"kind": PREPARE, "context": package.id, "found": found, "watch": watch}
        return library.add_check_step(vet_id, step)


def _found(library: Library, vet: Vet) -> tuple[list[Json], list[Json]]:
    """程序算出的发现，以及只能查到词、要请核稿的一方看原文判断的地方。"""
    result, view, last = assessed(library, vet), preview(library, vet), vet.parts[-1]["scene"]
    story = memory.history(view, vet.book, through=last, extra=[result])[1]
    mine = {i["id"]: i for i in result["items"] if i["status"] == ACCEPTED}
    draft = drafted(library, vet)
    issues = [i for i in story.summary["issues"] if _is_new(i, mine, result)]
    found = [_issue(issue, mine, story) for issue in issues]
    found += _unopened(story, mine)
    found += _pending(result)
    for at, text in draft.items():
        for mark in sorted(set(writing.MARK.findall(text))):
            found.append(_finding("夹带", CONFLICT, "正文里夹带了出处标记，须去掉", at, mark))
    chosen = plans.current(library, vet.book, vet.payload["through"])
    watch = _lost(result)
    if chosen is not None:
        leaks, mentions = _hidden(chosen, vet.payload["chapter"], story, mine, draft)
        watch += mentions
        world = plans.World(passages(view, vet.book, last), story, (), vet.payload["chapter"] + 1)
        found += [*leaks, *_deadlines(chosen, world)]
    return found, watch


def _finding(
    kind: str, level: str, message: str, at: str | None, quote: str | None, evidence: Iterable[Json] = ()
) -> Json:
    given = {"by": "program", "kind": kind, "level": level, "message": message, "at": at, "quote": quote}
    return {**given, "evidence": list(evidence)}


def _places(item: Mapping[str, Any]) -> list[Json]:
    return [{"at": e["at"], "quote": e["quote"]} for e in item["evidence"]]


def _is_new(issue: Json, mine: Mapping[str, Json], result: Json) -> bool:
    """只管这份稿子带来的矛盾，以前就有的不重复报。"""
    if issue["sources"]:
        return any(s in mine for s in issue["sources"])
    return not result["entities"].get(issue.get("entity"), {"known": True})["known"]


def _issue(issue: Json, mine: Mapping[str, Json], story: memory.Story) -> Json:
    every = {i["id"]: i for i in story.items}
    own = [_places(mine[s]) for s in issue["sources"] if s in mine]
    first = own[-1][0] if own else {"at": None, "quote": None}
    others = [p for s in issue["sources"] for p in _places(every[s]) if p != first]
    kind, wording = _ISSUES[issue["kind"]]
    names = {k: _called(story, v) for k, v in issue.items() if k in _NAMED}
    message = issue["message"] + ("。" + wording.format(**{**issue, **names}) if wording else "")
    level = CONFLICT if issue["level"] == "conflict" else MISSING
    return _finding(kind, level, message, first["at"], first["quote"], others)


def _called(story: memory.Story, identifier: Any) -> str:
    entity = story.entities.get(identifier)
    return entity["names"][0]["name"] if entity else "不明" if identifier is None else str(identifier)


def _unopened(story: memory.Story, mine: Mapping[str, Json]) -> list[Json]:
    """了结了一件没有开头的事。提取材料只列没了结的，所以重复兑现也会落在这里。"""
    found = []
    for opening in story.openings.values():
        first = opening["steps"][0]
        item = mine.get(first["source"])
        if item is None or first["op"] not in _CLOSING or item.get("ref"):
            continue
        place = _places(item)[0]
        text = "了结了一件没有开头的事，可能已经了结过，也可能当初漏记"
        found.append(_finding("承诺", MISSING, text, place["at"], place["quote"]))
    return found


def _pending(result: Json) -> list[Json]:
    """复核之后仍说不清的必要事实。推断的内容不算，动机和关系允许有几种读法。"""
    found, skip, names = [], set(), _names(result)
    for item in result["items"]:
        if item["status"] != PENDING or item["kind"] not in _NECESSARY or item["id"] in skip:
            continue
        if "inferred" in item["flags"]:
            continue
        skip.add(item.get("rival"))
        place = _places(item)[0]
        reasons = "；".join(MESSAGES[f] for f in item["flags"])
        text = f"这里写的是不是“{worded(item, names)}”，读下来说不准：{reasons}"
        found.append(_finding(_NECESSARY[item["kind"]], UNCLEAR, text, place["at"], place["quote"]))
    return found


def _lost(result: Json) -> list[Json]:
    """引文或编号对不上、两次提取都没有留下的必要事实。不能当作已经查过，请核稿的一方回到原文看。"""
    aside = {"id", "status", "flags", "evidence", "basis", "agreed", "review", "ref"}

    def content(item: Mapping[str, Any]) -> str:
        return canonical({k: v for k, v in item.items() if k not in aside})

    kept = {content(i) for i in result["items"] if i["status"] != REJECTED}
    names = _names(result)
    lost: dict[str, Json] = {}
    for item in result["items"]:
        broken = {"unknown_entity", "bad_location", "quote_not_found"} & set(item["flags"])
        if item["status"] == REJECTED and broken and item["kind"] in _NECESSARY and content(item) not in kept:
            text = f"提取时登记过“{worded(item, names)}”，但对不上原文，没有采用。请看稿子里有没有写这件事，写得对不对"
            lost[content(item)] = {"at": None, "text": text}
    return list(lost.values())


def _names(result: Json) -> dict[str, str]:
    return {k: "／".join(n["name"] for n in e["names"]) or k for k, e in result["entities"].items()}


def worded(item: Json, names: Mapping[str, str]) -> str:
    """一条变化的内容，不带出处。"""
    change = {**describe(translate(item, names)), "evidence": [{"at": "", "quote": ""}]}
    return write_change(change, skip=("id", "ref")).partition(" | @")[0]


def _hidden(
    chosen: plans.Plan, chapter: int, story: memory.Story, mine: Mapping[str, Json], draft: Mapping[str, str]
) -> tuple[list[Json], list[Json]]:
    """计划里写明还要瞒着的事。人物以这份稿子登记的知情为准，读者只能查到词，要看原文判断。"""
    found, watch = [], []
    for item in chosen.items.values():
        hide = item.get("hide")
        if hide is None or item["status"] == plans.DROPPED or chapter >= hide["until"]:
            continue
        for person in hide["from"]:
            if person == READER:
                places = [at for at, text in draft.items() if plans.matches(hide["terms"], text)]
                about = f"计划第 {hide['until']} 章才让读者知道：{hide['what']}"
                watch += [{"at": at, "text": f"{about}。这一段同时写到了有关的词"} for at in places]
                continue
            for fact in story.summary["knowledge"].get(person, []):
                source = mine.get(fact["source"])
                if source is None or fact["stance"] == "doubts":
                    continue
                quotes = "\n".join(e["quote"] for e in source["evidence"])
                if plans.matches(hide["terms"], f"{fact['what']}\n{quotes}"):
                    name = story.entities[person]["names"][0]["name"]
                    text = f"计划第 {hide['until']} 章才让{name}知道：{hide['what']}（{item['id']}）"
                    place = _places(source)[0]
                    found.append(_finding("揭示", CONFLICT, text, place["at"], place["quote"]))
    return found, watch


def _deadlines(chosen: plans.Plan, world: plans.World) -> list[Json]:
    """预计到这一章为止兑现、写完却还没有了结的长线。作者定下的期限必须处理，主创自己的只作提示。"""
    found = []
    for identifier, row in progress(chosen, world).items():
        if row.get("timing") != "overdue" or row["chapters"] != 1:
            continue
        item = chosen.items[identifier]
        level = CONFLICT if item.get("source") == "author" else HINT
        text = f"预计到这一章为止兑现，写完还没有了结：{item['text']}（{identifier}）"
        found.append(_finding("期限", level, text, None, None))
    return found


def _request(library: Library, vet: Vet) -> ContextRequest:
    """按稿子里实际写到的人、东西和旧事取材。作者硬要求和本章约束沿用创作时的。"""
    given = context.load(library, writing.load(library, vet.parts[-1]["work"]).payload["context"]).request
    result, packet = assessed(library, vet), library.load_entry("packet", vet.payload["packet"])
    text = "\n".join(drafted(library, vet).values())
    used = [i for i in result["items"] if i["status"] in {ACCEPTED, PENDING}]
    named = {p for i in used for p in participants(i)}
    cast, focus = {_id(i): i for i in given.cast}, {}
    for entity in result["entities"].values():
        names = [n["name"] for n in entity["names"]]
        if not names or entity["id"] not in named and not any(n in text for n in names):
            continue
        group = cast if entity["kind"] in {"person", "group"} else focus
        group.setdefault(entity["id"], {"id": entity["id"], "names": names})
    openings = {o["id"] for o in packet["open"]}
    touched = sorted({i["ref"] for i in used if i.get("ref") in openings})
    # 说明、候选稿和登记的变化先留出位置
    fixed = tokens(memory.guide(JUDGE)) + tokens("\n".join(_candidate(library, vet))) + FRAME
    return replace(
        given,
        goal="核对后面的候选稿。只核对，不续写。",
        through=vet.payload["through"],
        until=None,
        chapter=vet.payload["chapter"],
        cast=tuple(cast.values()),
        focus=(*focus.values(), *touched),
        terms=(),
        voice=(),
        needs=(),
        parts=(),
        memory=True,  # 创作时关掉的帮助不影响核验
        outline=True,
        limit=vet.payload["limit"],
        allowance=None,
        overhead=claude.OVERHEAD + fixed,
        history=0,
    )


def _id(item: Any) -> str:
    return str(item if isinstance(item, str) else item["id"])


# ---- 发出的文字 ----


def brief(library: Library, move: Mapping[str, Any]) -> str:
    """某一步要交给模型的完整文字。同一步重编总得到同样的文字，依据变了就拒绝。"""
    with library.transaction(write=False):
        vet = load(library, move["vet"])
        require(library, vet)
        if move["do"] in {EXTRACT, AUDIT}:
            return memory.render_brief(preview(library, vet), vet.payload["packet"])
        if move["do"] == REVIEW:
            return memory.review_brief(preview(library, vet), vet.replies[EXTRACT], vet.replies[AUDIT])
        if move["do"] == JUDGE:
            return _judge_brief(library, vet, move)
        if move["do"] == SECOND:
            return _second_brief(library, vet, move)
    raise InvalidInput("这一步不需要模型", do=move["do"])


def _package(library: Library, vet: Vet) -> context.Package:
    if vet.ready is None:
        raise Conflict("还没有编好核稿材料", vet=vet.id)
    return context.load(library, vet.ready["context"])


def _candidate(library: Library, vet: Vet) -> list[str]:
    """候选稿逐段标出编号，后面附上登记的变化，方便看出哪些只是有人这样说。"""
    lines = ["# 候选稿", "", "还没有生效。方括号里是段落编号。", ""]
    for at, text in drafted(library, vet).items():
        lines += [f"[{at}] {text.strip()}", ""]
    if AUDIT in vet.replies:
        result = assessed(library, vet)
        names = _names(result)
        rows = [
            write_change(describe(translate(i, names)), skip=("id", "ref"))
            for i in result["items"]
            if i["status"] == ACCEPTED
        ]
        if rows:
            about = "`said` 是有人这样说，`thought` 是有人这样想，都不等于属实。登记可能有漏，以稿子为准。"
            lines += ["## 稿子里登记的变化", "", about, "", *rows, ""]
    return lines


def _judge_brief(library: Library, vet: Vet, move: Mapping[str, Any]) -> str:
    package = _package(library, vet)
    then = Vet(vet.id, vet.payload, vet.steps[: move["after"]])
    parts = [memory.guide(JUDGE), *_material(library, vet, package, then.looks)]
    if vet.ready and vet.ready["watch"]:
        rows = [f"- {w['at'] or '全稿'}：{w['text']}。" for w in vet.ready["watch"]]
        parts.append(
            "\n".join(
                [
                    "# 请特别留意",
                    "",
                    "这几处程序判断不了，请你看原文。写到有关的词，不等于已经说破。",
                    "",
                    *rows,
                ]
            )
        )
    log = _look_log(library, package, then.looks)
    log += [f"## 上一轮的结论没有采用\n\n{s['trouble']}" for s in then.judged if "trouble" in s]
    if log:
        parts += ["# 到目前为止", *log]
    if move["final"]:
        parts.append("# 现在\n\n这是最后一轮，不能再查，请写出全部结论。")
    else:
        room = left(library, then)
        parts.append(f"# 现在\n\n可以查原文，本次剩余约 {room} token 的空间。查够了就写出全部结论。")
    return _join(parts)


def _material(library: Library, vet: Vet, package: context.Package, looks: Iterable[Json]) -> list[str]:
    """核对和复核看到同样的前文和候选稿。"""
    unseen, candidate = _unseen(library, vet, package, looks), "\n".join(_candidate(library, vet))
    return [context.render(library, package), *unseen, candidate]


def _unseen(library: Library, vet: Vet, package: context.Package, looks: Iterable[Json]) -> list[str]:
    """标注过可见范围的前文里，哪几段是出场的人看不到的。人物自己写的、想的和私下说的，不能当成人人知道。"""
    past, names = _past(library, vet), _names(assessed(library, vet))
    cast = [(i, names[i]) for i in map(_id, package.request.cast) if i in names]  # 稿子没有写到的人不必列
    shown: set[int] = set()
    for block in package.payload["layout"]:
        if "scene" in block:
            first, last = (past.by_at[f"{block['scene']}/{block[k]}"].index for k in ("first", "last"))
            shown.update(range(first, last + 1))
    for look in looks:
        for piece in look.get("found", ()):
            shown.update(past.window(past.by_at[piece["at"]].index, lookups.AROUND))
    runs: list[tuple[list[str], list[int]]] = []
    for index in sorted(shown):
        record = past.places[index].record
        if record.label != CONFIRMED or not record.visible_to - {READER}:
            continue
        who = [name for i, name in cast if i not in record.visible_to]
        last = runs[-1][1][-1] if runs else None
        joined = last == index - 1 and past.places[last].info.id == past.places[index].info.id
        if joined and runs[-1][0] == who:
            runs[-1][1].append(index)
        else:
            runs.append((who, [index]))
    rows = [f"- {_span(past, run)}：{'、'.join(who)}不在场或看不到" for who, run in runs if who]
    lead = "只列标注过的。没有列出的不等于人人知道。后来有人转告过的，以转告为准。"
    return ["\n".join(["# 哪几段有人不知道", "", lead, "", *rows])] if rows else []


def _span(past: Passages, run: Sequence[int]) -> str:
    first, last = past.places[run[0]], past.places[run[-1]]
    return first.at if first is last else f"{first.at}..{last.record.id}"


def _look_log(library: Library, package: context.Package, looks: Iterable[Json]) -> list[str]:
    return [f"## 查原文：{look['line']}\n\n{lookups.show(library, package, look)}" for look in looks]


def _join(parts: Iterable[str]) -> str:
    return "\n\n".join(p.strip("\n") for p in parts) + "\n"


def left(library: Library, vet: Vet) -> int:
    """核稿的一方还能查多少。"""
    package = _package(library, vet)
    added = [*_look_log(library, package, vet.looks), *_unseen(library, vet, package, vet.looks)]
    return int(package.payload["usage"]["lookup"]) - tokens("\n\n".join(added))


def _second_brief(library: Library, vet: Vet, move: Mapping[str, Any]) -> str:
    """复核看到同样的材料和待核的几处，不知道是谁提出的，也不知道以前的意见。"""
    package = _package(library, vet)
    then = Vet(vet.id, vet.payload, vet.steps[: move["after"]])
    parts = [memory.guide(SECOND), *_material(library, vet, package, then.looks)]
    log = _look_log(library, package, [look for look in then.looks if "found" in look])
    if log:
        parts += ["# 另外查过的原文", *log]
    parts.append("# 待核的几处")
    past, draft = _past(library, vet), drafted(library, vet)
    for name in move["of"]:
        finding = then.finding(name)
        lines = [f"## {name}（{finding['kind']}）", ""]
        if finding["at"]:
            lines.append(f"原句：〔{finding['at']}〕{finding['quote']}")
        lines.append(f"说明：{finding['message']}")
        lines += [f"依据：{_cite(past, draft, e)}" for e in finding["evidence"]]
        for group in finding.get("searched", ()):
            lines.append(f"程序重查：{_again(past, draft, group)}")
        lines += [f"补充依据：{_cite(past, draft, e)}" for e in finding.get("added", ())]
        parts.append("\n".join(lines))
    return _join(parts)


def _cite(past: Passages, draft: Mapping[str, str], piece: Mapping[str, str]) -> str:
    """引出整段，免得断章取义。"""
    at = piece["at"]
    if at in past.by_at:
        place = past.by_at[at]
        return f"〔第{place.info.chapter}章 {at}〕{place.text.strip()}"
    return f"〔候选稿 {at}〕{draft.get(at, piece['quote']).strip()}"


def _again(past: Passages, draft: Mapping[str, str], line: str) -> str:
    """按核稿的一方写的词再查一遍前文和候选稿。"""
    groups = lookups.words(line)
    ranked = past.rank(groups)
    whole = [i for _, i in ranked if plans.matches(groups, past.places[i].text)]
    here = [at for at, text in draft.items() if plans.matches(groups, text)]
    shown = [_cite(past, draft, {"at": past.places[i].at}) for i in sorted(whole[:SEARCHED])]
    count = f"“{line}”在前文同一段里同时出现 {len(whole)} 处"
    inside = f"，候选稿里 {len(here)} 处" + (f"（{'、'.join(here[:SEARCHED])}）" if here else "")
    return count + inside + ("。\n" + "\n".join(shown) if shown else "。")


# ---- 收回件 ----


def record(library: Library, move: Mapping[str, Any], text: str, origin: Json) -> Json:
    """收下一步的回件。格式不对时拒绝，什么都不留。已经不是下一步的算迟到。"""
    with library.transaction():
        vet = load(library, move["vet"])
        require(library, vet)
        if {"vet": vet.id, **next_move(library, vet)} != dict(move):
            raise StaleSource("等待期间这次核验有了新的一步", vet=vet.id)
        if move["do"] in {EXTRACT, AUDIT, REVIEW}:
            step = _record_reply(library, vet, move["do"], text, origin)
        elif move["do"] == JUDGE:
            step = {"kind": JUDGE, **_read_judge(library, vet, text, final=move["final"])}
        else:
            step = {"kind": SECOND, "decisions": _read_second(text, move["of"])}
        added = library.add_check_step(vet.id, {**step, "origin": origin})
        if move["do"] in {AUDIT, REVIEW}:
            assessed(library, load(library, vet.id))  # 三份回件须各自独立，不符时整步撤销
        return added


def _record_reply(library: Library, vet: Vet, role: str, text: str, origin: Json) -> Json:
    view, packet = preview(library, vet), vet.payload["packet"]
    memory.check_reply(view, packet, text, review=role == REVIEW)
    given = {"model": origin["model"], "run": origin.get("attempt") or origin["run"]}
    reviews = [vet.replies[EXTRACT], vet.replies[AUDIT]] if role == REVIEW else ()
    fixed = origin.get("fixed", False)
    reply = memory.submit(view, packet, text, role=role, reviews=reviews, fixed=fixed, **given)[0]
    return {"kind": role, "reply": reply}


def _read_judge(library: Library, vet: Vet, text: str, *, final: bool) -> Json:
    """读出要查的几处，或全部结论。引文对不上时请对方改正重写，最后一轮只留对得上的。"""
    blocks: list[tuple[str, str, list[str]]] = []
    for line in re.sub(r"^\s*(```|~~~)\w*\s*$", "", text, flags=re.M).splitlines():
        head = _HEAD.fullmatch(line.strip())
        if head:
            blocks.append((head[1], head[2].strip(), []))
        elif blocks:
            blocks[-1][2].append(line)
    names = {name for name, *_ in blocks}
    if len(names) != 1:
        raise InvalidInput("回件须只写查原文、问题或没有问题中的一种", reason=text.strip()[:80])
    if names == {"查原文"}:
        lines = [s.strip() for _, first, rest in blocks for s in (first, *rest) if s.strip()]
        if final:
            raise InvalidInput("最后一轮须写结论，不能再查")
        if not lines:
            raise InvalidInput("没有写要查什么")
        package, room = _package(library, vet), left(library, vet)
        return {"looks": lookups.fetch(library, package, lines, earlier=vet.looks, room=room)}
    if names == {"没有问题"}:
        return {"found": []}
    past, draft = _past(library, vet), drafted(library, vet)
    found, dropped = [], []
    for _, kind, rest in blocks:
        finding, trouble = _read_finding(kind, rest, past, draft)
        if trouble:
            dropped.append({"why": trouble, "finding": finding})
        else:
            found.append(finding)
    if dropped and not final:
        rows = [f"- {d['finding']['quote'][:40]}：{d['why']}" for d in dropped]
        return {"trouble": "\n".join(["引文须逐字照抄，并写对段落编号。请改正后把全部结论重写一遍：", *rows])}
    return {"found": found, **({"dropped": dropped} if dropped else {})}


def _read_finding(
    kind: str, lines: Sequence[str], past: Passages, draft: Mapping[str, str]
) -> tuple[Json, str | None]:
    fields: dict[str, list[str]] = {}
    name = None
    for line in lines:
        field = _FIELD.fullmatch(line)
        if field:
            name = field[1]
            fields.setdefault(name, []).append(field[2].strip())
        elif name and line.strip():
            fields[name][-1] += line.strip()
    if kind not in KINDS or len(fields.get("原句", ())) != 1 or not any(fields.get("说明", ())):
        raise InvalidInput("每个问题须写明种类、一处原句和说明", reason=f"{kind} {lines[:2]}"[:80])
    at, quote = _piece(fields["原句"][0])
    pieces = [dict(zip(("at", "quote"), _piece(e), strict=True)) for e in fields.get("依据", ()) if e]
    searched = [line for line in fields.get("查过", ()) if lookups.words(line)]
    if not pieces and not searched:
        raise InvalidInput("每个问题须写依据，或写出查过的词", reason=quote[:80])
    finding = {
        **{"by": "model", "kind": kind, "level": CONFLICT if pieces else MISSING},
        **{"message": "".join(fields["说明"]), "at": at, "quote": quote, "evidence": pieces},
        **({"searched": searched} if searched else {}),
    }
    here = _locate(at, quote, draft)
    if here is None:
        return finding, "候选稿的这一段里没有这句话"
    finding["at"] = here
    written = {**{p.at: p.text for p in past.places}, **draft} if pieces else {}
    for piece in pieces:
        found = _locate(piece["at"], piece["quote"], written)
        if found is None:
            return finding, f"所引依据 {piece['at']} 里没有这句话"
        piece["at"] = found
    return finding, None


def _locate(at: str, quote: str, texts: Mapping[str, str]) -> str | None:
    """原句在哪一段。编号数错了、而这句话只在一处出现时，由程序改正。"""
    if not quote or quote in texts.get(at, ""):
        return at if quote else None
    found = [k for k, text in texts.items() if quote in text]
    return found[0] if len(found) == 1 else None


def _piece(text: str) -> tuple[str, str]:
    """“段落编号 原句”。编号有没有方括号都认。"""
    at, *rest = text.split(None, 1)
    return at.strip("[]〔〕"), rest[0].strip() if rest else ""


def _read_second(text: str, wanted: Sequence[str]) -> Json:
    rows = [
        r.strip() for r in re.sub(r"^\s*(```|~~~)\w*\s*$", "", text, flags=re.M).splitlines() if r.strip()
    ]
    if not rows or rows[-1] != "end":
        raise InvalidInput("回件没有以 end 结束，可能没有写完")
    decisions: Json = {}
    for row in rows[:-1]:
        cells = [c.strip() for c in row.split("|", 2)]
        if len(cells) != 3 or cells[0] not in DECISIONS or not cells[2]:
            raise InvalidInput("每行须写判断、编号和理由", reason=row[:80])
        if cells[1] not in wanted or cells[1] in decisions:
            raise InvalidInput("编号不在待核之列，或判断了两次", reason=row[:80])
        decisions[cells[1]] = {"decision": DECISIONS[cells[0]], "why": cells[2]}
    missing = [name for name in wanted if name not in decisions]
    if missing:
        raise InvalidInput("还有几处没有判断", reason="、".join(missing))
    return decisions


# ---- 解决发现 ----


def answer(
    library: Library, vet_id: str, finding_id: str, by: str, why: str, places: Sequence[str] = ()
) -> Json:
    """给一处发现补上前文出处，之后再复核一次。没有新出处的不再复核。

    “没写清”的可以不给出处，说明是有意留白即可，相应的变化不计入故事记忆。
    """
    check_text(by, "答复者")
    check_text(why, "说明")
    with library.transaction():
        vet = load(library, vet_id)
        require(library, vet)
        finding = vet.finding(finding_id)
        if finding["status"] != "open":
            raise InvalidInput("这处发现现在不需要答复", finding=finding_id, status=finding["status"])
        if finding["level"] == UNCLEAR:
            return library.add_check_step(
                vet_id, {"kind": "answer", "finding": finding_id, "by": by, "why": why, "evidence": []}
            )
        past, draft = _past(library, vet), drafted(library, vet)
        unknown = [at for at in places if at not in past.by_at and at not in draft]
        if unknown:
            raise NotFound("前文和候选稿里都没有这一段", at=unknown)
        shown = {e["at"] for e in (*finding["evidence"], *finding.get("added", ()))}
        evidence = [
            {"at": at, "quote": past.by_at[at].text if at in past.by_at else draft[at]}
            for at in dict.fromkeys(places)
            if at not in shown
        ]
        if not evidence:
            raise InvalidInput("没有新的出处，不再复核。请改稿，或由真人裁决", finding=finding_id)
        step = {"kind": "answer", "finding": finding_id, "by": by, "why": why, "evidence": evidence}
        return library.add_check_step(vet_id, step)


def rule(library: Library, vet_id: str, finding_id: str, by: str, why: str) -> Json:
    """真人裁决一处发现不成问题。只对这份稿子有效，稿子一改就要重新核验。"""
    check_text(by, "裁决者")
    check_text(why, "理由")
    with library.transaction():
        vet = load(library, vet_id)
        require(library, vet)
        if vet.finding(finding_id)["status"] not in {"new", "open"}:
            raise InvalidInput("这处发现已经解决", finding=finding_id)
        step = {"kind": "ruling", "finding": finding_id, "by": by, "why": why}
        return library.add_check_step(vet_id, step)


def send(library: Library, vet_id: str) -> list[str]:
    """把没解决的发现交给主创，返回要重写的创作。同一次核验、同样的发现只交一次。"""
    with library.transaction():
        vet = load(library, vet_id)
        require(library, vet)
        if next_move(library, vet)["do"] != HELD:
            raise Conflict("没有要交给主创的发现", vet=vet_id)
        works = {p["scene"]: p["work"] for p in vet.parts}
        by_work: dict[str, list[Json]] = {}
        for finding in vet.open:
            scene = str(finding["at"]).rpartition("/")[0]
            by_work.setdefault(works.get(scene, vet.parts[-1]["work"]), []).append(finding)
        given = {w: [f["id"] for f in found] for w, found in by_work.items()}
        if any(s["kind"] == "sent" and s["given"] == given for s in vet.steps):
            raise Conflict("这些发现已经交给主创，没有新的进展", vet=vet_id)
        library.add_check_step(vet_id, {"kind": "sent", "given": given})
        for work, found in by_work.items():
            writing.note(library, work, "check", BY, _note(found))
        return list(by_work)


def _note(found: Sequence[Json]) -> str:
    lines = [
        "稿子里有几处要处理。可以改稿。认为没有问题就留用，并在想法里写明前文哪一段能说明，"
        "如 c12/p3。标着“没写清”的，有意留白就留用并说明。没有点名的地方不要动。"
    ]
    for number, finding in enumerate(found, 1):
        head = f"{number}. （{finding['kind']}，{LEVELS[finding['level']]}）"
        lines.append(head + (f"“{finding['quote']}”。" if finding["quote"] else "") + finding["message"])
        lines += [f"   依据〔{e['at']}〕{e['quote']}" for e in finding["evidence"]]
        opinion = finding.get("opinion")
        if opinion:
            lines.append(f"   复核：{opinion['why']}")
    return "\n".join(lines)


def listen(library: Library, vet_id: str) -> int:
    """主创留用了原稿时，看想法里有没有给出新的出处或说明留白。返回处理了几处。"""
    with library.transaction():
        vet = load(library, vet_id)
        works = {p["scene"]: writing.load(library, p["work"]) for p in vet.parts}
        known = {*_past(library, vet).by_at, *drafted(library, vet)}
        count = 0
        for finding in vet.open:
            scene = str(finding["at"]).rpartition("/")[0]
            work = works.get(scene) or works[vet.parts[-1]["scene"]]
            turn = work.turns[-1] if work.turns else {}
            if "keep" not in turn or turn["number"] < work.demanded or not turn.get("note"):
                continue
            places = [at for at in _PLACE.findall(turn["note"]) if at in known]
            try:
                answer(library, vet_id, finding["id"], "主创", turn["note"], places)
            except InvalidInput:
                continue  # 没有新的出处，留给真人裁决
            count += 1
        return count


# ---- 查看 ----


def show(library: Library, vet_id: str, *, full: bool = False) -> Json:
    """进度、各处发现和下一步。full 时附上全部步骤。"""
    vet = load(library, vet_id)
    result = check(library, vet_id)
    move = next_move(library, vet) if result["usable"] else {"do": "stale"}
    counts: Json = {}
    problems: list[str] = []
    if result["usable"] and AUDIT in vet.replies:
        registered = assessed(library, vet)
        counts, problems = registered["counts"], registered["problems"]
    shown = {
        **{"vet": vet_id, **{k: vet.payload[k] for k in ("book", "chapter", "through", "parts")}},
        **{"next": move, "usable": result["usable"], "reasons": result["reasons"]},
        **{"changes": counts, "problems": problems, "replies": vet.replies},
        **{"open": [f["id"] for f in vet.open], "findings": vet.findings},
        "dropped": [d for step in vet.judged for d in step.get("dropped", ())],
    }
    return {**shown, "steps": json.loads(canonical(vet.steps))} if full else shown
