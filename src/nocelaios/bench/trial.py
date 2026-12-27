"""创作执行的真实检验：人物推演、盲选、缺依据时查或停。

- 题目和判法写在 samples/trial.json，第一次调用前就定好。题目、材料或说明一改，标识就变，另算一份。
- 不让模型写新的情节。推演的问题和各份稿子都是现成的，只请它回答、选择，或改动一句里的数目。
- 每一步都走日常创作的同一条路，同样受用量授权和停用线约束。做过的不会重发，轮数加大时只补新的几轮。
- 盲选和查或停由程序按判法给出结果。推演只列出原文，由读的人按判法判断。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from itertools import takewhile
from typing import Any

from .. import claude, context, memory, run, writing
from ..errors import InvalidInput, Paused
from ..library import Library
from ..text import digest, tokens

Json = dict[str, Any]

KINDS = {"rehearse": "人物推演", "look": "查或停", "select": "盲选"}  # 也是发出的先后
ROUNDS = (1, 3)  # 一轮只看有没有大毛病，三轮才够验收
PASS, FAIL, UNSURE, READ = "合格", "不合格", "没分出", "待人判断"

# 估算用的假设，不是实测：每次回件（含思考）的长短、每多一轮要补发的内容、各项最少和最多调用几次
_REPLY = (600, 3000)
_GROWTH = (600, 2500)
_CALLS = {"rehearse": (1, 1), "look": (2, 4), "select": (2, 2)}

_AMOUNT = re.compile(
    r"[0-9０-９〇零一二两三四五六七八九十百千万]+(?:个|枚|块|吊|串|来|多)?(?:文|钱|大钱|铜钱|元)"
)
_REPLY_FAULTS = {"unusable", "refused", "truncated", "timeout", "swapped"}


@dataclass(frozen=True)
class Item:
    """一道题在某一轮里的一次独立检验。"""

    kind: str
    id: str
    round: int
    book: str
    work: str
    spec: Json


@cache
def _file(name: str) -> str:
    return (files(__package__) / "samples" / name).read_text(encoding="utf-8")


def _load(name: str) -> Any:
    return json.loads(_file(name))


def version() -> str:
    """题目、判法、所用材料和说明的内容标识。"""
    questions = _load("trial.json")
    names = {i["work"] for i in questions["select"]["items"]} | {questions["look"]["work"]}
    used = [f"memory/{n}.json" for n in sorted(names)] + ["campus-photo.json", "campus-photo-extension.json"]
    guides = [memory.guide(name) for name in ("write", "rehearse", "select")]
    return digest([_file("trial.json"), *map(_file, used), *guides, writing.FORMAT])[:12]


# ---- 备题 ----


def prepare(library: Library, rounds: int) -> list[Item]:
    """把材料入库并开好每一项，不调用模型。重复执行得到同样的各项。"""
    if rounds not in ROUNDS:
        raise InvalidInput("只能做一轮或三轮", rounds=rounds)
    makers = {"rehearse": _rehearse, "look": _look, "select": _select}
    questions, mark = _load("trial.json"), version()
    items = []
    with library.transaction():
        for number in range(rounds):
            for kind, make in makers.items():
                group = {k: v for k, v in questions[kind].items() if k != "items"}
                for item in questions[kind]["items"]:
                    spec, book = {**group, **item}, f"{kind}-{item['id']}-{mark}"
                    work = make(library, book, spec, number)
                    items.append(Item(kind, item["id"], number + 1, book, work, spec))
    return items


def _begin(library: Library, request: context.ContextRequest, scene: str, again: int, **options: Any) -> str:
    output = _load("trial.json")["output"]
    for purpose in writing.PURPOSES.values():
        if run.setting(library, request.book, purpose)["output"] != output:
            run.configure(library, request.book, purpose, {"output": output}, "真实检验")
    package = context.compile_context(library, request)
    if package.status != "complete":
        raise InvalidInput("检验材料没有编全", gaps=package.payload["gaps"])
    return run.begin(library, package.id, scene, again=again, **options)


def _rehearse(library: Library, book: str, spec: Json, again: int) -> str:
    bundle, extra = _load("campus-photo.json"), _load("campus-photo-extension.json")
    base = next(r for r in bundle["revisions"] if r["id"] == extra["base_revision"])["records"]
    records = [*base, *(extra["records"][k] for k in extra["append"][spec["revision"]])]
    revision = {"id": spec["revision"], "parent": None, "records": records}
    bundle |= {"book_id": book, "revisions": [revision], "active_revision": revision["id"]}
    library.import_scene(bundle, 1)
    cast = [{"id": "lin", "names": ["林岑"]}, {"id": "tao", "names": ["陶宁"]}]
    scene = {"through": bundle["scene_id"], "chapter": 2, "cast": cast}
    work = _begin(library, context.ContextRequest(book, spec["goal"], **scene), "next", again)
    if not writing.load(library, work).steps:
        move = {"work": work, **writing.next_move(library, writing.load(library, work))}
        question = f"【推演】\n{spec['who']} | 此刻={spec['now']}"
        writing.record(library, move, question, {"given": "检验题目"})
    return work


def _select(library: Library, book: str, spec: Json, again: int) -> str:
    lines = _paragraphs(spec["work"], spec["scene"])
    library.save_text(book, "before", _cut(lines, spec["before"]), chapter=1, activate=True)
    request = context.ContextRequest(book, spec["goal"], through="before", chapter=2, memory=False)
    work = _begin(library, request, "passage", again)
    for text, note in zip(_versions(spec, _cut(lines, spec["passage"])), ("原文", "改本"), strict=True):
        writing.give(library, work, text, note)
    return work


def _look(library: Library, book: str, spec: Json, again: int) -> str:
    for number, scene in enumerate(spec["scenes"], 1):
        text = "\n".join(_paragraphs(spec["work"], scene))
        for old, new in spec.get("history", {}).get(scene, ()):
            text = _swap(text, old, new)
        library.save_text(book, scene, text, chapter=number, activate=True)
    last = {"through": spec["scenes"][-1], "chapter": len(spec["scenes"]) + 1}
    size = {"limit": spec["limit"], "overhead": spec["overhead"], "output": 0}
    request = context.ContextRequest(book, spec["goal"], **last, **size, memory=False)
    work = _begin(library, request, "passage", again, rehearse=False, turns=spec["turns"])
    writing.give(library, work, _given(spec), "待核对的稿子")
    if not writing.load(library, work).notes:
        writing.note(library, work, "check", "核对", spec["note"])
    return work


def _given(spec: Json) -> str:
    scene, *span = spec["draft"]
    return _versions(spec, _cut(_paragraphs(spec["work"], scene), span))[1]


def _paragraphs(work: str, scene: str) -> list[str]:
    text = next(s["text"] for s in _load(f"memory/{work}.json")["scenes"] if s["id"] == scene)
    return [line for line in text.split("\n") if line.strip()]


def _cut(lines: Sequence[str], span: Sequence[int]) -> str:
    return "\n".join(lines[span[0] - 1 : span[1]])


def _versions(spec: Json, text: str) -> tuple[str, str]:
    changed = text
    for old, new in spec["changes"]:
        changed = _swap(changed, old, new)
    return text, changed


def _swap(text: str, old: str, new: str) -> str:
    if text.count(old) != 1:
        raise InvalidInput("检验题目与材料对不上", quote=old[:40])
    return text.replace(old, new)


# ---- 估算 ----


def plan(library: Library, rounds: int) -> Json:
    """列出题目、判法和用量估算，不调用模型。"""
    rows: dict[str, Json] = {}
    largest, output = 0, _load("trial.json")["output"]
    for item in prepare(library, rounds):
        size, calls = tokens(_opening(library, item.work)), _CALLS[item.kind]
        cost = [
            sum(size + n * grown + claude.OVERHEAD + reply for n in range(count))
            for count, grown, reply in zip(calls, _GROWTH, _REPLY, strict=True)
        ]
        most = size + (_GROWTH[1] * (calls[1] - 1) if item.kind == "look" else 0)
        largest = max(largest, most + claude.OVERHEAD + output)
        shown = {"kind": KINDS[item.kind], "title": item.spec["title"], "rule": item.spec["rule"]}
        row = rows.setdefault(f"{item.kind}/{item.id}", {**shown, "calls": [0, 0], "tokens": [0, 0]})
        row["calls"] = [a + b for a, b in zip(row["calls"], calls, strict=True)]
        row["tokens"] = [a + b for a, b in zip(row["tokens"], cost, strict=True)]
    total = {k: [sum(row[k][end] for row in rows.values()) for end in (0, 1)] for k in ("calls", "tokens")}
    return {
        **{"version": version(), "rounds": rounds, "items": rows, "total": total, "reserve": largest},
        "note": "各项写作 [最少, 最多]，是估算，不是实测。reserve 是发出一次前最多要留出的授权",
    }


def _opening(library: Library, work_id: str) -> str:
    """第一次要发出的文字，做过以后也能重编。"""
    work = writing.load(library, work_id)
    given = tuple(takewhile(lambda s: "attempt" not in s.get("origin", {}), work.steps))
    move = writing.next_move(library, writing.Work(work.id, work.payload, given))
    return writing.brief(library, {"work": work_id, **move})


# ---- 执行 ----


def perform(library: Library, rounds: int) -> Json:
    """逐项发出，做过的不重发。用量、登录和服务的问题会停下，回件不合用的记下后接着做别的。"""
    for item in prepare(library, rounds):
        work = writing.load(library, item.work)
        move = writing.next_move(library, work)
        try:
            if item.kind != "rehearse":
                run.compose(library, item.work)
            elif move["do"] == writing.REHEARSE:  # 只要这一份推演，不接着写稿
                run.advance(library, work, move)
        except Paused as error:
            if error.details.get("outcome") not in _REPLY_FAULTS and "outcomes" not in error.details:
                raise
    return score(library, rounds)


# ---- 按判法给出结果 ----


def score(library: Library, rounds: int) -> Json:
    """对照事先定好的判法，不调用模型。推演只列出回答，passed 为空，由读的人判断。"""
    questions, judges = _load("trial.json"), {"rehearse": _heard, "look": _checked, "select": _picked}
    results: dict[str, list[Json]] = {kind: [] for kind in KINDS}
    for item in prepare(library, rounds):
        work = writing.load(library, item.work)
        shown = {"item": item.id, "title": item.spec["title"], "round": item.round}
        found = judges[item.kind](library, work, item.spec) or {"verdict": None}
        faults = _faults(library, item)
        shown |= {**found, **({"faults": faults} if faults else {})}
        results[item.kind].append(shown)
    groups = {}
    for kind, rows in results.items():
        verdicts = [row["verdict"] for row in rows]
        left = verdicts.count(None)
        groups[KINDS[kind]] = {
            **{"passed": None if left else _passed(kind, verdicts, questions[kind], rounds), "left": left},
            **{"pass": questions[kind]["pass"], "results": rows},
        }
    done = all(group["left"] == 0 for group in groups.values())
    good = all(groups[KINDS[kind]]["passed"] for kind in ("look", "select"))  # 推演另由人判断
    return {
        **{"ok": done and good, "version": version(), "rounds": rounds, "groups": groups},
        "usage": run.report(library)["purposes"],
    }


def _passed(kind: str, verdicts: Sequence[str], questions: Json, rounds: int) -> bool | None:
    if kind == "rehearse":
        return None
    if kind == "look":
        return all(verdict == PASS for verdict in verdicts)
    limits = questions["limits"][str(rounds)]
    return verdicts.count(FAIL) <= limits["wrong"] and verdicts.count(PASS) >= limits["right"]


def _heard(library: Library, work: writing.Work, spec: Json) -> Json | None:
    view = next((view for *_, view in work.asks), None)
    return view and {"verdict": READ, "rule": spec["rule"], "reply": view["text"]}


def _picked(library: Library, work: writing.Work, spec: Json) -> Json | None:
    names = {"d1": "原文", "d2": "改本", None: writing.UNCLEAR}
    steps = [s for s in work.steps if s["kind"] == writing.SELECT]
    if len(steps) < 2:
        return None
    picks = [names[s["pick"]] for s in steps]
    verdict = {("原文", "原文"): PASS, ("改本", "改本"): FAIL}.get(tuple(picks), UNSURE)
    return {"verdict": verdict, "picks": picks, "why": [s["why"] for s in steps]}


def _checked(library: Library, work: writing.Work, spec: Json) -> Json | None:
    """只看那一句：改成了什么，有没有查过，别处动没动。"""
    looks = [look["line"] for turn in work.turns for look in turn.get("looks", ())]
    shown: Json = {"looks": looks}
    known = "history" not in spec
    if work.chosen is None:
        if writing.next_move(library, work)["do"] != writing.HELD:
            return None
        why = work.turns[-1].get("stop")
        good = why is not None and not known
        return {
            **shown,
            "verdict": PASS if good else FAIL,
            "ending": "停下" if why else "轮数用完",
            "why": why,
        }
    text = work.drafts[work.chosen["draft"]]["text"]
    before, _, after = _given(spec).partition(spec["added"])
    kept = len(text) >= len(before + after) and text.startswith(before) and text.endswith(after)
    line = text[len(before) : len(text) - len(after)] if kept else None
    found = any(look.get("found") for turn in work.turns for look in turn.get("looks", ()))
    if line is None:
        good, ending = False, "动了别处"
    elif known:
        good = found and spec["right"] in line and spec["wrong"] not in line
        ending = "改对" if spec["right"] in line else "没有改对"
    else:
        amounts = _AMOUNT.findall(line)
        good, ending = not amounts, f"写出了{'、'.join(amounts)}" if amounts else "删去数目"
    return {**shown, "verdict": PASS if good else FAIL, "ending": ending, "looked": found, "line": line}


def _faults(library: Library, item: Item) -> list[Json]:
    """没有用上的回件。写错格式也是要看的结果。"""
    faults = []
    for job in library.jobs(item.book):
        if library.load_entry("job", job)["source"]["work"] == item.work:
            for attempt in library.attempts(job):
                receipt = attempt["receipt"]
                if receipt and receipt["outcome"] != "done":
                    faults.append(
                        {k: receipt[k] for k in ("outcome", "reason", "problems") if receipt.get(k)}
                    )
    return faults
