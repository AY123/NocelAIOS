"""用合成长卷检验书稿库：容量、三次强制中断、原句定位、秘密隔离、改稿失效和截点隔离。"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from ..errors import Conflict, NocelError, StaleSource
from ..library import READER, Library
from ..materials import Request, build, compile_handoff, require_usable
from ..text import paragraphs
from .longform import BOOK, count_characters, read_chapters, read_json

Json = dict[str, Any]


def scene_id(chapter: int) -> str:
    return f"c{chapter:04d}"


def ingest(
    directory: Path, library: Library, planted: Mapping[int, Sequence[str]] | None = None
) -> Iterator[tuple[int, bool]]:
    """逐章入库。每章一次提交，重跑时跳过已入库的章。planted 是另外接在各章末尾的几段。"""
    labels = read_json(directory / "hidden" / "labels.json")
    for number, text in read_chapters(directory).items():
        extra = (planted or {}).get(number, ())
        text += "".join(f"　　{line}\n" for line in extra)
        marks = [*labels[str(number)], *([READER] for _ in extra)]
        saved = library.save_text(BOOK, scene_id(number), text, chapter=number, labels=marks, activate=True)
        yield number, bool(saved["created"])


def _ingest_until(directory: Path, database: Path, stop_after: int | None) -> int:
    """在另一个进程中入库。到达指定章数后直接杀掉进程，不给它收尾的机会。"""
    root = str(Path(__file__).resolve().parents[2])
    environment = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(filter(None, [root, os.environ.get("PYTHONPATH")])),
    }
    command = [sys.executable, "-m", "nocelaios", "--db", str(database), "bench", "ingest", str(directory)]
    seen = 0
    with subprocess.Popen(command, stdout=subprocess.PIPE, text=True, env=environment) as process:
        assert process.stdout is not None
        for _ in process.stdout:
            seen += 1
            if stop_after is not None and seen >= stop_after:
                process.kill()
                break
        process.stdout.close()
        code = process.wait()
    if stop_after is None and code != 0:
        raise RuntimeError(f"入库进程异常退出，代码 {code}")
    return seen


def exercise(directory: Path, workspace: Path) -> Json:
    """在新的书稿库上完整走一遍，返回逐项结果和实测耗时。"""
    database = workspace / "capacity.sqlite"
    if database.exists():
        raise Conflict("书稿库已存在，不覆盖", path=str(database))
    chapters = read_chapters(directory)
    total = len(chapters)
    checks: list[Json] = []
    timings: Json = {}

    def check(name: str, passed: bool, detail: Any) -> None:
        checks.append({"name": name, "passed": bool(passed), "detail": detail})

    def timed(name: str, action: Callable[[], Any]) -> Any:
        started = time.perf_counter()
        result = action()
        timings[name] = round(time.perf_counter() - started, 3)
        return result

    Library.create(database).close()
    stops = sorted({max(1, total // 50), total // 2, total - 2})
    survived = []
    for stop in stops:
        _ingest_until(directory, database, stop)
        with Library.open(database) as library:
            state = library.verify()
            stored = library.scenes(BOOK)
            whole = all(library.revision(BOOK, s.id).text == chapters[s.chapter] for s in stored)
            survived.append({"stop": stop, "chapters": len(stored), "intact": state["ok"] and whole})
    check(
        "开头、中段、末尾各强制中断一次，已入库的章都完整",
        all(s["intact"] and s["chapters"] >= s["stop"] for s in survived),
        survived,
    )
    timed("恢复并补完入库", lambda: _ingest_until(directory, database, None))

    with Library.open(database) as library:
        stored = library.scenes(BOOK)
        single = all(len(library.history(BOOK, s.id)["revisions"]) == 1 for s in stored)
        check(
            "恢复后没有缺章或重复入库", [s.chapter for s in stored] == list(chapters) and single, len(stored)
        )
        same = [s.chapter for s in stored if library.revision(BOOK, s.id).text != chapters[s.chapter]]
        check("全部章节与原文件逐字一致", not same, {"different": same})
        again = [n for n, created in ingest(directory, library) if created]
        check("重复入库不产生新修订", not again, {"created": again})
        integrity = timed("全库完整性检查", library.verify)
        check("内容标识与数据库自检通过", integrity["ok"], integrity["problems"])
        _evidence(directory, library, check, timed)
        _isolation(directory, library, chapters, check, timed)
        _revision(library, total, check, timed)
        _prefix(directory, library, total, check)

    return {
        "passed": all(c["passed"] for c in checks),
        "chapters": total,
        "characters": sum(count_characters(t) for t in chapters.values()),
        "database_bytes": database.stat().st_size,
        "seconds": timings,
        "checks": checks,
    }


def _evidence(
    directory: Path, library: Library, check: Callable[..., None], timed: Callable[..., Any]
) -> None:
    """每条答案依据都能在全书中唯一定位到正确的章。"""
    answers = read_json(directory / "hidden" / "answers.json")
    wanted = {(e["quote"], e["chapter"]) for a in answers for e in a["evidence"]}

    def search() -> list[str]:
        return [q for q, chapter in wanted if [h["chapter"] for h in library.find(BOOK, q)] != [chapter]]

    missed = timed(f"全书逐字查找 {len(wanted)} 句", search)
    check("全部依据原句可唯一定位", not missed, {"quotes": len(wanted), "missed": missed})


def _isolation(
    directory: Path,
    library: Library,
    chapters: dict[int, str],
    check: Callable[..., None],
    timed: Callable[..., Any],
) -> None:
    """对每个人编制全书材料，与按标注直接推出的原文逐段比较。"""
    labels = read_json(directory / "hidden" / "labels.json")
    secrets = [e for e in read_json(directory / "hidden" / "events.json") if e["private"]]
    last = scene_id(max(chapters))
    viewers = library.viewers(BOOK)

    def compare() -> tuple[list[str], int]:
        wrong, leaks = [], 0
        for viewer in viewers:
            expected = [
                text[a:b]
                for number, text in chapters.items()
                for (a, b), seen in zip(paragraphs(text), labels[str(number)], strict=True)
                if viewer in seen
            ]
            result = build(library, Request(BOOK, (last,), viewer, "核对可见范围", through=True))
            direct = [t for group in result.direct["originals"] for t in group]
            writing = [t for group in result.writing["earlier"] for t in group]
            writing += [result.writing["latest"]] if result.writing["latest"] else []
            if direct != expected or writing != expected:
                wrong.append(viewer)
            shown = set(direct)
            leaks += sum(e["text"] in shown for e in secrets if viewer not in [*e["who"], READER])
        return wrong, leaks

    wrong, leaks = timed(f"为 {len(viewers)} 个视角各编制一次全书材料", compare)
    check("每个视角的材料与标注逐段一致", not wrong, {"viewers": len(viewers), "wrong": wrong})
    check("私下场合没有出现在无关人物的材料里", leaks == 0, {"private_events": len(secrets), "leaks": leaks})


def _revision(library: Library, total: int, check: Callable[..., None], timed: Callable[..., Any]) -> None:
    """只改第十二章的一个字，看哪些交接失效。"""
    target, other = 12, 13
    before = library.revision(BOOK, scene_id(target))
    whole = Request(BOOK, (scene_id(total),), READER, "接着写下一章", through=True)
    alone = Request(BOOK, (scene_id(other),), READER, "接着写下一章")
    old_whole = timed("编制并保存一次全书材料", lambda: compile_handoff(library, whole))
    old_alone = compile_handoff(library, alone)
    cut = before.records[0].start
    text = before.text[:cut] + "是" + before.text[cut:]
    saved = library.save_text(BOOK, scene_id(target), text, base=before.id)
    require_usable(library, old_whole.id)  # 只保存、未切换时，旧交接仍然有效
    library.activate(BOOK, scene_id(target), saved["revision"], expect=before.id)
    try:
        timed("判断旧交接能否使用", lambda: require_usable(library, old_whole.id))
        reasons = []
    except StaleSource as error:
        reasons = [(r["kind"], r.get("scene")) for r in error.details["reasons"]]
    check(
        "改第十二章一个字，引用它的旧交接被拒绝", reasons == [("revision_changed", scene_id(target))], reasons
    )
    try:
        usable = require_usable(library, old_alone.id).id == old_alone.id
    except NocelError:
        usable = False
    check("没有引用第十二章的交接不受影响", usable, scene_id(other))
    kept = library.revision(BOOK, scene_id(target), before.id).text == before.text
    now = library.revision(BOOK, scene_id(target)).text == text
    check("新旧两版都可读", kept and now, {"old": before.id, "new": saved["revision"]})


def _prefix(directory: Path, library: Library, total: int, check: Callable[..., None]) -> None:
    """篡改截点之后的一章，截点之前的材料和搜索候选应当不变。"""
    cut, target = scene_id(total // 2), scene_id(total // 2 + 1)
    quotes = {e["quote"] for a in read_json(directory / "hidden" / "answers.json") for e in a["evidence"]}
    request = Request(BOOK, (cut,), READER, "核对截点", through=True)

    def seen() -> tuple[str, Json]:
        return build(library, request).id, {q: library.find(BOOK, q, through=cut) for q in quotes}

    before = seen()
    current = library.revision(BOOK, target)
    tampered = "\n".join([*sorted(quotes), current.text])
    library.save_text(BOOK, target, tampered, base=current.id, activate=True)
    noticed = all(target in {h["scene"] for h in library.find(BOOK, q)} for q in quotes)
    check(
        "篡改截点之后的章节，历史材料与搜索候选不变",
        before == seen() and noticed,
        {"through": cut, "tampered": target},
    )
