"""创作执行：主创查原文、按需推演、写稿改稿，再从几稿里选出一份候选稿。

- 一项创作绑定一份编好的上下文。每一步逐条留底，由已有的步骤推出下一步该做什么，所以随时可以停下再接着做。
- 主创每轮只做一件事：查原文、请人物推演、交稿、改稿、留用，或说明缺什么而停下。材料够用时一轮就能写完。
- 只有一稿就直接选定。有几稿时另开上下文盲选两次，第二次把顺序倒过来，两次一致才换掉原稿。
- 推演和审稿意见可以关掉。关掉要另起一项，看过这些意见才写出的稿子带不过去。
- 选定的稿子存成没有生效的修订。核验和生效由后面的环节负责，这里不改当前书稿，也不登记故事记忆。

这里不调用模型。由 run 发出，或由使用者把回件交回。
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from . import claude, context, memory, rehearsal
from .errors import Conflict, InvalidInput, NocelError, NotFound, OverBudget, StaleSource
from .library import Library, check_id
from .search import passages
from .text import canonical, check_text, digest, occurrences, tokens

Json = dict[str, Any]

FORMAT = "n06-1"
TURNS = 6  # 主创最多回几轮。作者或核验提出新要求后重新计
ASKS = 6  # 一项创作最多推演几次
DRAFTS = 10  # 最多比较几稿
AROUND = 1500  # 打开一处原文时前后共取这么多字
TAIL = 2000  # 盲选时附上一场结尾的字数

TURN, REHEARSE, SELECT, SETTLE = "turn", "rehearse", "select", "settle"
DONE, HELD = "done", "held"
PURPOSES = {TURN: "write", REHEARSE: "rehearse", SELECT: "select"}

ROLES = {"author": "作者的要求", "check": "核验发现", "opinion": "审稿意见，可以不采纳"}
UNCLEAR = "分不出"

_LABELS = "甲乙丙丁戊己庚辛壬癸"
_HEADS = {
    **{"想法": "note", "查原文": "look", "推演": "ask", "正文": "text", "改稿": "edit"},
    **{"留用": "keep", "再改": "again", "停下": "stop"},
}
_HEAD = re.compile(rf"【({'|'.join(_HEADS)})】\s*(.*)")
_SWAP = re.compile(r"【(原句|改为)】\s*(.*)")
_FENCE = re.compile(r"\s*(```|~~~)\w*[ \t]*\n(.*)\n\1\s*", re.S)
_MARK = re.compile(r"〔[^〔〕\n]*[^\s〔〕]/p\d+[^〔〕\n]*〕")
_ASK_FIELDS = {"此刻": "now", "自述": "self", "没听说": "without"}


# ---- 一项创作 ----


@dataclass(frozen=True)
class Work:
    """steps 按先后排列，只增不改。其余内容都由它推出。"""

    id: str
    payload: Json
    steps: tuple[Json, ...]

    @property
    def book(self) -> str:
        return str(self.payload["book"])

    @property
    def help(self) -> Json:
        return dict(self.payload["help"])

    @cached_property
    def drafts(self) -> dict[str, Json]:
        return {s["draft"]: s for s in self.steps if "draft" in s and "text" in s}

    @cached_property
    def turns(self) -> list[Json]:
        return [s for s in self.steps if s["kind"] == TURN]

    @cached_property
    def notes(self) -> list[Json]:
        """会影响主创的外来意见。没有开启审稿意见时，意见只留底。"""
        return [
            s for s in self.steps if s["kind"] == "note" and (s["role"] != "opinion" or self.help["opinions"])
        ]

    @property
    def demanded(self) -> int:
        """最近一条作者要求或核验发现在第几步。之后写成或留用的稿子才算回应了它。"""
        return max((s["number"] for s in self.notes if s["role"] != "opinion"), default=0)

    @cached_property
    def asks(self) -> list[tuple[Json, Json, Json | None]]:
        """每次推演在哪一轮第几问、问了什么、回答是什么。被拒的不算。"""
        views = {(s["turn"], s["ask"]): s for s in self.steps if s["kind"] == REHEARSE}
        return [
            ({"turn": turn["number"], "ask": i}, ask, views.get((turn["number"], i)))
            for turn in self.turns
            for i, ask in enumerate(turn.get("asks", ()))
            if "refused" not in ask
        ]

    @property
    def chosen(self) -> Json | None:
        """现行的选定结果。选定之后又有新要求的，要重新选。"""
        found = next((s for s in reversed(self.steps) if s["kind"] == "chosen"), None)
        later = self.steps[found["number"] :] if found else ()
        reopened = any(s in self.notes or s.get("draft") in self.drafts for s in later)
        return None if found is None or reopened else found

    @property
    def candidates(self) -> list[Json]:
        """参加选稿的各稿，原稿总在其中。作者或核验有要求时，只比较回应了要求的。"""
        kept = {s["keep"] for s in self.turns if "keep" in s and s["number"] > self.demanded}
        return [d for name, d in self.drafts.items() if d["number"] > self.demanded or name in kept]


def load(library: Library, work_id: str) -> Work:
    return Work(work_id, library.load_entry("work", work_id), tuple(library.work_steps(work_id)))


def start(
    library: Library,
    context_id: str,
    scene: str,
    *,
    rehearse: bool = True,
    opinions: bool = False,
    turns: int = TURNS,
    after: str | None = None,
    carry: Sequence[str] = (),
    models: Mapping[str, Any] | None = None,
    again: int = 0,
) -> str:
    """开始一项创作。设置相同就是同一项，会接着原来的进度。

    after 是同一章里前面几场的创作，它选定的稿子随材料送上。carry 从另一项创作带来某一稿，写成“创作编号:d1”。
    models 是开始时各用途的模型设置，中途换设置不影响这一项。
    """
    check_id(scene, "场编号")
    if not 1 <= turns <= 20:
        raise InvalidInput("轮数须为 1 至 20", turns=turns)
    with library.transaction():
        package = context.require_usable(library, context_id)
        request, chapter = package.request, package.payload["chapter"]
        order = {s.id: s for s in library.scenes(request.book)}
        here = order.get(scene)
        if here is not None:
            last = order[request.through] if request.through else None
            if here.chapter != chapter:
                raise InvalidInput(
                    "这一场不在材料所说的章里", scene=scene, chapter=here.chapter, wanted=chapter
                )
            if last and (here.chapter, here.ordinal) <= (last.chapter, last.ordinal):
                raise InvalidInput("材料已经包含这一场，请用写到它之前的材料", scene=scene)
        before = None
        if after is not None:
            earlier = load(library, after)
            if earlier.chosen is None:
                raise InvalidInput("前面几场还没有选定稿子", work=after)
            base = context.load(library, earlier.payload["context"])
            if (earlier.book, base.payload["chapter"]) != (request.book, chapter):
                raise InvalidInput("前面几场须是同一本书的同一章", work=after)
            if earlier.payload["scene"] == scene:
                raise InvalidInput("前面几场不能是这一场自己", scene=scene)
            before = {"work": after, "draft": earlier.chosen["draft"]}
        payload = {
            **{"format": FORMAT, "book": request.book, "context": context_id, "scene": scene},
            **{"chapter": chapter, "base": here.active if here else None, "after": before},
            **{"help": {"rehearse": rehearse, "opinions": opinions}, "turns": turns},
            **{"models": dict(models or {}), "carry": list(carry)},
            **({"again": again} if again else {}),
        }
        work_id, created = library.save_entry("work", request.book, payload)
        if created:
            if payload["base"]:
                text = library.revision(request.book, scene, payload["base"]).text
                _add_draft(library, work_id, text, {"revision": payload["base"]})
            for item in carry:
                _carry(library, work_id, item)
        room = left(library, load(library, work_id))
        if room < 0:
            message = "材料几乎占满，放不下写作说明和已有稿子。请精简或拆成几场"
            raise OverBudget(message, needed=-room)
    return work_id


def _carry(library: Library, work_id: str, item: str) -> None:
    work, (source, _, name) = load(library, work_id), item.partition(":")
    other = load(library, source)
    draft = other.drafts.get(name)
    if draft is None:
        raise NotFound("没有这一稿，写法是“创作编号:d1”", draft=item)
    if (other.book, other.payload["scene"]) != (work.book, work.payload["scene"]):
        raise InvalidInput("只能带来同一本书同一场的稿子", draft=item)
    off = [k for k in draft["influence"] if not work.help[k]]
    if off:
        titles = {"rehearse": "人物推演", "opinions": "审稿意见"}
        message = f"这一稿看过{'和'.join(titles[k] for k in off)}才写成，关掉以后不能带来"
        raise InvalidInput(message, draft=item)
    _add_draft(library, work_id, draft["text"], {"work": source, "draft": name}, draft["influence"])


def _add_draft(
    library: Library, work_id: str, text: str, origin: Json, influence: Sequence[str] = ()
) -> Json:
    work = load(library, work_id)
    return library.add_step(
        work_id, {"kind": "draft", "origin": origin, **_draft(work, text), "influence": sorted(influence)}
    )


def _draft(work: Work, text: str) -> Json:
    if len(work.drafts) >= DRAFTS:
        raise InvalidInput(f"已有 {DRAFTS} 稿，先选定再继续", work=work.id)
    check_text(text, "正文")
    found = {"draft": f"d{len(work.drafts) + 1}", "text": text}
    marks = sorted(set(_MARK.findall(text)))
    return {**found, **({"marks": marks} if marks else {})}


def give(library: Library, work_id: str, text: str, note: str) -> str:
    """放进一份现成的候选稿，note 写明来自哪里。"""
    check_text(note, "来源说明")
    with library.transaction():
        require(library, load(library, work_id))
        same = next((d for d in load(library, work_id).drafts.values() if d["text"] == text), None)
        return str((same or _add_draft(library, work_id, text, {"given": note}))["draft"])


def note(library: Library, work_id: str, role: str, by: str, text: str) -> Json:
    """记下作者的要求、核验发现或审稿意见。前两种主创必须回应，意见关掉时只留底。"""
    if role not in ROLES:
        raise InvalidInput("意见的来源只能是 author、check 或 opinion", role=role)
    check_text(by, "提出者")
    check_text(text, "意见")
    with library.transaction():
        step = library.add_step(work_id, {"kind": "note", "role": role, "by": by, "text": text.strip()})
        return {"number": step["number"], "used": any(s == step for s in load(library, work_id).notes)}


# ---- 依据还在不在 ----


def check(library: Library, work_id: str) -> Json:
    """材料、补查结果、所改的原稿和前面几场的稿子，有一项变了就不能接着写。"""
    with library.transaction(write=False):
        work = load(library, work_id)
        package = context.load(library, work.payload["context"])
        reasons = list(context.check(library, package.id)["reasons"])
        for turn in work.turns:
            for look in turn.get("looks", ()):
                if "found" in look and not _same(library, package, look):
                    message = "补查的结果已经不同" if look["found"] else "当时没有查到，现在有了"
                    reasons.append({"kind": "lookup_changed", "message": message, "query": look["query"]})
        scene = next((s for s in library.scenes(work.book) if s.id == work.payload["scene"]), None)
        active = scene.active if scene else None
        if active != work.payload["base"]:
            versions = {"from": work.payload["base"], "to": active}
            reasons.append({"kind": "base_changed", "message": "这一场的当前修订已变", **versions})
        after = work.payload["after"]
        if after and (load(library, after["work"]).chosen or {}).get("draft") != after["draft"]:
            reasons.append({"kind": "earlier_changed", "message": "本章前面几场改选了别的稿子", **after})
    return {"work": work_id, "usable": not reasons, "reasons": reasons}


def _same(library: Library, package: context.Package, look: Json) -> bool:
    try:
        return bool(context.fetch(library, package, look["query"])[1] == look["found"])
    except NocelError:
        return False


def require(library: Library, work: Work) -> context.Package:
    result = check(library, work.id)
    if not result["usable"]:
        raise StaleSource("这项创作的依据变了，请重编材料另起一项", work=work.id, reasons=result["reasons"])
    return context.load(library, work.payload["context"])


# ---- 下一步 ----


def next_move(library: Library, work: Work) -> Json:
    """由已有的步骤推出下一步。do 之外的字段说明要用到哪些步骤。"""
    if work.chosen:
        return {"do": DONE}
    for place, _, view in work.asks:
        if view is None:
            return {"do": REHEARSE, **place}
    last = work.turns[-1] if work.turns else None
    heard = last["number"] if last else 0
    waiting = [s for s in work.notes if s["number"] > heard]
    fresh = [d for d in work.candidates if "revision" not in d["origin"] or _kept(work, d)]
    if last and "stop" in last and not waiting:
        return {"do": HELD, "why": last["stop"]}
    more = last is not None and any(last.get(k) for k in ("looks", "asks", "again", "trouble"))
    if waiting or more or not fresh:
        since = max((s["number"] for s in work.notes), default=0)
        used = sum(t["number"] > since for t in work.turns)
        room = left(library, work)
        full = len(work.drafts) >= DRAFTS
        if used < work.payload["turns"] and room >= 0 and not full:
            final = used + 1 == work.payload["turns"]
            return {"do": TURN, "after": len(work.steps), "final": final}
        if not fresh:
            why = f"已经写满 {DRAFTS} 稿" if full else "约定的轮数用完" if room >= 0 else "材料已放不下"
            return {"do": HELD, "why": f"{why}，还没有能用的稿子"}
    if len({d["text"] for d in work.candidates}) == 1:
        return {"do": SETTLE, "draft": work.candidates[0]["draft"], "why": "只有一稿"}
    newest = max(d["number"] for d in work.candidates)
    since = max(newest, work.demanded, *(t["number"] for t in work.turns), 0)
    picks = [s["pick"] for s in work.steps if s["kind"] == SELECT and s["number"] > since]
    if len(picks) < 2:
        return {"do": SELECT, "after": since, "order": len(picks)}
    if picks[0] == picks[1] and picks[0] is not None:
        return {"do": SETTLE, "draft": picks[0], "why": "两次盲选一致"}
    first = work.candidates[0]["draft"]
    return {"do": SETTLE, "draft": first, "why": "两次盲选不一致或分不出，保留原稿"}


def _kept(work: Work, draft: Json) -> bool:
    return any(t.get("keep") == draft["draft"] for t in work.turns)


def left(library: Library, work: Work) -> int:
    """这次请求还能加多少内容。说明和逐步增加的内容都要算进去。"""
    package = context.load(library, work.payload["context"])
    spare = tokens(_guide(work)) + claude.OVERHEAD - package.request.overhead
    added = tokens("\n".join([*_earlier(library, work), *_log(library, package, work.steps, work)]))
    return int(package.payload["usage"]["lookup"]) - max(0, spare) - added


# ---- 发出的文字 ----


def brief(library: Library, move: Mapping[str, Any]) -> str:
    """某一步要交给模型的完整文字。同一步重编总得到同样的文字，依据变了就拒绝。"""
    with library.transaction(write=False):
        work = load(library, move["work"])
        package = require(library, work)
        if move["do"] == TURN:
            return _turn_brief(library, work, package, move)
        if move["do"] == REHEARSE:
            return rehearsal.material(library, package, _step(work, move["turn"])["asks"][move["ask"]])
        if move["do"] == SELECT:
            return _select_brief(library, work, package, move)
    raise InvalidInput("这一步不需要模型", do=move["do"])


def _step(work: Work, number: int) -> Json:
    return work.steps[number - 1]


def _guide(work: Work) -> str:
    text = memory.guide("write")
    if not work.help["rehearse"]:
        text = re.sub(r"<!-- rehearse -->.*?<!-- /rehearse -->\n+", "", text, flags=re.S)
    return re.sub(r"<!-- /?rehearse -->\n", "", text)


def _turn_brief(library: Library, work: Work, package: context.Package, move: Mapping[str, Any]) -> str:
    then = Work(work.id, work.payload, work.steps[: move["after"]])
    parts = [_guide(work), context.render(library, package), *_earlier(library, work)]
    log = _log(library, package, then.steps, then)
    if log:
        parts += ["# 到目前为止", *log]
    parts += ["# 现在"]
    if move["final"]:
        parts += ["这是最后一轮，只能交正文、改稿、留用或停下，不能再查、再推演或再改。"]
    else:
        room = left(library, then)
        parts += [f"还可以查原文，本项剩余约 {room} token 的空间。按上面的写法回。"]
    return "\n\n".join(p.strip("\n") for p in parts) + "\n"


def _earlier(library: Library, work: Work) -> list[str]:
    """同一章里排在前面的几场，由远到近。"""
    found, after = [], work.payload["after"]
    while after:
        other = load(library, after["work"])
        found.append(other.drafts[after["draft"]]["text"])
        after = other.payload["after"]
    lead = "# 本章前面几场\n\n已经选定，还没有核验。接着它往下写，不要重复。"
    return [lead, *reversed(found)] if found else []


def _log(library: Library, package: context.Package, steps: Sequence[Json], work: Work) -> list[str]:
    parts = []
    for step in steps:
        kind = step["kind"]
        if kind == TURN:
            parts += _turn_log(library, package, step)
        elif kind == REHEARSE:
            ask = _step(work, step["turn"])["asks"][step["ask"]]
            missed = f"\n（假设没听说 {'、'.join(ask['without'])}）" if ask.get("without") else ""
            parts.append(f"## 推演：{ask['who']}\n\n此刻：{ask['now']}{missed}\n\n{step['text'].strip()}")
        elif kind == "note" and any(step == s for s in work.notes):
            parts.append(f"## {ROLES[step['role']]}（{step['by']}）\n\n{step['text']}")
        elif kind == "draft":
            parts.append(
                _draft_log(step, "这一场现在的稿子" if "revision" in step["origin"] else "现成的候选稿")
            )
    return parts


def _turn_log(library: Library, package: context.Package, step: Json) -> list[str]:
    parts = []
    if step.get("note"):
        parts.append(f"## 你先前的想法\n\n{step['note']}")
    for look in step.get("looks", ()):
        parts.append(f"## 查原文：{look['line']}\n\n{_look_log(library, package, look)}")
    for ask in step.get("asks", ()):
        if "refused" in ask:
            parts.append(f"## 没有推演：{ask['line']}\n\n{ask['refused']}")
    if "trouble" in step:
        parts.append(f"## 上一轮没有用上\n\n{step['trouble']}")
    if "text" in step:
        parts.append(_draft_log(step, f"由 {step['from']} 改成" if "from" in step else "你写的"))
    return parts


def _draft_log(step: Json, about: str) -> str:
    marks = f"\n\n（正文里夹带了出处标记，须去掉：{'、'.join(step['marks'])}）" if "marks" in step else ""
    return f"## 候选稿 {step['draft']}（{about}）\n\n{step['text']}{marks}"


def _look_log(library: Library, package: context.Package, look: Json) -> str:
    if "refused" in look:
        return str(look["refused"])
    result, found = context.fetch(library, package, look["query"])
    if found != look["found"]:
        raise StaleSource("补查的结果已经不同", query=look["query"])
    return _look_text(result)


def _look_text(result: Json) -> str:
    if "hits" not in result:
        return f"〔第{result['chapter']}章 {result['first']} 至 {result['last']}〕\n{result['text']}"
    if not result["hits"]:
        return "前文里没有查到。只说明这个范围里没有写，不说明事情没有发生过。"
    shown = [f"〔第{h['chapter']}章 {h['at']} 前后〕\n{h['text']}" for h in result["hits"]]
    more = [f"另有 {result['more']} 段没有列出。"] if result["more"] else []
    none = [w for w, count in result["counts"].items() if not count]
    return "\n\n".join([*shown, *more, *([f"没有查到：{'、'.join(none)}"] if none else [])])


def _select_brief(library: Library, work: Work, package: context.Package, move: Mapping[str, Any]) -> str:
    """盲选只给硬要求、声音样本、上一场结尾和各稿，不说明来源、先后、想法和意见。"""
    parts, keep = [memory.guide("select")], False
    for block in package.payload["layout"]:
        text = block.get("text", "")
        if text.startswith("## "):
            keep = text == f"## {context.TITLES['rules']}"
        if keep:
            parts.append(text)
    before = _earlier(library, work)[-1:] or [_tail(library, package)]
    if before[0]:
        parts += ["## 前文结尾", before[0][-TAIL:]]
    parts.append(f"## 这一段要写的\n\n{package.request.goal}")
    for label, name in _shuffled(work, move).items():
        parts.append(f"## 稿 {label}\n\n{work.drafts[name]['text']}")
    return "\n\n".join(p.strip("\n") for p in parts) + "\n"


def _tail(library: Library, package: context.Package) -> str:
    request, taken = package.request, []
    for place in reversed(passages(library, request.book, request.through, request.until).places):
        taken.append(place.text)
        if sum(map(len, taken)) >= TAIL:
            break
    return "\n".join(reversed(taken))


def _shuffled(work: Work, move: Mapping[str, Any]) -> dict[str, str]:
    """第一次按内容标识排，与写作先后无关。第二次倒过来，抵消靠前或靠后占的便宜。"""
    then = Work(work.id, work.payload, work.steps[: move["after"]])
    names = {d["text"]: d["draft"] for d in reversed(then.candidates)}  # 文字相同的只列一份
    order = sorted(names.values(), key=lambda n: digest([work.id, move["after"], n]))
    return dict(zip(_LABELS, reversed(order) if move["order"] else order, strict=False))


# ---- 收回件 ----


def record(library: Library, move: Mapping[str, Any], text: str, origin: Json) -> Json:
    """收下一步的回件。格式不对时拒绝，什么都不留。已经不是下一步的算迟到。"""
    with library.transaction():
        work = load(library, move["work"])
        package = require(library, work)
        if {"work": work.id, **next_move(library, work)} != dict(move):
            raise StaleSource("等待期间这项创作有了新的一步", work=work.id)
        fenced = _FENCE.fullmatch(text)
        text = fenced[2] if fenced else text
        if move["do"] == REHEARSE:
            rehearsal.check_reply(text)
            where = {"turn": move["turn"], "ask": move["ask"]}
            step = {"kind": REHEARSE, **where, "text": text.strip()}
        elif move["do"] == SELECT:
            label, why = _read_pick(text)
            names = _shuffled(work, move)
            if label != UNCLEAR and label not in names:
                raise InvalidInput("没有这一稿", choice=label)
            shown = {"order": list(names.values()), "pick": names.get(label), "why": why}
            step = {"kind": SELECT, **shown}
        else:
            step = _read_turn(library, work, package, text, final=move["final"])
        return library.add_step(work.id, {**step, "origin": origin})


def _read_pick(text: str) -> tuple[str, str]:
    choice = re.search(rf"^\s*选\s*[=＝]\s*稿?\s*([{_LABELS}]|{UNCLEAR})\s*$", text, re.M)
    why = re.search(r"^\s*理由\s*[=＝]\s*(\S.*)$", text, re.M)
    if choice is None or why is None:
        raise InvalidInput("回件须写明 选= 和 理由=", reason=text.strip()[:80])
    return choice[1], why[1].strip()


def _sections(text: str) -> dict[str, str]:
    """按【】标题分节。正文一直到结尾，里面出现的标题不再拆。"""
    found: dict[str, list[str]] = {}
    name = None
    for line in text.replace("\r\n", "\n").split("\n"):
        head = _HEAD.fullmatch(line.strip()) if name != "text" else None
        if head:
            name = _HEADS[head[1]]
            found.setdefault(name, []).append(head[2])
        elif name:
            found[name].append(line)
        elif line.strip():
            found.setdefault("note", []).append(line)
    body = {k: "\n".join(v).strip("\n") for k, v in found.items()}  # 段首的空格是原稿的一部分
    if body.get("text", "").rstrip().endswith("\n【再改】"):  # 写在正文后面也认
        body["text"], body["again"] = body["text"].rstrip().removesuffix("【再改】").rstrip("\n"), ""
    return body


def _read_turn(library: Library, work: Work, package: context.Package, text: str, *, final: bool) -> Json:
    given = _sections(text)
    moves = {"look": "查", "ask": "查", "text": "写", "edit": "改", "keep": "留", "stop": "停"}
    kinds = {moves[k] for k in given if k in moves}
    if len(kinds) != 1:
        raise InvalidInput("每次只做一件事，并用【】写明", reason="、".join(given) or text[:80])
    step: Json = {"kind": TURN, **({"note": given["note"].strip()} if given.get("note", "").strip() else {})}
    if "again" in given and not final:
        step["again"] = True
    if kinds == {"查"} and final:
        step["trouble"] = "最后一轮没有交稿。"
    elif kinds == {"查"}:
        lines = {k: [s.strip() for s in given.get(k, "").splitlines() if s.strip()] for k in ("look", "ask")}
        if not lines["look"] and not lines["ask"]:
            raise InvalidInput("没有写要查什么")
        step |= _looks(library, work, package, lines["look"]) if lines["look"] else {}
        step |= _asks(library, work, package, lines["ask"]) if lines["ask"] else {}
    elif kinds == {"停"}:
        step["stop"] = check_text(given["stop"], "停下的原因").strip()
    elif kinds == {"留"}:
        step["keep"] = given["keep"].strip()
        if step["keep"] not in work.drafts:
            raise InvalidInput("没有这一稿", draft=step["keep"])
    elif kinds == {"写"}:
        step |= {**_draft(work, given["text"]), "influence": _influence(work)}
    else:
        step |= _edit(work, given["edit"])
    return step


def _influence(work: Work) -> list[str]:
    """写这一稿时看过哪些可以关掉的协作，包括从前面的稿子间接带来的。"""
    seen = {k for d in work.drafts.values() for k in d["influence"]}
    seen |= {"rehearse"} if any(s["kind"] == REHEARSE for s in work.steps) else set()
    seen |= {"opinions"} if any(s["role"] == "opinion" for s in work.notes) else set()
    return sorted(seen)


def _edit(work: Work, given: str) -> Json:
    """只换点名的句子，其余一字不动。对不上时整次不用，下一轮告诉主创。"""
    name, _, rest = given.partition("\n")
    name = name.strip()
    swaps: list[dict[str, list[str]]] = []
    side = None
    for line in rest.split("\n"):
        head = _SWAP.fullmatch(line.strip())
        if head:
            side = head[1]
            if side == "原句":
                swaps.append({"原句": []})
            elif not swaps or "改为" in swaps[-1]:
                raise InvalidInput("改稿须按【原句】【改为】成对写")
            swaps[-1][side] = [head[2]] if head[2] else []
        elif side:
            swaps[-1][side].append(line)
        elif line.strip():
            raise InvalidInput("改稿须按【原句】【改为】成对写", reason=line.strip()[:80])
    pairs = [("\n".join(s["原句"]).strip("\n"), "\n".join(s.get("改为", ())).strip("\n")) for s in swaps]
    if not pairs or not all(old and "改为" in s for (old, _), s in zip(pairs, swaps, strict=True)):
        raise InvalidInput("改稿须按【原句】【改为】成对写")
    if name not in work.drafts:
        return {
            "trouble": f"没有 {name or '写明要改哪一稿'} 这一稿，现有 {'、'.join(work.drafts) or '没有稿子'}"
        }
    text = work.drafts[name]["text"]
    spans, trouble = [], []
    for old, new in pairs:
        found = occurrences(text, old)
        if len(found) != 1:
            trouble.append(f"{'找不到' if not found else '不止一处'}：{old[:40]}")
        else:
            spans.append((*found[0], new))
    spans.sort()
    if any(b[0] < a[1] for a, b in zip(spans, spans[1:], strict=False)):
        trouble.append("几处改动互相重叠")
    if not trouble:
        for start_at, end_at, new in reversed(spans):
            text = text[:start_at] + new + text[end_at:]
        if not text.strip():
            trouble.append("改完什么都不剩了")
    if trouble:
        return {"trouble": f"{name} 没有改动。" + "；".join(trouble)}
    return {**_draft(work, text), "from": name, "influence": _influence(work)}


def _looks(library: Library, work: Work, package: context.Package, lines: Sequence[str]) -> Json:
    """逐条查，放得下才收。查不了的写明原因，下一轮告诉主创。"""
    request = package.request
    text = passages(library, request.book, request.through, request.until)
    done = {
        canonical(look["query"]) for turn in work.turns for look in turn.get("looks", ()) if "found" in look
    }
    room, looks = left(library, work), []
    for line in lines:
        look: Json = {"line": line}
        looks.append(look)
        if not text.places:
            look["refused"] = "这是第一章，前面没有正文可查。"
            continue
        look["query"] = _query(text, line)
        if canonical(look["query"]) in done:
            look["refused"] = "已经查过，结果在前面。"
            continue
        try:
            result, found = context.fetch(library, package, look["query"])
        except NocelError:
            look["refused"] = "前文里没有这一处，请核对出处。"
            continue
        size = tokens(f"## 查原文：{line}\n\n{_look_text(result)}\n")
        if size > room:
            look["refused"] = f"结果约 {size} token，只剩 {max(0, room)}，放不下。请缩小范围。"
            continue
        room -= size
        done.add(canonical(look["query"]))
        look["found"] = found
    return {"looks": looks}


def _query(text: Any, line: str) -> Json:
    if line in text.spans:
        return {"at": text.places[text.spans[line][0]].at}
    if re.fullmatch(r"[^\s|]+/[^\s|/]+", line):
        return {"at": line, "characters": AROUND}
    groups = [[w for w in group.split("|") if w] for group in line.replace("｜", "|").split()]
    return {"terms": [g for g in groups if g] or [[line]]}


def _asks(library: Library, work: Work, package: context.Package, lines: Sequence[str]) -> Json:
    """每行问一个人。先试编材料，编不成的写明原因，不发出。"""
    keys = ("who", "now", "self", "without")
    done = {canonical({k: a.get(k) for k in keys}) for _, a, _ in work.asks}
    asks: list[Json] = []
    count = len(done)
    for line in lines:
        ask: Json = {"line": line}
        asks.append(ask)
        if not work.help["rehearse"]:
            ask["refused"] = "这一项没有开人物推演。"
            continue
        who, *cells = [cell.strip() for cell in re.split(r"[|｜]", line)]
        fields = [re.split(r"[=＝]", cell, maxsplit=1) for cell in cells]
        if not who or any(len(f) != 2 or f[0].strip() not in _ASK_FIELDS or not f[1].strip() for f in fields):
            ask["refused"] = "写法不对，应为：编号 | 此刻=……，可加 自述= 和 没听说=。"
            continue
        ask |= {"who": who, **{_ASK_FIELDS[k.strip()]: v.strip() for k, v in fields}}
        if "now" not in ask:
            ask["refused"] = "须写此刻。"
            continue
        if "without" in ask:
            ask["without"] = [at for at in re.split(r"[,，、\s]+", ask["without"]) if at]
        key = canonical({k: ask.get(k) for k in keys})
        if key in done:
            ask["refused"] = "同样的情形已经推演过。"
        elif count >= ASKS:
            ask["refused"] = f"这一项最多推演 {ASKS} 次，已经用完。"
        else:
            try:
                rehearsal.material(library, package, ask)
            except NocelError as error:
                ask["refused"] = error.message
                continue
            done.add(key)
            count += 1
    return {"asks": asks}


# ---- 选定 ----


def settle(library: Library, work_id: str) -> Json:
    """按盲选结果选定，存成没有生效的修订。"""
    with library.transaction():
        work = load(library, work_id)
        require(library, work)
        move = next_move(library, work)
        if move["do"] != SETTLE:
            raise Conflict("还不能选定", next=move["do"], work=work_id)
        return _choose(library, work, move["draft"], "程序", move["why"])


def choose(library: Library, work_id: str, name: str, by: str, why: str) -> Json:
    """由真人直接选定一稿，不必等盲选。"""
    check_text(by, "选定者")
    check_text(why, "理由")
    with library.transaction():
        work = load(library, work_id)
        require(library, work)
        if name not in work.drafts:
            raise NotFound("没有这一稿", draft=name, known=list(work.drafts))
        if work.chosen and work.chosen["draft"] == name:
            return work.chosen
        return _choose(library, work, name, by, why)


def _choose(library: Library, work: Work, name: str, by: str, why: str) -> Json:
    draft, payload = work.drafts[name], work.payload
    saved = library.save_text(
        work.book, payload["scene"], draft["text"], chapter=payload["chapter"], base=payload["base"]
    )
    chosen = {"kind": "chosen", "draft": name, "by": by, "why": why, "revision": saved["revision"]}
    return library.add_step(work.id, chosen)


# ---- 查看 ----


def show(library: Library, work_id: str, *, full: bool = False) -> Json:
    """进度、各稿的来历和下一步。full 时附上全部步骤的文字。"""
    work = load(library, work_id)
    result = check(library, work_id)
    move = next_move(library, work) if result["usable"] or work.chosen else {"do": "stale"}
    kept = ("draft", "from", "origin", "influence", "marks")
    shown = {
        **{"work": work_id, **{k: work.payload[k] for k in ("book", "chapter", "scene", "context", "help")}},
        **{"next": move, "usable": result["usable"], "reasons": result["reasons"], "chosen": work.chosen},
        "drafts": [
            {**{k: d[k] for k in kept if k in d}, "characters": len(d["text"])} for d in work.drafts.values()
        ],
        "turns": len(work.turns),
        "rehearsals": sum(view is not None for *_, view in work.asks),
        "picks": [{k: s[k] for k in ("pick", "why")} for s in work.steps if s["kind"] == SELECT],
    }
    return {**shown, "steps": json.loads(canonical(work.steps))} if full else shown
