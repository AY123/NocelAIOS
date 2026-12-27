"""驱动替身程序，不联网，不消耗任何用量。"""

import json
import time
from pathlib import Path

from nocelaios import run

ROOT = Path(__file__).resolve().parents[1]


class Fake:
    def __init__(self, home):
        self.home = home
        home.mkdir()
        self.login(loggedIn=True, authMethod="claude.ai", apiProvider="firstParty", subscriptionType="max")
        self.room(None)
        self.script("ok")

    def login(self, **fields):
        (self.home / "login.json").write_text(json.dumps(fields))

    def room(self, used, week=10, extra=False, **others):
        windows = {"five_hour": used, "seven_day": week, **others}
        limits = {k: {"utilization": v, "resets_at": "2026-12-27T12:00:00Z"} for k, v in windows.items()}
        value = None if used is None else {**limits, "extra_usage": {"is_enabled": extra}}
        (self.home / "usage.json").write_text(json.dumps(value))

    def script(self, *steps):
        """每次调用依次怎样表现。一段文字表示正常回这段文字，用元组指明情形和文字。"""
        rows = [s if isinstance(s, tuple) else (s, "通") for s in steps]
        script = [{"mode": mode, "text": text} for mode, text in rows]
        (self.home / "script.json").write_text(json.dumps(script))
        (self.home / "calls.jsonl").unlink(missing_ok=True)

    def replies(self, *texts):
        self.script(*(("ok", text) for text in texts))

    @property
    def calls(self):
        path = self.home / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def wait_for(self, name):
        deadline = time.monotonic() + 20
        while not (self.home / name).exists():
            assert time.monotonic() < deadline
            time.sleep(0.02)


def allow(library, total=10_000_000, calls=None, five_hour=50, weekly=50):
    return run.allow(library, "wilson", "可以", total=total, calls=calls, five_hour=five_hour, weekly=weekly)
