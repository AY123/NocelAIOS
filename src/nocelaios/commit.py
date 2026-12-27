"""生效：正文、故事记忆和依据只能从这里一起改变。

- 候选稿核验通过后提交，成为暂定稿，后文从此可以使用。真人确认以后才是定稿。
- 每次提交先在事务外算好，再进一个短事务，确认书稿库从那时起没有变过才写入。变过就重算，中途失败什么都不留。
- 同一请求再交一次，得到当时的回执，不会重复入账。同一编号换了内容就拒绝。
- 改稿、撤回都会逐条对照后文登记过的依据。对不上的暂停，依赖它们的跟着暂停，在同一事务里写明。
- 暂停的场要按先后复核：改稿、按新的前文重新核验，或写明另有什么依据而保留。依据恢复原样的自动解除。
- 撤回也是一次新的提交，换回先前的稿子和登记，同样要对照依据。历史只增不改。

这里不调用模型。复核要用的核验由 vetting 和 run 完成。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Any

from . import basis, context, memory, vetting, writing
from .basis import Reading, Want
from .context import ContextRequest
from .errors import Conflict, InvalidInput, NotFound
from .extraction import ACCEPTED
from .library import Library, Preview, Revision, SceneInfo
from .standing import (
    ACCEPT,
    CONFIRM,
    FINAL,
    KEEP,
    KINDS,
    STATUS,
    SUSPECT,
    TAKEOVER,
    WITHDRAW,
    Standing,
    after,
    standings,
)
from .text import canonical, check_text, digest

Json = dict[str, Any]

TRIES = 3  # 事务外算好以后书稿库又变了，重算几次还赶不上，就在事务内算


@dataclass
class _Ready:
    """算好等着写入的一次提交。write 在事务内执行，返回最终的内容和要切换的场。"""

    entry: Json
    write: Callable[[Json], list[tuple[str, str | None, str]]] = lambda _: []
    report: Json | None = None  # 没有什么可写的，只把结果告诉调用者


def _once(
    library: Library, book: str, content: Json, request: str | None, prepare: Callable[[], _Ready]
) -> Json:
    """同一请求只做一次。"""
    request = request or f"{content['kind']}-{digest(canonical(content))[:24]}"
    for attempt in range(TRIES + 1):
        done = _receipt(library, book, request, content)
        if done:
            return done
        if attempt == TRIES:
            with library.transaction():
                return _receipt(library, book, request, content) or _write(
                    library, book, request, content, prepare()
                )
        mark = library.mark()
        with library.transaction(write=False):
            ready = prepare()
        with library.transaction():
            if library.mark() == mark:
                return _write(library, book, request, content, ready)
    raise AssertionError("不会走到这里")


def _write(library: Library, book: str, request: str, content: Json, ready: _Ready) -> Json:
    if ready.report is not None:
        return ready.report
    switches = ready.write(ready.entry)
    entry = library.add_commit(book, request, {"content": content, **ready.entry}, switches)
    return {**_shown(library, book, entry), "repeated": False}


def _receipt(library: Library, book: str, request: str, content: Json) -> Json | None:
    if book not in library.books():
        raise NotFound("书不存在", book=book)
    entry = next((e for e in library.commits(book) if e["request"] == request), None)
    if entry is None:
        return None
    if entry["content"] != content:
        raise Conflict("这个请求编号已用于别的内容", request=request, commit=entry["commit"])
    return {**_shown(library, book, entry), "repeated": True}


def _shown(library: Library, book: str, entry: Json) -> Json:
    """回执。current 表示这次定下的内容现在是否仍然有效。"""
    now = standings(library, book)
    chapters = {s.id: s.chapter for s in library.scenes(book)}
    parts = [
        {"chapter": chapters[p["scene"]], **{k: p[k] for k in ("scene", "from", "to")}}
        for p in entry.get("parts", ())
    ]
    current = all(now[p["scene"]].commit == entry["commit"] for p in parts)
    if entry["kind"] == CONFIRM:
        held = [(now[p["scene"]], p) for p in entry["confirmed"]]
        current = all(h.status == FINAL and not h.paused and h.basis == p["basis"] for h, p in held)
    return {
        **{k: entry[k] for k in ("commit", "at", "request", "kind", "by")},
        **{k: entry[k] for k in ("why", "vet", "confirmed", "refused", "suspected") if k in entry},
        **({"parts": parts} if parts else {}),
        **({"current": current} if parts or entry["kind"] == CONFIRM else {}),
        "paused": {s: [say(c) for c in causes] for s, causes in entry.get("paused", {}).items()},
        "released": entry.get("released", []),
    }


def _managed(library: Library, book: str) -> dict[str, Standing]:
    now = standings(library, book)
    if not now and any(s.active for s in library.scenes(book)):
        raise Conflict("书里有直接导入的正文，请先用 takeover 接管，登记它们的依据", book=book)
    return now


def _bases(library: Library, now: Mapping[str, Standing]) -> dict[str, Json]:
    return {s.scene: library.load_entry("basis", s.basis) for s in now.values() if s.basis}


def _needs(bound: Json) -> list[Json]:
    return [entry["need"] for entry in bound["needs"]]


def _change(entry: Json, before: Mapping[str, Standing], causes: Mapping[str, list[Json]]) -> Json:
    """比较前后，写明新暂停、原因有变和已解除的场。"""
    now = after(before, entry)
    paused = {s: c for s, c in causes.items() if list(now[s].causes) != c}
    released = [s for s, held in before.items() if held.paused and s not in causes]
    return {**({"paused": paused} if paused else {}), **({"released": released} if released else {})}


# ---- 接管已有的正文 ----


def takeover(
    library: Library,
    book: str,
    by: str,
    why: str,
    *,
    needs: Mapping[str, Sequence[Json]] | None = None,
    request: str | None = None,
) -> Json:
    """把直接导入的正文交给生效入口管理。依据取自已登记的故事记忆，needs 逐场补写另外依据了什么。"""
    check_text(by, "提交者")
    check_text(why, "理由")
    stated = _stated(needs)
    content = {"kind": TAKEOVER, "by": by, "why": why, "needs": needs or {}}

    def prepare() -> _Ready:
        if standings(library, book):
            raise Conflict("这本书已经由生效入口管理", book=book)
        scenes = [s for s in library.scenes(book) if s.active]
        waiting = [s.id for s in library.scenes(book) if not s.active]
        unknown = sorted(set(stated) - {s.id for s in scenes})
        if not scenes or unknown:
            raise InvalidInput("没有可以接管的正文" if not scenes else "这些场没有正文", scenes=unknown)
        if waiting and library.scene(book, waiting[0]).chapter < scenes[-1].chapter:
            raise InvalidInput("前面还有没生效的场，不能接管", scenes=waiting)
        results, chosen, _ = memory.registered(library, book)
        wanted, before = {}, None
        for info in scenes:
            own = results[chosen[info.id]]["items"] if info.id in chosen else []
            wanted[info.id] = [*basis.registered(own, info.id, before), *stated.get(info.id, ())]
            before = info.id
        reading = Reading.of(library, book, {s: [w.need for w in ws] for s, ws in wanted.items()})
        parts, bound = [], {}
        for info in scenes:
            part = {"scene": info.id, "from": info.active, "to": info.active, "set": chosen.get(info.id)}
            bound[info.id] = basis.bind(reading, info.id, wanted[info.id])
            parts.append({**part, "basis": ""})

        def write(entry: Json) -> list[tuple[str, str | None, str]]:
            for part in entry["parts"]:
                part["basis"] = _save_basis(library, book, part, bound[part["scene"]])
            return []

        return _Ready({"kind": TAKEOVER, "by": by, "why": why, "parts": parts}, write)

    return _once(library, book, content, request, prepare)


def _stated(needs: Mapping[str, Sequence[Json]] | None) -> dict[str, list[Want]]:
    return {s: [Want(basis.normal(n), basis.STATED) for n in given] for s, given in (needs or {}).items()}


def _save_basis(library: Library, book: str, part: Json, bound: Json) -> str:
    where = {"scene": part["scene"], "revision": part["to"], "set": part["set"]}
    return library.save_entry("basis", book, {"format": basis.FORMAT, "book": book, **where, **bound})[0]


# ---- 生效 ----


def accept(
    library: Library,
    vet_id: str,
    by: str,
    *,
    needs: Mapping[str, Sequence[Json]] | None = None,
    request: str | None = None,
) -> Json:
    """核验通过的一章一次提交。needs 逐场补写程序看不出来的依据。"""
    check_text(by, "提交者")
    _stated(needs)
    book = vetting.load(library, vet_id).book
    content = {"kind": ACCEPT, "vet": vet_id, "by": by, "needs": needs or {}}
    return _once(library, book, content, request, lambda: _accepting(library, vet_id, by, needs))


def _accepting(library: Library, vet_id: str, by: str, needs: Mapping[str, Sequence[Json]] | None) -> _Ready:
    vet, stated = vetting.require_passed(library, vet_id), _stated(needs)
    book, view = vet.book, vetting.preview(library, vet)
    now = _managed(library, book)
    bases = _bases(library, now)
    scenes = [p["scene"] for p in vet.parts]
    if set(stated) - set(scenes):
        raise InvalidInput("needs 写了不在这次核验里的场", scenes=sorted(set(stated) - set(scenes)))
    order = [s.id for s in library.scenes(book)]
    first = order.index(scenes[0])
    later = [s for s in order[first:] if s in now and s not in scenes]
    result = vetting.assessed(library, vet)
    same = _same(library, now, vet, result) if later or any(s in now for s in scenes) else {}
    result = memory.adopt(result, same)
    wanted: dict[str, list[Want]] = {}
    for scene in scenes:
        place = order.index(scene)
        wanted[scene] = [
            *basis.registered(result["items"], scene, order[place - 1] if place else None),
            *basis.consulted(library, vet, scene, vet.payload["chapter"]),
            *stated.get(scene, ()),
        ]
    asked = {s: [w.need for w in ws] for s, ws in wanted.items()} | {s: _needs(bases[s]) for s in later}
    reading = Reading.of(view, book, asked, extra=[result])
    bound = {s: basis.bind(reading, s, wanted[s]) for s in scenes}
    waiting = {
        cause
        for s in scenes
        for places, _ in basis.broken(reading, s, bound[s])[1]
        for cause in {at.rpartition("/")[0] for at in places}
        if cause in now and now[cause].paused and cause not in scenes
    }
    if waiting:
        raise Conflict("所依据的前文还在复核，要先处理它们", scenes=[s for s in order if s in waiting])
    parts = [
        {
            **{"scene": p["scene"], "from": library.scene(book, p["scene"]).active, "to": p["revision"]},
            **{"set": "", "basis": "", "vetted": p["revision"]},
        }
        for p in vet.parts
    ]
    entry = {"kind": ACCEPT, "by": by, "vet": vet_id, "parts": parts}
    causes = basis.affected(reading, after(now, entry), {**bases, **bound}, scenes)
    entry |= _change(entry, now, causes)

    def write(entry: Json) -> list[tuple[str, str | None, str]]:
        replies = [
            vet.replies[r] for r in (vetting.EXTRACT, vetting.AUDIT, vetting.REVIEW) if r in vet.replies
        ]
        set_id = memory.register(library, *replies, same=same)[0]
        for part in entry["parts"]:
            marks = memory.audiences(result, part["scene"], library.revision(book, part["scene"], part["to"]))
            part["to"] = library.relabel(book, part["scene"], part["to"], marks)
            part["set"] = set_id
            part["basis"] = _save_basis(library, book, part, bound[part["scene"]])
        return [(p["scene"], p["from"], p["to"]) for p in entry["parts"]]

    return _Ready(entry, write)


def _same(library: Library, now: Mapping[str, Standing], vet: vetting.Vet, result: Json) -> Json:
    """改稿前后仍是同一个人、同一件事的对照。"""
    book, scenes = vet.book, {p["scene"] for p in vet.parts}
    old: Json = {"entities": {}, "items": []}
    unchanged: set[str] = set()
    for part in vet.parts:
        if part["scene"] not in now:
            continue
        before = library.revision(book, part["scene"], now[part["scene"]].revision)
        unchanged |= _unchanged(before, library.revision(book, part["scene"], part["revision"]))
    for set_id in {now[s].set for s in scenes if s in now} - {None}:
        used = {s for s in scenes if s in now and now[s].set == set_id}
        earlier = memory.within(library, memory.recall(library, set_id, pinned=True), used)
        old["entities"] |= {k: e for k, e in earlier["entities"].items() if e["names"] and not e["known"]}
        old["items"] += [i for i in earlier["items"] if i["evidence"][0]["at"].rpartition("/")[0] in used]
    elsewhere = memory.history(library, book)[1].entities
    taken = {k: e for k, e in elsewhere.items() if k not in old["entities"]}
    return memory.matching(old, result, unchanged, taken)


def _unchanged(before: Revision, now: Revision) -> set[str]:
    old = {r.id: before.text_of(r) for r in before.records}
    return {f"{now.scene}/{r.id}" for r in now.records if old.get(r.id) == now.text_of(r)}


# ---- 撤回 ----


def withdraw(
    library: Library, book: str, commit_id: str, by: str, why: str, *, request: str | None = None
) -> Json:
    """撤回一次提交，换回每一场先前的稿子和登记。之后又改过的要先撤回后来的改动。"""
    check_text(by, "撤回者")
    check_text(why, "理由")
    content = {"kind": WITHDRAW, "commit": commit_id, "by": by, "why": why}

    def prepare() -> _Ready:
        log = library.commits(book)
        target = next((e for e in log if e["commit"] == commit_id), None)
        if target is None:
            raise NotFound("没有这条生效记录", commit=commit_id)
        if target["kind"] not in {ACCEPT, KEEP, WITHDRAW}:
            raise InvalidInput("只能撤回一次生效、保留或撤回", kind=target["kind"])
        now, bases = standings(library, book), {}
        moved = [p["scene"] for p in target["parts"] if now[p["scene"]].commit != commit_id]
        if moved:
            raise Conflict("这几场之后又有新的改动，请先撤回后来的", scenes=moved, by=now[moved[0]].commit)
        earlier: dict[str, Json] = {}
        for entry in log[: target["number"] - 1]:
            earlier |= {p["scene"]: p for p in entry.get("parts", ())}
        alone = [p["scene"] for p in target["parts"] if p["scene"] not in earlier]
        if alone:
            raise InvalidInput("这几场没有更早的稿子可以换回，请改稿或标为存疑", scenes=alone)
        parts = []
        for part in target["parts"]:
            old = earlier[part["scene"]]
            here = {"scene": part["scene"], "from": now[part["scene"]].revision, "to": old["to"]}
            parts.append({**here, "set": old["set"], "basis": old["basis"]})
        entry = {"kind": WITHDRAW, "by": by, "why": why, "undone": commit_id, "parts": parts}
        then = after(now, entry)
        bases = _bases(library, then)
        view = Preview(library, book, {p["scene"]: p["to"] for p in parts})
        reading = Reading.of(view, book, {s: _needs(b) for s, b in bases.items()}, now=then)
        causes = basis.affected(reading, then, bases, [p["scene"] for p in parts])
        entry |= _change(entry, now, causes)
        return _Ready(entry, lambda entry: [(p["scene"], p["from"], p["to"]) for p in entry["parts"]])

    return _once(library, book, content, request, prepare)


# ---- 复核暂停的场 ----


def keep(
    library: Library,
    book: str,
    scene: str,
    by: str,
    why: str,
    evidence: Sequence[Mapping[str, str]] = (),
    *,
    request: str | None = None,
) -> Json:
    """复核后认为这一场不用改，按现在的前文重新登记依据。

    依据变了的，要引出原文说明现在凭什么仍然成立。登记里接着用的旧账已经没有了，或算出新的矛盾，
    不能只凭一句话保留，要改稿或重新核验。
    """
    check_text(by, "复核者")
    check_text(why, "理由")
    quotes = [{"at": e["at"], "quote": e["quote"]} for e in evidence]
    now = standings(library, book)
    content = {"kind": KEEP, "scene": scene, "by": by, "why": why, "evidence": quotes}
    if scene in now:
        content["basis"] = now[scene].basis  # 同样的话针对的是哪一次依据
        content["causes"] = digest(canonical(list(now[scene].causes)))[:16]

    def prepare() -> _Ready:
        now = standings(library, book)
        if scene not in now or not now[scene].paused:
            raise InvalidInput("这一场没有暂停，不用复核", scene=scene)
        held, bases = now[scene], _bases(library, now)
        above = [c["scene"] for c in held.causes if c["kind"] == "upstream"]
        if above:
            raise Conflict("要先复核它所依赖的前文", scene=scene, scenes=above)
        reading = Reading.of(library, book, {s: _needs(b) for s, b in bases.items()})
        lost = [c for c in held.causes if _gone(c)]
        if lost:
            message = "登记里接着用的旧账已经对不上，不能原样保留，请改稿或重新核验"
            raise Conflict(message, scene=scene, reasons=[say(c) for c in lost])
        if any(c["kind"] == "changed" for c in held.causes) and not quotes:
            raise InvalidInput("依据变了，保留时须引出原文说明现在凭什么成立", scene=scene)
        here, more = reading.order[scene], []
        for piece in quotes:
            place = reading.text.by_at.get(piece["at"])
            if place is None or piece["quote"] not in place.text or reading.order[place.info.id] > here:
                raise InvalidInput("所引原句不在这一场或它的前文里", **piece)
            if place.info.id != scene:
                more.append(Want(dict(piece), basis.STATED))
        bound = basis.bind(reading, scene, [*basis.wanted(bases[scene]), *more])
        same = {"scene": scene, "from": held.revision, "to": held.revision, "set": held.set}
        entry = {"kind": KEEP, "by": by, "why": why, "evidence": quotes, "parts": [{**same, "basis": ""}]}
        causes = basis.affected(reading, after(now, entry), {**bases, scene: bound}, [scene])
        entry |= _change(entry, now, causes)

        def write(entry: Json) -> list[tuple[str, str | None, str]]:
            entry["parts"][0]["basis"] = _save_basis(library, book, entry["parts"][0], bound)
            return []

        return _Ready(entry, write)

    return _once(library, book, content, request, prepare)


def _gone(cause: Json) -> bool:
    """登记的内容自己立不住了，只有重新提取才能改。"""
    if cause["kind"] == "issue":
        return True
    registered = cause["kind"] == "changed" and cause["why"] in {basis.REGISTERED, basis.PEOPLE}
    return registered and not cause["now"]


def suspect(
    library: Library,
    book: str,
    scene: str,
    by: str,
    why: str,
    *,
    at: str | None = None,
    quote: str | None = None,
    request: str | None = None,
) -> Json:
    """程序没有登记、但意思上受前文改动牵连的一场，先暂停等复核。"""
    now = standings(library, book)
    item = {"scene": scene, "why": why, **({"at": at, "quote": quote} if at or quote else {})}
    content = {"kind": SUSPECT, "by": by, "basis": now[scene].basis if scene in now else None, **item}
    return _doubt(library, book, [item], by, content, request)


def implicate(
    library: Library, book: str, change: str, items: Sequence[Json], by: str, *, request: str | None = None
) -> Json:
    """一次改动另外牵连到的几处，一并暂停等复核。改动撤回时，这些疑点随之解除。"""
    items = [{**item, "change": change} for item in items]
    if not items or change not in {e["commit"] for e in library.commits(book)}:
        raise InvalidInput("要写明是哪一次改动，牵连了哪几处", commit=change)
    return _doubt(library, book, items, by, {"kind": SUSPECT, "by": by, "items": items}, request)


def _doubt(
    library: Library, book: str, items: Sequence[Json], by: str, content: Json, request: str | None
) -> Json:
    check_text(by, "提出者")
    for item in items:
        check_text(item["why"], "理由")

    def prepare() -> _Ready:
        now = standings(library, book)
        for item in items:
            scene, at, quote = item["scene"], item.get("at"), item.get("quote")
            if scene not in now:
                raise InvalidInput("这一场还没有生效", scene=scene)
            if at or quote:
                revision = library.revision(book, scene)
                name = str(at).rpartition("/")[2]
                record = revision.record(name) if str(at).startswith(f"{scene}/") else None
                if record is None or not quote or quote not in revision.text_of(record):
                    raise InvalidInput("所引原句不在这一场里", at=at, quote=quote)
        bases = _bases(library, now)
        reading = Reading.of(library, book, {s: _needs(b) for s, b in bases.items()})
        marked = [
            {
                "scene": i["scene"],
                "about": {"by": by, **{k: v for k, v in i.items() if k != "scene"}, **_of(i)},
            }
            for i in items
        ]
        entry = {"kind": SUSPECT, "by": by, "suspected": marked}
        causes = basis.affected(reading, after(now, entry), bases, [i["scene"] for i in items])
        return _Ready(entry | _change(entry, now, causes))

    return _once(library, book, content, request, prepare)


def _of(item: Json) -> Json:
    """指明了是哪一句的，只牵连写在那一段的事。没有指明的，整场都算。"""
    return {"of": [item["at"]]} if item.get("at") else {}


def receipt(library: Library, book: str, request: str) -> Json | None:
    """按请求编号查回执。没有这次请求时返回 None。"""
    entry = next((e for e in library.commits(book) if e["request"] == request), None)
    return {**_shown(library, book, entry), "repeated": True} if entry else None


def suspicions(library: Library, book: str) -> list[Json]:
    """提出过的每一处疑点，和后来怎样了。原样保留的就是误报，由此看出谁提的更准。"""
    log, found = library.commits(book), []
    for entry in log:
        for part in entry.get("suspected", ()):
            scene, about = part["scene"], part["about"]
            row = {"scene": scene, **about, "commit": entry["commit"], "outcome": "待复核"}
            for later in log[entry["number"] :]:
                own = next((p for p in later.get("parts", ()) if p["scene"] == scene), None)
                if own:
                    old, new = (library.revision(book, scene, own[k]) for k in ("from", "to"))
                    row["outcome"] = "原样保留" if new.same_text(old) else "改了稿"
                elif about.get("change") and later.get("undone") == about["change"]:
                    row["outcome"] = "改动已撤回"
                if row["outcome"] != "待复核":
                    break
            found.append(row)
    return found


def recheck(library: Library, book: str, scene: str, by: str) -> str:
    """原文不改、按现在的前文重新核验时用。返回一项已经选定原稿的创作，接着照常核验和提交。"""
    return _reopen(library, book, scene, None, by, "按现在的前文重新核验这一场，原文不改。")


def revise(library: Library, book: str, scene: str, text: str, by: str) -> str:
    """真人改过的整场文字，作为新的候选稿交回。返回已经选定这一稿的创作，接着照常核验和提交。"""
    return _reopen(library, book, scene, text, by, "核验真人改过的这一场。")


def _reopen(library: Library, book: str, scene: str, text: str | None, by: str, goal: str) -> str:
    check_text(by, "复核者" if text is None else "改稿者")
    with library.transaction():
        now = standings(library, book)
        if scene not in now:
            raise InvalidInput("这一场还没有生效", scene=scene)
        order = library.scenes(book)
        place = next(i for i, s in enumerate(order) if s.id == scene)
        rules, plan = _wanted(library, book, scene, now[scene].revision)
        request = ContextRequest(
            book=book,
            goal=goal,
            through=order[place - 1].id if place else None,
            chapter=order[place].chapter,
            rules=rules,
            plan=plan,
        )
        package = context.compile_context(library, request)
        if package.status != context.COMPLETE:
            raise Conflict("前文材料编不成，先处理缺少的几项", gaps=package.payload["gaps"])
        work = writing.start(library, package.id, scene)
        draft = "d1" if text is None else writing.give(library, work, text, f"{by}改稿")
        writing.choose(library, work, draft, by, "原文不改，重新核验" if text is None else "真人改稿")
        return work


def _wanted(library: Library, book: str, scene: str, revision: str) -> tuple[Any, Any]:
    """当初写这一稿时的硬要求和本章约束，重新核验时照旧要查。"""
    for entry in reversed(library.commits(book)):
        if entry["kind"] == ACCEPT and any(
            (p["scene"], p["to"]) == (scene, revision) for p in entry["parts"]
        ):
            work = next(p["work"] for p in vetting.load(library, entry["vet"]).parts if p["scene"] == scene)
            given = context.load(library, writing.load(library, work).payload["context"]).request
            return given.rules, tuple({k: v for k, v in e.items() if k != "refs"} for e in given.plan)
    return (), ()


# ---- 定稿 ----


def sheet(library: Library, book: str, chapters: tuple[int, int] | None = None) -> Json:
    """确认单：每一场现在是哪一稿、凭什么依据。真人看过以后原样交回，中途变过的会被挑出来。"""
    now = standings(library, book)
    rows = []
    for info in library.scenes(book):
        held = now.get(info.id)
        if held is None or chapters and not chapters[0] <= info.chapter <= chapters[1]:
            continue
        row = {"chapter": info.chapter, "scene": info.id, "revision": held.revision, "basis": held.basis}
        rows.append({**row, "status": STATUS[held.status], "paused": [say(c) for c in held.causes]})
    return {"book": book, "scenes": rows}


def confirm(
    library: Library, book: str, items: Sequence[Mapping[str, Any]], by: str, *, request: str | None = None
) -> Json:
    """真人批量确认。逐场核对看过的稿子和依据是不是现在的，过期、暂停的单独列出，不影响其余各场。"""
    check_text(by, "确认者")
    wanted = [{k: i.get(k) for k in ("scene", "revision", "basis")} for i in items]
    if not wanted or not all(isinstance(v, str) and v for i in wanted for v in i.values()):
        raise InvalidInput("每一项须写明 scene、revision 和 basis，可用 sheet 列出")
    if len({i["scene"] for i in wanted}) != len(wanted):
        raise InvalidInput("同一场写了两次")
    content = {"kind": CONFIRM, "by": by, "items": wanted}
    if request is None:  # 确认过的不会再记一次，所以重交同一份时重新核对，先前被挑出来的可以补上
        request = f"{CONFIRM}-{len(library.commits(book)) + 1}-{digest(canonical(content))[:16]}"

    def prepare() -> _Ready:
        now = standings(library, book)
        confirmed, refused, already = [], [], []
        for item in wanted:
            held = now.get(item["scene"])
            if held is None:
                refused.append({**item, "why": "还没有生效"})
            elif held.revision != item["revision"]:
                refused.append({**item, "why": "看过的不是现在这一稿", "now": held.revision})
            elif held.basis != item["basis"]:
                refused.append({**item, "why": "稿子没变，但它的依据后来变过，请重看", "now": held.basis})
            elif held.paused:
                refused.append({**item, "why": "正在复核", "paused": [say(c) for c in held.causes]})
            elif held.status == FINAL:
                already.append(item)
            else:
                confirmed.append(item)
        entry = {"kind": CONFIRM, "by": by, "confirmed": confirmed, "refused": refused}
        if confirmed:
            return _Ready({**entry, **({"already": already} if already else {})})
        return _Ready(entry, report={**entry, "commit": None, "already": already, "repeated": False})

    return _once(library, book, content, request, prepare)


# ---- 对照与查看 ----


def compare(before: Revision | None, now: Revision) -> list[Json]:
    """两稿逐段对照，只列有变化的。"""

    def rows(revision: Revision | None) -> list[Json]:
        records = revision.records if revision else ()
        return [{"at": f"{now.scene}/{r.id}", "text": revision.text_of(r)} for r in records]  # type: ignore[union-attr]

    old, new = rows(before), rows(now)
    matcher = SequenceMatcher(None, [r["text"] for r in old], [r["text"] for r in new], autojunk=False)
    return [
        {"before": old[a:b], "after": new[c:d]} for tag, a, b, c, d in matcher.get_opcodes() if tag != "equal"
    ]


def diff(library: Library, book: str, scene: str, base: str | None = None, to: str | None = None) -> Json:
    """一场的两稿对照，默认是现在这一稿和它先前的一稿。只补了可见范围的不算另一稿。"""
    now, history = library.revision(book, scene, to), library.history(book, scene)
    before = base or now.parent
    if base is None and now.id == history["active"]:
        before = history["activations"][-1]["previous"]
    old = library.revision(book, scene, before) if before else None
    while base is None and old is not None and old.text == now.text:
        old = library.revision(book, scene, old.parent) if old.parent else None
    shown = {"book": book, "scene": scene, "from": old.id if old else None, "to": now.id}
    return {**shown, "changes": compare(old, now)}


def rehearse(library: Library, vet_id: str, *, needs: Mapping[str, Sequence[Json]] | None = None) -> Json:
    """提交之前先看：每一场改了哪些话，登记的事多了什么、少了什么，哪些后文会暂停。不写入任何东西。"""
    with library.transaction(write=False):
        vet = vetting.load(library, vet_id)
        now = standings(library, vet.book)
        entry = _accepting(library, vet_id, "预演", needs).entry
        old: list[Json] = []
        for set_id in {now[p["scene"]].set for p in vet.parts if p["scene"] in now} - {None}:
            used = {s for s in now if now[s].set == set_id}
            old += memory.within(library, memory.recall(library, set_id, pinned=True), used)["items"]
        scenes = {p["scene"] for p in vet.parts}
        story = memory.history(
            vetting.preview(library, vet), vet.book, extra=[vetting.assessed(library, vet)]
        )[1]
        told = [_told(items, scenes, story) for items in (old, vetting.assessed(library, vet)["items"])]
        texts = []
        for part in vet.parts:
            base = library.scene(vet.book, part["scene"]).active
            before = library.revision(vet.book, part["scene"], base) if base else None
            revision = library.revision(vet.book, part["scene"], part["revision"])
            texts.append({**part, "from": base, "changes": compare(before, revision)})
        return {
            **{"vet": vet_id, "chapter": vet.payload["chapter"], "texts": texts},
            **{"added": sorted(told[1] - told[0]), "removed": sorted(told[0] - told[1])},
            "paused": {s: [say(c) for c in causes] for s, causes in entry.get("paused", {}).items()},
            "released": entry.get("released", []),
        }


def _told(items: Sequence[Json], scenes: set[str], story: memory.Story) -> set[str]:
    names = {k: "／".join(n["name"] for n in e["names"]) or k for k, e in story.entities.items()}
    return {
        vetting.worded(i, names)
        for i in items
        if i["status"] == ACCEPTED and i["evidence"][0]["at"].rpartition("/")[0] in scenes
    }


def status(library: Library, book: str) -> Json:
    """全书各场的效力，以及等着复核的场。先列可以马上动手的。"""
    now = standings(library, book)
    scenes = library.scenes(book)
    counts = {name: sum(s.status == key for s in now.values()) for key, name in STATUS.items()}
    review = [_waiting(info, now[info.id]) for info in scenes if info.id in now and now[info.id].paused]
    outside = [s.id for s in scenes if s.active and s.id not in now]
    log = library.commits(book)
    last = {k: log[-1][k] for k in ("commit", "kind", "at", "by")} if log else None
    return {
        **{"book": book, "commits": len(log), "last": last, "counts": counts},
        **{"paused": len(review), "review": review},
        **({"unmanaged": outside} if outside else {}),
        **({"suspicions": _tally(suspicions(library, book))} if any("suspected" in e for e in log) else {}),
    }


def _tally(rows: Sequence[Json]) -> Json:
    """每一方提出的疑点，各有多少改了稿，多少是误报。"""
    counts: Json = {}
    for row in rows:
        mine = counts.setdefault(row["by"], {})
        mine[row["outcome"]] = mine.get(row["outcome"], 0) + 1
    return counts


def _waiting(info: SceneInfo, held: Standing) -> Json:
    above = [c["scene"] for c in held.causes if c["kind"] == "upstream"]
    own = [say(c) for c in held.causes if c["kind"] != "upstream"]
    row = {"chapter": info.chapter, "scene": info.id, "status": STATUS[held.status], "ready": not above}
    return {**row, "reasons": own, **({"after": above} if above else {})}


def trail(library: Library, book: str, scene: str) -> list[Json]:
    """一场从头到尾的经过：每次生效、保留、定稿、撤回和暂停。"""
    library.scene(book, scene)
    found = []
    for entry in library.commits(book):
        row: Json = {k: entry[k] for k in ("commit", "at", "by")}
        row |= {k: entry[k] for k in ("why",) if k in entry}
        part = next((p for p in entry.get("parts", ()) if p["scene"] == scene), None)
        named = {p["scene"] for k in ("confirmed", "suspected") for p in entry.get(k, ())}
        if part or scene in named:
            versions = {k: part[k] for k in ("from", "to")} if part else {}
            found.append({**row, "what": KINDS[entry["kind"]], **versions})
        if scene in entry.get("paused", {}):
            found.append({**row, "what": "暂停", "reasons": [say(c) for c in entry["paused"][scene]]})
        if scene in entry.get("released", ()):
            found.append({**row, "what": "解除暂停"})
    return found


# ---- 全量重算 ----


def audit(library: Library, book: str) -> Json:
    """不看逐次累积的结果，从现在的稿子、登记和依据重新算一遍，核对是否一致。"""
    with library.transaction(write=False):
        now, problems = standings(library, book), []
        for info in library.scenes(book):
            held = now.get(info.id)
            if (held.revision if held else None) != info.active:
                problems.append({"scene": info.id, "message": "当前修订与生效记录不一致"})
        if now and not problems:
            bases = _bases(library, now)
            reading = Reading.of(library, book, {s: _needs(b) for s, b in bases.items()})
            fresh = basis.affected(reading, now, bases)
            for scene, held in now.items():
                if list(held.causes) != fresh.get(scene, []):
                    message = "重新推算的暂停原因与记录不一致"
                    stored = [say(c) for c in held.causes]
                    again = [say(c) for c in fresh.get(scene, ())]
                    problems.append({"scene": scene, "message": message, "stored": stored, "fresh": again})
    return {"book": book, "ok": not problems, "scenes": len(now), "problems": problems}


# ---- 说明 ----


def say(cause: Json) -> str:
    """暂停的原因，写成一句话。"""
    if cause["kind"] == "upstream":
        return f"它依赖的 {cause['scene']} 还在复核"
    if cause["kind"] == "suspect":
        where = f"〔{cause['at']}〕{cause['quote']}" if "at" in cause else ""
        return f"{cause['by']}认为受到牵连：{cause['why']}{where}"
    if cause["kind"] == "issue":
        return f"按现在的前文推算，登记出现新的矛盾：{cause['message']}"
    need, was, now = cause["need"], cause["value"], cause["now"]
    name = next(iter(need))
    if "terms" in need:
        words = " ".join("|".join(g) for g in need["terms"])
        places = [s for s, _ in now if [s, dict(now)[s]] not in (was or [])]
        gone = [s for s, _ in was or [] if s not in dict(now)]
        if not was:
            return f"{cause['why']}：当时没有查到“{words}”，现在有了：{'、'.join(places)}"
        changed = "、".join([*places, *(f"{s}（没有了）" for s in gone)])
        return f"{cause['why']}：“{words}”的查找结果变了：{changed}"
    if "quote" in need:
        return f"{cause['why']}：原句已经不在〔{need['at']}〕：{need['quote'][:30]}"
    if "open" in need:
        return f"{cause['why']}：看过的原文〔{need['open']}〕改了"
    if "follows" in need:
        return f"{cause['why']}：{need['follows']} 的结尾改了"
    if name == "entity":
        return f"{cause['why']}：前文不再有这个人或物，或换了叫法：{'、'.join(was)}"
    keys = need[name] if isinstance(need[name], list) else [need[name]]
    title = {"holder": "归属", "debt": "欠款", "state": "情况", "relation": "关系", "number": "数目"}
    about = f"{title.get(name, '承诺或线索')} {'→'.join(keys)}"
    return f"{cause['why']}：{about} 原先是{_plain(was)}，现在是{_plain(now)}"


def _plain(value: Any) -> str:
    if value is None or value == []:
        return "没有记录"
    if isinstance(value, list):
        return "、".join(_plain(v) for v in value if v is not None)
    return {"open": "未了结", "kept": "已兑现", "broken": "已失约", "dropped": "已作罢"}.get(
        value, str(value)
    )
