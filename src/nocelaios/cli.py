"""命令行入口。结果一律输出 JSON，便于 AI 直接调用。

退出码：0 成功，1 检查未通过，2 输入或状态有误，3 交接已过期，4 模型调用已暂停，处理后可重跑。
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

from . import claude, commit, context, longline, materials, memory, run, vetting, writing
from . import plan as plans
from .bench import acceptance, capacity, extraction, longform, replay, trial, vet_trial
from .bench import commit as commit_bench
from .bench import context as context_bench
from .bench import longline as longline_bench
from .bench import vetting as vetting_bench
from .errors import InvalidInput, NocelError, NotFound, Paused, StaleSource
from .library import Library
from .text import tokens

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


# ---- 故事记忆 ----


def _write_private(directory: str, name: str, content: str) -> str:
    target = private_path(directory, directory=True) / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return str(target)


def _memory_brief(library: Library, args: argparse.Namespace) -> Json:
    packet, created = memory.brief(library, args.book, args.scene, tasks=args.task or memory.TASKS)
    path = _write_private(args.out, f"{packet}.md", memory.render_brief(library, packet))
    return {"packet": packet, "created": created, "file": path}


def _memory_submit(library: Library, args: argparse.Namespace) -> Json:
    reply, created = memory.submit(
        library,
        args.packet,
        _read_text(args.file),
        **{"role": args.role, "model": args.model, "run": args.run},
        **{"fixed": args.fixed, "reviews": args.of or ()},
    )
    return {"reply": reply, "created": created}


def _memory_assess(library: Library, args: argparse.Namespace) -> Json:
    result = memory.assess(library, args.extract, args.audit, args.review)
    return result if args.full else {k: result[k] for k in ("packet", "scenes", "runs", "counts", "problems")}


def _memory_review(library: Library, args: argparse.Namespace) -> Json:
    text = memory.review_brief(library, args.extract, args.audit)
    return {"file": _write_private(args.out, f"{args.extract}-review.md", text)}


def _memory_register(library: Library, args: argparse.Namespace) -> Json:
    set_id, created = memory.register(library, args.extract, args.audit, args.review)
    return {"set": set_id, "created": created}


def _memory_state(library: Library, args: argparse.Namespace) -> Json:
    return memory.state(library, args.book, through=args.through, until=args.until)


def _memory_labels(library: Library, args: argparse.Namespace) -> Json:
    marks = memory.labels(library, args.set, args.scene)
    path = _write_private(args.out, f"{args.scene}-labels.json", json.dumps(marks, ensure_ascii=False))
    return {"file": path, "labelled": sum(m is not None for m in marks), "paragraphs": len(marks)}


# ---- 上下文 ----


def _search(library: Library, args: argparse.Namespace) -> Json:
    options = {"limit": args.limit, "characters": args.characters}
    return context.search(library, args.book, _terms(args.term), through=args.through, **options)


def _open(library: Library, args: argparse.Namespace) -> Json:
    return context.open_passage(library, args.book, args.at, through=args.through, characters=args.characters)


def _terms(given: Sequence[str]) -> list[list[str]]:
    """同一个词的几种说法写成“怀表|铜怀表”。"""
    return [term.split("|") for term in given]


def _context_build(library: Library, args: argparse.Namespace) -> Json:
    """编成的写出 context.md，拒发的只写核对记录。拆分时各分场分别写出。"""
    value = _read_json(args.request)
    if not isinstance(value, dict):
        raise InvalidInput("请求须为 JSON 对象", path=args.request)
    target = private_path(args.out, directory=True)
    package = context.compile_context(library, context.ContextRequest.from_dict(value))
    parts = [context.load(library, i) for i in package.payload.get("parts", [])]
    files = {p.id: _write_context(library, p, target) for p in (package, *parts)}
    payload = package.payload
    return {
        "ok": package.status != context.REFUSED,
        "context": package.id,
        "directory": files[package.id],
        **{k: payload[k] for k in ("status", "chapter", "usage", "gaps", "notes")},
        **{k: payload[k] for k in ("over", "largest", "uncovered") if k in payload},
        **({"parts": [{"context": p.id, "status": p.status} for p in parts]} if parts else {}),
    }


def _write_context(library: Library, package: context.Package, target: Path) -> str:
    directory = target / package.id
    audit = json.dumps(package.payload, ensure_ascii=False, indent=2) + "\n"
    _write_private(str(directory), "audit.json", audit)
    if package.status == context.COMPLETE:
        _write_private(str(directory), "context.md", context.render(library, package))
    return str(directory)


def _context_search(library: Library, args: argparse.Namespace) -> Json:
    query = {"terms": _terms(args.term), "limit": args.limit, "characters": args.characters}
    return context.look_up(library, args.context, query)


def _context_open(library: Library, args: argparse.Namespace) -> Json:
    around = {} if args.characters is None else {"characters": args.characters}
    return context.look_up(library, args.context, {"at": args.at, **around})


def _context_check(library: Library, args: argparse.Namespace) -> Json:
    result = context.check(library, args.context)
    if not result["usable"]:
        raise StaleSource("上下文包不能用于当前写作", **{k: v for k, v in result.items() if k != "usable"})
    return result


def _context_delivered(library: Library, args: argparse.Namespace) -> Json:
    result = context.delivered(library, args.context, _read_text(args.file))
    return {"ok": result["complete"], **result}


def _context_usage(library: Library, args: argparse.Namespace) -> Json:
    return context.usage(library, args.context)


# ---- 计划与长线 ----


def _plan_brief(library: Library, args: argparse.Namespace) -> Json:
    text = longline.brief(library, args.book, through=args.through, chapter=args.chapter)
    return {"file": _write_private(args.out, f"{args.book}-plan.md", text), "tokens": tokens(text)}


def _plan_propose(library: Library, args: argparse.Namespace) -> Json:
    """保存后立即检查这一版，选用之前就能看到会有哪些提醒。"""
    plan_id, created = plans.propose(library, _read_json(args.file))
    saved = plans.load(library, plan_id)
    scope = {"through": saved.through, "chapter": saved.chapter, "plan_id": plan_id}
    result = longline.remind(library, saved.book, **scope)
    return {"plan": plan_id, "created": created, **{k: result[k] for k in ("counts", "reminders")}}


def _plan_choose(library: Library, args: argparse.Namespace) -> Json:
    return plans.choose(library, args.plan, args.by, expect=args.expect)


def _plan_remind(library: Library, args: argparse.Namespace) -> Json:
    scope = {"through": args.through, "chapter": args.chapter, "plan_id": args.plan}
    return longline.remind(library, args.book, **scope)


def _plan_show(library: Library, args: argparse.Namespace) -> Json:
    """当时选定的计划，或指定的一版。放弃的和已兑现的也列出。"""
    through = args.through or longline.last_scene(library, args.book)
    chosen = plans.load(library, args.plan) if args.plan else plans.current(library, args.book, through)
    if chosen is None:
        raise NotFound("这个时点还没有选定的计划", book=args.book, through=through)
    hidden = {"bound"}
    items = [{k: v for k, v in item.items() if k not in hidden} for item in chosen.items.values()]
    scope = {k: getattr(chosen, k) for k in ("book", "through", "chapter")}
    return {"plan": chosen.id, **scope, "items": items, "left": chosen.left}


def _plan_list(library: Library, args: argparse.Namespace) -> Json:
    return {"book": args.book, "plans": plans.listing(library, args.book)}


def _plan_trace(library: Library, args: argparse.Namespace) -> Json:
    return {"id": args.id, "changes": plans.trace(library, args.plan, args.id)}


# ---- 创作 ----


def _write_start(library: Library, args: argparse.Namespace) -> Json:
    options = {k: getattr(args, k) for k in ("turns", "after", "opinions", "again")}
    options |= {"rehearse": not args.no_rehearse, "carry": args.carry or ()}
    work = run.begin(library, args.context, args.scene, **options)
    return writing.show(library, work)


def _write_draft(library: Library, args: argparse.Namespace) -> Json:
    return {"draft": writing.give(library, args.work, _read_text(args.file), args.source)}


def _write_note(library: Library, args: argparse.Namespace) -> Json:
    return writing.note(library, args.work, args.role, args.by, _read_text(args.file))


def _write_brief(library: Library, args: argparse.Namespace) -> Json:
    """写出下一步要发出的文字，不消耗用量。"""
    move = writing.next_move(library, writing.load(library, args.work))
    if move["do"] not in writing.PURPOSES:
        return {"next": move}
    text = writing.brief(library, {"work": args.work, **move})
    return {
        "next": move,
        "file": _write_private(args.out, f"{args.work}-next.md", text),
        "tokens": tokens(text),
    }


def _write_submit(library: Library, args: argparse.Namespace) -> Json:
    """收下别处取得的回件，只能是下一步的。"""
    move = writing.next_move(library, writing.load(library, args.work))
    if move["do"] not in writing.PURPOSES:
        raise InvalidInput("现在不需要回件", next=move)
    origin = {"model": args.model, "run": args.run, "fixed": args.fixed}
    writing.record(library, {"work": args.work, **move}, _read_text(args.file), origin)
    if writing.next_move(library, writing.load(library, args.work))["do"] == writing.SETTLE:
        writing.settle(library, args.work)
    return writing.show(library, args.work)


def _write_choose(library: Library, args: argparse.Namespace) -> Json:
    return writing.choose(library, args.work, args.draft, args.by, args.why)


def _write_show(library: Library, args: argparse.Namespace) -> Json:
    return writing.show(library, args.work, full=args.full)


def _write_text(library: Library, args: argparse.Namespace) -> Json:
    """写出各稿，已选定的另外标明。"""
    work = writing.load(library, args.work)
    files = {
        name: _write_private(f"{args.out}/{args.work}", f"{name}.txt", draft["text"])
        for name, draft in work.drafts.items()
    }
    return {"files": files, "chosen": work.chosen}


def _write_check(library: Library, args: argparse.Namespace) -> Json:
    result = writing.check(library, args.work)
    if not result["usable"]:
        raise StaleSource("这项创作的依据变了", work=args.work, reasons=result["reasons"])
    return result


# ---- 核验 ----


def _vet_start(library: Library, args: argparse.Namespace) -> Json:
    options = {"turns": args.turns, "limit": args.limit, "again": args.again}
    return vetting.show(library, run.begin_vet(library, args.work, **options))


def _vet_brief(library: Library, args: argparse.Namespace) -> Json:
    """程序能做的一步直接做完，再写出要发给模型的文字。"""
    private_path(args.out, directory=True)
    move = vetting.next_move(library, vetting.load(library, args.vet))
    if move["do"] == vetting.PREPARE:
        vetting.prepare(library, args.vet)
        move = vetting.next_move(library, vetting.load(library, args.vet))
    if move["do"] in {vetting.PASSED, vetting.HELD}:
        return {"next": move}
    text = vetting.brief(library, {"vet": args.vet, **move})
    name = f"{args.vet}-{len(vetting.load(library, args.vet).steps)}.md"
    return {"next": move, "file": _write_private(args.out, name, text), "tokens": tokens(text)}


def _vet_submit(library: Library, args: argparse.Namespace) -> Json:
    move = vetting.next_move(library, vetting.load(library, args.vet))
    if move["do"] not in vetting.PURPOSES:
        raise InvalidInput("现在没有等着交回的回件", next=move)
    origin = {"model": args.model, "run": args.run, "fixed": args.fixed}
    vetting.record(library, {"vet": args.vet, **move}, _read_text(args.file), origin)
    return vetting.show(library, args.vet)


def _vet_answer(library: Library, args: argparse.Namespace) -> Json:
    vetting.answer(library, args.vet, args.finding, args.by, args.why, args.at or ())
    return vetting.show(library, args.vet)


def _vet_rule(library: Library, args: argparse.Namespace) -> Json:
    vetting.rule(library, args.vet, args.finding, args.by, args.why)
    return vetting.show(library, args.vet)


def _vet_send(library: Library, args: argparse.Namespace) -> Json:
    return {"works": vetting.send(library, args.vet)}


def _vet_listen(library: Library, args: argparse.Namespace) -> Json:
    return {"answered": vetting.listen(library, args.vet), **vetting.show(library, args.vet)}


def _vet_show(library: Library, args: argparse.Namespace) -> Json:
    return vetting.show(library, args.vet, full=args.full)


def _vet_check(library: Library, args: argparse.Namespace) -> Json:
    """能不能放行。依据变了、没核验完或还有待核，都不能。"""
    vet = vetting.require_passed(library, args.vet)
    return {"vet": vet.id, "passed": True, "parts": vet.parts}


# ---- 生效与定稿 ----


def _commit_preview(library: Library, args: argparse.Namespace) -> Json:
    return commit.rehearse(library, args.vet, needs=_read_json(args.needs))


def _commit_accept(library: Library, args: argparse.Namespace) -> Json:
    return commit.accept(library, args.vet, args.by, needs=_read_json(args.needs), request=args.request)


def _commit_takeover(library: Library, args: argparse.Namespace) -> Json:
    given = {"needs": _read_json(args.needs), "request": args.request}
    receipt = commit.takeover(library, args.book, args.by, args.why, **given)
    return {**{k: v for k, v in receipt.items() if k != "parts"}, "scenes": len(receipt["parts"])}


def _commit_status(library: Library, args: argparse.Namespace) -> Json:
    return commit.status(library, args.book)


def _commit_sheet(library: Library, args: argparse.Namespace) -> Json:
    """写出确认单和对应的原文，两份文件出自同一时刻。"""
    private_path(args.out, directory=True)
    with library.transaction(write=False):
        rows = commit.sheet(library, args.book, _chapters(args.chapters))
        blocks = []
        for row in rows["scenes"]:
            state = f"{row['status']}，正在复核" if row["paused"] else row["status"]
            head = f"## 第 {row['chapter']} 章　{row['scene']}　{row['revision']}　（{state}）"
            blocks.append(f"{head}\n\n{library.revision(args.book, row['scene'], row['revision']).text}")
    text = _write_private(args.out, "confirm.md", "\n\n".join(blocks) + "\n")
    path = _write_private(args.out, "confirm.json", json.dumps(rows, ensure_ascii=False, indent=2) + "\n")
    return {"book": args.book, "scenes": len(rows["scenes"]), "sheet": path, "text": text}


def _chapters(value: str | None) -> tuple[int, int] | None:
    if value is None:
        return None
    first, _, last = value.partition("-")
    if not first.isdigit() or last and not last.isdigit():
        raise InvalidInput("章号写成 12 或 12-20", value=value)
    return int(first), int(last or first)


def _commit_confirm(library: Library, args: argparse.Namespace) -> Json:
    rows, wanted = _read_json(args.sheet), _chapters(args.chapters)
    if (
        not isinstance(rows, dict)
        or rows.get("book") != args.book
        or not isinstance(rows.get("scenes"), list)
    ):
        raise InvalidInput("这不是这本书的确认单，请用 commit sheet 生成", book=args.book)
    items = [r for r in rows["scenes"] if wanted is None or wanted[0] <= r["chapter"] <= wanted[1]]
    result = commit.confirm(library, args.book, items, args.by, request=args.request)
    return {**result, "ok": not result["refused"]}


def _commit_withdraw(library: Library, args: argparse.Namespace) -> Json:
    return commit.withdraw(library, args.book, args.commit, args.by, args.why, request=args.request)


def _commit_keep(library: Library, args: argparse.Namespace) -> Json:
    pieces = [piece.split(None, 1) for piece in args.evidence or ()]
    if any(len(p) != 2 for p in pieces):
        raise InvalidInput("依据写成“场/段 原句”", value=args.evidence)
    evidence = [{"at": at, "quote": quote} for at, quote in pieces]
    return commit.keep(library, args.book, args.scene, args.by, args.why, evidence, request=args.request)


def _commit_suspect(library: Library, args: argparse.Namespace) -> Json:
    piece = {"at": args.at, "quote": args.quote}
    return commit.suspect(library, args.book, args.scene, args.by, args.why, **piece, request=args.request)


def _commit_recheck(library: Library, args: argparse.Namespace) -> Json:
    return writing.show(library, commit.recheck(library, args.book, args.scene, args.by))


def _commit_revise(library: Library, args: argparse.Namespace) -> Json:
    return writing.show(
        library, commit.revise(library, args.book, args.scene, _read_text(args.file), args.by)
    )


def _commit_trail(library: Library, args: argparse.Namespace) -> Json:
    steps = commit.trail(library, args.book, args.scene)
    return {"book": args.book, "scene": args.scene, "steps": steps}


def _commit_diff(library: Library, args: argparse.Namespace) -> Json:
    return commit.diff(library, args.book, args.scene, args.base, args.to)


def _commit_audit(library: Library, args: argparse.Namespace) -> Json:
    return commit.audit(library, args.book)


# ---- 模型任务 ----


def _run_account(library: Library, _: argparse.Namespace) -> Json:
    return run.account(library)


def _run_limit(library: Library, args: argparse.Namespace) -> Json:
    """不带 --tokens 时只查看。"""
    if args.tokens is None:
        return run.spent(library)
    shares = {"five_hour": args.five_hour, "weekly": args.weekly}
    return run.allow(library, args.by, args.words, total=args.tokens, calls=args.calls, **shares)


def _run_model(library: Library, args: argparse.Namespace) -> Json:
    changes = {k: getattr(args, k) for k in ("model", "effort", "output", "minutes")}
    if args.purpose and any(v is not None for v in changes.values()):
        return run.configure(library, args.book, args.purpose, changes, args.by)
    wanted = [args.purpose] if args.purpose else list(run.PURPOSES)
    return {"book": args.book, "purposes": {p: run.setting(library, args.book, p) for p in wanted}}


def _run_ping(library: Library, args: argparse.Namespace) -> Json:
    return run.ping(library, again=args.again)


def _run_memory(library: Library, args: argparse.Namespace) -> Json:
    return run.remember(library, args.book, args.scene, tasks=args.task or memory.TASKS, again=args.again)


def _run_plan(library: Library, args: argparse.Namespace) -> Json:
    scope = {"through": args.through, "chapter": args.chapter}
    result = run.outline(library, args.book, **scope, again=args.again)
    found = longline.remind(library, args.book, **scope, plan_id=result["plan"])
    return {**result, **{k: found[k] for k in ("counts", "reminders")}}


def _run_context(library: Library, args: argparse.Namespace) -> Json:
    private_path(args.out, directory=True)
    result = run.answer(library, args.context, again=args.again)
    path = _write_private(args.out, f"{result['step']['attempt']}.md", result["text"])
    return {"file": path, "step": result["step"]}


def _run_write(library: Library, args: argparse.Namespace) -> Json:
    return run.compose(library, args.work)


def _run_vet(library: Library, args: argparse.Namespace) -> Json:
    return run.vet(library, args.work, fix=args.fix, again=args.again)


def _run_read(library: Library, args: argparse.Namespace) -> Json:
    return run.read(library, args.work, draft=args.draft, report=args.report, again=args.again)


def _run_impact(library: Library, args: argparse.Namespace) -> Json:
    return run.check_impact(library, args.book, args.commit, again=args.again)


def _run_recover(library: Library, _: argparse.Namespace) -> Json:
    return {"settled": run.recover(library)}


def _run_show(library: Library, args: argparse.Namespace) -> Json:
    return run.show(library, args.id)


def _run_usage(library: Library, args: argparse.Namespace) -> Json:
    return run.report(library, args.book)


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


def _bench_replay(args: argparse.Namespace) -> Json:
    path = private_path(args.workspace, directory=True) / "replay.sqlite"
    with Library.create(path) as library:
        return replay.replay(Path(args.directory), library)


def _bench_context(args: argparse.Namespace) -> Json:
    source = Path(args.source)
    path = private_path(args.workspace, directory=True) / "context.sqlite"
    run = context_bench.synthetic if source.is_dir() else context_bench.novel
    with Library.create(path) as library:
        return run(source, library, args.limit)


def _bench_longline(args: argparse.Namespace) -> Json:
    path = private_path(args.workspace, directory=True) / "longline.sqlite"
    source = Path(args.source)
    with Library.create(path) as library:
        if source.is_dir():
            return longline_bench.exercise(source, library, args.seed)
        return longline_bench.novel(source, library)


def _bench_vetting(args: argparse.Namespace) -> Json:
    path = private_path(args.workspace, directory=True) / "vetting.sqlite"
    with Library.create(path) as library:
        return vetting_bench.exercise(Path(args.directory), library)


def _bench_commit(args: argparse.Namespace) -> Json:
    path = private_path(args.workspace, directory=True) / "commit.sqlite"
    with Library.create(path) as library:
        return commit_bench.exercise(Path(args.directory), library)


def _bench_extract_make(library: Library, args: argparse.Namespace) -> Json:
    packets = extraction.prepare(library, args.work or extraction.WORKS, Path(args.out))
    return {"packets": packets, "material": extraction.fingerprint()}


def _bench_extract_score(library: Library, args: argparse.Namespace) -> Json:
    if library.load_entry("packet", library.load_entry("reply", args.extract)["packet"])["book"] == "p4":
        return extraction.score_cases(
            library, memory.register(library, args.extract, args.audit, args.review)[0]
        )
    return extraction.score_facts(library, memory.assess(library, args.extract, args.audit, args.review))


def _bench_trial(library: Library, args: argparse.Namespace) -> Json:
    actions = {"trial-plan": trial.plan, "trial-run": trial.perform, "trial-score": trial.score}
    actions |= {"vet-plan": vet_trial.estimate, "vet-run": vet_trial.perform, "vet-score": vet_trial.score}
    return actions[args.bench](library, args.rounds)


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

    for name, action, text in (
        ("search", _search, "按几个词在原文里查相关段落，越集中越靠前"),
        ("open", _open, "打开一处原文，默认整场"),
    ):
        p = add(name, action, text)
        p.add_argument("book")
        _lookup_arguments(p, name)
        p.add_argument("--through", metavar="SCENE", help="只看全书开头到这一场，默认全书")

    group = commands.add_parser("memory", help="故事记忆：提取、查漏、复核和按时点推算状态")
    story = group.add_subparsers(dest="memory", required=True)
    p = add("brief", _memory_brief, "编制交给 AI 的提取材料，两次提取用同一份", to=story)
    p.add_argument("book")
    p.add_argument("--scene", action="append", required=True, help="要提取的场，可重复")
    p.add_argument("--task", action="append", choices=memory.TASKS, help="默认两项都做")
    p.add_argument("--out", required=True, help="输出目录")
    p = add("submit", _memory_submit, "原样保存一份 AI 回件", to=story)
    p.add_argument("packet")
    p.add_argument("file")
    p.add_argument("--role", choices=sorted(memory.ROLES), required=True)
    p.add_argument("--model", required=True, help="实际使用的模型")
    p.add_argument("--run", required=True, help="这次独立运行的标识")
    p.add_argument("--of", action="append", help="复核回件须依次给出所复核的提取和查漏回件")
    p.add_argument("--fixed", action="store_true", help="预先写好的固定回件，只用来检验程序")
    for name, action, text in (
        ("assess", _memory_assess, "核对出处，比较两次提取，列出接受、待核和拒绝"),
        ("review", _memory_review, "编制复核材料，只含有疑点的条目"),
        ("register", _memory_register, "登记候选变化，供预演和以后的提取沿用编号"),
    ):
        p = add(name, action, text, to=story)
        p.add_argument("extract")
        p.add_argument("--audit", required=name != "assess", help="独立查漏的回件")
        if name == "review":
            p.add_argument("--out", required=True, help="输出目录")
        else:
            p.add_argument("--review", help="复核回件")
        if name == "assess":
            p.add_argument("--full", action="store_true", help="输出逐条内容")
    p = add("state", _memory_state, "用候选变化推算某一时点的状态，并列出前后矛盾", to=story)
    p.add_argument("book")
    p.add_argument("--through", metavar="SCENE", help="截至这一场，默认全书")
    p.add_argument("--until", help="时点限定到这一场的这条记录，含该条")
    p = add("labels", _memory_labels, "导出一场的候选可见范围，供 save-text --labels 使用", to=story)
    p.add_argument("set")
    p.add_argument("scene")
    p.add_argument("--out", required=True, help="输出目录")

    group = commands.add_parser("context", help="上下文：动笔前编制必需旧事、现状和到期事项")
    package = group.add_subparsers(dest="context_command", required=True)
    p = add("build", _context_build, "按请求编制一份材料，放不下或缺必需项时拒发", to=package)
    p.add_argument("request", help="JSON，字段见 docs/08")
    p.add_argument("--out", required=True, help="输出目录")
    for name, action, text in (
        ("search", _context_search, "在这份材料的时点之内补查原文，计入用量"),
        ("open", _context_open, "在这份材料的时点之内打开一处原文，计入用量"),
        ("check", _context_check, "判断旧材料还能不能用"),
        ("delivered", _context_delivered, "核对最终发出的文字里必需项是否一条不少"),
        ("usage", _context_usage, "这次请求现在有多大，还能补查多少"),
    ):
        p = add(name, action, text, to=package)
        p.add_argument("context")
        _lookup_arguments(p, name)
        if name == "delivered":
            p.add_argument("file", help="最终发出的完整文字")

    group = commands.add_parser("plan", help="计划与长线：分版保存，检查到期、依据变动和重复局面")
    outline = group.add_subparsers(dest="plan_command", required=True)
    p = add("brief", _plan_brief, "编制规划材料：现行计划、提醒、没了结的事和写法", to=outline)
    p.add_argument("book")
    p.add_argument("--out", required=True, help="输出目录")
    _moment_arguments(p)
    p = add("propose", _plan_propose, "保存一版计划并检查，不会自动选用", to=outline)
    p.add_argument("file", help="JSON，写法见 plan brief 或 docs/08")
    p = add("choose", _plan_choose, "选定一版计划", to=outline)
    p.add_argument("plan")
    p.add_argument("--by", required=True, help="由谁选定")
    p.add_argument("--expect", help="看到的当前版本。放弃当前方向、改用另一版时必填")
    p = add("remind", _plan_remind, "列出到期、逾期、依据变动、漏收、重复等提醒", to=outline)
    p.add_argument("book")
    p.add_argument("--plan", help="检查没有选用的一版")
    _moment_arguments(p)
    p = add("show", _plan_show, "读取一版计划的全部内容，默认当时选定的", to=outline)
    p.add_argument("book")
    p.add_argument("--plan")
    p.add_argument("--through", metavar="SCENE", help="回看写到这一场时选定的计划")
    p = add("list", _plan_list, "列出全部版本，包括没有选用的", to=outline)
    p.add_argument("book")
    p = add("trace", _plan_trace, "一项计划从最初到某一版的历次改动和理由", to=outline)
    p.add_argument("plan")
    p.add_argument("id")

    group = commands.add_parser("write", help="创作：查原文、推演、写稿、改稿和选稿，逐步留底")
    craft = group.add_subparsers(dest="write_command", required=True)
    p = add("start", _write_start, "用一份编好的上下文开始写一场，设置相同就接着原来的进度", to=craft)
    p.add_argument("context")
    p.add_argument("--scene", required=True, help="要写的场编号。已有正文的场，原稿也参加选稿")
    p.add_argument("--no-rehearse", action="store_true", help="关掉人物推演")
    p.add_argument("--opinions", action="store_true", help="让主创看到审稿意见，默认只留底")
    p.add_argument("--turns", type=int, default=writing.TURNS, help="主创最多回几轮")
    p.add_argument("--after", metavar="WORK", help="同一章里前一场的创作，接着它选定的稿子写")
    p.add_argument("--carry", action="append", metavar="WORK:d1", help="从另一项创作带来一稿")
    _again_argument(p)
    p = add("draft", _write_draft, "放进一份现成的候选稿", to=craft)
    p.add_argument("work")
    p.add_argument("file")
    p.add_argument("--source", required=True, help="来自哪里")
    p = add("note", _write_note, "记下作者的要求、核验发现或审稿意见", to=craft)
    p.add_argument("work")
    p.add_argument("file")
    p.add_argument("--role", choices=list(writing.ROLES), required=True)
    p.add_argument("--by", required=True, help="谁提出的")
    p = add("brief", _write_brief, "写出下一步要发出的文字，不消耗用量", to=craft)
    p.add_argument("work")
    p.add_argument("--out", required=True, help="输出目录")
    p = add("submit", _write_submit, "交回下一步的回件", to=craft)
    p.add_argument("work")
    p.add_argument("file")
    p.add_argument("--model", required=True, help="实际使用的模型")
    p.add_argument("--run", required=True, help="这次独立运行的标识")
    p.add_argument("--fixed", action="store_true", help="预先写好的固定回件，只用来检验程序")
    p = add("choose", _write_choose, "由真人直接选定一稿", to=craft)
    p.add_argument("work")
    p.add_argument("draft")
    p.add_argument("--by", required=True, help="由谁选定")
    p.add_argument("--why", required=True, help="理由")
    p = add("show", _write_show, "进度、各稿来历和下一步", to=craft)
    p.add_argument("work")
    p.add_argument("--full", action="store_true", help="附上每一步的文字")
    p = add("text", _write_text, "写出各稿的文字", to=craft)
    p.add_argument("work")
    p.add_argument("--out", required=True, help="输出目录")
    p = add("check", _write_check, "判断依据还在不在，能不能接着写", to=craft)
    p.add_argument("work")

    group = commands.add_parser("vet", help="核验：选定的稿子能不能作为后文的依据，不能关闭")
    checks = group.add_subparsers(dest="vet_command", required=True)
    p = add("start", _vet_start, "开始核验一章，给出这一章最后一场的创作", to=checks)
    p.add_argument("work")
    p.add_argument("--turns", type=int, default=vetting.TURNS, help="通读的一方最多回几轮，含查原文")
    p.add_argument("--limit", type=int, default=vetting.LIMIT, help="一次通读请求的参考输入上限")
    _again_argument(p)
    p = add("brief", _vet_brief, "做完程序检查，写出下一步要发出的文字，不消耗用量", to=checks)
    p.add_argument("vet")
    p.add_argument("--out", required=True, help="输出目录")
    p = add("submit", _vet_submit, "交回下一步的回件", to=checks)
    p.add_argument("vet")
    p.add_argument("file")
    p.add_argument("--model", required=True, help="实际使用的模型")
    p.add_argument("--run", required=True, help="这次独立运行的标识")
    p.add_argument("--fixed", action="store_true", help="预先写好的固定回件，只用来检验程序")
    p = add("answer", _vet_answer, "给一处发现补上出处，之后再复核一次", to=checks)
    p.add_argument("vet")
    p.add_argument("finding")
    p.add_argument("--at", action="append", metavar="场/段", help="前文或稿子里的出处，可重复")
    p.add_argument("--by", required=True, help="谁答复的")
    p.add_argument("--why", required=True, help="说明")
    p = add("rule", _vet_rule, "由真人裁决一处发现不成问题，只对这份稿子有效", to=checks)
    p.add_argument("vet")
    p.add_argument("finding")
    p.add_argument("--by", required=True, help="由谁裁决")
    p.add_argument("--why", required=True, help="理由")
    p = add("send", _vet_send, "把没解决的发现交回主创，列出要重写的创作", to=checks)
    p.add_argument("vet")
    p = add("listen", _vet_listen, "主创留用原稿时，取想法里给出的新出处再复核", to=checks)
    p.add_argument("vet")
    p = add("show", _vet_show, "进度、各处发现和下一步", to=checks)
    p.add_argument("vet")
    p.add_argument("--full", action="store_true", help="附上每一步")
    p = add("check", _vet_check, "判断能不能放行", to=checks)
    p.add_argument("vet")

    group = commands.add_parser("commit", help="生效与定稿：提交、确认、改稿影响、复核和撤回")
    entry = group.add_subparsers(dest="commit_command", required=True)
    p = add("preview", _commit_preview, "提交之前先看改了什么、哪些后文会暂停，不写入", to=entry)
    p.add_argument("vet")
    _needs_argument(p)
    p = add("accept", _commit_accept, "提交核验通过的一章，成为暂定稿", to=entry)
    p.add_argument("vet")
    _needs_argument(p)
    _commit_arguments(p)
    p = add("takeover", _commit_takeover, "接管直接导入的正文，登记它们的依据", to=entry)
    p.add_argument("book")
    _needs_argument(p)
    _commit_arguments(p, why=True)
    p = add("status", _commit_status, "各场的效力，以及等着复核的场和原因", to=entry)
    p.add_argument("book")
    p = add("sheet", _commit_sheet, "写出确认单和对应的原文，供真人阅读", to=entry)
    p.add_argument("book")
    p.add_argument("--chapters", help="只要这几章，如 12 或 12-20")
    p.add_argument("--out", required=True, help="输出目录")
    p = add("confirm", _commit_confirm, "真人看过以后交回确认单，成为定稿", to=entry)
    p.add_argument("book")
    p.add_argument("sheet", help="commit sheet 写出的 confirm.json")
    p.add_argument("--chapters", help="只确认其中几章，如 12 或 12-20")
    _commit_arguments(p)
    p = add("withdraw", _commit_withdraw, "撤回一次提交，换回先前的稿子，同样对照后文", to=entry)
    p.add_argument("book")
    p.add_argument("commit", help="回执里的提交编号")
    _commit_arguments(p, why=True)
    p = add("keep", _commit_keep, "复核后认为不用改，写明现在凭什么仍然成立", to=entry)
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("--evidence", action="append", metavar="“场/段 原句”", help="仍然成立的依据，可重复")
    _commit_arguments(p, why=True)
    p = add("suspect", _commit_suspect, "程序没有登记到的牵连，先暂停等复核", to=entry)
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("--at", metavar="场/段", help="受牵连的一处")
    p.add_argument("--quote", help="那一处的原句")
    _commit_arguments(p, why=True)
    p = add("recheck", _commit_recheck, "原文不改，按现在的前文重新核验，给出要核验的创作", to=entry)
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("--by", required=True, help="由谁复核")
    p = add("revise", _commit_revise, "交回真人改过的一场，给出要核验的创作", to=entry)
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("file", help="改过的整场文字")
    p.add_argument("--by", required=True, help="由谁改的")
    p = add("trail", _commit_trail, "一场从头到尾的生效、暂停和定稿经过", to=entry)
    p.add_argument("book")
    p.add_argument("scene")
    p = add("diff", _commit_diff, "两稿逐段对照，默认与先前的那一稿比", to=entry)
    p.add_argument("book")
    p.add_argument("scene")
    p.add_argument("--from", dest="base", help="较早的修订")
    p.add_argument("--to", help="较晚的修订，默认当前修订")
    p = add("audit", _commit_audit, "从头重算一遍，核对暂停的场与逐次累积的是否一致", to=entry)
    p.add_argument("book")

    group = commands.add_parser("run", help="模型任务：用自己的 Claude 套餐调用，按授权计量，可中断续做")
    jobs = group.add_subparsers(dest="run_command", required=True)
    add("account", _run_account, "核对登录方式和套餐余量，不消耗用量", to=jobs)
    p = add("limit", _run_limit, "登记用量授权并重新计数，不带参数时查看已用多少", to=jobs)
    p.add_argument("--tokens", type=int, help="最多处理多少 token，输入、缓存和输出都算")
    p.add_argument("--calls", type=int, help="最多调用几次")
    p.add_argument(
        "--five-hour", type=int, default=50, metavar="百分比", help="套餐五小时用量到此停下，默认 50"
    )
    p.add_argument("--weekly", type=int, default=50, metavar="百分比", help="套餐每周用量到此停下，默认 50")
    p.add_argument("--by", default="", help="授权人")
    p.add_argument("--words", default="", help="授权人的原话")
    p = add("model", _run_model, "查看或更换一本书某个用途的模型，不影响其他用途和其他书", to=jobs)
    p.add_argument("book")
    p.add_argument("purpose", nargs="?", choices=list(run.PURPOSES))
    p.add_argument("--model", help="完整型号")
    p.add_argument("--effort", choices=claude.EFFORTS)
    p.add_argument("--output", type=int, help="单次输出上限，含思考")
    p.add_argument("--minutes", type=int, help="单次时限")
    p.add_argument("--by", default="", help="由谁决定")
    add("recover", _run_recover, "处理中断留下的请求，已完成的照常采用", to=jobs)
    p = add("usage", _run_usage, "按用途汇总次数、结果和用量，对照事前估算", to=jobs)
    p.add_argument("book", nargs="?")
    p = add("show", _run_show, "查看一项任务的配置、来源和全部回执", to=jobs)
    p.add_argument("id", help="任务或尝试编号")
    p = add("ping", _run_ping, "只发一句话，核对能否接通和实际型号", to=jobs)
    _again_argument(p)
    p = add("memory", _run_memory, "提取、查漏、复核并登记候选变化", to=jobs)
    p.add_argument("book")
    p.add_argument("--scene", action="append", required=True, help="要提取的场，可重复")
    p.add_argument("--task", action="append", choices=memory.TASKS, help="默认两项都做")
    _again_argument(p)
    p = add("plan", _run_plan, "让主创提出一版长线计划并检查，不会自动选用", to=jobs)
    p.add_argument("book")
    _moment_arguments(p)
    _again_argument(p)
    p = add("context", _run_context, "发出一份编好的上下文材料，文字存到输出目录，不进书稿库", to=jobs)
    p.add_argument("context")
    p.add_argument("--out", required=True, help="输出目录")
    _again_argument(p)

    p = add("write", _run_write, "把一项创作做到选定一稿，或说明缺什么而停下", to=jobs)
    p.add_argument("work")
    p = add("vet", _run_vet, "核验一章，做到通过或停在待核", to=jobs)
    p.add_argument("work", help="这一章最后一场的创作")
    p.add_argument("--fix", type=int, default=0, help="没解决的发现最多交回主创几次，默认不交")
    _again_argument(p)
    p = add("read", _run_read, "文学盲读，默认只观察，不影响创作和核验", to=jobs)
    p.add_argument("work")
    p.add_argument("--draft", metavar="d1", help="读哪一稿，默认读选定的")
    p.add_argument("--report", action="store_true", help="把读后意见交给主创，主创可以不采纳")
    _again_argument(p)
    p = add("impact", _run_impact, "改稿以后另查没有登记到的牵连，指出来的先暂停等复核", to=jobs)
    p.add_argument("book")
    p.add_argument("commit", help="改稿那次的提交编号")
    _again_argument(p)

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
    p = add("replay", _bench_replay, "用固定回件检验故事状态的推算", needs_library=False, to=bench)
    p.add_argument("directory")
    p.add_argument("--workspace", required=True, help="存放临时书稿库的目录")
    p = add("context", _bench_context, "比较三组取材能不能送到所需依据", needs_library=False, to=bench)
    p.add_argument("source", help="合成长卷目录，或《三国演义》的 sanguo_docs.json")
    p.add_argument("--workspace", required=True, help="存放临时书稿库的目录")
    p.add_argument("--limit", type=int, default=context_bench.LIMIT, help="三组共同的输入上限")
    p = add("longline", _bench_longline, "逐章更新计划，核对每章的提醒", needs_library=False, to=bench)
    p.add_argument("source", help="合成长卷目录，或《三国演义》的 sanguo_docs.json")
    p.add_argument("--workspace", required=True, help="存放临时书稿库的目录")
    p.add_argument("--seed", type=int, default=1, help="排长线日程用的随机种子")
    p = add("vetting", _bench_vetting, "在长卷末尾接候选稿，检验程序硬检查", needs_library=False, to=bench)
    p.add_argument("directory")
    p.add_argument("--workspace", required=True, help="存放临时书稿库的目录")
    p = add("commit", _bench_commit, "在长卷里改稿，检验暂停、复核和撤回", needs_library=False, to=bench)
    p.add_argument("directory")
    p.add_argument("--workspace", required=True, help="存放临时书稿库的目录")
    p = add("extract-make", _bench_extract_make, "把提取测试的原文入库，写出交给 AI 的材料", to=bench)
    p.add_argument("--work", action="append", choices=extraction.WORKS, help="默认全部")
    p.add_argument("--out", required=True)
    p = add("extract-score", _bench_extract_score, "对照隐藏标注，给提取结果评分", to=bench)
    p.add_argument("extract")
    p.add_argument("--audit", required=True)
    p.add_argument("--review")
    for name, text in (
        ("trial-plan", "列出推演、盲选、查或停的真实检验题目和用量估算，不调用模型"),
        ("trial-run", "用套餐做真实检验，先用 run limit 登记授权。中断后重跑会接着做"),
        ("trial-score", "按事先定好的判法列出已有结果，不调用模型"),
        ("vet-plan", "列出核验的真实检验题目和用量估算，不调用模型"),
        ("vet-run", "用套餐做核验的真实检验，先用 run limit 登记授权。中断后重跑会接着做"),
        ("vet-score", "统计漏报、误报和误改，不调用模型"),
    ):
        p = add(name, _bench_trial, text, to=bench)
        p.add_argument("--rounds", type=int, choices=trial.ROUNDS, default=1, help="独立做几轮")
    return parser


def _again_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--again", type=int, default=0, metavar="N", help="另要一份独立的回件，如 1、2")


def _needs_argument(parser: argparse.ArgumentParser) -> None:
    text = '补写程序看不出的依据，JSON，如 {"c13": [{"absent": [["周老师"], ["同意", "答应"]]}]}'
    parser.add_argument("--needs", metavar="FILE", help=text)


def _commit_arguments(parser: argparse.ArgumentParser, *, why: bool = False) -> None:
    parser.add_argument("--by", required=True, help="由谁决定")
    if why:
        parser.add_argument("--why", required=True, help="理由")
    parser.add_argument("--request", help="请求编号。没收到回执时用同一编号重试，不会重复生效")


def _moment_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--through", metavar="SCENE", help="截至这一场，默认写到的最后一场")
    parser.add_argument("--chapter", type=int, help="接下来要写第几章，默认下一章")


def _lookup_arguments(parser: argparse.ArgumentParser, name: str) -> None:
    if name == "search":
        parser.add_argument("term", nargs="+", help="要查的词，几种说法用 | 隔开")
        parser.add_argument("--limit", type=int, default=8, help="最多返回几处")
        parser.add_argument("--characters", type=int, default=240, help="每处前后共取多少字")
    elif name == "open":
        parser.add_argument("at", help="出处，如 c12/p3")
        parser.add_argument("--characters", type=int, help="只取前后共这么多字")


def _emit(value: Any, stream: Any = None) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2), file=stream or sys.stdout)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "init" or args.needs_library:
            if not args.db:
                raise InvalidInput("请用 --db 或环境变量 NOCELAIOS_DB 指明书稿库文件")
        if args.needs_library:
            path = private_path(args.db)
            if args.command == "run" or getattr(args, "bench", None) in {"trial-run", "vet-run"}:
                private_path(f"{path}.runs", directory=True)  # 请求和回件会暂存在这里
            with Library.open(path) as library:
                result = args.action(library, args)
        else:
            result = args.action(args)
    except StaleSource as error:
        _emit(error.as_dict(), sys.stderr)
        return 3
    except Paused as error:
        _emit(error.as_dict(), sys.stderr)
        return 4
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
