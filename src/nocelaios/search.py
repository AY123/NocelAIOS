"""在截至某一时点的原文里查找。

后文在载入时就已排除，不参与查找、排序和计数，因此改动后文不会影响历史时点的结果。
按普通包含匹配，两个字的人名也能查到。不认识同义说法，需要由提问者一并给出。
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Any

from .errors import InvalidInput, NotFound
from .library import Library, Record, Revision, SceneInfo
from .text import tokens

Json = dict[str, Any]
Group = Sequence[str]  # 同一个人或同一件事的几种叫法，出现任何一种都算

NEAR = 300  # 两个词相隔这么多字以内，视为说的是同一处


@dataclass(frozen=True)
class Place:
    """一段原文。index 是它在可见前文中的顺序。"""

    index: int
    at: str
    info: SceneInfo
    record: Record
    text: str
    size: int


@dataclass
class Passages:
    """截至某一时点的全部原文，按先后排列。"""

    places: list[Place] = field(default_factory=list)
    revisions: dict[str, Revision] = field(default_factory=dict)
    inactive: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.by_at = {p.at: p for p in self.places}
        self.spans: dict[str, tuple[int, int]] = {}
        for p in self.places:
            self.spans[p.info.id] = (self.spans.get(p.info.id, (p.index,))[0], p.index + 1)
        # 每段在全文中的起点，用来量两段相隔多少字
        self.offsets = [0, *accumulate(len(p.text) for p in self.places)]

    def find(self, group: Group) -> list[int]:
        return [p.index for p in self.places if any(term in p.text for term in group)]

    def rank(self, groups: Iterable[Group]) -> list[tuple[float, int]]:
        """按相关程度给段落排序。越少见的词分量越重，几个词离得越近分数越高。

        只在同一场里计算远近，不把上一场的结尾和下一场的开头当成一处。
        """
        found = [hits for hits in (self.find(g) for g in groups) if hits]
        weights = [math.log(1 + len(self.places) / len(hits)) for hits in found]
        scored = []
        for index in sorted({i for hits in found for i in hits}):
            low, high = self.spans[self.places[index].info.id]
            score = 0.0
            for hits, weight in zip(found, weights, strict=True):
                spot = bisect_left(hits, index)
                around = [i for i in hits[max(0, spot - 1) : spot + 1] if low <= i < high]
                if around:
                    score += weight * math.exp(-min(self._gap(index, i) for i in around) / NEAR)
            scored.append((score, index))
        return sorted(scored, key=lambda s: (-s[0], -s[1]))

    def _gap(self, a: int, b: int) -> int:
        """两段之间隔了多少字，同一段为零。"""
        a, b = sorted((a, b))
        return 0 if a == b else self.offsets[b] - self.offsets[a + 1]

    def window(self, index: int, characters: int) -> range:
        """以一段为中心，在同一场内向前后扩展到大约这么多字。前文先补，便于看清来由。"""
        low, high = index, index + 1
        first, last = self.spans[self.places[index].info.id]
        while low > first or high < last:
            size = self.offsets[high] - self.offsets[low]
            before = self.offsets[low] - self.offsets[low - 1] if low > first else None
            after = self.offsets[high + 1] - self.offsets[high] if high < last else None
            grown = False
            if before is not None and size + before <= characters:
                low, size, grown = low - 1, size + before, True
            if after is not None and size + after <= characters:
                high, grown = high + 1, True
            if not grown:
                break
        return range(low, high)

    def scene(self, index: int) -> range:
        return range(*self.spans[self.places[index].info.id])

    def chapters(self) -> list[int]:
        return sorted({p.info.chapter for p in self.places})

    def before(self, chapter: int) -> int:
        """这一章之前共有多少段。"""
        return bisect_right([p.info.chapter for p in self.places], chapter - 1)


def passages(library: Library, book: str, through: str | None, until: str | None = None) -> Passages:
    """载入从全书开头到 through（含）的当前修订。through 为空表示前面还没有正文。"""
    if through is None:
        if until is not None:
            raise InvalidInput("指定记录时须同时指定所在的场")
        return Passages()
    places: list[Place] = []
    revisions: dict[str, Revision] = {}
    inactive = []
    limit = library.scene(book, through)
    for info in library.scenes(book):
        if (info.chapter, info.ordinal) > (limit.chapter, limit.ordinal):
            break
        if info.active is None:
            inactive.append(info.id)
            continue
        revision = library.revision(book, info.id, info.active)
        records = revision.records
        if info.id == through and until is not None:
            last = revision.record(until)
            if last is None:
                raise NotFound("时点所指的记录不在当前修订中", scene=through, record=until)
            records = records[: records.index(last) + 1]
        revisions[info.id] = revision
        for record in records:
            text = revision.text_of(record)
            places.append(
                Place(len(places), f"{info.id}/{record.id}", info, record, text, tokens(text + "\n"))
            )
    return Passages(places, revisions, inactive)
