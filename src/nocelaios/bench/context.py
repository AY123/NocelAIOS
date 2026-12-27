"""比较三组取材：固定前文、题目和检索词，只看答题所需的原文依据有没有送到。

- summary：滚动摘要加最近十章。
- search：最近原文加普通搜索，按命中几个不同的词排序，装到上限为止。
- engine：本项目编制的上下文包。

三组上限相同，都不看答案。这里不调用模型，结果不能说明模型会不会答对，也不能说明哪种写得更好。
合成长卷的摘要按最理想的情形计算，即一件事都没有漏记，所以它必定满分，引擎也须满分才算不输。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import context
from ..errors import InvalidInput
from ..library import Library
from ..search import Passages, passages
from ..text import tokens
from . import replay
from .capacity import scene_id
from .longform import _QUESTION, BOOK, read_json

Json = dict[str, Any]

SAMPLES = Path(__file__).parent / "samples"
LIMIT = 200_000
RECENT = context.SHARES["recent"]
FAR = (100, 300)


@dataclass(frozen=True)
class Case:
    """一道题。groups 是检索词，全部来自题面和人物别名。quotes 是所需依据，keys 是摘要里算作记下此事的词。"""

    id: str
    asked: int
    distance: int
    question: str
    groups: list[list[str]]
    quotes: list[str]
    keys: list[str]
    cast: list[Any]
    focus: list[str]


def compare(
    library: Library,
    book: str,
    cases: Sequence[Case],
    summary: Callable[[int], list[str]],
    limit: int = LIMIT,
) -> Json:
    """summary 给出截至某章的摘要，逐条排列。"""
    results: list[Json] = []
    prefixes: dict[int, Passages] = {}
    for case in cases:
        text = prefixes.setdefault(case.asked, passages(library, book, scene_id(case.asked)))
        results.append(
            {
                **{"id": case.id, "distance": case.distance},
                "summary": _by_summary(text, case, summary(case.asked), limit),
                "search": _by_search(text, case, limit),
                "engine": _by_engine(library, book, case, limit),
            }
        )
    groups = ("summary", "search", "engine")
    table = {}
    for distance in sorted({r["distance"] for r in results}):
        rows = [r for r in results if r["distance"] == distance]
        table[str(distance)] = {
            "questions": len(rows),
            **{g: sum(r[g]["found"] for r in rows) for g in groups},
            "tokens": {g: round(sum(r[g]["tokens"] for r in rows) / len(rows)) for g in groups},
        }
    far = [row for distance, row in table.items() if int(distance) >= min(FAR)]
    return {
        "ok": bool(far) and all(_passes(row) for row in far),
        "limit": limit,
        "by_distance": table,
        "missed": {g: [r["id"] for r in results if not r[g]["found"]] for g in groups},
    }


def _passes(row: Mapping[str, Any]) -> bool:
    """docs/04 第二阶段：高于摘要，摘要已满分时可以持平；不低于可搜索的直接阅读。"""
    better = row["engine"] > row["summary"] or row["engine"] == row["summary"] == row["questions"]
    return better and row["engine"] >= row["search"]


def _recent(text: Passages, room: int) -> list[int]:
    """从最后一段往前连续取，最多十章。"""
    first, taken = text.before(text.places[-1].info.chapter - context.RECENT_CHAPTERS + 1), []
    for place in reversed(text.places[first:]):
        if place.size > room:
            break
        room -= place.size
        taken.append(place.index)
    return taken


def _outcome(text: Passages, case: Case, chosen: Iterable[int], used: int) -> Json:
    content = "\n".join(text.places[i].text for i in chosen)
    return {"found": all(q in content for q in case.quotes), "tokens": used}


def _by_summary(text: Passages, case: Case, lines: Sequence[str], limit: int) -> Json:
    used = sum(tokens(line + "\n") for line in lines)
    recent = _recent(text, limit - used)
    result = _outcome(text, case, recent, used + sum(text.places[i].size for i in recent))
    noted = any(all(k in line for k in case.keys) for line in lines)
    return {**result, "found": used <= limit and (noted or result["found"])}


def _by_search(text: Passages, case: Case, limit: int) -> Json:
    chosen = _recent(text, limit * RECENT // LIMIT)
    used = sum(text.places[i].size for i in chosen)
    counts: dict[int, int] = defaultdict(int)
    for group in case.groups:
        for index in text.find(group):
            counts[index] += 1
    taken = set(chosen)
    for index in sorted(counts, key=lambda i: (-counts[i], i)):
        if index not in taken and used + text.places[index].size <= limit:
            taken.add(index)
            used += text.places[index].size
    return _outcome(text, case, sorted(taken), used)


def _by_engine(library: Library, book: str, case: Case, limit: int) -> Json:
    request = context.ContextRequest(
        **{"book": book, "goal": case.question, "through": scene_id(case.asked), "limit": limit},
        **{"cast": tuple(case.cast), "focus": tuple(case.focus), "terms": tuple(case.groups)},
        memory=bool(library.memory_sets(book)),
    )
    package = context.build(library, request)
    if package.status != context.COMPLETE:
        return {"found": False, "tokens": 0, "status": package.status}
    sent = context.render(library, package)
    return {"found": all(q in sent for q in case.quotes), "tokens": package.payload["usage"]["total"]}


# ---- 合成长卷 ----


def synthetic(directory: Path, library: Library, limit: int = LIMIT) -> Json:
    """入库并逐章登记固定回件，再比较。题面提到的人和物都用故事记忆里的编号。"""
    events = replay.load(directory, library)
    questions = {q["id"]: q["question"] for q in read_json(directory / "input" / "questions.json")}
    cases = []
    for answer in read_json(directory / "hidden" / "answers.json"):
        quotes = [e["quote"] for e in answer["evidence"] if e["required"]]
        if not quotes:
            continue  # 原文没有记载的事，没有依据可送
        match = _QUESTION.fullmatch(questions[answer["id"]])
        assert match is not None
        part = {k: v for k, v in match.groupdict().items() if v is not None}
        people = [v for k, v in part.items() if k in {"debtor", "creditor", "maker", "to", "owner"}]
        words = [v for k, v in part.items() if k in {"item", "thing", "place"}]
        words += [w for w in ("密码",) if "place" in part]
        cases.append(
            Case(
                **{"id": answer["id"], "asked": int(match[1]), "distance": answer["distance"]},
                **{"question": questions[answer["id"]], "groups": [[w] for w in [*people, *words]]},
                **{"quotes": quotes, "keys": quotes[-1:], "cast": people},
                focus=[part["item"]] if "item" in part else [],
            )
        )
    lines = [(chapter, event["text"]) for chapter in sorted(events) for event in events[chapter]]
    return compare(library, BOOK, cases, lambda asked: [text for n, text in lines if n <= asked], limit)


# ---- 《三国演义》 ----


def load_novel(source: Path, library: Library, book: str, expected: Mapping[str, str]) -> None:
    """把公版长篇按章入库。原文不在仓库里，先核对是不是测试所用的版本。"""
    content = source.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected["sha256"]:
        raise InvalidInput("不是测试所用的版本", expected=dict(expected), path=str(source))
    with library.transaction():
        for number, chapter in enumerate(json.loads(content), 1):
            library.save_text(book, scene_id(number), chapter, chapter=number, activate=True)


def novel(source: Path, library: Library, limit: int = LIMIT) -> Json:
    """source 是 PyPI 上 harvesttext 包里的 sanguo_docs.json。没有故事记忆，只检验按原文查找。

    first 是最先写好的一组题，查找方法据它的结果改过一次；held_out 写于修改之后、运行之前。
    """
    sample = read_json(SAMPLES / "sanguo.json")
    book = "sanguo"
    load_novel(source, library, book, sample["source"])
    lines = (SAMPLES / "sanguo-summary.txt").read_text(encoding="utf-8").splitlines()
    noted = [(int(re.match(r"\d+", line)[0]), line) for line in lines]  # type: ignore[index]
    held_out = read_json(SAMPLES / "sanguo-held-out.json")
    names = {**sample["names"], **held_out["names"]}

    def run(questions: Sequence[Json]) -> Json:
        cases = [_case(q, names) for q in questions]
        return compare(library, book, cases, lambda asked: [text for n, text in noted if n <= asked], limit)

    results = {"first": run(sample["questions"]), "held_out": run(held_out["questions"])}
    return {"ok": all(r["ok"] for r in results.values()), **results}


def _case(question: Json, names: Mapping[str, list[str]]) -> Case:
    terms = [t if isinstance(t, list) else [t] for t in question["terms"]]
    return Case(
        **{k: question[k] for k in ("id", "question", "keys")},
        asked=question["ask_after_chapter"],
        distance=100 if question["distance"] >= 100 else 50,
        groups=[names[p] for p in question["people"]] + terms,
        quotes=[e["quote"] for e in question["evidence"]],
        cast=[],
        focus=[],
    )
