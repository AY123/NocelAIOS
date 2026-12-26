"""写作交接：按人物和时点编制受限材料，并能判断旧交接还能不能用。

用于人物推演与知情核验。掌握全局的主创另用 N03 的上下文包。

一次编制得到三份分开的材料：
- direct：当前视角能看到的原文，按原序。
- writing：同一范围，分成前因和最近一段。
- audit：后台核验记录，含来源、取舍依据和待核项，不进入人物材料。

前两份只含目标、已确认身份和原文，不含编号、可见名单、版本，也不提示有内容被省略。
交接编号由全部依据算出：依据相同则编号相同，任何一项变化都会得到另一个编号。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import AmbiguousQuote, CrossBook, InvalidInput, NocelError, NotFound, QuoteNotFound, StaleSource
from .library import CARRIED, UNLABELLED, Library, Record, Revision, SceneInfo
from .text import canonical, check_text, digest, locate

RULES = "n01-1"

EXCLUDED_BY_RULE = ("其他修订", "未采纳的方案和猜测", "预标注的动作标签", "所选时点之后的原文")

_REF = {"book", "scene", "revision"}


@dataclass(frozen=True)
class Request:
    """选择书、场、时点、视角与目标。

    scenes 是取材的场，最后一场就是当前时点。through 为真时只给一场，取从全书开头到它的全部场。
    until 把时点进一步限定到最后一场的某条记录（含该条）。
    speakers、identities 是单独提供的可信依据，annotations 是只供查证的预标注。
    """

    book: str
    scenes: tuple[str, ...]
    viewpoint: str
    goal: str
    through: bool = False
    until: str | None = None
    next_scene: str | None = None
    speakers: tuple[Mapping[str, Any], ...] = field(default=())
    identities: tuple[Mapping[str, Any], ...] = field(default=())
    annotations: tuple[Mapping[str, Any], ...] = field(default=())

    def __post_init__(self) -> None:
        if isinstance(self.scenes, str):
            raise InvalidInput("scenes 须为场编号列表")
        object.__setattr__(self, "scenes", tuple(self.scenes))
        for name in ("speakers", "identities", "annotations"):
            # 与入库后再读出的形式一致，才能逐项比较
            object.__setattr__(self, name, tuple(json.loads(canonical(list(getattr(self, name))))))
        check_text(self.goal, "目标")
        if not self.scenes or len(set(self.scenes)) != len(self.scenes):
            raise InvalidInput("须选择至少一场，且不能重复")
        if self.through and len(self.scenes) != 1:
            raise InvalidInput("从开头取材时只指定当前所在的一场")

    def as_dict(self) -> dict[str, Any]:
        return {
            "book": self.book,
            "scenes": list(self.scenes),
            "through": self.through,
            "until": self.until,
            "viewpoint": self.viewpoint,
            "goal": self.goal,
            "next_scene": self.next_scene,
            "speakers": [dict(x) for x in self.speakers],
            "identities": [dict(x) for x in self.identities],
            "annotations": [dict(x) for x in self.annotations],
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> Request:
        return cls(**value)


@dataclass(frozen=True)
class Handoff:
    id: str
    binding: dict[str, Any]
    direct: dict[str, Any]
    writing: dict[str, Any]
    audit: dict[str, Any]

    @property
    def request(self) -> Request:
        return Request.from_dict(self.binding["request"])


@dataclass(frozen=True)
class _Source:
    info: SceneInfo
    revision: Revision
    records: tuple[Record, ...]  # 时点之内的记录
    later: tuple[Record, ...]


# ---- 编制 ----


def compile_handoff(library: Library, request: Request) -> Handoff:
    """编制并保存。相同依据重复编制得到同一份，不新增修订。"""
    with library.transaction():
        handoff = build(library, request)
        library.save_handoff(handoff.id, request.book, canonical(_payload(handoff)))
    return handoff


def build(library: Library, request: Request) -> Handoff:
    """只计算，不保存。"""
    with library.transaction(write=False):
        sources = _sources(library, request)
        if not library.knows_viewer(request.book, request.viewpoint):
            raise NotFound(
                "书中没有任何记录标注过这个视角，请核对编号",
                viewpoint=request.viewpoint,
                known=library.viewers(request.book),
            )
    viewer = request.viewpoint
    current = {s.info.id: s for s in sources}
    pending: list[dict[str, Any]] = []

    visible = [(s, [r for r in s.records if viewer in r.visible_to]) for s in sources]
    visible = [(s, records) for s, records in visible if records]
    originals = [[s.revision.text_of(r) for r in records] for s, records in visible]
    selected = [
        {**_ref(s, r), "scene_span": [r.start, r.end], "direct_index": [i, j]}
        for i, (s, records) in enumerate(visible)
        for j, r in enumerate(records)
    ]
    if not originals:
        pending.append({"kind": "nothing_visible", "message": "所选范围内没有该视角可见的原文"})

    identities, identity_audit = _identities(request, current, pending)
    head: dict[str, Any] = {"goal": request.goal}
    if identities:
        head["identities"] = identities
    direct = {**head, "originals": originals}
    writing = {**head, "earlier": [], "latest": None}
    if originals:
        earlier = [*originals[:-1], originals[-1][:-1]]
        writing.update(earlier=[group for group in earlier if group], latest=originals[-1][-1])

    omitted = []
    for s in sources:
        hidden = [r for r in s.records if viewer not in r.visible_to]
        omitted += [
            {**_ref(s, r), "reason": "unlabelled" if r.label == UNLABELLED else "not_visible"} for r in hidden
        ]
        omitted += [{**_ref(s, r), "reason": "after_time_point"} for r in s.later]
        for kind, records, message in (
            (
                "visibility_unlabelled",
                [r.id for r in hidden if r.label == UNLABELLED],
                "这些原文还没有标注该视角是否知情，暂不提供",
            ),
            (
                "visibility_carried",
                [r.id for r in s.records if r.label == CARRIED],
                "这些可见范围沿用自上一修订，本场文字已改，须复核谁能知道",
            ),
        ):
            if records:
                where = {"scene": s.info.id, "revision": s.revision.id, "records": records}
                pending.append({"kind": kind, "message": message, **where})

    binding = {
        "rules": RULES,
        "request": request.as_dict(),
        "sources": [
            {
                "chapter": s.info.chapter,
                "scene": s.info.id,
                "revision": s.revision.id,
                "digest": s.revision.digest,
            }
            for s in sources
        ],
        "outputs": {"direct": digest(direct), "writing": digest(writing)},
    }
    audit = {
        "book": request.book,
        "viewpoint": viewer,
        "next_scene": request.next_scene,
        "sources": binding["sources"],
        "selected": selected,
        "latest": selected[-1] if selected else None,
        "omitted": omitted,
        "excluded_by_rule": list(EXCLUDED_BY_RULE),
        "identities": identity_audit,
        "annotations": _annotations(request, current, pending),
        "pending": pending,
    }
    return Handoff("h-" + digest(binding)[:32], binding, direct, writing, audit)


def _sources(library: Library, request: Request) -> list[_Source]:
    ordered = library.scenes(request.book)
    known = {info.id for info in ordered}
    missing = [scene for scene in request.scenes if scene not in known]
    if missing:
        raise NotFound("场不存在", book=request.book, scenes=missing)
    if request.through:
        last = next(i for i, info in enumerate(ordered) if info.id == request.scenes[0])
        chosen = ordered[: last + 1]
    else:
        chosen = [info for info in ordered if info.id in set(request.scenes)]
    inactive = [info.id for info in chosen if info.active is None]
    if inactive:
        raise NotFound("这些场还没有当前修订", book=request.book, scenes=inactive)
    sources = []
    for info in chosen:
        revision = library.revision(info.book, info.id, info.active)
        records = revision.records
        cut = len(records)
        if request.until is not None and info is chosen[-1]:
            found = revision.record(request.until)
            if found is None:
                raise NotFound("时点所指的记录不在当前修订中", scene=info.id, record=request.until)
            cut = records.index(found) + 1
        sources.append(_Source(info, revision, records[:cut], records[cut:]))
    return sources


def _ref(source: _Source, record: Record) -> dict[str, Any]:
    return {
        "book": source.info.book,
        "chapter": source.info.chapter,
        "scene": source.info.id,
        "revision": source.revision.id,
        "record": record.id,
        "span": [0, record.end - record.start],
        "visible_to": sorted(record.visible_to),
    }


# ---- 单独提供的依据 ----


def _fields(value: Any, what: str, required: set[str], optional: set[str], book: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise InvalidInput(f"{what}须为对象")
    missing, unknown = sorted(required - set(value)), sorted(set(value) - required - optional)
    if missing or unknown:
        raise InvalidInput(f"{what}的字段不符合格式", missing=missing, unknown=unknown)
    wrong = sorted(k for k in set(value) - {"span", "visible_to", "source"} if not isinstance(value[k], str))
    if wrong:
        raise InvalidInput(f"{what}的字段须为文字", fields=wrong)
    if value["book"] != book:
        raise CrossBook(f"{what}属于另一本书，不能引用", expected=book, found=value["book"])
    return dict(value)


def _stale(item: Mapping[str, Any], current: Mapping[str, _Source]) -> str | None:
    source = current.get(item["scene"])
    if source is None:
        return "out_of_scope"
    return None if source.revision.id == item["revision"] else "stale"


def _identities(
    request: Request, current: Mapping[str, _Source], pending: list[dict[str, Any]]
) -> tuple[list[str], list[dict[str, Any]]]:
    """身份只来自明确提供的记录。没有提供、已过期或没有来源时都不补。"""
    used, audit = [], []
    for raw in request.identities:
        item = _fields(
            raw, "身份记录", _REF | {"character", "text", "source", "visible_to"}, set(), request.book
        )
        check_text(item["text"], "身份")
        if not isinstance(item["visible_to"], (list, tuple)):
            raise InvalidInput("身份记录的 visible_to 须为编号列表")
        status = _stale(item, current)
        if status is None and not str(item["source"] or "").strip():
            status = "no_source"
        if status is not None:
            pending.append(
                {"kind": f"identity_{status}", "message": "身份依据无效，未采用", "identity": item}
            )
        elif request.viewpoint not in item["visible_to"]:
            status = "not_visible"
        else:
            status = "used"
            used.append(item["text"])
        audit.append({**item, "status": status})
    return used, audit


def _speakers(request: Request) -> dict[tuple[str, str, str], str]:
    known: dict[tuple[str, str, str], str] = {}
    for raw in request.speakers:
        item = _fields(raw, "说话人记录", _REF | {"record", "speaker"}, {"source"}, request.book)
        key = (item["scene"], item["revision"], item["record"])
        if known.setdefault(key, item["speaker"]) != item["speaker"]:
            raise InvalidInput(
                "同一条记录给出了不同的说话人", record=item["record"], revision=item["revision"]
            )
    return known


def _annotations(
    request: Request, current: Mapping[str, _Source], pending: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """核对预标注的位置和归属。位置匹配只证明这句话出现过，动作标签一律视为未核实。"""
    speakers = _speakers(request)
    results = []
    for raw in request.annotations:
        item = _fields(raw, "预标注", _REF | {"record", "quote"}, {"span", "actor", "action"}, request.book)
        result: dict[str, Any] = {
            **item,
            "span": None,
            "status": _stale(item, current) or "located",
            "attribution": None,
            "action_verified": False,
        }
        if result["status"] == "stale":
            result["active_revision"] = current[item["scene"]].revision.id
        if result["status"] == "located":
            source = current[item["scene"]]
            record = source.revision.record(item["record"])
            if record is None:
                result["status"] = "record_missing"
            elif record in source.later:
                result["status"] = "out_of_scope"
            else:
                result["visible_to_viewpoint"] = request.viewpoint in record.visible_to
                try:
                    span = _span(item.get("span"))
                    result["span"] = list(locate(source.revision.text_of(record), item["quote"], span))
                except QuoteNotFound:
                    result["status"] = "quote_not_found"
                except AmbiguousQuote as error:
                    result["status"] = "ambiguous"
                    result["candidates"] = error.details["spans"]
        if item.get("actor") is not None:
            speaker = speakers.get((item["scene"], item["revision"], item["record"]))
            if result["status"] != "located" or speaker is None:
                result["attribution"] = "pending"
            else:
                result["attribution"] = "matches" if speaker == item["actor"] else "mismatch"
        problem = _ANNOTATION_PROBLEMS.get(result["status"]) or _ATTRIBUTION_PROBLEMS.get(
            result["attribution"]
        )
        if problem:
            pending.append(
                {
                    "kind": "annotation",
                    "message": problem,
                    **{k: item[k] for k in ("scene", "revision", "record", "quote")},
                }
            )
        results.append(result)
    return results


def _span(value: Any) -> tuple[int, int] | None:
    if value is None:
        return None
    if not isinstance(value, list) or len(value) != 2 or not all(type(x) is int for x in value):
        raise InvalidInput("span 须为两个整数，表示记录内的起止位置", span=value)
    return value[0], value[1]


_ANNOTATION_PROBLEMS = {
    "stale": "标注绑定的修订不是当前修订，依据失效",
    "out_of_scope": "标注所在位置不在本次取材范围",
    "record_missing": "当前修订没有这条记录，依据不足",
    "quote_not_found": "当前记录没有这句原文，依据不足",
    "ambiguous": "引文出现多次且没有给出位置",
}
_ATTRIBUTION_PROBLEMS = {
    "pending": "没有可信的说话人记录，归属待核",
    "mismatch": "说话人与标注不符，不能归给所标人物",
}


# ---- 重查 ----


def load(library: Library, handoff_id: str) -> Handoff:
    """读取历史交接。读取不代表还能用于当前写作。"""
    value = json.loads(library.load_handoff(handoff_id))
    return Handoff(handoff_id, **value)


def check_handoff(library: Library, handoff_id: str, request: Request | None = None) -> dict[str, Any]:
    """按当前状态重算依据，逐项说明旧交接为什么不能用。

    给出 request 时，还核对这份交接是不是为它编制的。
    """
    with library.transaction(write=False):
        old = load(library, handoff_id)
        wanted = request or old.request
        reasons: list[dict[str, Any]] = []
        before = old.request.as_dict()
        for name, value in wanted.as_dict().items():
            if value != before[name]:
                reasons.append(
                    {"kind": f"{name}_differs", "message": f"交接的{_REQUEST_NAMES[name]}与本次要求不同"}
                )
        if old.binding["rules"] != RULES:
            reasons.append({"kind": "rules_changed", "message": "编制规则已更新"})
        rebuilt: Handoff | None = None
        try:
            rebuilt = build(library, wanted)
        except NocelError as error:
            reasons.append({"kind": "cannot_rebuild", **error.as_dict()})
        if wanted.book == old.binding["request"]["book"]:
            reasons += _source_changes(library, old, rebuilt, wanted.viewpoint)
        if rebuilt is not None and rebuilt.id != old.id and not reasons:
            reasons.append({"kind": "binding_changed", "message": "依据已变化"})
    return {
        "handoff": old.id,
        "usable": not reasons,
        "reasons": reasons,
        "replacement": rebuilt.id if rebuilt is not None and rebuilt.id != old.id else None,
    }


def require_usable(library: Library, handoff_id: str, request: Request | None = None) -> Handoff:
    """写作前的唯一取用入口。过期或不匹配时拒绝。"""
    with library.transaction(write=False):
        result = check_handoff(library, handoff_id, request)
        if not result["usable"]:
            raise StaleSource("交接不能用于当前写作", handoff=handoff_id, reasons=result["reasons"])
        return load(library, handoff_id)


_REQUEST_NAMES = {
    "book": "书",
    "scenes": "取材场",
    "through": "取材方式",
    "until": "时点",
    "viewpoint": "视角",
    "goal": "目标",
    "next_scene": "下一场",
    "speakers": "说话人依据",
    "identities": "身份依据",
    "annotations": "预标注",
}


def _source_changes(
    library: Library, old: Handoff, rebuilt: Handoff | None, viewpoint: str
) -> list[dict[str, Any]]:
    """比较取材的场。改动发生在视角看不见的地方时同样算过期，并在后台注明。"""
    before = {s["scene"]: s for s in old.binding["sources"]}
    book = old.binding["request"]["book"]
    if rebuilt is not None:
        after = {s["scene"]: s for s in rebuilt.binding["sources"]}
    else:
        after = {}
        for info in library.scenes(book):
            if info.id in before and info.active is not None:
                revision = library.revision(book, info.id, info.active)
                after[info.id] = {"chapter": info.chapter, "revision": revision.id, "digest": revision.digest}
    changes: list[dict[str, Any]] = []
    for scene, source in after.items():
        if scene not in before:
            changes.append({"kind": "scene_added", "message": "取材范围多出一场", "scene": scene})
        elif source["revision"] != before[scene]["revision"]:
            changes.append(
                {
                    "kind": "revision_changed",
                    "message": "来源已变",
                    "scene": scene,
                    "from": before[scene]["revision"],
                    "to": source["revision"],
                    "records": _record_changes(
                        library.revision(book, scene, before[scene]["revision"]),
                        library.revision(book, scene, source["revision"]),
                        viewpoint,
                    ),
                }
            )
    for scene in before:
        if scene not in after:
            changes.append({"kind": "scene_removed", "message": "取材范围少了一场", "scene": scene})
    return changes


def _record_changes(before: Revision, after: Revision, viewpoint: str) -> list[dict[str, Any]]:
    def view(revision: Revision) -> dict[str, tuple[str, frozenset[str]]]:
        return {r.id: (revision.text_of(r), r.visible_to) for r in revision.records}

    old, new = view(before), view(after)
    changes = []
    for record in [*old, *(r for r in new if r not in old)]:
        if old.get(record) == new.get(record):
            continue
        change = "added" if record not in old else "removed" if record not in new else "changed"
        seen = any(viewpoint in side[record][1] for side in (old, new) if record in side)
        changes.append({"record": record, "change": change, "visible_to_viewpoint": seen})
    return changes


# ---- 输出 ----


def _payload(handoff: Handoff) -> dict[str, Any]:
    return {
        "binding": handoff.binding,
        "direct": handoff.direct,
        "writing": handoff.writing,
        "audit": handoff.audit,
    }


def render(material: Mapping[str, Any]) -> str:
    """把 direct 或 writing 排成可直接阅读的文字。"""

    def block(title: str, groups: Sequence[Sequence[str]]) -> list[str]:
        return [f"【{title}】", "\n\n".join("\n".join(group) for group in groups)] if groups else []

    lines = ["【目标】", material["goal"]]
    if material.get("identities"):
        lines += ["【已确认身份】", *material["identities"]]
    lines += block("原文", material.get("originals", []))
    lines += block("前因原文", material.get("earlier", []))
    if material.get("latest"):
        lines += ["【最近一段原文】", material["latest"]]
    return "\n".join(lines) + "\n"


def write_outputs(handoff: Handoff, directory: Path) -> Path:
    """人物材料与后台记录分在两个目录，做人物推演时只交出 character 目录。"""
    contents = {
        "character/direct.json": json.dumps(handoff.direct, ensure_ascii=False, indent=2) + "\n",
        "character/direct.txt": render(handoff.direct),
        "character/handoff.json": json.dumps(handoff.writing, ensure_ascii=False, indent=2) + "\n",
        "character/handoff.txt": render(handoff.writing),
        "backstage/audit.json": json.dumps(
            {"handoff": handoff.id, "binding": handoff.binding, **handoff.audit}, ensure_ascii=False, indent=2
        )
        + "\n",
    }
    for name, content in contents.items():
        path = directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return directory
