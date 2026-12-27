"""用合成长卷检验故事记忆的推算：逐章提交依照事件表写成的固定回件，再按提问时点核对状态。

回件由程序写成，只检验编号沿用、时点、账目、归属、承诺和知情的推算，不检验 AI 能否读懂正文。
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .. import memory
from ..library import Library
from .capacity import ingest, scene_id
from .longform import BOOK, UNKNOWN, read_json

Json = dict[str, Any]

_STATUS = {"kept": "已办成", "dropped": "已作罢", "open": "未了结"}


def replay(directory: Path, library: Library) -> Json:
    """入库、逐章登记候选变化，然后回答全部问题。"""
    started = time.perf_counter()
    by_chapter = load(directory, library)
    registered = time.perf_counter() - started

    questions = {q["id"]: q for q in read_json(directory / "input" / "questions.json")}
    answers = read_json(directory / "hidden" / "answers.json")
    events: dict[str, list[Json]] = defaultdict(list)
    for chapter_events in by_chapter.values():
        for event in chapter_events:
            events[event["chain"]].append(event)
    states: dict[int, Json] = {}
    wrong = []
    for answer in answers:
        asked = questions[answer["id"]]["ask_after_chapter"]
        if asked not in states:
            states[asked] = memory.state(library, BOOK, through=scene_id(asked))
        given = _answer(answer, events[answer["chain"]], states[asked], questions[answer["id"]]["question"])
        if given != answer["answer"]:
            wrong.append({"id": answer["id"], "expected": answer["answer"], "given": given})
    final = memory.state(library, BOOK)
    return {
        "ok": not wrong and final["clean"],
        "chapters_with_changes": len(by_chapter),
        "changes": sum(map(len, by_chapter.values())),
        "questions": len(answers),
        "correct": len(answers) - len(wrong),
        "wrong": wrong,
        "issues": final["issues"],
        "seconds": {"register": round(registered, 1)},
    }


def load(
    directory: Path, library: Library, planted: Mapping[int, Sequence[Json]] | None = None
) -> dict[int, list[Json]]:
    """入库并登记每一章，返回各章的事件。没有变化的章合成一份空回件，表示已经读过。

    planted 是另外加进各章的事件，change 直接写明要登记的变化，of 写明接着的是哪一条承诺。
    """
    by_chapter: dict[int, list[Json]] = defaultdict(list)
    for event in read_json(directory / "hidden" / "events.json"):
        by_chapter[event["chapter"]].append(event)
    planted = planted or {}
    for chapter, events in planted.items():
        by_chapter[chapter] += events
    lines = {chapter: [e["text"] for e in events] for chapter, events in planted.items()}
    chapters = [chapter for chapter, _ in ingest(directory, library, lines)]
    for chapter in sorted(by_chapter):
        register(library, chapter, by_chapter[chapter])
    quiet = [scene_id(chapter) for chapter in chapters if chapter not in by_chapter]
    if quiet:
        packet_id, _ = memory.brief(library, BOOK, quiet, tasks=["changes"])
        _submit(library, packet_id, [], [])
    return dict(by_chapter)


def register(library: Library, chapter: int, events: list[Json]) -> None:
    scene = scene_id(chapter)
    packet_id, _ = memory.brief(library, BOOK, [scene], tasks=["changes"])
    packet = library.load_entry("packet", packet_id)
    known = {e["id"] for e in packet["known"]}
    unfinished = {o["what"]: o["id"] for o in packet["open"]}
    revision = library.revision(BOOK, scene)
    entities: dict[str, Json] = {}
    changes = []
    for event in events:
        at = next(f"{scene}/{r.id}" for r in revision.records if revision.text_of(r) == event["text"])
        fields = _change(event, unfinished)
        changes.append({"id": f"c{len(changes)}", "at": at, "quote": event["text"], **fields})
        for name in ("who", "to", "from", "by", "item"):
            value = fields.get(name)
            for entity in value if isinstance(value, list) else [value] if value else []:
                if entity not in known:
                    kind = "item" if name == "item" else "person"
                    names = [{"name": entity, "at": at}]
                    entities.setdefault(entity, {"id": entity, "kind": kind, "names": names})
    _submit(library, packet_id, list(entities.values()), changes)


def _submit(library: Library, packet_id: str, entities: list[Json], changes: list[Json]) -> None:
    raw = json.dumps({"packet": packet_id, "entities": entities, "changes": changes}, ensure_ascii=False)
    replies = [
        memory.submit(library, packet_id, raw, role=role, model="固定回件", run=role, fixed=True)[0]
        for role in ("extract", "audit")
    ]
    memory.register(library, *replies)


def _change(event: Json, unfinished: Json) -> Json:
    if "change" in event:
        ref = {"ref": unfinished[event["of"]]} if "of" in event else {}
        return {"basis": "shown", **event["change"], **ref}
    kind, who, data, text = event["kind"], event["who"], event["data"], event["text"]
    shown: Json = {"basis": "shown"}
    if kind in {"borrow", "repay"}:
        fields = {"who": who[0], "to": who[1], "op": kind, "amount": data["amount"], "unit": "元"}
        return {"kind": "debt", **fields, **shown}
    if kind == "transfer":
        item = text.partition("把")[2].partition("交给")[0]
        return {"kind": "hold", "item": item, "from": who[0], "to": who[1], "how": "give", **shown}
    if kind in {"promise", "kept", "dropped"}:
        what = event["chain"]
        fields = {"who": who[0], "to": who[1], "what": what, "op": "made" if kind == "promise" else kind}
        return {
            "kind": "promise",
            **fields,
            **shown,
            **({"ref": unfinished[what]} if kind != "promise" else {}),
        }
    if kind == "tell":
        fields = {"who": who[1], "what": event["chain"], "via": "told", "from": who[0], "stance": "knows"}
        return {"kind": "know", **fields, **shown}
    if kind == "lie":
        return {"kind": "event", "who": [who[0]], "what": "说钱已还清", "basis": "said", "by": who[0]}
    if kind == "mistake":
        return {
            "kind": "event",
            "who": [who[0]],
            "what": "记错东西在谁手里",
            "basis": "thought",
            "by": who[0],
        }
    return {"kind": "event", "who": who, "what": "问起密码没有得到回答", **shown}


def _answer(answer: Json, events: list[Json], story: Json, question: str) -> Any:
    first = events[0]
    if answer["kind"] == "money":
        pair = first["who"]
        owed = [d["balance"] for d in story["debts"] if [d["who"], d["to"]] == pair]
        return owed[0] if owed else UNKNOWN
    if answer["kind"] == "item":
        item = first["text"].partition("把")[2].partition("交给")[0]
        return story["holders"].get(item, {"holder": UNKNOWN})["holder"]
    if answer["kind"] == "promise":
        status = [p["status"] for p in story["promises"] if p["what"] == answer["chain"]]
        return _STATUS[status[0]] if status else UNKNOWN
    told = {p for p, facts in story["knowledge"].items() if any(f["what"] == answer["chain"] for f in facts)}
    if answer["kind"] == "secret":
        return sorted(told)
    asker = question.partition("，")[2].partition("得知的")[0]
    return "知道" if asker in told else UNKNOWN
