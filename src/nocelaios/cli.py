"""命令行入口。结果一律输出 JSON，便于 AI 直接调用。

退出码：0 成功，1 检查未通过，2 输入或状态有误，3 交接已过期。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import materials
from .bench import acceptance, capacity, longform
from .errors import InvalidInput, NocelError, StaleSource
from .library import Library

Json = dict[str, Any]


def private_path(value: str, *, directory: bool = False) -> Path:
    """拒绝把书稿写进会被提交的位置：在 Git 仓库内时，必须已被忽略。"""
    path = Path(value).expanduser().resolve()
    root = next((p for p in (path, *path.parents) if (p / ".git").exists()), None)
    if root is None:
        return path
    if path != root and shutil.which("git"):
        probe = path / "file" if directory else path  # 目录可能还不存在，用其中的文件名判断
        ignored = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", str(probe)], capture_output=True
        )
        if ignored.returncode == 0:
            return path
    raise InvalidInput(
        "该位置在 Git 仓库内且没有被忽略，书稿可能被提交。请改用仓库外的目录，或 private/ 等已忽略目录",
        path=str(path),
    )


def _read_text(path: str) -> str:
    """按 UTF-8 原样读取，保留换行符，只去掉文件开头的编码标记。"""
    try:
        with open(path, encoding="utf-8-sig", newline="") as stream:
            return stream.read()
    except OSError as error:
        raise InvalidInput("无法读取文件", path=path, reason=error.strerror) from None
    except UnicodeDecodeError as error:
        raise InvalidInput("文件不是 UTF-8 编码", path=path, position=error.start) from None


def _read_json(path: str | None) -> Any:
    return None if path is None else longform.read_json(Path(path))


# ---- 书稿库 ----


def _init(args: argparse.Namespace) -> Json:
    path = private_path(args.db)
    Library.create(path).close()
    return {"created": str(path)}


def _import(library: Library, args: argparse.Namespace) -> Json:
    return library.import_scene(_read_json(args.file), args.chapter, title=args.title, ordinal=args.ordinal)


def _save_text(library: Library, args: argparse.Namespace) -> Json:
    return library.save_text(
        args.book,
        args.scene,
        _read_text(args.file),
        chapter=args.chapter,
        title=args.title,
        base=args.base,
        labels=_read_json(args.labels),
        activate=args.activate,
    )


def _activate(library: Library, args: argparse.Namespace) -> Json:
    return library.activate(args.book, args.scene, args.revision, expect=args.expect)


def _list(library: Library, args: argparse.Namespace) -> Any:
    if args.book is None:
        return {"books": library.books()}
    titles = library.chapter_titles(args.book)
    return {
        "book": args.book,
        "viewers": library.viewers(args.book),
        "scenes": [
            {
                "chapter": s.chapter,
                "title": titles[s.chapter],
                "ordinal": s.ordinal,
                "scene": s.id,
                "active": s.active,
            }
            for s in library.scenes(args.book)
        ],
    }


def _show(library: Library, args: argparse.Namespace) -> Json:
    revision = library.revision(args.book, args.scene, args.revision)
    return {
        "book": revision.book,
        "scene": revision.scene,
        "revision": revision.id,
        "parent": revision.parent,
        "active": library.scene(args.book, args.scene).active == revision.id,
        "digest": revision.digest,
        "text": revision.text,
        "records": [
            {"id": r.id, "span": [r.start, r.end], "visible_to": sorted(r.visible_to), "label": r.label}
            for r in revision.records
        ],
    }


def _history(library: Library, args: argparse.Namespace) -> Json:
    return library.history(args.book, args.scene)


def _find(library: Library, args: argparse.Namespace) -> Json:
    hits = library.find(args.book, args.quote, through=args.through)
    return {"count": len(hits), "hits": hits}


def _propose(library: Library, args: argparse.Namespace) -> Json:
    return {"added": library.add_proposal(args.book, args.id, args.kind, args.text)}


def _request(args: argparse.Namespace) -> materials.Request:
    extras = _read_json(args.extras) or {}
    allowed = {"speakers", "identities", "annotations"}
    if (
        not isinstance(extras, dict)
        or set(extras) - allowed
        or not all(isinstance(v, list) for v in extras.values())
    ):
        raise InvalidInput("附加依据只能包含 speakers、identities、annotations 三个列表")
    return materials.Request(
        book=args.book,
        scenes=tuple(args.scene),
        viewpoint=args.viewpoint,
        goal=args.goal,
        through=args.through,
        until=args.until,
        next_scene=args.next_scene,
        **extras,
    )


def _compile(library: Library, args: argparse.Namespace) -> Json:
    target = private_path(args.out, directory=True)
    handoff = materials.compile_handoff(library, _request(args))
    directory = materials.write_outputs(handoff, target / handoff.id)
    return {
        "handoff": handoff.id,
        "character": str(directory / "character"),
        "backstage": str(directory / "backstage"),
        "pending": handoff.audit["pending"],
    }


def _check(library: Library, args: argparse.Namespace) -> Json:
    request = materials.load(library, args.handoff).request
    wanted = {k: v for k, v in (("book", args.book), ("viewpoint", args.viewpoint)) if v is not None}
    result = materials.check_handoff(library, args.handoff, replace(request, **wanted))
    if not result["usable"]:
        raise StaleSource(
            "交接不能用于当前写作", **{k: result[k] for k in ("handoff", "reasons", "replacement")}
        )
    return result


def _export(library: Library, args: argparse.Namespace) -> Json:
    """按章导出当前修订的 UTF-8 文本，附清单以便核对每场的来源和位置。"""
    target = private_path(args.out, directory=True)
    if target.exists() and any(target.iterdir()):
        raise InvalidInput("输出目录不是空的，不覆盖", path=str(target))
    with library.transaction(write=False):
        titles = library.chapter_titles(args.book)
        chapters: dict[int, list[Any]] = {}
        for scene in library.scenes(args.book):
            if scene.active is not None:
                chapters.setdefault(scene.chapter, []).append(library.revision(args.book, scene.id))
    target.mkdir(parents=True, exist_ok=True)
    manifest = []
    for number, revisions in chapters.items():
        content = f"{titles[number]}\n\n" if titles[number] else ""
        name = f"{number:04d}.txt"
        for index, revision in enumerate(revisions):
            content += "\n\n" if index else ""
            start = len(content)
            content += revision.text
            manifest.append(
                {
                    **{"file": name, "chapter": number, "scene": revision.scene, "revision": revision.id},
                    **{"span": [start, len(content)], "digest": revision.digest},
                }
            )
        (target / name).write_bytes(content.encode("utf-8"))
    listing = json.dumps({"book": args.book, "scenes": manifest}, ensure_ascii=False, indent=2)
    (target / "manifest.json").write_text(listing + "\n", encoding="utf-8")
    return {"out": str(target), "chapters": len(chapters), "scenes": len(manifest)}


def _backup(library: Library, args: argparse.Namespace) -> Json:
    path = library.backup(private_path(args.out))
    with Library.open(path) as copy:
        return {"backup": str(path), **copy.verify()}


def _verify(library: Library, _: argparse.Namespace) -> Json:
    return library.verify()


# ---- 测试台 ----


def _bench_accept(args: argparse.Namespace) -> Json:
    results = acceptance.run_all()
    if args.out:
        target = Path(args.out)
        target.mkdir(parents=True, exist_ok=True)
        (target / "report.md").write_text(acceptance.report(results), encoding="utf-8")
        details = json.dumps([r.as_dict() for r in results], ensure_ascii=False, indent=2)
        (target / "report.json").write_text(details + "\n", encoding="utf-8")
        acceptance.write_dual_inputs(target / "inputs")
    return {
        "ok": all(r.passed for r in results),
        "checks": sum(len(r.checks) for r in results),
        "cases": {r.id: "通过" if r.passed else "失败" for r in results},
        "failures": [r.as_dict() for r in results if not r.passed],
    }


def _bench_make(args: argparse.Namespace) -> Json:
    volume = longform.generate(args.seed, args.chapters, args.chains)
    summary = longform.write(volume, Path(args.out), seed=args.seed)
    return {"ok": not summary["problems"], **summary}


def _bench_ingest(library: Library, args: argparse.Namespace) -> None:
    for number, created in capacity.ingest(Path(args.directory), library):
        print(json.dumps({"chapter": number, "created": created}), flush=True)


def _bench_load(args: argparse.Namespace) -> Json:
    result = capacity.exercise(Path(args.directory), private_path(args.workspace, directory=True))
    return {"ok": result.pop("passed"), **result}


def _bench_score(args: argparse.Namespace) -> Json:
    responses = _read_json(args.responses)
    if not isinstance(responses, dict):
        raise InvalidInput("回答须为“题号：答案”的对象")
    return longform.score(Path(args.directory), responses)


# ---- 参数 ----


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nocelaios", description="长篇书稿库与长篇能力测试台")
    parser.add_argument(
        "--db", default=os.environ.get("NOCELAIOS_DB"), help="书稿库文件，也可用环境变量 NOCELAIOS_DB"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, action: Any, text: str, *, needs_library: bool = True, to: Any = commands) -> Any:
        sub = to.add_parser(name, help=text, description=text)
        sub.set_defaults(action=action, needs_library=needs_library)
        return sub

    add("init", _init, "新建书稿库", needs_library=False)

    p = add("import", _import, "导入一场的结构化修订，格式同 docs/06 的样例")
    p.add_argument("file")
    p.add_argument("--chapter", type=int, required=True, help="章号")
    p.add_argument("--title", help="章名")
    p.add_argument("--ordinal", type=int, help="本章内的场序，默认排在最后")

    p = add("save-text", _save_text, "把一个 UTF-8 文本保存为一场的新修订")
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("file")
    p.add_argument("--chapter", type=int, help="章号，新场必填")
    p.add_argument("--title", help="章名")
    p.add_argument("--base", help="本次修改依据的修订，已有当前修订时必填")
    p.add_argument("--labels", help="JSON 列表，按段落给出可见对象，null 表示待标注")
    p.add_argument("--activate", action="store_true", help="保存后设为当前修订")

    p = add("activate", _activate, "切换一场的当前修订")
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("revision")
    p.add_argument("--expect", help="只有当前仍是这个修订时才切换")

    p = add("list", _list, "列出全部书，或一本书的章、场和当前修订")
    p.add_argument("book", nargs="?")

    p = add("show", _show, "读取一场的原文和记录，默认当前修订")
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("--revision")

    p = add("history", _history, "列出一场的全部修订和切换记录")
    p.add_argument("book")
    p.add_argument("scene")

    p = add("find", _find, "在全书当前修订中逐字查找原句")
    p.add_argument("book")
    p.add_argument("quote")
    p.add_argument("--through", metavar="SCENE", help="只查全书开头到这一场，不看后文")

    p = add("propose", _propose, "保存未采纳的方案或猜测，不进入既成事实")
    p.add_argument("book")
    p.add_argument("id")
    p.add_argument("text")
    p.add_argument("--kind", choices=["plan", "guess"], default="plan")

    p = add("compile", _compile, "按视角和时点编制写作交接，人物材料与后台记录分开存放")
    p.add_argument("book")
    p.add_argument("--scene", action="append", required=True, help="取材的场，可重复，最后一场为当前时点")
    p.add_argument("--through", action="store_true", help="从全书开头取到所给的场")
    p.add_argument("--until", help="时点限定到最后一场的这条记录，含该条")
    p.add_argument("--viewpoint", required=True, help="人物编号，或 reader")
    p.add_argument("--goal", required=True, help="写进人物材料的中性目标")
    p.add_argument("--next-scene", help="要写的下一场编号，只留在后台")
    p.add_argument("--extras", help="JSON，可含 speakers、identities、annotations")
    p.add_argument("--out", required=True, help="输出目录")

    p = add("check", _check, "判断旧交接还能不能用于当前写作")
    p.add_argument("handoff")
    p.add_argument("--book", help="这次要用于哪本书，默认按交接原来的书")
    p.add_argument("--viewpoint", help="这次要用于哪个视角，默认按交接原来的视角")

    p = add("export", _export, "按章导出当前修订")
    p.add_argument("book")
    p.add_argument("--out", required=True)

    p = add("backup", _backup, "生成包含全部历史的副本并核对")
    p.add_argument("out")

    add("verify", _verify, "核对全部内容标识和数据库完整性")

    bench = commands.add_parser("bench", help="长篇能力测试台").add_subparsers(dest="bench", required=True)
    p = add("accept", _bench_accept, "逐项运行 T01～T20", needs_library=False, to=bench)
    p.add_argument("--out", help="保存逐项预期、实际和双输入的目录")
    p = add("make", _bench_make, "生成合成长卷，答案与模型输入分开存放", needs_library=False, to=bench)
    p.add_argument("--out", required=True)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--chapters", type=int, default=longform.FULL_CHAPTERS)
    p.add_argument("--chains", type=int, default=12, help="每类事实链的条数")
    p = add("ingest", _bench_ingest, "把合成长卷逐章入库，可中断后重跑", to=bench)
    p.add_argument("directory")
    p = add("load", _bench_load, "检验容量、中断恢复、定位、隔离和改稿失效", needs_library=False, to=bench)
    p.add_argument("directory")
    p.add_argument("--workspace", required=True, help="存放临时书稿库的目录")
    p = add("score", _bench_score, "对照隐藏答案评分", needs_library=False, to=bench)
    p.add_argument("directory")
    p.add_argument("responses", help="JSON 对象，键为题号")
    return parser


def _emit(value: Any, stream: Any = None) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2), file=stream or sys.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "init" or args.needs_library:
            if not args.db:
                raise InvalidInput("请用 --db 或环境变量 NOCELAIOS_DB 指明书稿库文件")
        if args.needs_library:
            with Library.open(private_path(args.db)) as library:
                result = args.action(library, args)
        else:
            result = args.action(args)
    except StaleSource as error:
        _emit(error.as_dict(), sys.stderr)
        return 3
    except NocelError as error:
        _emit(error.as_dict(), sys.stderr)
        return 2
    except (sqlite3.Error, OSError) as error:
        _emit({"error": "storage", "message": f"读写失败，本次操作未生效：{error}"}, sys.stderr)
        return 2
    if result is None:
        return 0
    _emit(result)
    return 0 if result.get("ok", True) else 1
