"""人物推演的材料：一个人在某一刻看得到、听得到、记得住的事。

- 先按可见范围取原文，再在其中查找和排序。看不到的段落不参与查找，也不提示有内容被省略。
- 情况、关系和知情取自故事记忆，出处有一处此人看不到就不带。相信的事一律写成“你认为”，不说破对错。
- 主创写的“此刻”和“自述”会对照计划里还瞒着此人的事，写到了就拒绝。
- 没有登记过的秘密查不出来，由主创自己负责。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from . import context, memory
from . import plan as plans
from .errors import InvalidInput
from .library import Library
from .search import Passages, passages
from .standing import paused
from .text import tokens

Json = dict[str, Any]

ROOM = 30_000  # 一次推演最多带这么多经历
RECENT = 8_000  # 其中先给最近的
MIND = 6_000  # 知道和相信的事最多带这么多，先给最近的
SPAN = 600
SECTIONS = ("怎么做", "为什么", "代价", "什么会让你改主意", "怎么说")

_ASPECTS = ("身份", "处境", "目标", "底线", "性格", "身体", "声口")
_STANCE = {"knows": "你知道", "believes": "你认为", "doubts": "你怀疑"}


def material(library: Library, package: context.Package, ask: Mapping[str, Any]) -> str:
    """编制交给这个人的全部文字。依据不足或写到了他不该知道的事时拒绝。"""
    request, who = package.request, ask["who"]
    with library.transaction(write=False):
        everything = passages(library, request.book, request.through, request.until)
        story = None
        if request.memory and request.through and library.memory_sets(request.book):
            scope = {"through": request.through, "until": request.until}
            story = memory.history(library, request.book, **scope)[1]
        _guard(library, package, ask)
        unknown = [at for at in ask.get("without", ()) if at not in everything.by_at]
        if unknown:
            raise InvalidInput("没听说 所指的段落不在前文里", at=unknown)
        seen = _visible(everything, who, ask.get("without", ()), paused(library, request.book))
        registered = story is not None and who in story.entities
        if not seen.places:
            if registered or library.knows_viewer(request.book, who):
                raise InvalidInput("前文没有一段标注过此人看得到，推演没有依据，请先标注可见范围", who=who)
            if not ask.get("self"):
                raise InvalidInput("这个编号没有任何记录。第一次登场的人须写自述", who=who)
        elif ask.get("self"):
            raise InvalidInput("此人已有记录，不用另写自述", who=who)
        names = _names(story, seen)
        lines = ["# 你是谁", "", f"你是{names.get(who) or _called(package, who)}。"]
        if ask.get("self"):
            lines.append(ask["self"])
        lines += _mind(story, seen, who, names) if registered else []
        lived = _lived(seen, _groups(package, names, who, ask["now"]))
        if lived:
            lines += ["", "# 你经历过的事", "", "下面是你还记得的一些事，先后有序。", "", *lived]
        lines += ["", "# 此刻", "", ask["now"]]
    return "\n".join([memory.guide("rehearse"), *lines]) + "\n"


def check_reply(text: str) -> None:
    """五项都要有内容。做法可以和别的推演相同，但理由和代价不能空着。

    用自己的口气回答时，常把标题里的“你”写成“我”，也照收。
    """
    found, name = {}, None
    for line in text.replace("【什么会让我改主意】", "【什么会让你改主意】").splitlines():
        head = next((s for s in SECTIONS if line.strip().startswith(f"【{s}】")), None)
        if head:
            name, line = head, line.strip()[len(head) + 2 :]
        if name:
            found[name] = found.get(name, "") + line.strip()
    missing = [s for s in SECTIONS if not found.get(s)]
    if missing:
        raise InvalidInput("推演没有写全", fields=missing)


def _guard(library: Library, package: context.Package, ask: Mapping[str, Any]) -> None:
    """计划里写明还瞒着此人的事，不能写进他眼前的情形。"""
    request = package.request
    chosen = plans.current(library, request.book, request.through, request.until)
    given = f"{ask['now']}\n{ask.get('self', '')}"
    for item in chosen.items.values() if chosen else ():
        hide = item.get("hide")
        if hide is None or item["status"] == plans.DROPPED or ask["who"] not in hide["from"]:
            continue
        if package.payload["chapter"] < hide["until"] and plans.matches(hide["terms"], given):
            raise InvalidInput(f"写到了此人还不能知道的事（{item['id']}），请改写", who=ask["who"])


def _visible(everything: Passages, who: str, without: Any, held: Any) -> Passages:
    """此人看得到的段落。正在复核的场内容可能要改，先不当作他的经历。"""
    kept = [p for p in everything.places if who in p.record.visible_to]
    kept = [p for p in kept if p.at not in without and p.info.id not in held]
    return Passages([replace(p, index=i) for i, p in enumerate(kept)])


def _names(story: memory.Story | None, seen: Passages) -> dict[str, str]:
    """此人看得到的原文里出现过的称呼。只有读者知道的身份和化名不会带出。"""
    text = "\n".join(p.text for p in seen.places)
    found: dict[str, str] = {}
    for entity in story.entities.values() if story else ():
        name = next((n["name"] for n in entity["names"] if n["name"] in text), None)
        if name:
            found[entity["id"]] = name
    return found


def _called(package: context.Package, who: str) -> str:
    """请求里给没有登记过的人写的称呼。"""
    given = [i for i in (*package.request.cast, *package.request.focus) if isinstance(i, dict)]
    return next((i["names"][0] for i in given if i["id"] == who), who)


def _mind(story: memory.Story, seen: Passages, who: str, names: Mapping[str, str]) -> list[str]:
    sources = {i["id"]: i for i in story.items}

    def known(entry: Json) -> bool:
        return all(e["at"] in seen.by_at for e in sources[entry["source"]]["evidence"])

    facts, lines = story.summary, []
    states = facts["states"].get(who, {})
    lines += [f"- {a}：{states[a]['value']}" for a in _ASPECTS if a in states and known(states[a])]
    for pair, steps in facts["relations"].items():
        owner, _, to = pair.partition("→")
        if owner == who and to in names and known(steps[-1]):
            lines.append(f"- 你对{names[to]}：{steps[-1]['value']}")
    told, room = [], MIND
    for fact in reversed(facts["knowledge"].get(who, [])):
        line = f"- {_STANCE[fact['stance']]}：{fact['what']}"
        room -= tokens(line)
        if room < 0:
            break
        told += [line] if known(fact) else []
    lines += reversed(told)
    return ["", *lines] if lines else []


def _groups(package: context.Package, names: Mapping[str, str], who: str, now: str) -> list[list[str]]:
    """按眼前提到的人和本章的人查旧事，不用主创另列的检索词，那里可能写着秘密。"""
    cast = [i if isinstance(i, str) else i["id"] for i in package.request.cast]
    wanted = [n for i, n in names.items() if i != who and (i in cast or n in now)]
    return [[name] for name in wanted]


def _lived(seen: Passages, groups: list[list[str]]) -> list[str]:
    """先给最近的，再给和眼前的人有关的。全部放得下就都给。"""
    chosen: set[int] = set()
    room = ROOM

    def take(indexes: Any, limit: int) -> int:
        fresh = [i for i in indexes if i not in chosen]
        cost = sum(seen.places[i].size for i in fresh)
        if cost > limit:
            return 0
        chosen.update(fresh)
        return cost

    if sum(p.size for p in seen.places) <= ROOM:
        chosen = {p.index for p in seen.places}
    else:
        left = RECENT
        for place in reversed(seen.places):
            cost = take([place.index], left)
            if not cost:
                break
            left -= cost
        room -= RECENT - left
        for _, index in seen.rank(groups):
            room -= take(seen.window(index, SPAN), room)
    blocks: list[list[str]] = []
    previous = None
    for index in sorted(chosen):
        place = seen.places[index]
        if previous is None or index != previous.index + 1 or place.info.id != previous.info.id:
            blocks.append([])
        blocks[-1].append(place.text)
        previous = place
    return ["\n\n……\n\n".join("\n".join(block) for block in blocks)] if blocks else []
