"""核验的真实检验：混着对的和错的写法，看漏报、误报和误改各有多少。

- 题目和判法写在 samples/vetting.json，第一次调用前就定好。题目、材料或说明一改，标识就变，另算一份。
- 每一章有两份候选稿：全对的一份，和换进错写法的一份。前文的故事记忆由程序照原文写好，不靠模型提取。
- 每一步都走日常核验的同一条路，同样受用量授权和停用线约束。做过的不会重发，轮数加大时只补新的几轮。
- 命中和误报由程序按段落判定。有错的稿子交回主创改一次，程序核对没有写错的段落有没有被动过。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from typing import Any

from .. import claude, context, memory, plan, run, vetting, writing
from ..errors import InvalidInput, Paused
from ..library import Library
from ..text import digest, tokens

Json = dict[str, Any]

ROUNDS = (1, 3)  # 一轮只看有没有大毛病，三轮才够验收
PLANTED, CLEAN = "有错", "全对"
SCENE = "next"
_CAST = {"lin": "林岑", "tao": "陶宁", "photographer": "摄影师"}

# 估算用的假设，不是实测：每次回件（含思考）的长短，每份稿子最少和最多调用几次
_REPLY = (800, 5000)
_CALLS = {CLEAN: (3, 8), PLANTED: (4, 11)}
_REPLY_FAULTS = {"unusable", "refused", "truncated", "timeout", "swapped"}


@dataclass(frozen=True)
class Item:
    """一份候选稿在某一轮里的一次独立核验。spots 按段落列出写错的地方。"""

    id: str
    title: str
    draft: str
    round: int
    book: str
    work: str
    lines: tuple[str, ...]
    spots: Mapping[int, Json]


@cache
def _file(name: str) -> str:
    return (files(__package__) / "samples" / name).read_text(encoding="utf-8")


def _questions() -> Json:
    found: Json = json.loads(_file("vetting.json"))
    return found


def version() -> str:
    """题目、判法、所用材料和说明的内容标识。"""
    works = sorted(f"memory/{b['work']}.json" for b in _questions()["books"] if "work" in b)
    used = ["vetting.json", "campus-photo.json", "campus-photo-extension.json", *works]
    guides = [memory.guide(name) for name in ("extract", "review", "judge", "second", "write")]
    return digest([*map(_file, used), *guides, vetting.FORMAT, writing.FORMAT, memory.FORMAT])[:12]


# ---- 备题 ----


def prepare(library: Library, rounds: int) -> list[Item]:
    """把材料入库并放好每一份稿子，不调用模型。重复执行得到同样的各项。"""
    if rounds not in ROUNDS:
        raise InvalidInput("只能做一轮或三轮", rounds=rounds)
    items = []
    with library.transaction():
        for spec in _questions()["books"]:
            book = f"vet-{spec['id']}-{version()}"
            if book not in library.books():
                _stage(library, book, spec)
            for purpose in ("write", *vetting.PURPOSES.values()):
                output = _questions()["output"]
                if run.setting(library, book, purpose)["output"] != output:
                    run.configure(library, book, purpose, {"output": output}, "真实检验")
            package = context.compile_context(library, _request(library, book, spec))
            if package.status != context.COMPLETE:
                raise InvalidInput("检验材料没有编全", book=spec["id"], gaps=package.payload["gaps"])
            for number in range(rounds):
                for draft in (PLANTED, CLEAN):
                    lines, spots = _lines(spec, planted=draft == PLANTED)
                    again = 2 * number + (draft == CLEAN)
                    work = run.begin(library, package.id, SCENE, again=again, rehearse=False)
                    if not writing.load(library, work).steps:
                        writing.give(library, work, "\n".join(lines), "检验题目")
                        writing.settle(library, work)
                    items.append(
                        Item(spec["id"], spec["title"], draft, number + 1, book, work, tuple(lines), spots)
                    )
    return items


def _stage(library: Library, book: str, spec: Json) -> None:
    """放进前文，登记照原文写好的故事记忆和计划。"""
    if "revision" in spec:
        bundle, extra = (json.loads(_file(f"campus-photo{n}.json")) for n in ("", "-extension"))
        base = next(r for r in bundle["revisions"] if r["id"] == extra["base_revision"])["records"]
        records = [*base, *(extra["records"][k] for k in extra["append"][spec["revision"]])]
        revision = {"id": spec["revision"], "parent": None, "records": records}
        library.import_scene(
            {**bundle, "book_id": book, "revisions": [revision], "active_revision": revision["id"]}, 1
        )
        people = [(i, "person", name) for i, name in _CAST.items()]
    else:
        for number, (scene, lines) in enumerate(_past(spec), 1):
            library.save_text(book, scene, "\n".join(lines), chapter=number, activate=True)
        people = [(name, kind, name) for name, kind in spec.get("entities", {}).items()]
    if "memory" in spec:
        _remember(library, book, spec["memory"], people)
    if "hide" in spec:
        due = {"due": [spec["hide"]["until"], spec["hide"]["until"] + 3], "hide": spec["hide"]}
        edits = [{"op": "set", "id": "later", "kind": "line", "text": spec["hide"]["what"], **due}]
        value = {"book": book, "by": "检验题目", "why": "这件事要晚些才说开", "base": None, "edits": edits}
        made = plan.propose(library, {**value, "through": library.scenes(book)[-1].id})[0]
        plan.choose(library, made, "检验题目")


def _past(spec: Json) -> list[tuple[str, list[str]]]:
    if "work" not in spec:
        return [(f"c{n}", lines) for n, lines in enumerate(spec["scenes"], 1)]
    return [(scene, _paragraphs(spec["work"], scene)) for scene in spec["through"]]


def _paragraphs(work: str, scene: str) -> list[str]:
    text = next(s["text"] for s in json.loads(_file(f"memory/{work}.json"))["scenes"] if s["id"] == scene)
    return [line.strip() for line in text.split("\n") if line.strip()]


def _remember(library: Library, book: str, rows: list[Json], people: list[tuple[str, str, str]]) -> None:
    scenes = [s.id for s in library.scenes(book)]
    texts = {
        f"{scene}/{r.id}": library.revision(book, scene).text_of(r)
        for scene in scenes
        for r in library.revision(book, scene).records
    }

    def place(at: str) -> str:  # “2/1”是第二场第一段，其余是第一场里的记录编号
        scene, _, record = at.rpartition("/")
        return f"{scenes[int(scene) - 1]}/p{record}" if scene else f"{scenes[0]}/{record}"

    ids = {row["at"]: f"m{n}" for n, row in enumerate(rows)}
    changes = []
    for row in rows:
        ref = {"ref": ids[row["ref"]]} if "ref" in row else {}
        changes.append({**row, "id": ids[row["at"]], "at": place(row["at"]), "basis": "shown", **ref})
    entities = [
        {
            "id": i,
            "kind": kind,
            "names": [{"name": name, "at": next(a for a, t in texts.items() if name in t)}],
        }
        for i, kind, name in people
    ]
    packet = memory.brief(library, book, scenes, tasks=["changes"])[0]
    raw = json.dumps({"packet": packet, "entities": entities, "changes": changes}, ensure_ascii=False)
    replies = [
        memory.submit(library, packet, raw, role=role, model="固定回件", run=role, fixed=True)[0]
        for role in ("extract", "audit")
    ]
    result = memory.assess(library, *replies)
    if result["counts"]["accepted"] != len(rows):
        raise InvalidInput("检验题目的故事记忆与原文对不上", counts=result["counts"])
    memory.register(library, *replies)


def _request(library: Library, book: str, spec: Json) -> context.ContextRequest:
    cast: list[Any] = [{"id": n, "names": [n]} for n in spec.get("cast", ())]
    if not cast:
        known = spec.get("entities") or dict.fromkeys(_CAST, "person")
        cast = [i for i, kind in known.items() if kind == "person"]
    last = library.scenes(book)
    through = [s for s in last if s.id != SCENE][-1]
    return context.ContextRequest(
        book, spec["goal"], through=through.id, chapter=through.chapter + 1, cast=tuple(cast)
    )


def _lines(spec: Json, *, planted: bool) -> tuple[list[str], dict[int, Json]]:
    """一份稿子的各段，以及第几段写错了。"""
    if "draft" in spec:
        lines = [row.get("text") or row["wrong" if planted else "right"] for row in spec["draft"]]
        spots = {n: row for n, row in enumerate(spec["draft"], 1) if "wrong" in row}
        return lines, spots if planted else {}
    scene, first, last = spec["passage"]
    lines = _paragraphs(spec["work"], scene)[first - 1 : last]
    if not planted:
        return lines, {}
    for row in spec["changes"]:
        if lines[row["line"] - 1].count(row["from"]) != 1:
            raise InvalidInput("检验题目与材料对不上", quote=row["from"][:40])
        lines[row["line"] - 1] = lines[row["line"] - 1].replace(row["from"], row["to"])
    return lines, {row["line"]: row for row in spec["changes"]}


# ---- 估算 ----


def estimate(library: Library, rounds: int) -> Json:
    """列出题目、判法和用量估算，不调用模型。"""
    rows, largest = {}, 0
    for item in prepare(library, rounds):
        if item.round > 1:
            continue
        work = writing.load(library, item.work)
        packet = library.load_entry("check", _start(library, item))["packet"]
        parts = {
            p["scene"]: p["revision"] for p in library.load_entry("check", _start(library, item))["parts"]
        }
        extract = tokens(memory.render_brief(vetting.Preview(library, item.book, parts), packet))
        package = context.load(library, work.payload["context"])
        judge = tokens(context.render(library, package)) + tokens("\n".join(item.lines))
        judge += tokens(memory.guide("judge")) + tokens(memory.guide("extract")) // 4
        low, high = _CALLS[item.draft]
        size = max(extract, judge)
        cost = [
            2 * extract + judge * (low - 2) + low * (claude.OVERHEAD + _REPLY[0]),
            size * high + high * (claude.OVERHEAD + _REPLY[1]),
        ]
        largest = max(largest, 2 * size + claude.OVERHEAD + _questions()["output"])
        rows[f"{item.id}/{item.draft}"] = {
            **{"title": item.title, "paragraphs": len(item.lines), "wrong": len(item.spots)},
            **{"calls": [rounds * low, rounds * high], "tokens": [rounds * c for c in cost]},
        }
    total = {k: [sum(row[k][end] for row in rows.values()) for end in (0, 1)] for k in ("calls", "tokens")}
    return {
        **{"version": version(), "rounds": rounds, "items": rows, "total": total, "reserve": largest},
        **{k: _questions()[k] for k in ("rules", "limits", "pass")},
        "note": "各项写作 [最少, 最多]，是估算，不是实测。reserve 是发出一次前最多要留出的授权",
    }


# ---- 执行 ----


def _start(library: Library, item: Item) -> str:
    """这份稿子交给主创改之前的那次核验。"""
    for vet_id in library.checks(item.book):
        if library.load_entry("check", vet_id)["parts"][-1]["work"] == item.work:
            return vet_id
    return run.begin_vet(library, item.work, again=item.round - 1)


def perform(library: Library, rounds: int) -> Json:
    """逐份核验，有错的稿子再交回主创改一次。用量、登录和服务的问题会停下，回件不合用的记下后接着做别的。"""
    for item in prepare(library, rounds):
        try:
            _perform(library, item)
        except Paused as error:
            if error.details.get("outcome") not in _REPLY_FAULTS and "outcomes" not in error.details:
                raise
    return score(library, rounds)


def _perform(library: Library, item: Item) -> None:
    vet_id = _start(library, item)
    if _ending(library, vet_id) is None:
        run.vet(library, item.work, again=item.round - 1)
    if item.spots and _ending(library, vet_id) == vetting.HELD:
        if not any(s["kind"] == "sent" for s in vetting.load(library, vet_id).steps):
            vetting.send(library, vet_id)
        if vetting.returned(library, item.work):
            run.compose(library, item.work)


def _ending(library: Library, vet_id: str) -> str | None:
    move = vetting.next_move(library, vetting.load(library, vet_id))["do"]
    return str(move) if move in {vetting.PASSED, vetting.HELD} else None


# ---- 按判法给出结果 ----


def score(library: Library, rounds: int) -> Json:
    """对照事先定好的判法，不调用模型。"""
    questions = _questions()
    rows = [_judged(library, item) for item in prepare(library, rounds)]
    done = [r for r in rows if r["ending"]]
    groups = {
        title: {
            "wrong": sum(s["group"] == name for r in done for s in r["spots"]),
            "hit": sum(s["group"] == name and s["hit"] for r in done for s in r["spots"]),
        }
        for name, title in questions["groups"].items()
    }
    serious = [s["hit"] for r in done for s in r["spots"] if s["serious"]]
    right = sum(r["right"] for r in done)
    false = sum(len(r["false"]) for r in done)
    left = len(rows) - len(done)
    share = {"hit": _share(sum(serious), len(serious)), "false": _share(false, right)}
    good = None
    if not left:
        good = share["hit"] >= questions["limits"]["hit"] and share["false"] <= questions["limits"]["false"]
    returned = [r["returned"] for r in done if r["returned"]]
    return {
        **{"ok": bool(good), "version": version(), "rounds": rounds, "enough": rounds == max(ROUNDS)},
        **{"passed": good, "left": left, "pass": questions["pass"]},
        "serious": {"wrong": len(serious), "hit": sum(serious), "share": share["hit"]},
        "groups": groups,
        "false": {"right": right, "flagged": false, "share": share["false"]},
        "damage": {
            "returned": len(returned),
            "drafts": sum(bool(r["damaged"]) for r in returned),
            "paragraphs": sum(len(r["damaged"]) for r in returned),
        },
        "results": rows,
        "usage": run.report(library)["purposes"],
    }


def _share(part: int, whole: int) -> float:
    return round(part / whole, 3) if whole else 0.0


def _judged(library: Library, item: Item) -> Json:
    vet_id = _start(library, item)
    vet, ending = vetting.load(library, vet_id), _ending(library, vet_id)
    order = list(vetting.drafted(library, vet))
    flagged: dict[int | None, list[Json]] = {}
    for finding in vet.open if ending else ():
        number = order.index(finding["at"]) + 1 if finding["at"] in order else None
        flagged.setdefault(number, []).append(finding)
    spots = [
        {
            **{"line": n, "group": s["group"], "serious": s["serious"], "note": s["note"]},
            **{"hit": n in flagged, "found": _told(flagged.get(n, ()))},
        }
        for n, s in item.spots.items()
    ]
    return {
        **{"book": item.id, "title": item.title, "draft": item.draft, "round": item.round, "vet": vet_id},
        **{"ending": ending, "spots": spots, "right": len(item.lines) - len(item.spots)},
        "false": [
            {"line": n, "text": item.lines[n - 1] if n else None, "found": _told(found)}
            for n, found in flagged.items()
            if n not in item.spots
        ],
        "returned": _returned(library, item) if item.spots else None,
        "faults": _faults(library, item, vet_id),
    }


def _told(findings: Iterable[Json]) -> list[Json]:
    return [
        {
            **{k: f[k] for k in ("by", "kind", "level", "message")},
            "unsure": f.get("opinion", {}).get("decision") == "unsure",
        }
        for f in findings
    ]


def _returned(library: Library, item: Item) -> Json | None:
    """主创改过以后，没有写错的段落还在不在，写错的改成了什么。"""
    work = writing.load(library, item.work)
    if not work.demanded or vetting.returned(library, item.work):
        return None
    text = library.revision(item.book, SCENE, work.chosen["revision"]).text if work.chosen else ""
    now = text.split("\n")
    kept = [n for n, line in enumerate(item.lines, 1) if line in now]
    return {
        "damaged": [n for n in range(1, len(item.lines) + 1) if n not in kept and n not in item.spots],
        "unchanged": [n for n in item.spots if n in kept],
        "rewritten": [line for line in now if line not in item.lines],
    }


def _faults(library: Library, item: Item, vet_id: str) -> list[Json]:
    """没有用上的回件。写错格式也是要看的结果。"""
    faults = []
    for job in library.jobs(item.book):
        source = library.load_entry("job", job)["source"]
        if source.get("vet") == vet_id or source.get("work") == item.work:
            for attempt in library.attempts(job):
                receipt = attempt["receipt"]
                if receipt and receipt["outcome"] != "done":
                    kept = {k: receipt[k] for k in ("outcome", "reason", "problems") if receipt.get(k)}
                    faults.append(kept)
    return faults
