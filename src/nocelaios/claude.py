"""通过官方 Claude Code 程序、用使用者自己的 Claude 套餐调用模型。

只运行没有改动过的官方程序，登录由它自己完成，这里不读取也不保存任何登录凭据。
- 清掉环境里的接口密钥和其他服务商设置，发出前再核对登录方式，不会悄悄改成按量付费。
- 关掉工具、个人配置和自动换模型。程序若自行续写或换了模型，回件不采用。
- 回件直接写进文件。调用方中途退出时，已经发出的请求仍可完成，之后从文件恢复。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .errors import InvalidInput, Paused

Json = dict[str, Any]

PROVIDER = "claude-plan"
SYSTEM = "你在执行一项输出格式固定的任务。只按用户给出的说明完成，直接输出结果，不加开场白、解释或结语。"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
METHODS = {"claude.ai", "oauth_token"}  # 账号登录，或 claude setup-token 生成的套餐令牌
OVERHEAD = 1000  # 程序自带的说明和环境信息，偏多估计

# 这些结果来自官方程序，不是模型写的
_ACCOUNT = {
    *("authentication_failed", "oauth_org_not_allowed", "account_on_hold"),
    *("verification_required", "billing_error"),
}
_BUSY = {"overloaded", "server_error", "unknown", "rate_limit"}


def program() -> str:
    given = os.environ.get("NOCELAIOS_CLAUDE")
    found = shutil.which(given or "claude")
    if found is None:
        raise Paused("没有找到 Claude Code 程序，请先安装并登录", program=given or "claude")
    return found


def environment() -> dict[str, str]:
    """只留下套餐登录要用的设置。接口密钥、代理网关和其他服务商一律不带。"""
    kept = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"}
    clean = {
        k: v
        for k, v in os.environ.items()
        if k in kept or not (k.startswith(("ANTHROPIC_", "CLAUDE")) or k == "AI_AGENT")
    }
    return {
        **clean,
        "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK": "1",  # 不自动换模型
        "CLAUDE_CODE_MAX_RETRIES": "3",
        "DISABLE_AUTOUPDATER": "1",
    }


def command(config: Mapping[str, Any]) -> list[str]:
    return [
        *(program(), "-p", "--output-format", "stream-json", "--verbose"),
        *("--model", config["model"], "--effort", config["effort"]),
        *("--system-prompt", SYSTEM, "--tools", "", "--strict-mcp-config"),
        *("--safe-mode", "--setting-sources", "", "--no-session-persistence"),
    ]


# ---- 登录与套餐用量，不消耗模型用量 ----


def account() -> Json:
    """核对登录方式。不是套餐登录就停下，不改用按量付费的密钥。"""
    try:
        done = subprocess.run(
            [program(), "auth", "status"], capture_output=True, text=True, env=environment(), timeout=60
        )
        value = json.loads(done.stdout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        raise Paused("读不到 Claude Code 的登录状态，请确认能正常运行", reason=str(error)[:200]) from None
    method = value.get("authMethod")
    if not value.get("loggedIn"):
        raise Paused("Claude Code 还没有登录，请先运行 claude auth login", method=method)
    if method not in METHODS or value.get("apiProvider") != "firstParty" or value.get("apiKeySource"):
        raise Paused(
            "当前不是用 Claude 套餐登录，可能按量收费，没有发出",
            method=method,
            provider=value.get("apiProvider"),
        )
    return {"method": method, "plan": value.get("subscriptionType"), "expires": value.get("loginExpiresAt")}


def plan_usage(directory: Path) -> Json | None:
    """套餐各个时段已用的百分比，以及有没有开启额外付费用量。读不到时返回 None。

    用的是官方程序的实验性查询，以后可能变动，所以只作参考，读不到不算错误。
    """
    request = {"type": "control_request", "request_id": "usage", "request": {"subtype": "get_usage"}}
    request["request"]["skip_behaviors"] = True
    arguments = [program(), "-p", "--input-format", "stream-json", "--output-format", "stream-json"]
    arguments += [
        "--verbose",
        "--safe-mode",
        "--setting-sources",
        "",
        "--tools",
        "",
        "--no-session-persistence",
    ]
    process = subprocess.Popen(
        arguments,
        **{"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL},
        **{"env": environment(), "cwd": directory, "text": True, "encoding": "utf-8"},
    )
    timer = threading.Timer(40, process.kill)
    timer.start()
    try:
        process.stdin.write(json.dumps(request) + "\n")
        process.stdin.flush()
        for event in events(process.stdout):
            if event.get("type") == "control_response":
                return _windows((event.get("response") or {}).get("response") or {})
    except OSError:
        pass
    finally:
        timer.cancel()
        process.kill()
        process.communicate()
    return None


def _windows(value: Mapping[str, Any]) -> Json | None:
    limits = value.get("rate_limits")
    if not isinstance(limits, dict):
        return None
    windows = {
        name: {"used": window["utilization"], "resets": window.get("resets_at")}
        for name, window in limits.items()
        if isinstance(window, dict) and name != "extra_usage" and window.get("utilization") is not None
    }
    extra = limits.get("extra_usage")
    return {"windows": windows, "extra": extra.get("is_enabled") if isinstance(extra, dict) else None}


# ---- 读回件 ----


def events(lines: Iterable[str]) -> Iterable[Json]:
    """逐行读出事件。最后一行可能只写了一半，跳过。"""
    for line in lines:
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def must_stop(event: Mapping[str, Any]) -> bool:
    """没有工具可用，所以出现用户消息说明程序正在自行续写或重试，会成倍消耗用量。"""
    return event.get("type") == "user"


def read(stream: Iterable[str], model: str) -> Json:
    """把一次运行的全部事件归纳成一份回执。outcome 为 replied 时才有可用的回件。"""
    start: Json = {}
    result: Json = {}
    limits: Json = {}
    again: Json | None = None
    texts: list[str] = []
    models: list[str] = []
    problem = None
    cut = False
    for event in events(stream):
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            start = event
        elif kind == "rate_limit_event":
            limits = event.get("rate_limit_info") or {}
        elif kind == "result":
            result = event
        elif kind == "user":
            again = again or event
            cut = cut or _interrupted(event)
        elif kind == "assistant":
            message = event.get("message") or {}
            if event.get("error") or message.get("model") == "<synthetic>":
                problem = event.get("error") or problem
            elif again is None:
                texts += [b["text"] for b in message.get("content", []) if b.get("type") == "text"]
                if message.get("model") not in models:
                    models.append(message.get("model"))
    receipt = {
        **{"text": "".join(texts), "models": models, "program": start.get("claude_code_version")},
        **{"session": start.get("session_id"), "usage": None if cut else _usage(start, result)},
        **{"price": result.get("total_cost_usd"), "duration_ms": result.get("duration_ms")},
        "windows": {
            name: {"used": round(window["utilization"] * 100, 1), "resets": window.get("resetsAt")}
            for name, window in (limits.get("unifiedWindows") or {}).items()
            if window.get("utilization") is not None
        },
        "extra": limits.get("overageStatus") in {"allowed", "allowed_warning"} if limits else None,
        "paid": bool(limits.get("isUsingOverage")) or start.get("apiKeySource", "none") != "none",
    }
    receipt["outcome"] = _outcome(start, result, limits, again, problem, models, model)
    if receipt["outcome"] == "limit":
        receipt["resets"] = limits.get("resetsAt")
    if receipt["outcome"] not in {"replied", "lost"} and result.get("is_error"):
        receipt["reason"] = str(result.get("result") or result.get("errors") or "")[:500]
    return receipt


def _interrupted(event: Json) -> bool:
    """被中途叫停。这时程序报告的用量只算到叫停前收到的数字，不能当作实际用量。"""
    content = (event.get("message") or {}).get("content")
    return "[Request interrupted" in json.dumps(content)


def _usage(start: Json, result: Json) -> Json | None:
    """没有结束记录时用量未知。没有发出过请求时为零。"""
    if not result:
        return None if start else dict.fromkeys(("input", "written", "cached", "output"), 0)
    names = {
        **{"input": "inputTokens", "written": "cacheCreationInputTokens"},
        **{"cached": "cacheReadInputTokens", "output": "outputTokens"},
    }
    rows = (result.get("modelUsage") or {}).values()
    return {name: sum(row.get(field) or 0 for row in rows) for name, field in names.items()}


def _outcome(
    start: Json, result: Json, limits: Json, again: Json | None, problem: Any, models: list[str], model: str
) -> str:
    if again is not None:
        if _interrupted(again):
            return "lost"
        return "refused" if again.get("refusal_retry") else "truncated"
    if not start:
        return "unsent"
    if not result:
        return "lost"
    if result.get("is_error") or result.get("subtype") != "success":
        if result.get("stop_reason") == "refusal":
            return "refused"
        if problem == "max_output_tokens":
            return "truncated"
        if limits.get("status") == "rejected":
            return "limit"
        if problem in _ACCOUNT:
            return "account"
        return "unavailable" if problem in _BUSY or problem is None else "invalid"
    if not models or any(not same_model(model, m) for m in models):
        return "swapped"
    return "replied"


def same_model(asked: str, returned: Any) -> bool:
    """服务方可能在型号后面补上日期。别的差异一律算换了模型。"""
    return isinstance(returned, str) and re.fullmatch(re.escape(asked) + r"(-\d{8})?", returned) is not None


def check_model(model: Any) -> str:
    if not isinstance(model, str) or not re.fullmatch(r"claude-[a-z0-9-]+", model):
        raise InvalidInput("模型须写完整型号，如 claude-opus-5-6，不用简称", model=model)
    return model


def stop(process: subprocess.Popen[Any]) -> None:
    """先请它结束这一轮，让它写完用量，再逐级强制停止。"""
    for sign, patience in ((signal.SIGINT, 10), (signal.SIGTERM, 10), (signal.SIGKILL, None)):
        if process.poll() is not None:
            return
        process.send_signal(sign)
        try:
            process.wait(patience)
        except subprocess.TimeoutExpired:
            continue
