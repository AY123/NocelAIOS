"""模型任务：登记、发出、核对、记录消耗，中断后接着做。

流程：
1. 一项任务由书、用途、材料、模型配置和实际发出的文字确定。同一任务已有可用结果时直接返回，不再调用。
2. 发出前核对用量授权、套餐余量、登录方式和材料是否仍然有效，登记一次尝试后才发出。
3. 回件核对型号和格式，确认材料没有过期，再交给原有的提交入口。回执与提交在同一个事务内完成。
4. 每条命令对每项任务最多调用一次。没有得到可用回件就停下说明原因，重跑同一条命令从停下的地方接着做。

换模型只影响指定的书和用途，旧任务仍按原配置结束。任何情况下都不自动改用别的模型或付费方式。
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import claude, commit, context, impact, longline, memory, reading, vetting, writing
from . import plan as plans
from .errors import Conflict, InvalidInput, NocelError, NotFound, Paused, StaleSource
from .library import Library
from .text import digest, tokens

Json = dict[str, Any]

FORMAT = "n04-1"
PURPOSES = {
    "extract": "提取故事变化",
    "audit": "独立查漏",
    "review": "复核疑点",
    "plan": "制订长线计划",
    "write": "主创执笔，或按上下文材料作答",
    "rehearse": "人物推演",
    "select": "盲选候选稿",
    "judge": "通读候选稿，核对事实、知情和揭示",
    "second": "复核核稿发现",
    "read": "文学盲读",
    "impact": "另查改稿牵连到的后文",
}
DEFAULT = {"provider": claude.PROVIDER, "model": "claude-opus-5-6", "effort": "medium"}
DEFAULT |= {"output": 64000, "minutes": 30}
TRIES = 3  # 同一任务几次都没有可用回件，应当查材料或说明，不再重试
PING = "只回复一个字：通"
_PING_OUTPUT = 4000  # 连通试验只占很小的授权

# 各种没有得到可用回件的情形，以及接下来怎么办
OUTCOMES = {
    "limit": "套餐用量已用完，到重置时间后重跑",
    "account": "登录失效或账号受限，请在这台电脑上重新登录 Claude Code 后重跑",
    "unavailable": "服务暂时不可用，稍后重跑",
    "unsent": "程序没有启动成功，没有发出请求",
    "invalid": "请求被服务方拒绝",
    "refused": "模型拒绝了这次请求",
    "truncated": "回件超过输出上限，已停止自行续写。可以调高 output 或减少一次处理的场",
    "timeout": "超过时限，已停止",
    "stopped": "已按要求停止",
    "lost": "程序中断，没有收到完整回件",
    "swapped": "实际作答的不是指定的模型，回件没有采用",
    "unusable": "回件不符合格式，没有采用",
    "stale": "等待期间原文、记忆或计划已改，回件没有采用",
}
_WASTED = {"invalid", "refused", "truncated", "timeout", "lost", "swapped", "unusable"}


# ---- 按书和用途选择模型 ----


def setting(library: Library, book: str | None, purpose: str) -> Json:
    if book is None:
        return {**DEFAULT, "output": _PING_OUTPUT}
    return {**DEFAULT, **(library.run_setting(book, purpose) or {})}


def configure(library: Library, book: str, purpose: str, changes: Mapping[str, Any], by: str) -> Json:
    """只改一本书的一个用途。正在进行的任务仍按原配置结束。"""
    if purpose not in PURPOSES:
        raise InvalidInput("不认识的用途", purpose=purpose, known=list(PURPOSES))
    config = {**setting(library, book, purpose), **{k: v for k, v in changes.items() if v is not None}}
    claude.check_model(config["model"])
    if config["effort"] not in claude.EFFORTS:
        raise InvalidInput("effort 不在可选范围内", effort=config["effort"], known=list(claude.EFFORTS))
    if not 1000 <= config["output"] <= 128000 or not 1 <= config["minutes"] <= 240:
        raise InvalidInput("输出上限须为 1000 至 128000，时限须为 1 至 240 分钟")
    library.set_run_setting(book, purpose, config, _name(by))
    return config


# ---- 用量授权 ----


def allow(
    library: Library, by: str, words: str, *, total: int, calls: int | None, five_hour: int, weekly: int
) -> Json:
    """登记一次授权，从现在起重新计数。words 是授权人的原话。"""
    if total < 1 or (calls is not None and calls < 1):
        raise InvalidInput("总量和次数须为正整数")
    if not all(1 <= share <= 95 for share in (five_hour, weekly)):
        raise InvalidInput("套餐占用上限须为 1 至 95，留出余量以免动用额外付费")
    limits = {"tokens": total, "calls": calls, "five_hour": five_hour, "weekly": weekly}
    library.set_allowance({**limits, "words": _name(words)}, _name(by))
    return spent(library)


def spent(library: Library) -> Json:
    """现行授权和已用数量。用量不明的按发出前的最高估计计算。"""
    limits = library.allowance()
    if limits is None:
        raise Paused("还没有设定用量上限，先用 run limit 登记授权人同意的上限")
    mine = [a for a in library.attempts() if a["allowance"] == limits["id"]]
    used = sum(_used(a) for a in mine)
    return {
        "allowance": limits,
        "used": {"tokens": used, "calls": len(mine), "unknown": sum(_unknown(a) for a in mine)},
        "left": {
            "tokens": max(0, limits["tokens"] - used),
            "calls": None if limits["calls"] is None else max(0, limits["calls"] - len(mine)),
        },
        "paid": any(a["receipt"] and a["receipt"]["paid"] for a in mine),
    }


def _unknown(attempt: Json) -> bool:
    return attempt["receipt"] is None or attempt["receipt"]["usage"] is None


def _used(attempt: Json) -> int:
    return attempt["reserved"] if _unknown(attempt) else sum(attempt["receipt"]["usage"].values())


def _within(library: Library, reserved: int) -> int:
    """核对授权，返回这次尝试要记在哪一份授权名下。"""
    state = spent(library)
    if state["paid"]:
        raise Paused(
            "上一次调用动用了套餐以外的付费用量，已停下。请先在 Claude 的用量设置里关闭额外用量，再重新授权"
        )
    if state["left"]["calls"] == 0:
        raise Paused("已到授权的调用次数，需要重新授权", **state["used"])
    if reserved > state["left"]["tokens"]:
        raise Paused("剩余授权不够这一次最多可能用到的量，没有发出", needed=reserved, **state["left"])
    return state["allowance"]["id"]


def _room(library: Library, directory: Path, model: str) -> None:
    """核对套餐余量。能查到就用实时数字，查不到就用最近一次回执里还没过期的数字。"""
    limits = spent(library)["allowance"]
    receipts = [a["receipt"] for a in library.attempts() if a["receipt"]]
    now = time.time()
    if receipts and receipts[-1]["outcome"] == "limit" and (receipts[-1].get("resets") or 0) > now:
        raise Paused(OUTCOMES["limit"], resets=_clock(receipts[-1]["resets"]))
    live = claude.plan_usage(directory)
    if live is None:
        recent = next((r["windows"] for r in reversed(receipts) if r["windows"]), {})
        windows = {k: w for k, w in recent.items() if (w["resets"] or 0) > now}
    else:
        windows = live["windows"]
    family = model.split("-")[1]  # 有的套餐另给某一类模型单独的每周上限
    for name, label, cap in (
        ("five_hour", "五小时", limits["five_hour"]),
        ("seven_day", "每周", limits["weekly"]),
        (f"seven_day_{family}", f"{family} 每周", limits["weekly"]),
    ):
        window = windows.get(name)
        if window and window["used"] >= cap:
            message = f"套餐的{label}用量已到设定的 {cap}%，没有发出"
            raise Paused(message, used=window["used"], resets=_clock(window["resets"]))


def _clock(moment: Any) -> str | None:
    if isinstance(moment, (int, float)):
        return datetime.fromtimestamp(moment, UTC).isoformat(timespec="seconds")
    return moment


# ---- 任务 ----


def _text(library: Library, source: Mapping[str, Any]) -> str:
    """从来源重新得出要发出的完整文字。来源过期时拒绝，所以也用来核对回件是否迟到。"""
    kind = source["kind"]
    if kind == "packet":
        return memory.render_brief(library, source["packet"])
    if kind == "review":
        return memory.review_brief(library, *source["of"])
    if kind == "plan":
        return longline.brief(library, source["book"], through=source["through"], chapter=source["chapter"])
    if kind == "context":
        return context.render(library, context.require_usable(library, source["context"]))
    if kind == "work":
        return writing.brief(library, _move(source))
    if kind == "vet":
        return vetting.brief(library, _move(source))
    if kind == "read":
        return reading.material(library, source["work"], source["draft"])
    if kind == "impact":
        return impact.brief(library, source["book"], source["commit"], source.get("lines"))
    return PING


def _move(source: Mapping[str, Any]) -> Json:
    return {k: v for k, v in source.items() if k != "kind"}


def job(
    library: Library,
    book: str | None,
    purpose: str,
    source: Json,
    *,
    again: int = 0,
    config: Json | None = None,
) -> str:
    """登记一项任务。内容相同就是同一项，again 用来有意再要一份独立的回件。

    config 是开始创作时定下的模型设置，不给就用现在的。
    """
    config = config or setting(library, book, purpose)
    text = _text(library, source)
    payload = {
        **{"format": FORMAT, "book": book, "purpose": purpose, "source": source, "config": config},
        **{"system": digest(claude.SYSTEM)[:16], "prompt": digest(text), "estimate": tokens(text)},
        **({"again": again} if again else {}),
        **({"text": text} if source["kind"] == "plan" else {}),  # 规划材料会随计划变化，留下当时的原文
    }
    return library.save_entry("job", book, payload)[0]


def workspace(library: Library) -> Path:
    """正在进行的请求放在书稿库旁边，得到回执后删除。"""
    path = library.path.with_name(library.path.name + ".runs")
    for folder in (path, path / "empty"):
        folder.mkdir(exist_ok=True, mode=0o700)
    return path


def perform(library: Library, job_id: str) -> Json:
    """取得一项任务的可用回件，返回登记它的回执。已有结果时不再调用。"""
    recover(library)
    earlier = library.attempts(job_id)
    for attempt in earlier:
        if attempt["receipt"] is None:
            raise Paused("这项任务正在另一处运行，等它结束后重跑即可", job=job_id, attempt=attempt["id"])
        if attempt["receipt"]["outcome"] == "done":
            return {**attempt["receipt"], "attempt": attempt["id"], "reused": True}
    wasted = [a["receipt"]["outcome"] for a in earlier if a["receipt"]["outcome"] in _WASTED]
    if len(wasted) >= TRIES:
        message = f"同一任务已有 {TRIES} 次没有得到可用回件，不再重试。请先查明原因，再改配置或材料"
        raise Paused(message, job=job_id, outcomes=wasted)
    payload = library.load_entry("job", job_id)
    config = payload["config"]
    text = _text(library, payload["source"])
    if digest(text) != payload["prompt"] or digest(claude.SYSTEM)[:16] != payload["system"]:
        raise StaleSource("材料已更新，请重新登记任务", job=job_id)
    directory = workspace(library)
    reserved = payload["estimate"] + claude.OVERHEAD + config["output"]
    _within(library, reserved)
    claude.account()
    _room(library, directory / "empty", config["model"])
    with library.transaction():
        attempt = library.begin_attempt(job_id, _within(library, reserved), reserved)
        lock = _claim(_files(directory, attempt))  # 先占住再登记，别处才不会误判为中断
    with lock:
        receipt = _settle(library, attempt, _send(directory, attempt, text, config, lock))
    if receipt["outcome"] != "done":
        kept = {k: receipt[k] for k in ("reason", "problems") if receipt.get(k)}
        if receipt.get("resets"):
            kept["resets"] = _clock(receipt["resets"])
        raise Paused(
            OUTCOMES[receipt["outcome"]], outcome=receipt["outcome"], job=job_id, attempt=attempt, **kept
        )
    return {**receipt, "attempt": attempt, "reused": False}


def _files(directory: Path, attempt: str) -> dict[str, Path]:
    return {name: directory / f"{attempt}.{name}" for name in ("in", "out", "err", "lock")}


def _claim(files: Mapping[str, Path]) -> Any:
    """占住一次尝试。返回 None 表示别处正在进行。

    锁由发出请求的子进程一起持有，两边都退出后才释放，所以能看出中断后的请求是否还在进行。
    """
    lock = open(files["lock"], "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


def _send(directory: Path, attempt: str, text: str, config: Mapping[str, Any], lock: Any) -> str | None:
    """发出并等待。返回由这里主动停止的原因，正常结束返回 None。"""
    files = _files(directory, attempt)
    _write(files["in"], text)
    environment = claude.environment() | {"CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(config["output"])}
    with (
        open(files["in"], "rb") as given,
        open(files["out"], "wb") as out,
        open(files["err"], "wb") as err,
    ):
        process = subprocess.Popen(
            claude.command(config),
            **{"stdin": given, "stdout": out, "stderr": err, "cwd": directory / "empty"},
            **{"env": environment, "pass_fds": (lock.fileno(),), "start_new_session": True},
        )
        deadline = time.monotonic() + config["minutes"] * 60
        try:
            with open(files["out"], encoding="utf-8", errors="replace") as stream:
                pending = ""
                while process.poll() is None:
                    pending += stream.read()
                    *lines, pending = pending.split("\n")
                    if any(claude.must_stop(e) for e in claude.events(lines)):
                        claude.stop(process)
                    elif time.monotonic() > deadline:
                        claude.stop(process)
                        return "timeout"
                    else:
                        time.sleep(0.2)
        except KeyboardInterrupt:
            claude.stop(process)
            return "stopped"
    return None


def _write(path: Path, text: str) -> None:
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as stream:
        stream.write(text)


def recover(library: Library) -> list[Json]:
    """处理中断留下的请求。回件完整的照常采用，仍在进行的不动，其余记为没有收到。"""
    settled = []
    for attempt in library.attempts():
        if attempt["receipt"] is not None:
            continue
        lock = _claim(_files(workspace(library), attempt["id"]))
        if lock is not None:
            with lock:
                outcome = _settle(library, attempt["id"], None)["outcome"]
            settled.append({"attempt": attempt["id"], "job": attempt["job"], "outcome": outcome})
    return settled


def _settle(library: Library, attempt: str, ending: str | None) -> Json:
    """读回件、核对、提交并登记回执。中途再次中断时可以重做，不会重复提交。"""
    files = _files(workspace(library), attempt)
    entry = next(a for a in library.attempts() if a["id"] == attempt)
    if entry["receipt"] is not None:  # 别处已经处理完
        files["lock"].unlink(missing_ok=True)
        return entry["receipt"]
    payload = library.load_entry("job", entry["job"])
    lines: list[str] = []
    if files["out"].exists():
        lines = files["out"].read_text(encoding="utf-8", errors="replace").split("\n")
    receipt = claude.read(lines, payload["config"]["model"])
    if receipt["outcome"] == "lost" and ending:
        receipt["outcome"] = ending
    if receipt["outcome"] in {"unsent", "lost"} and files["err"].exists():
        receipt["reason"] = files["err"].read_text(encoding="utf-8", errors="replace").strip()[-500:]
    with library.transaction():
        if receipt["outcome"] == "replied":
            receipt |= _deliver(library, attempt, payload, receipt)
            if "reply" in receipt:
                receipt["text"] = ""  # 原文已存为回件，不重复存放
        library.end_attempt(attempt, receipt)
    for path in files.values():
        path.unlink(missing_ok=True)
    return receipt


# ---- 把回件交给原有入口 ----


def _deliver(library: Library, attempt: str, payload: Json, receipt: Json) -> Json:
    source, text = payload["source"], receipt["text"]
    if not text.strip():
        return {"outcome": "unusable", "reason": "回件是空的"}
    try:
        if digest(_text(library, source)) != payload["prompt"]:
            return {"outcome": "stale"}
    except StaleSource as error:
        return {"outcome": "stale", "reason": error.message}
    try:
        return {"outcome": "done", **_submit(library, attempt, payload, receipt["models"][0], text)}
    except StaleSource as error:
        return {"outcome": "stale", "reason": error.message}
    except NocelError as error:
        details = {k: v for k, v in error.details.items() if k in {"problems", "reason", "line", "fields"}}
        problems = {"problems": details} if details else {}
        return {"outcome": "unusable", "reason": error.message, **problems}


def _submit(library: Library, attempt: str, payload: Json, model: str, text: str) -> Json:
    source, purpose = payload["source"], payload["purpose"]
    if source["kind"] in {"packet", "review"}:
        memory.check_reply(library, source["packet"], text, review=purpose == "review")
        reviews = source.get("of", ())
        origin = {"role": purpose, "model": model, "run": attempt, "reviews": reviews}
        return {"reply": memory.submit(library, source["packet"], text, **origin)[0]}
    if source["kind"] == "plan":
        value = _json(text)
        if value.get("book") != source["book"]:
            raise InvalidInput("回件写的是另一本书")
        return {"plan": plans.propose(library, value)[0]}
    if source["kind"] == "context":
        sent = context.delivered(library, source["context"], _text(library, source))
        if not sent["complete"]:
            raise InvalidInput("发出的文字缺少必需项")
        return {"checked": sent["checked"]}
    if source["kind"] == "work":
        move = _move(source)
        if move["do"] == writing.TURN:
            package = writing.load(library, move["work"]).payload["context"]
            if not context.delivered(library, package, _text(library, source))["complete"]:
                raise InvalidInput("发出的文字缺少必需项")
        step = writing.record(library, move, text, {"attempt": attempt, "model": model})
        return {"step": step["number"]}
    if source["kind"] == "vet":
        move = _move(source)
        if move["do"] in {vetting.JUDGE, vetting.SECOND}:
            package = vetting.load(library, move["vet"]).ready["context"]
            if not context.delivered(library, package, _text(library, source))["complete"]:
                raise InvalidInput("发出的文字缺少必需项")
        step = vetting.record(library, move, text, {"attempt": attempt, "model": model})
        return {"step": step["number"]}
    if source["kind"] == "read":
        origin = {"attempt": attempt, "model": model}
        return {"reading": reading.record(library, source["work"], source["draft"], text, origin)}
    if source["kind"] == "impact":
        return impact.read(library, source["book"], source["commit"], source.get("lines"), text)
    return {}


def _json(text: str) -> Json:
    body = re.sub(r"^\s*```\w*\s*\n|\n\s*```\s*$", "", text.strip())
    try:
        value = json.loads(body)
    except ValueError as error:
        raise InvalidInput("回件不是有效的 JSON", reason=str(error)) from None
    if not isinstance(value, dict):
        raise InvalidInput("回件须为一个 JSON 对象")
    return value


# ---- 完整的一步 ----


def remember(
    library: Library, book: str, scenes: Sequence[str], *, tasks: Sequence[str] = memory.TASKS, again: int = 0
) -> Json:
    """提取、独立查漏，有疑点再复核，然后登记候选变化。中途停下后重跑会跳过已完成的步骤。"""
    packet = memory.brief(library, book, scenes, tasks=tasks)[0]
    source = {"kind": "packet", "packet": packet}
    done = {}
    for role in ("extract", "audit"):
        done[role] = perform(library, job(library, book, role, source, again=again))
    pair = [done[role]["reply"] for role in ("extract", "audit")]
    result = memory.assess(library, *pair)
    if memory.doubtful(result):
        source = {"kind": "review", "packet": packet, "of": pair}
        done["review"] = perform(library, job(library, book, "review", source, again=again))
        result = memory.assess(library, *pair, done["review"]["reply"])
    set_id = memory.register(library, *pair, *([done["review"]["reply"]] if "review" in done else []))[0]
    return {
        **{"set": set_id, "packet": packet, "counts": result["counts"], "problems": result["problems"]},
        "steps": {role: brief_receipt(receipt) for role, receipt in done.items()},
    }


def outline(
    library: Library, book: str, *, through: str | None = None, chapter: int | None = None, again: int = 0
) -> Json:
    """让主创提出一版计划。只保存，不自动选定。"""
    through = through or longline.last_scene(library, book)
    source = {"kind": "plan", "book": book, "through": through, "chapter": chapter}
    receipt = perform(library, job(library, book, "plan", source, again=again))
    return {"plan": receipt["plan"], "step": brief_receipt(receipt)}


def answer(library: Library, context_id: str, *, again: int = 0) -> Json:
    """发出一份编好的上下文材料，取回文字。文字只留在回执里，不进入书稿库。"""
    book = context.load(library, context_id).request.book
    source = {"kind": "context", "context": context_id}
    receipt = perform(library, job(library, book, "write", source, again=again))
    return {"text": receipt["text"], "step": brief_receipt(receipt)}


def begin(library: Library, context_id: str, scene: str, **options: Any) -> str:
    """开始一项创作，记下现在的模型设置。以后换模型只影响新开始的创作。"""
    book = context.load(library, context_id).request.book
    models = {p: setting(library, book, p) for p in writing.PURPOSES.values()}
    return writing.start(library, context_id, scene, models=models, **options)


def compose(library: Library, work_id: str) -> Json:
    """把一项创作做到选定一稿，或主创说明缺什么而停下。中途停下后重跑会接着做。"""
    receipts = []
    while True:
        work = writing.load(library, work_id)
        move = writing.next_move(library, work)
        if move["do"] == writing.SETTLE:
            writing.settle(library, work_id)
            continue
        if move["do"] in {writing.DONE, writing.HELD}:
            steps = [{"purpose": p, **brief_receipt(r)} for p, r in receipts]
            return {**writing.show(library, work_id), "ok": move["do"] == writing.DONE, "steps": steps}
        receipts.append((writing.PURPOSES[move["do"]], advance(library, work, move)))


def advance(library: Library, work: writing.Work, move: Mapping[str, Any]) -> Json:
    """只做一项创作的下一步，按开始时定下的模型设置调用一次。"""
    purpose = writing.PURPOSES[move["do"]]
    source = {"kind": "work", "work": work.id, **move}
    return perform(
        library, job(library, work.book, purpose, source, config=work.payload["models"].get(purpose))
    )


def begin_vet(library: Library, work_id: str, **options: Any) -> str:
    """开始核验一章，记下现在的模型设置。"""
    book = writing.load(library, work_id).book
    models = {p: setting(library, book, p) for p in vetting.PURPOSES.values()}
    return vetting.start(library, work_id, models=models, **options)


def vet(library: Library, work_id: str, *, fix: int = 0, again: int = 0) -> Json:
    """核验一章，做到通过或停在待核。work_id 是这一章最后一场的创作。

    fix 大于 0 时，把没解决的发现交回主创，最多 fix 次。改了稿子就从头核验，留用原稿的，
    只在主创给出新出处时再复核。没有新的进展就停下，留给真人。中途停下后重跑会接着做。
    """
    if fix < 0:
        raise InvalidInput("交回主创的次数不能为负", fix=fix)
    steps: list[Json] = []
    returned = 0
    rewrite: list[str] = []
    if fix and vetting.returned(library, work_id):  # 上次停在主创改稿的途中
        steps += compose(library, work_id)["steps"]
    while True:
        if vetting.returned(library, work_id):
            stopped = "交回的发现主创还没有处理完，看这项创作停在哪一步"
            return {"ok": False, "stopped": stopped, "work": work_id, "steps": steps}
        vet_id = begin_vet(library, work_id, again=again)
        steps += _examine(library, vet_id)
        if vetting.next_move(library, vetting.load(library, vet_id))["do"] == vetting.PASSED:
            break
        if vetting.listen(library, vet_id):
            continue
        if returned == fix:
            break
        try:
            rewrite = vetting.send(library, vet_id)
        except Conflict:
            break  # 同样的发现已经交过一次，没有新的进展
        returned += 1
        if rewrite != [work_id]:
            break  # 前面几场要改，后面几场得接着新稿重写，先停下
        steps += compose(library, work_id)["steps"]
        rewrite = []
    shown = vetting.show(library, vet_id)
    return {**shown, "ok": shown["next"]["do"] == vetting.PASSED, "rewrite": rewrite, "steps": steps}


def _examine(library: Library, vet_id: str) -> list[Json]:
    steps = []
    while True:
        vet = vetting.load(library, vet_id)
        move = vetting.next_move(library, vet)
        if move["do"] in {vetting.PASSED, vetting.HELD}:
            return steps
        if move["do"] == vetting.PREPARE:
            vetting.prepare(library, vet_id)
            continue
        purpose = vetting.PURPOSES[move["do"]]
        source = {"kind": "vet", "vet": vet_id, **move}
        config = vet.payload["models"].get(purpose)
        receipt = perform(library, job(library, vet.book, purpose, source, config=config))
        steps.append({"purpose": purpose, **brief_receipt(receipt)})


def read(
    library: Library, work_id: str, *, draft: str | None = None, report: bool = False, again: int = 0
) -> Json:
    """请不知情的读者读一稿，默认读选定的那一稿。只有 report 为真时才把意见交给主创。"""
    work = writing.load(library, work_id)
    if report and not work.help["opinions"]:
        raise InvalidInput("这项创作没有开审稿意见，盲读只作观察。要回传请另起一项并开启", work=work_id)
    draft = draft or (work.chosen or {}).get("draft")
    if draft is None:
        raise InvalidInput("还没有选定稿子，请写明读哪一稿", work=work_id, known=list(work.drafts))
    source = {"kind": "read", "work": work_id, "draft": draft}
    receipt = perform(library, job(library, work.book, "read", source, again=again))
    said = next(r for r in reading.show(library, work_id) if r["reading"] == receipt["reading"])
    told = reading.report(library, receipt["reading"])["told"] if report else False
    return {**said, "told": told, "step": brief_receipt(receipt)}


def check_impact(library: Library, book: str, change: str, *, again: int = 0) -> Json:
    """改稿以后另查程序没有登记到的牵连。指出来的先暂停等复核，不改稿。中途停下后重跑会接着做。"""
    request = f"impact-{change}-{again}"
    earlier = commit.receipt(library, book, request)
    if earlier:
        found = [{"scene": s["scene"], **s["about"]} for s in earlier["suspected"]]
        return {"commit": change, "found": found, "marked": earlier, "steps": []}
    source: Json = {"kind": "impact", "book": book, "commit": change}
    steps = [perform(library, job(library, book, "impact", source, again=again))]
    lines, found = steps[0]["lines"], []
    if lines:
        steps.append(perform(library, job(library, book, "impact", {**source, "lines": lines}, again=again)))
        found = steps[1]["found"]
    marked = commit.implicate(library, book, change, found, impact.BY, request=request) if found else None
    shown = {"commit": change, "lines": lines, "found": found}
    return {**shown, "marked": marked, "steps": [brief_receipt(s) for s in steps]}


def ping(library: Library, *, again: int = 0) -> Json:
    """只发一句话，核对能否接通、用的是不是指定型号，并量出程序自带说明占多少用量。"""
    receipt = perform(library, job(library, None, "ping", {"kind": "ping"}, again=again))
    return {"text": receipt["text"], "step": brief_receipt(receipt)}


def brief_receipt(receipt: Mapping[str, Any]) -> Json:
    names = ("attempt", "reused", "outcome", "models", "usage", "duration_ms", "windows", "extra", "paid")
    shown = {k: receipt[k] for k in names if k in receipt}
    windows = {k: {**w, "resets": _clock(w["resets"])} for k, w in shown["windows"].items()}
    return {**shown, "windows": windows}


# ---- 查看 ----


def account(library: Library) -> Json:
    """登录方式和套餐余量，不消耗模型用量。"""
    return {**claude.account(), "usage": claude.plan_usage(workspace(library) / "empty")}


def show(library: Library, identifier: str) -> Json:
    """一项任务或一次尝试的配置、材料来源和全部回执。"""
    found = [a for a in library.attempts() if identifier in {a["id"], a["job"]}]
    job_id = found[0]["job"] if found else identifier
    if not job_id.startswith("j-"):
        raise NotFound("没有这次尝试", id=identifier)
    return {"job": job_id, **library.load_entry("job", job_id), "attempts": found}


def report(library: Library, book: str | None = None) -> Json:
    """按用途汇总调用次数、结果、用量，并对照事前估算与实际输入。"""
    rows: dict[str, Json] = {}
    for job_id in library.jobs(book):
        payload = library.load_entry("job", job_id)
        for attempt in library.attempts(job_id):
            row = rows.setdefault(payload["purpose"], {"calls": 0, "outcomes": {}, "unknown": 0})
            receipt = attempt["receipt"]
            outcome = receipt["outcome"] if receipt else "running"
            row["calls"] += 1
            row["outcomes"][outcome] = row["outcomes"].get(outcome, 0) + 1
            row["unknown"] += _unknown(attempt)
            if _unknown(attempt):
                continue
            usage = receipt["usage"]
            for name, count in usage.items():
                row.setdefault("usage", dict.fromkeys(usage, 0))[name] += count
            if outcome == "done":
                row["estimated"] = row.get("estimated", 0) + payload["estimate"]
                row["sent"] = row.get("sent", 0) + sum(v for k, v in usage.items() if k != "output")
    for row in rows.values():
        if row.get("estimated"):
            row["actual_to_estimate"] = round(row["sent"] / row["estimated"], 3)
    return {"book": book, "purposes": rows}


def _name(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise InvalidInput("须写明由谁决定，授权还要附上原话")
    return text.strip()
