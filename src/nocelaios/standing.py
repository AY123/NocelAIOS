"""各场现在的效力，由生效记录依次推出，不另外保存。

- 暂定：核验通过并已提交，后文可以使用。
- 定稿：真人确认过现在这一稿，以及它现在的依据。稿子或依据一变就退回暂定，要重新确认。
- 导入：接管时已有的正文，没有经过这里的核验。
- 暂停：前文改动影响到它，复核之前不能作依据，也不能确认。暂停与上面三种并存。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from .library import Library

Json = dict[str, Any]

IMPORTED, PROVISIONAL, FINAL = "imported", "provisional", "final"
STATUS = {IMPORTED: "导入", PROVISIONAL: "暂定", FINAL: "定稿"}

ACCEPT, TAKEOVER, WITHDRAW, KEEP, CONFIRM, SUSPECT = (
    *("accept", "takeover", "withdraw"),
    *("keep", "confirm", "suspect"),
)
KINDS = {
    **{ACCEPT: "生效", TAKEOVER: "接管", WITHDRAW: "撤回"},
    **{KEEP: "复核后保留", CONFIRM: "定稿", SUSPECT: "存疑暂停"},
}


@dataclass(frozen=True)
class Standing:
    """一场现在用哪一稿、依据是什么。commit 是最近一次定下它的记录。"""

    scene: str
    revision: str
    set: str | None  # 故事记忆的登记
    basis: str
    commit: str
    status: str
    causes: tuple[Json, ...] = ()  # 暂停的原因，空表示没有暂停
    suspicions: tuple[Json, ...] = ()  # 有人提出、程序判断不了的疑点，定下新依据后清除

    @property
    def paused(self) -> bool:
        return bool(self.causes)


def standings(library: Library, book: str) -> dict[str, Standing]:
    """每一场的现状。没有生效记录的书返回空。"""
    found: dict[str, Standing] = {}
    for entry in library.commits(book):
        found = after(found, entry)
    return found


def after(before: dict[str, Standing], entry: Json) -> dict[str, Standing]:
    """在已有的现状上接一条记录。"""
    found = dict(before)
    commit = entry.get("commit", "")
    status = IMPORTED if entry["kind"] == TAKEOVER else PROVISIONAL
    for part in entry.get("parts", ()):
        found[part["scene"]] = Standing(part["scene"], part["to"], part["set"], part["basis"], commit, status)
    if "undone" in entry:  # 改动撤回了，因它提出的疑点也就没有了
        for scene, now in found.items():
            left = tuple(s for s in now.suspicions if s.get("change") != entry["undone"])
            found[scene] = replace(now, suspicions=left)
    for part in entry.get("confirmed", ()):
        found[part["scene"]] = replace(found[part["scene"]], status=FINAL)
    for part in entry.get("suspected", ()):
        now = found[part["scene"]]
        found[part["scene"]] = replace(now, suspicions=(*now.suspicions, part["about"]))
    for scene, causes in entry.get("paused", {}).items():
        found[scene] = replace(found[scene], causes=tuple(causes))
    for scene in entry.get("released", ()):
        found[scene] = replace(found[scene], causes=())
    return found


def paused(library: Library, book: str) -> dict[str, tuple[Json, ...]]:
    """暂停中的场和原因。"""
    return {s.scene: s.causes for s in standings(library, book).values() if s.paused}
