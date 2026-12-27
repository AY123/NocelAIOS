#!/usr/bin/env python3
"""测试用的替身程序，不联网。事件的写法照官方程序 2.1.358 对本机模拟服务的实际输出。

FAKE_CLAUDE 指向一个目录：login.json 是登录状态，usage.json 是套餐余量，script.json 列出每次调用
依次怎样表现，用完后重复最后一项。每次调用的参数、环境和输入追加到 calls.jsonl。
"""

import json
import os
import signal
import sys
import time
from pathlib import Path

HOME = Path(os.environ["FAKE_CLAUDE"])
RESETS = int(time.time()) + 9000


def emit(kind, **fields):
    print(json.dumps({"type": kind, **fields}, ensure_ascii=False), flush=True)


def limits(status="allowed", used=0.31, **extra):
    windows = {"five_hour": {"utilization": used, "resetsAt": RESETS}}
    windows["seven_day"] = {"utilization": 0.12, "resetsAt": RESETS + 300000}
    info = {"status": status, "resetsAt": RESETS, "rateLimitType": "five_hour", "overageStatus": "rejected"}
    emit("rate_limit_event", rate_limit_info={**info, "unifiedWindows": windows, **extra})


def say(text, model):
    emit("assistant", message={"model": model, "content": [{"type": "text", "text": text}]})


def note(text, **extra):
    """程序自己补上的用户消息，说明它在续写、重试或已被叫停。"""
    emit("user", message={"role": "user", "content": [{"type": "text", "text": text}]}, **extra)


def fail(error, status=None, code=1, **extra):
    emit("assistant", message={"model": "<synthetic>", "content": []}, error=error)
    emit("result", subtype="success", is_error=True, api_error_status=status, result=error, **extra)
    raise SystemExit(code)


def finish(model, output, **extra):
    usage = {"inputTokens": 120, "cacheCreationInputTokens": 30, "cacheReadInputTokens": 7}
    totals = {model: {**usage, "outputTokens": output}}
    result = {"subtype": "success", "is_error": False, "stop_reason": "end_turn", "duration_ms": 24}
    emit("result", **{**result, "total_cost_usd": 0.01, "modelUsage": totals, **extra})


def main():
    arguments = sys.argv[1:]
    if arguments == ["auth", "status"]:
        print((HOME / "login.json").read_text())
        return
    if "--input-format" in arguments:
        sys.stdin.readline()
        response = {"rate_limits": json.loads((HOME / "usage.json").read_text())}
        emit("control_response", response={"subtype": "success", "response": response})
        time.sleep(30)
        return
    calls = HOME / "calls.jsonl"
    number = len(calls.read_text().splitlines()) if calls.exists() else 0
    with open(calls, "a") as stream:
        call = {"arguments": arguments, "environment": dict(os.environ), "prompt": sys.stdin.read()}
        stream.write(json.dumps(call) + "\n")
    script = json.loads((HOME / "script.json").read_text())
    step = script[min(number, len(script) - 1)]
    behave(step["mode"], step.get("text", "通"), arguments[arguments.index("--model") + 1])


def behave(mode, text, model):
    if mode == "broken":
        print("无法启动", file=sys.stderr)
        raise SystemExit(1)
    emit("system", subtype="init", session_id="s", claude_code_version="2.1.358", apiKeySource="none")
    if mode == "limit":
        limits("rejected", 1.0)
        fail("rate_limit", 429, modelUsage={})
    if mode == "overloaded":
        emit("system", subtype="api_retry")
        fail("server_error", 529, modelUsage={})
    if mode == "signed_out":
        fail("authentication_failed", 401, modelUsage={})
    if mode == "slow":
        wait(text, model)
    limits(**({"overageStatus": "allowed", "isUsingOverage": True} if mode == "overage" else {}))
    say(text, "claude-sonnet-5-6" if mode == "swap" else model)
    if mode == "truncated":
        note("Output token limit hit. Resume directly", isSynthetic=True)
        time.sleep(30)
    if mode == "refused":
        note("retry", refusal_retry=True)
        fail("invalid_request", stop_reason="refusal")
    if mode == "cut":
        return
    finish(model, 9)


def wait(text, model):
    """写了一半就停住，直到测试放行。被叫停时只报告停下前收到的用量。"""

    def interrupted(*_):
        emit("assistant", message={"model": model, "content": [{"type": "text", "text": text}]}, aborted=True)
        note("[Request interrupted by user]")
        finish(model, 1, subtype="error_during_execution", is_error=True, stop_reason=None)
        os._exit(1)

    signal.signal(signal.SIGINT, interrupted)
    (HOME / "waiting").touch()
    deadline = time.monotonic() + 60
    while not (HOME / "go").exists() and time.monotonic() < deadline:
        time.sleep(0.02)


main()
