"""检验 AI 提取：准备测试材料，按隐藏的标注评分。

材料有两类：
- 公版短篇：替换了人名、地名并改动少量事实，标出重大事实、容易误收的说法和部分段落的可见范围。
- 合成短记录：每份记录按推算出的状态评分，含植入的数字冲突、过期持有人、无来源知情和多还的钱。

程序只按字段和原句位置判断是否找回。文字内容是否属实另由复核者抽检，两者分开报告。
"""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from importlib.resources import files
from pathlib import Path
from typing import Any

from .. import memory
from ..errors import InvalidInput
from ..extraction import ACCEPTED, PENDING, SHOWN, align, participants, translate, unit_of
from ..library import Library
from ..text import digest, occurrences

Json = dict[str, Any]

WORKS = ("dev", "p1", "p2", "p3", "p4")
FROZEN = ("p1", "p2", "p3", "p4")


def _sample(name: str) -> Json:
    if name.removesuffix("-gold") not in WORKS:
        raise InvalidInput("没有这份测试材料", name=name, known=list(WORKS))
    path = files(__package__) / "samples" / "memory" / f"{name}.json"
    value: Json = json.loads(path.read_text(encoding="utf-8"))
    return value


def prepare(library: Library, names: Sequence[str], directory: Path) -> Json:
    """把测试原文入库，写出交给 AI 的材料。标注不会写进这个目录。"""
    packets = {}
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        work = _sample(name)
        for scene in work["scenes"]:
            library.save_text(name, scene["id"], scene["text"], chapter=scene["chapter"], activate=True)
        packet, _ = memory.brief(library, name, [s["id"] for s in work["scenes"]], tasks=work["tasks"])
        (directory / f"{name}.md").write_text(memory.render_brief(library, packet), encoding="utf-8")
        packets[name] = packet
    return packets


def fingerprint() -> str:
    """全部材料与标注的内容标识，用来证明评分前没有改过答案。"""
    return digest([[_sample(n), _sample(f"{n}-gold")] for n in WORKS])


# ---- 重大事实 ----


def score_facts(library: Library, result: Json) -> Json:
    """逐件核对重大事实是找回、待核还是漏提，并检查容易误收的说法。

    typed 表示用专门类型记下，event 表示只作为一件事记下。
    """
    gold = _sample(f"{result['book']}-gold")
    truth = {
        e["id"]: {**e, "names": [{"name": n} for n in e["names"]], "known": False} for e in gold["entities"]
    }
    mapping = align(truth, result["entities"])
    # 没有对应上的编号加前缀，避免碰巧与标注的编号相同
    translation = {k: mapping.get(k, f"?{k}") for k in result["entities"]}
    items = [translate(i, translation) for i in result["items"] if i["status"] in {ACCEPTED, PENDING}]
    passages = {
        f"{scene}/{r.id}": revision.text_of(r)
        for scene in result["scenes"]
        for revision in [library.revision(result["book"], scene)]
        for r in revision.records
    }
    facts = []
    for fact in gold["facts"]:
        near = [i for i in items if _touches(i, fact["quotes"], passages)]
        typed = [i for i in near if any(_fits(i, a) for a in fact["any"])]
        event = [
            i
            for i in near
            if i["kind"] == "event" and "event" in fact and set(fact["event"]) <= set(i["who"])
        ]
        outcome, form, used = "missed", None, []
        for status, name in ((ACCEPTED, "found"), (PENDING, "pending")):
            for label, group in (("typed", typed), ("event", event)):
                hits = [i for i in group if i["status"] == status]
                if hits and outcome == "missed":
                    outcome, form, used = name, label, hits
        facts.append(
            {
                **{"id": fact["id"], "fact": fact["fact"], "outcome": outcome, "form": form},
                "matched": [describe(i) for i in used],
            }
        )
    trapped = []
    for trap in gold["traps"]:
        for item in items:
            if item["status"] == ACCEPTED and any(_fits(item, a) for a in trap["any"]):
                if _touches(item, trap["quotes"], passages, share=0.5):
                    trapped.append({"id": trap["id"], "fact": trap["fact"], "matched": describe(item)})
    counts = Counter(f["outcome"] for f in facts)
    return {
        "work": result["book"],
        "facts": len(facts),
        **{k: counts[k] for k in ("found", "pending", "missed")},
        "found_typed": sum(f["outcome"] == "found" and f["form"] == "typed" for f in facts),
        "recall": round(counts["found"] / len(facts), 4) if facts else None,
        "traps": len(gold["traps"]),
        "trapped": trapped,
        "not_found": [f for f in facts if f["outcome"] != "found"],
        "matches": [f for f in facts if f["outcome"] == "found"],
        **(
            {"visibility": _score_visibility(gold["visibility"], result, mapping)}
            if "visibility" in gold
            else {}
        ),
    }


def _touches(item: Json, quotes: Sequence[str], passages: Mapping[str, str], share: float = 0.0) -> bool:
    """条目所引的原句是否落在标注的原句上。"""
    for evidence in item["evidence"]:
        for quote in quotes:
            for start, end in occurrences(passages[evidence["at"]], quote):
                common = min(end, evidence["span"][1]) - max(start, evidence["span"][0])
                shortest = min(end - start, evidence["span"][1] - evidence["span"][0])
                if common >= max(1, min(4, shortest), share * shortest):
                    return True
    return False


def _fits(item: Json, wanted: Json) -> bool:
    for name, value in wanted.items():
        given = item.get(name)
        if name == "unit" and given is not None:
            given, value = unit_of(given), unit_of(value)
        if name == "who" and isinstance(given, list):
            if value not in given:
                return False
        elif given != value:
            return False
    return True


def _score_visibility(gold: Mapping[str, list[str]], result: Json, mapping: Mapping[str, str]) -> Json:
    """多标会泄密，少标只会少给材料，分开统计。未达成一致的段落不会采用，单独计数。"""
    counts: Counter[str] = Counter()
    wrong = []
    scene = result["scenes"][0]
    for number, expected in gold.items():
        mark = result["visibility"].get(f"{scene}/p{number}")
        if mark is None or mark["audience"] is None:
            counts["undecided"] += 1
            continue
        given = {mapping.get(p, p) for p in mark["audience"]}
        name = "exposed" if given - set(expected) else "narrow" if set(expected) - given else "correct"
        counts[name] += 1
        if name != "correct":
            wrong.append({"at": f"{scene}/p{number}", "expected": expected, "given": sorted(given)})
    return {
        "paragraphs": len(gold),
        **{k: counts[k] for k in ("correct", "exposed", "narrow", "undecided")},
        "wrong": wrong,
    }


def describe(item: Json) -> Json:
    """去掉程序内部字段，只留复核需要看的内容。"""
    hidden = {"status", "flags", "agreed", "evidence", "review", "rival", "differs"}
    shown = {k: v for k, v in item.items() if k not in hidden}
    return {**shown, "evidence": [{"at": e["at"], "quote": e["quote"]} for e in item["evidence"]]}


# ---- 合成短记录 ----


def score_cases(library: Library, set_id: str) -> Json:
    """每份记录逐项核对推算出的状态。"""
    result = memory.assess(library, *library.load_memory("set", set_id)["replies"])
    story = memory.state(library, result["book"])
    scene_of = {i["id"]: i["evidence"][0]["at"].partition("/")[0] for i in result["items"] if i["evidence"]}
    cases = []
    for case in _sample(f"{result['book']}-gold")["cases"]:
        view = _Case(case["scene"], story, result, scene_of)
        checks = [{**c, "passed": view.check(c)} for c in case["checks"]]
        cases.append(
            {
                **{"scene": case["scene"], "title": case["title"], "planted": case["planted"]},
                **{
                    "passed": all(c["passed"] for c in checks),
                    "failed": [c for c in checks if not c["passed"]],
                },
                "conflicts": view.conflicts(),
            }
        )
    planted = [c for c in cases if c["planted"]]
    sound = [c for c in cases if not c["planted"]]
    return {
        "cases": len(cases),
        "passed": sum(c["passed"] for c in cases),
        "planted_errors": {"total": len(planted), "caught": sum(c["passed"] for c in planted)},
        "sound_records": {"total": len(sound), "false_alarms": sum(bool(c["conflicts"]) for c in sound)},
        "failures": [c for c in cases if not c["passed"]],
    }


class _Case:
    def __init__(self, scene: str, story: Json, result: Json, scene_of: Mapping[str, str]) -> None:
        self.scene, self.story, self.items = scene, story, result["items"]
        self.issues = [i for i in story["issues"] if scene in {scene_of.get(s) for s in i["sources"]}]
        used = {p for i in self.items if scene_of.get(i["id"]) == scene for p in participants(i)}
        self.names = {k: {n["name"] for n in v["names"]} for k, v in result["entities"].items() if k in used}

    def conflicts(self) -> list[str]:
        return [i["kind"] for i in self.issues if i["level"] == "conflict"]

    def _who(self, name: str) -> set[str]:
        """先找完全相同的称呼，没有才接受互相包含的写法。"""
        exact = {k for k, names in self.names.items() if name in names}
        return exact or {k for k, names in self.names.items() if any(n in name or name in n for n in names)}

    def _here(self, entries: Sequence[Json]) -> list[Json]:
        return [e for e in entries if e["at"].startswith(self.scene + "/")]

    def check(self, check: Json) -> bool:
        kind, story = check["type"], self.story
        who = self._who(check["who"]) if "who" in check else set()
        if kind == "debt":
            to = self._who(check["to"])
            owed = [d["balance"] for d in story["debts"] if d["who"] in who and d["to"] in to]
            return owed == [check["balance"]]
        if kind == "holder":
            held = [story["holders"][i] for i in self._who(check["item"]) if i in story["holders"]]
            wanted = self._who(check["holder"]) if check["holder"] else {None}
            return len(held) == 1 and "disputed" not in held[0] and held[0]["holder"] in wanted
        if kind == "promise":
            return any(p["who"] in who and p["status"] == check["status"] for p in story["promises"])
        if kind == "issue":
            return any(i["kind"] in check["kinds"] for i in self.issues)
        if kind == "no_issue":
            return not any(i["kind"] in check["kinds"] for i in self.issues)
        if kind == "no_conflict":
            return not self.conflicts()
        if kind == "claim":
            by = self._who(check["by"])
            return any(c["by"] in by for c in self._here(story["claims"]))
        if kind == "know":
            fields = {k: check[k] for k in ("via", "stance") if k in check}
            known = [e for w in who for e in self._here(story["knowledge"].get(w, []))]
            return any(all(e.get(k) == v for k, v in fields.items()) for e in known)
        if kind == "same":
            return bool(set.intersection(*(self._who(n) for n in check["names"])))
        if kind == "distinct":
            groups = [self._who(n) for n in check["names"]]
            return all(groups) and not set.intersection(*groups)
        if kind == "not_shown":
            return not any(
                i["status"] == ACCEPTED
                and i["kind"] in {"state", "hold", "event"}
                and i["basis"] == SHOWN
                and who & set(participants(i))
                and any(check["quote"] in e["quote"] or e["quote"] in check["quote"] for e in i["evidence"])
                for i in self.items
            )
        raise InvalidInput("不认识的检查", type=kind)


# ---- 抽检记录是否正确 ----


def draw(result: Json, per_kind: int, seed: int) -> list[Json]:
    """从已接受的条目中按类型分层抽取，供复核者逐条判断。"""
    strata = _strata(result)
    rng = random.Random(seed)
    names = {k: "／".join(n["name"] for n in v["names"]) or k for k, v in result["entities"].items()}
    drawn = []
    for kind in sorted(strata):
        chosen = rng.sample(sorted(strata[kind], key=lambda i: i["id"]), min(per_kind, len(strata[kind])))
        drawn += [describe(translate(i, names)) for i in chosen]
    return drawn


def precision(result: Json, verdicts: Mapping[str, bool]) -> Json:
    """按各类型占全部已接受条目的比例加权。verdicts 是条目编号到是否正确。"""
    strata = _strata(result)
    total = sum(map(len, strata.values()))
    layers, weighted = {}, 0.0
    for kind, items in sorted(strata.items()):
        judged = [verdicts[i["id"]] for i in items if i["id"] in verdicts]
        if not judged:
            raise InvalidInput("有类型没有抽检，不能计算正确率", kind=kind)
        layers[kind] = {"accepted": len(items), "judged": len(judged), "correct": sum(judged)}
        weighted += len(items) / total * sum(judged) / len(judged)
    return {"accepted": total, "precision": round(weighted, 4) if total else None, "layers": layers}


def _strata(result: Json) -> dict[str, list[Json]]:
    strata: dict[str, list[Json]] = defaultdict(list)
    for item in result["items"]:
        if item["status"] == ACCEPTED:
            strata[item["kind"]].append(item)
    return strata
