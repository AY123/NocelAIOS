"""故事记忆：编制提取材料，保存 AI 回件，得出候选变化，并按时点推算故事状态。

流程：
1. brief 给出原文、已知编号和未了结的承诺，不附任何提取结果。
2. 两个互不通气的 AI 各自提取，submit 原样保存回件。
3. assess 核对出处并比较两份回件，有疑点的交 review_brief 复核。
4. register 登记候选变化。state 从登记过的候选推算某一时点的状态，并列出前后矛盾。

候选变化只供预演，不改书稿、不改可见范围，也不进入写作交接。正式生效由 N08 负责。
来源修订一变，相应的候选立即停用，状态从其余有效来源重算。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from importlib.resources import files
from typing import Any

from .errors import InvalidInput, NotFound, StaleSource
from .extraction import (
    ACCEPTED,
    FORMAT,
    MESSAGES,
    PENDING,
    SHOWN,
    THOUGHT,
    Passage,
    apply_review,
    describe,
    participants,
    read_raw,
    read_reply,
    reconcile,
    same_value,
    translate,
    unit_of,
)
from .library import Library, Revision, SceneInfo
from .lines import write_change
from .text import digest

Json = dict[str, Any]

ROLES = {"extract", "audit", "review"}
TASKS = ("changes", "visibility")
NOTICE = "候选变化的预演，不是有效历史"
RECENT_THREADS = 20  # 悬念不一定点名，最近开启的几条总是带上


def guide(name: str) -> str:
    return (files(__package__) / "prompts" / f"{name}.md").read_text(encoding="utf-8")


# ---- 提取材料 ----


def brief(
    library: Library, book: str, scenes: Sequence[str], *, tasks: Sequence[str] = TASKS
) -> tuple[str, bool]:
    """编制并保存提取材料。"""
    with library.transaction():
        return library.save_entry("packet", book, compose(library, book, scenes, tasks=tasks))


def compose(library: Library, book: str, scenes: Sequence[str], *, tasks: Sequence[str] = TASKS) -> Json:
    """编制提取材料，不保存。已知编号只取自这几场之前，不带入后文才揭晓的名字。"""
    if not scenes or len(set(scenes)) != len(scenes):
        raise InvalidInput("须选择至少一场，且不能重复")
    if not tasks or set(tasks) - set(TASKS):
        raise InvalidInput("任务只能是 changes 和 visibility", tasks=list(tasks))
    with library.transaction(write=False):
        order = {s.id: i for i, s in enumerate(library.scenes(book))}
        missing = [s for s in scenes if s not in order]
        if missing:
            raise NotFound("场不存在", book=book, scenes=missing)
        sources = [library.revision(book, s) for s in sorted(scenes, key=order.__getitem__)]
        first = min(order[s] for s in scenes)
        before = [s for s, i in order.items() if i < first]
        known, unfinished, reserved = _known(library, book, before, "\n".join(r.text for r in sources))
    return {
        "format": FORMAT,
        "guide": digest(guide("extract"))[:16],
        "book": book,
        "sources": [{"scene": r.scene, "revision": r.id, "digest": r.digest} for r in sources],
        "known": known,
        "open": unfinished,
        "reserved": reserved,
        "tasks": [t for t in TASKS if t in tasks],
    }


def _known(
    library: Library, book: str, scenes: Sequence[str], text: str
) -> tuple[list[Json], list[Json], list[str]]:
    """只带这几场用得上的编号：原文里出现了名字的，以及上一场的参与者，因为开头可能只写“他”。

    列出来的承诺，双方的编号都要带上。替人了结时，立下承诺的人可能整场没有出现。
    其余编号不交给 AI，只留在材料里防止新编号与它们重复，否则写到后面每份材料都要带上全书的人名。
    """
    if not scenes or not library.memory_sets(book):
        return [], [], []
    header, story = history(library, book, through=scenes[-1])
    last = header["covered"][-1] if header["covered"] else None
    recent = {
        p for i in story.items if i["evidence"][0]["at"].rpartition("/")[0] == last for p in participants(i)
    }
    known = [
        e for e in story.entities.values() if e["id"] in recent or any(n["name"] in text for n in e["names"])
    ]
    kept = {e["id"] for e in known}
    names = {n["name"] for e in known if e["kind"] in {"person", "group"} for n in e["names"]}
    pending = [o for o in story.openings.values() if o["status"] == "open"]
    fresh = {o["id"] for o in [o for o in pending if o["kind"] == "thread"][-RECENT_THREADS:]}
    unfinished = [
        {k: v for k, v in entry.items() if k in {"id", "kind", "who", "to", "what"}}
        for entry in pending
        if entry["id"] in fresh
        or {entry.get("who"), entry.get("to")} & kept
        or (entry["kind"] == "thread" and any(n in step["what"] for n in names for step in entry["steps"]))
    ]
    kept |= {entry[k] for entry in unfinished for k in ("who", "to") if entry.get(k)}
    known = [e for e in story.entities.values() if e["id"] in kept]
    return known, unfinished, sorted(set(story.entities) - kept)


def render_brief(library: Library, packet_id: str) -> str:
    """交给 AI 的完整文字。两次提取拿到的内容相同。"""
    packet = library.load_entry("packet", packet_id)
    if packet["guide"] != digest(guide("extract"))[:16]:
        raise StaleSource("提取说明已更新，请重新编制材料", packet=packet_id)
    lines = [guide("extract"), "# 这份材料", "", f"材料编号：`{packet_id}`", ""]
    if "visibility" in packet["tasks"]:
        lines += ["这次要提取变化，并为每一段标注可见范围。", ""]
    else:
        lines += ["这次只提取变化，不需要 `visibility`。", ""]
    if packet["known"]:
        lines += ["## 已知编号", ""]
        for entity in packet["known"]:
            names = "、".join(n["name"] for n in entity["names"])
            lines.append(f"- `{entity['id']}`（{entity['kind']}）{names}")
        lines.append("")
    if packet["open"]:
        lines += ["## 尚未了结的承诺和线索", ""]
        for entry in packet["open"]:
            sides = " 对 ".join(f"`{entry[k]}`" for k in ("who", "to") if entry.get(k))
            lines.append(f"- `{entry['id']}`（{entry['kind']}）{sides} {entry['what']}".rstrip())
        lines.append("")
    return "\n".join([*lines, *_render_text(_sources(library, packet))])


def _render_text(sources: Iterable[tuple[SceneInfo, Revision]]) -> list[str]:
    lines = ["## 原文", ""]
    for info, revision in sources:
        lines += [f"### 第 {info.chapter} 章，场 `{info.id}`", ""]
        for record in revision.records:
            lines += [f"[{info.id}/{record.id}] {revision.text_of(record)}", ""]
    return lines


def _sources(library: Library, packet: Json) -> list[tuple[SceneInfo, Revision]]:
    """按材料绑定的修订取原文，并确认它们仍是当前修订。"""
    book, found, changed = packet["book"], [], []
    for source in packet["sources"]:
        info = library.scene(book, source["scene"])
        if info.active != source["revision"]:
            changed.append({"scene": info.id, "from": source["revision"], "to": info.active})
            continue
        revision = library.revision(book, info.id, source["revision"])
        if revision.digest != source["digest"]:
            changed.append({"scene": info.id, "from": source["revision"], "to": info.active})
        found.append((info, revision))
    if changed:
        raise StaleSource("原文已改，这份材料及其回件不能再用", changes=changed)
    return found


# ---- 回件 ----


def submit(
    library: Library,
    packet_id: str,
    raw: str,
    *,
    role: str,
    model: str,
    run: str,
    fixed: bool = False,
    reviews: Sequence[str] = (),
) -> tuple[str, bool]:
    """原样保存一份回件。fixed 表示预先写好的固定回件，只用来检验程序。"""
    if role not in ROLES:
        raise InvalidInput("用途只能是 extract、audit 或 review", role=role)
    if (role == "review") != (len(reviews) == 2):
        raise InvalidInput("复核回件须指明所复核的提取和查漏两份回件")
    if not all(isinstance(v, str) and v.strip() for v in (raw, model, run)):
        raise InvalidInput("回件、模型和运行标识都不能为空")
    library.load_entry("packet", packet_id)
    payload: Json = {"packet": packet_id, "role": role, "model": model, "run": run, "fixed": fixed}
    if reviews:
        payload["reviews"] = list(reviews)
    return library.save_entry("reply", packet_id, {**payload, "raw": raw})


def check_reply(library: Library, packet_id: str, raw: str, *, review: bool = False) -> None:
    """核对回件写完整了、对应的是这份材料。逐条内容留给 assess 判断。"""
    value = read_raw(raw, review=review)
    if value.get("packet") != packet_id:
        raise InvalidInput("回件对应的不是这份材料", reason=str(value.get("packet"))[:80])
    if not review:
        packet = library.load_entry("packet", packet_id)
        read_reply(raw, "check", packet_id, packet, Passage(_sources(library, packet)))


# ---- 候选变化 ----


def assess(library: Library, extract: str, audit: str | None = None, review: str | None = None) -> Json:
    """从原始回件和当前原文重新得出候选变化。同样的输入总得到同样的结果。"""
    with library.transaction(write=False):
        replies = {"extract": library.load_entry("reply", extract)}
        if audit is not None:
            replies["audit"] = library.load_entry("reply", audit)
        if review is not None:
            replies["review"] = library.load_entry("reply", review)
        packet_id = replies["extract"]["packet"]
        for role, reply in replies.items():
            if reply["role"] != role:
                raise InvalidInput("回件的用途不符", expected=role, found=reply["role"])
            if reply["packet"] != packet_id:
                raise InvalidInput("这些回件不是针对同一份材料", packet=packet_id, found=reply["packet"])
        runs = [r["run"] for r in replies.values()]
        if len(set(runs)) != len(runs):
            raise InvalidInput("提取、查漏和复核须分别独立运行", runs=runs)
        if review is not None and replies["review"]["reviews"] != [extract, audit]:
            raise InvalidInput("复核针对的是另外两份回件", found=replies["review"]["reviews"])
        packet = library.load_entry("packet", packet_id)
        passage = Passage(_sources(library, packet))
        first = read_reply(replies["extract"]["raw"], extract, packet_id, packet, passage)
        second = None
        if audit is not None:
            second = read_reply(replies["audit"]["raw"], audit, packet_id, packet, passage)
        result = reconcile(first, second, passage)
        if review is not None:
            apply_review(result, replies["review"]["raw"], packet_id)
    counts = {s: sum(i["status"] == s for i in result["items"]) for s in ("accepted", "pending", "rejected")}
    return {
        "packet": packet_id,
        "book": packet["book"],
        "scenes": [s["scene"] for s in packet["sources"]],
        "runs": {role: {k: r[k] for k in ("model", "run", "fixed")} for role, r in replies.items()},
        "counts": counts,
        **result,
    }


def doubtful(result: Json) -> list[Json]:
    """要交给复核的条目。推断不能当作事实，不必复核。"""
    return [i for i in result["items"] if i["status"] == PENDING and "inferred" not in i["flags"]]


def review_brief(library: Library, extract: str, audit: str) -> str:
    """只列有疑点的条目，按原文先后排列，不说明各条来自哪一份回件。"""
    result = assess(library, extract, audit)
    packet = library.load_entry("packet", result["packet"])
    names = {k: "／".join(n["name"] for n in v["names"]) or k for k, v in result["entities"].items()}
    items = {
        i["id"]: write_change(describe(translate(i, names)), skip=("id",))
        for i in result["items"]
        if i["kind"]
    }
    shown = []
    for item in doubtful(result):
        cells = [item["id"], items[item["id"]], "疑点=" + "；".join(MESSAGES[f] for f in item["flags"])]
        if "rival" in item:
            cells.append(f"另一说法={item['rival']}")
        if "same_as" in item:
            cells.append(f"可能重复={items[item['same_as']]}")
        shown.append(" | ".join(cells))
    lines = [guide("review"), "# 这份材料", "", f"材料编号：`{result['packet']}`", ""]
    lines += [*_render_text(_sources(library, packet)), "## 待核条目", "", *shown]
    return "\n".join(lines) + "\n"


def register(library: Library, extract: str, audit: str, review: str | None = None) -> tuple[str, bool]:
    """登记一份候选变化，供预演和以后的提取沿用编号。只记录由哪些回件得出，内容随时重算。"""
    with library.transaction():
        packet_id = assess(library, extract, audit, review)["packet"]
        replies = [r for r in (extract, audit, review) if r is not None]
        return library.save_entry("set", packet_id, {"packet": packet_id, "replies": replies})


def labels(library: Library, set_id: str, scene: str) -> list[list[str] | None]:
    """把一致的可见范围排成 save-text 可用的列表，不一致或没标的留空待标。"""
    result = assess(library, *library.load_entry("set", set_id)["replies"])
    if scene not in result["scenes"]:
        raise NotFound("这份候选不含该场", scene=scene, scenes=result["scenes"])
    marks = []
    for record in library.revision(result["book"], scene).records:
        mark = result["visibility"].get(f"{scene}/{record.id}")
        audience = mark["audience"] if mark else None
        marks.append(None if audience is None else sorted({*audience, "reader"}))
    return marks


# ---- 按时点推算状态 ----


def state(
    library: Library,
    book: str,
    *,
    through: str | None = None,
    until: str | None = None,
    sets: Sequence[str] | None = None,
) -> Json:
    """用登记过的候选推算截至某一时点的故事状态。

    只用依据全部出现在时点之内的条目和名字，后文揭晓的内容不会提前出现。
    同一场有多份候选时用最近登记的一份，sets 可以指定只用哪几份。
    来源已改的候选停用，并列在 stale 中。
    """
    header, story = history(library, book, through=through, until=until, sets=sets)
    return {**header, **story.summary}


def history(
    library: Library,
    book: str,
    *,
    through: str | None = None,
    until: str | None = None,
    sets: Sequence[str] | None = None,
    extra: Sequence[Json] = (),
) -> tuple[Json, Story]:
    """与 state 相同，另外给出推算所用的逐条变化，供上下文引擎查找出处。

    extra 是 assess 得出、还没有登记的候选变化，核验时接在后面一起推算。
    """
    with library.transaction(write=False):
        scenes = library.scenes(book)
        order = {s.id: (s.chapter, s.ordinal) for s in scenes}
        limit = _limit(library, book, order, through, until)
        chosen: dict[str, str] = {}
        results: dict[str, Json] = {}
        stale: list[Json] = []
        for set_id in library.memory_sets(book):
            if sets is not None and set_id not in sets:
                continue
            try:
                results[set_id] = assess(library, *library.load_entry("set", set_id)["replies"])
            except StaleSource as error:
                stale.append({"set": set_id, "changes": error.details["changes"]})
                continue
            chosen.update(dict.fromkeys(results[set_id]["scenes"], set_id))
        for number, result in enumerate(extra, 1):
            results[f"extra-{number}"] = result
            chosen.update(dict.fromkeys(result["scenes"], f"extra-{number}"))
        story = Story()
        for set_id, result in results.items():
            used = {scene for scene, owner in chosen.items() if owner == set_id}
            if used:
                story.add(result, used, limit)
    covered = [s.id for s in scenes if s.id in chosen]
    inside = [s.id for s in scenes if limit is None or order[s.id] <= limit[:2]]
    header = {
        "notice": NOTICE,
        "book": book,
        "through": {"scene": through, "record": until},
        "covered": [s for s in covered if s in inside],
        "missing": [s for s in inside if s not in chosen],
        "stale": stale,
    }
    story.replay()
    return header, story


def _limit(
    library: Library,
    book: str,
    order: Mapping[str, tuple[int, int]],
    through: str | None,
    until: str | None,
) -> tuple[int, ...] | None:
    if through is None:
        if until is not None:
            raise InvalidInput("指定记录时须同时指定所在的场")
        return None
    if through not in order:
        raise NotFound("场不存在", book=book, scene=through)
    if until is None:
        return (*order[through], 10**9)
    records = [r.id for r in library.revision(book, through).records]
    if until not in records:
        raise NotFound("时点所指的记录不在当前修订中", scene=through, record=until)
    return (*order[through], records.index(until))


class Story:
    """逐条重放变化。items 按先后排列，summary 是推算出的状态。"""

    def __init__(self) -> None:
        self.summary: Json = {}
        self.entities: dict[str, Json] = {}
        self.items: list[Json] = []
        self.pending = 0
        self.issues: list[Json] = []

    def add(self, result: Json, scenes: set[str], limit: tuple[int, ...] | None) -> None:
        def inside(order: Sequence[int]) -> bool:
            return limit is None or tuple(order[:3]) <= limit

        used = [
            i
            for i in result["items"]
            if i["status"] in {ACCEPTED, PENDING}
            and i["evidence"][0]["at"].rpartition("/")[0] in scenes
            and all(inside(e["order"]) for e in i["evidence"])
        ]
        for entity in result["entities"].values():
            names = [n for n in entity["names"] if inside(n["order"])]
            if not names:
                continue
            have = self.entities.get(entity["id"])
            if have is None:
                self.entities[entity["id"]] = {"id": entity["id"], "kind": entity["kind"], "names": names}
                continue
            old = {n["name"] for n in have["names"]}
            if not entity["known"] and not old & {n["name"] for n in names}:
                self._issue("conflict", "entity_reused", "同一编号先后用于不同的人或物", entity=entity["id"])
            have["names"] += [n for n in names if n["name"] not in old]
        self.items += [i for i in used if i["status"] == ACCEPTED]
        self.pending += sum(i["status"] == PENDING for i in used)

    def replay(self) -> None:
        self.items.sort(key=lambda i: (i["evidence"][0]["order"], i["id"]))
        self.holders: dict[str, Json] = {}
        self.debts: dict[tuple[str, str, str | None], Json] = {}
        self.openings: dict[str, Json] = {}
        self.numbers: dict[tuple[str, str], Json] = {}
        found: dict[str, list[Json]] = defaultdict(list)
        profiles: dict[str, dict[str, Json]] = defaultdict(dict)
        relations: dict[str, list[Json]] = defaultdict(list)
        knowledge: dict[str, list[Json]] = defaultdict(list)
        for item in self.items:
            kind = item["kind"]
            source = {"at": item["evidence"][0]["at"], "source": item["id"]}
            if item.get("basis") != SHOWN and kind != "thread":
                # 说过、想过的事只作为说法保存，不改变状态
                content = {
                    k: v
                    for k, v in item.items()
                    if k not in {"id", "status", "flags", "evidence", "agreed", "review", "basis"}
                }
                found["beliefs" if item["basis"] == THOUGHT else "claims"].append({**content, **source})
            elif kind == "hold":
                self._hold(item, source)
            elif kind == "debt":
                self._debt(item, source)
            elif kind in {"promise", "thread"}:
                self._opening(item, source)
            elif kind == "number":
                self._number(item, source)
            elif kind == "state":
                profiles[item["who"]][item["aspect"]] = {"value": item["value"], **source}
            elif kind == "relation":
                relations[f"{item['who']}→{item['to']}"].append({"value": item["value"], **source})
            elif kind == "know":
                content = {k: item[k] for k in ("what", "via", "from", "stance") if k in item}
                knowledge[item["who"]].append({**content, **source})
                if item["via"] == "unknown":
                    self._issue("check", "no_source", "原文没有交代此人怎么知道", item["id"], who=item["who"])
            elif kind == "event":
                found["events"].append({"who": item["who"], "what": item["what"], **source})
            elif kind == "name":
                found["names"].append({k: item[k] for k in ("who", "name", "op")} | source)
        self.summary = {
            "clean": not any(i["level"] == "conflict" for i in self.issues),
            "issues": self.issues,
            "pending": self.pending,
            "entities": self.entities,
            "holders": self.holders,
            "debts": list(self.debts.values()),
            "promises": [o for o in self.openings.values() if o["kind"] == "promise"],
            "threads": [o for o in self.openings.values() if o["kind"] == "thread"],
            "numbers": list(self.numbers.values()),
            "states": dict(profiles),
            "relations": dict(relations),
            "knowledge": dict(knowledge),
            **{k: found[k] for k in ("names", "events", "claims", "beliefs")},
        }

    def _issue(self, level: str, kind: str, message: str, *sources: str, **details: Any) -> None:
        self.issues.append(
            {"level": level, "kind": kind, "message": message, "sources": list(sources), **details}
        )

    def _hold(self, item: Json, source: Json) -> None:
        now = self.holders.get(item["item"])
        entry = {"holder": item["to"], "how": item["how"], **source}
        if now is not None:
            if item.get("past") or ("disputed" not in now and now["holder"] == item["to"]):
                return  # 追述早先的归属，或再次提到已知的归属
            expected = item.get("from")
            if now.get("disputed"):
                entry = {**entry, "holder": None, "disputed": [*now["disputed"], item["to"]]}
            elif expected is not None and now["holder"] is not None and expected != now["holder"]:
                self._issue(
                    *("conflict", "not_holder", "交出东西的人此前并没有拿着它"),
                    *(now["source"], item["id"]),
                    **{"item": item["item"], "recorded": now["holder"], "stated": expected},
                )
                entry = {**entry, "holder": None, "disputed": [now["holder"], item["to"]]}
        self.holders[item["item"]] = entry

    def _debt(self, item: Json, source: Json) -> None:
        """同一对人的欠款按币种分开记。没写数目的一笔影响两人之间的全部欠款。"""
        pair, amount = (item["who"], item["to"]), item["amount"]
        between = {key: debt for key, debt in self.debts.items() if key[:2] == pair}
        if amount is None and between:
            for debt in between.values():
                self._account(debt, True, item, source)
            return
        unit = None if amount is None else unit_of(item["unit"])
        # 先前没写数目、也就不知道币种的欠款，在这里得知币种
        debt = between.get((*pair, unit)) or self.debts.pop((*pair, None), None)
        opened = debt is not None
        if debt is None:
            debt = {"who": item["who"], "to": item["to"], "balance": 0, "entries": []}
        debt["unit"] = unit
        self.debts[(*pair, unit)] = debt
        self._account(debt, opened, item, source)

    def _account(self, debt: Json, opened: bool, item: Json, source: Json) -> None:
        """balance 为 None 表示余额算不出来，例如借了却没写数目。"""
        op, amount, balance = item["op"], item["amount"], debt["balance"]
        details = {k: debt[k] for k in ("who", "to", "unit")}
        entry = {"op": op, "amount": amount, **source}
        if op == "borrow":
            balance = None if balance is None or amount is None else balance + amount
        elif op == "clear":
            balance = 0
        elif op == "balance":
            if amount is None:
                balance = balance or None
            elif opened and balance is not None and balance != amount:
                self._issue(
                    *("conflict", "balance_mismatch", "原文报出的余额与逐笔推算不符"),
                    *([e["source"] for e in debt["entries"]] + [item["id"]]),
                    **{**details, "computed": balance, "stated": amount},
                )
                balance = None
            else:
                balance = amount
        elif not opened:
            self._issue("check", "no_loan", "还了钱，但没有找到当初欠下的记录", item["id"], **details)
            balance = None
        elif balance is None or amount is None:
            balance = None
        elif amount > balance:
            self._issue(
                *("conflict", "over_repaid", "还的比欠的多"),
                *([e["source"] for e in debt["entries"]] + [item["id"]]),
                **{**details, "owed": balance, "repaid": amount},
            )
            balance = None
        else:
            balance -= amount
        debt["balance"] = balance
        debt["entries"].append(entry)

    def _opening(self, item: Json, source: Json) -> None:
        op, ref = item["op"], item.get("ref")
        closing = {"kept", "broken", "dropped", "resolved"}
        entry = self.openings.get(ref) if ref else None
        if entry is None:
            content = {k: item[k] for k in ("who", "to", "what", "due") if k in item}
            status = op if op in closing else "open"
            entry = {"id": item["id"], "kind": item["kind"], **content, "status": status, "steps": []}
            self.openings[item["id"]] = entry
            if ref:
                self._issue("check", "ref_missing", "所指的承诺或线索不在有效候选中", item["id"], ref=ref)
        elif entry["status"] != "open":
            self._issue(
                *("conflict", "closed_twice", "已经了结的承诺或线索又有了变化"),
                *(entry["steps"][-1]["source"], item["id"]),
                **{"was": entry["status"], "now": op},
            )
        else:
            entry["status"] = op if op in closing else "open"
            if op == "changed":
                entry["what"] = item["what"]
                if "due" in item:
                    entry["due"] = item["due"]
        entry["steps"].append({"op": op, "what": item["what"], **source})

    def _number(self, item: Json, source: Json) -> None:
        key = (item["who"], item["measure"])
        now = self.numbers.get(key)
        entry = {k: item[k] for k in ("who", "measure", "value", "unit") if k in item} | source
        if now is not None and not same_value(now["value"], item["value"]):
            self._issue(
                *("check", "number_changed", "同一项数目前后不同，核对是变化还是矛盾"),
                *(now["source"], item["id"]),
                **{"who": item["who"], "measure": item["measure"], "values": [now["value"], item["value"]]},
            )
        if now is None or not item.get("past"):
            self.numbers[key] = entry
