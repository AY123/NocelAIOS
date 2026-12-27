"""模型任务。全部使用替身程序，不联网，不消耗任何用量。"""

import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest
from memory_helpers import change, entity, reply, save
from plan_helpers import put

from nocelaios import Library, claude, context, memory, plan, run
from nocelaios.cli import main
from nocelaios.errors import InvalidInput, NotFound, Paused, StaleSource
from nocelaios.library import _UPGRADES, APPLICATION_ID, SCHEMA_VERSION

ROOT = Path(__file__).resolve().parents[1]
LOAN = "周一，林岑向陶宁借了二百元。\n周二，林岑还给陶宁五十元。"
PEOPLE = [entity("lin", ("林岑", "c1/p1")), entity("tao", ("陶宁", "c1/p1"))]
BORROW = change(
    "c1", "debt", "c1/p1", "林岑向陶宁借了二百元", who="lin", to="tao", op="borrow", amount=200, unit="元"
)
REPAY = change(
    "c2", "debt", "c1/p2", "林岑还给陶宁五十元", who="lin", to="tao", op="repay", amount=50, unit="元"
)
ONCE = 120 + 30 + 7 + 9  # 替身程序每次报告的用量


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


@pytest.fixture
def fake(tmp_path, monkeypatch):
    made = Fake(tmp_path / "fake")
    monkeypatch.setenv("NOCELAIOS_CLAUDE", str(ROOT / "tests/fake_claude.py"))
    monkeypatch.setenv("FAKE_CLAUDE", str(made.home))
    return made


def allow(library, total=10_000_000, calls=None, five_hour=50, weekly=50):
    return run.allow(library, "wilson", "可以", total=total, calls=calls, five_hour=five_hour, weekly=weekly)


@pytest.fixture
def ready(library, fake):
    allow(library)
    return library


@pytest.fixture
def loan(ready):
    save(ready, "c1", LOAN, 1)
    return ready, memory.brief(ready, "b", ["c1"])[0]


def paused(call, *args, **extra):
    with pytest.raises(Paused) as caught:
        call(*args, **extra)
    return caught.value


def outcome(library, again=0):
    return paused(run.ping, library, again=again).details["outcome"]


# ---- 正常的一步 ----


def test_two_readers_and_a_reviewer_end_in_candidates(loan, fake):
    library, packet = loan
    both, one = reply(packet, PEOPLE, [BORROW, REPAY]), reply(packet, PEOPLE, [BORROW])
    fake.script(("ok", both), ("ok", one), ("ok", json.dumps({"packet": packet, "decisions": []})))
    done = run.remember(library, "b", ["c1"])
    assert list(done["steps"]) == ["extract", "audit", "review"]
    assert done["counts"]["accepted"] == 1 and done["counts"]["pending"] == 1
    assert library.memory_sets("b") == [done["set"]]
    prompts = [c["prompt"] for c in fake.calls]
    assert prompts[0] == prompts[1] == memory.render_brief(library, packet)
    assert "林岑还给陶宁五十元" in prompts[2]
    first = library.attempts()[0]
    kept = library.load_entry("reply", first["receipt"]["reply"])
    assert (kept["model"], kept["run"], kept["raw"]) == ("claude-opus-5-6", first["id"], both)
    assert library.verify()["ok"]


def test_running_again_costs_nothing(loan, fake):
    library, packet = loan
    fake.replies(reply(packet, PEOPLE, [BORROW, REPAY]))
    first = run.remember(library, "b", ["c1"])
    again = run.remember(library, "b", ["c1"])
    assert len(fake.calls) == 2, "没有疑点时不需要复核"
    assert again["set"] == first["set"]
    assert all(step["reused"] for step in again["steps"].values())
    assert run.spent(library)["used"] == {"tokens": 2 * ONCE, "calls": 2, "unknown": 0}


def test_a_stopped_step_continues_where_it_stopped(loan, fake):
    library, packet = loan
    good = reply(packet, PEOPLE, [BORROW, REPAY])
    fake.script(("ok", good), "overloaded", ("ok", good))
    assert paused(run.remember, library, "b", ["c1"]).details["outcome"] == "unavailable"
    assert library.memory_sets("b") == []
    done = run.remember(library, "b", ["c1"])
    assert [s["reused"] for s in done["steps"].values()] == [True, False]
    assert len(fake.calls) == 3


def test_an_independent_second_opinion_can_be_asked_for(ready, fake):
    assert run.ping(ready)["step"]["attempt"] != run.ping(ready, again=1)["step"]["attempt"]
    assert run.ping(ready, again=1)["step"]["reused"]
    assert len(fake.calls) == 2


def test_a_plan_is_saved_but_never_chosen(ready, fake):
    save(ready, "c1", LOAN, 1)
    value = {"book": "b", "by": "主创", "why": "开局", "through": "c1", "base": None}
    fake.replies(f"```json\n{json.dumps({**value, 'edits': [put('a', 'line', '还清旧账')]})}\n```")
    made = run.outline(ready, "b")
    assert plan.load(ready, made["plan"]).items["a"]["text"] == "还清旧账"
    assert plan.current(ready, "b", "c1") is None
    assert run.outline(ready, "b")["step"]["reused"]


def test_a_context_is_sent_whole_and_the_answer_stays_out_of_the_book(ready, fake):
    save(ready, "c1", LOAN, 1)
    request = context.ContextRequest(book="b", goal="林岑去见陶宁。", through="c1")
    package = context.compile_context(ready, request)
    fake.replies("他推开了门。")
    before = [s.id for s in ready.scenes("b")]
    assert run.answer(ready, package.id)["text"] == "他推开了门。"
    assert fake.calls[0]["prompt"] == context.render(ready, package)
    assert [s.id for s in ready.scenes("b")] == before


# ---- 只换一处 ----


def test_changing_the_extractor_leaves_other_purposes_and_books_alone(ready, fake):
    for book in ("b", "other"):
        save(ready, "c1", LOAN, 1, book=book)
    everything = [(b, p) for b in ("b", "other") for p in run.PURPOSES]
    before = {key: run.setting(ready, *key) for key in everything}
    run.configure(ready, "b", "extract", {"model": "claude-sonnet-5-6"}, "wilson")
    changed = {key for key in everything if run.setting(ready, *key) != before[key]}
    assert changed == {("b", "extract")}

    for book in ("b", "other"):
        packet = memory.brief(ready, book, ["c1"])[0]
        fake.replies(reply(packet, PEOPLE, [BORROW, REPAY]))
        run.remember(ready, book, ["c1"])
        used = [c["arguments"][c["arguments"].index("--model") + 1] for c in fake.calls]
        extractor = "claude-sonnet-5-6" if book == "b" else "claude-opus-5-6"
        assert used == [extractor, "claude-opus-5-6"]


def test_a_new_model_makes_a_new_job_and_keeps_the_old_receipt(loan, fake):
    library, packet = loan
    fake.replies(reply(packet, PEOPLE, [BORROW, REPAY]))
    run.remember(library, "b", ["c1"])
    run.configure(library, "b", "extract", {"model": "claude-sonnet-5-6"}, "wilson")
    steps = run.remember(library, "b", ["c1"])["steps"]
    assert (steps["extract"]["reused"], steps["audit"]["reused"]) == (False, True)
    models = [a["receipt"]["models"][0] for a in library.attempts()]
    assert models == ["claude-opus-5-6", "claude-opus-5-6", "claude-sonnet-5-6"]


@pytest.mark.parametrize(
    "edit",
    [{"model": "opus"}, {"model": "--help"}, {"effort": "huge"}, {"output": 10}, {"minutes": 0}],
)
def test_unclear_settings_are_refused(ready, edit):
    save(ready, "c1", LOAN, 1)
    with pytest.raises(InvalidInput):
        run.configure(ready, "b", "extract", edit, "wilson")


# ---- 没有得到可用回件 ----


@pytest.mark.parametrize(
    ("mode", "expected", "used"),
    [
        ("limit", "limit", 0),
        ("overloaded", "unavailable", 0),
        ("signed_out", "account", 0),
        ("broken", "unsent", 0),
        ("swap", "swapped", ONCE),
        ("refused", "refused", 0),
        ("truncated", "truncated", None),
        ("cut", "lost", None),
    ],
)
def test_every_failure_stops_after_one_call(ready, fake, mode, expected, used):
    fake.script(mode)
    assert outcome(ready) == expected
    assert len(fake.calls) == 1
    attempt = ready.attempts()[0]
    reserved = attempt["reserved"]
    assert run.spent(ready)["used"]["tokens"] == (reserved if used is None else used)
    assert reserved > 4000, "用量不明时按最多可能用到的量计算"
    assert not list(run.workspace(ready).glob("t-*")), "回执已入库，不留下含正文的临时文件"


def test_a_used_up_plan_waits_for_its_reset(ready, fake):
    fake.script("limit", "ok")
    first = paused(run.ping, ready)
    assert first.details["resets"].startswith("20")
    assert "重置" in paused(run.ping, ready, again=1).message
    assert len(fake.calls) == 1, "重置之前不再试"


def test_a_call_that_takes_too_long_is_stopped(ready, fake, monkeypatch):
    monkeypatch.setitem(run.DEFAULT, "minutes", 0.01)
    fake.script("slow")
    assert outcome(ready) == "timeout"
    receipt = ready.attempts()[0]["receipt"]
    assert receipt["usage"] is None, "被叫停时程序报告的用量不完整，不能采信"


def test_another_model_is_never_accepted(loan, fake):
    library, packet = loan
    fake.script(("swap", reply(packet, PEOPLE, [BORROW])))
    error = paused(run.remember, library, "b", ["c1"])
    assert error.details["outcome"] == "swapped"
    assert library.attempts()[0]["receipt"]["models"] == ["claude-sonnet-5-6"]
    assert "reply" not in library.attempts()[0]["receipt"]


def test_a_dated_name_is_the_same_model():
    assert claude.same_model("claude-haiku-4-5", "claude-haiku-4-5-20251001")
    assert not claude.same_model("claude-opus-5", "claude-opus-5-6")
    assert not claude.same_model("claude-opus-5-6", None)


@pytest.mark.parametrize("text", ["抱歉，我做不到。", "   ", reply("k-other", [], [])])
def test_an_unusable_reply_is_kept_but_not_submitted(loan, fake, text):
    library, _ = loan
    fake.replies(text)
    assert paused(run.remember, library, "b", ["c1"]).details["outcome"] == "unusable"
    assert library.attempts()[0]["receipt"]["text"] == text
    assert library.memory_sets("b") == []


def test_three_wasted_calls_are_the_end(loan, fake):
    library, _ = loan
    fake.replies("不是回件")
    for _ in range(3):
        assert paused(run.remember, library, "b", ["c1"]).details["outcome"] == "unusable"
    assert paused(run.remember, library, "b", ["c1"]).details["outcomes"] == ["unusable"] * 3
    assert len(fake.calls) == 3


def test_a_busy_service_does_not_count_as_a_wasted_call(ready, fake):
    fake.script(*["overloaded"] * 4, "ok")
    for _ in range(4):
        assert outcome(ready) == "unavailable"
    assert run.ping(ready)["text"] == "通"


def test_a_reply_that_arrives_after_an_edit_is_not_used(loan, fake, monkeypatch):
    library, packet = loan
    fake.replies(reply(packet, PEOPLE, [BORROW, REPAY]))
    send = run._send

    def edited_meanwhile(*args):
        ending = send(*args)
        save(library, "c1", LOAN.replace("二百", "三百"), 1, base="r1")
        return ending

    monkeypatch.setattr(run, "_send", edited_meanwhile)
    assert paused(run.remember, library, "b", ["c1"]).details["outcome"] == "stale"
    assert library.memory_sets("b") == []


def test_an_old_job_is_not_sent_after_an_edit(loan, fake):
    library, packet = loan
    old = run.job(library, "b", "extract", {"kind": "packet", "packet": packet})
    save(library, "c1", LOAN.replace("二百", "三百"), 1, base="r1")
    with pytest.raises(StaleSource):
        run.perform(library, old)
    assert fake.calls == []


# ---- 中断与恢复 ----

PINGING = """
import sys
from nocelaios import Library, run
with Library.open(sys.argv[1]) as library:
    run.ping(library)
"""


def start(library, fake):
    environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    quiet = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    process = subprocess.Popen([sys.executable, "-c", PINGING, str(library.path)], env=environment, **quiet)
    fake.wait_for("waiting")
    return process


def settle(library):
    deadline = time.monotonic() + 20
    while not (settled := run.recover(library)):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    return settled


def test_a_reply_survives_the_death_of_the_caller(ready, fake):
    fake.script("slow")
    caller = start(ready, fake)
    caller.kill()
    caller.wait()
    assert run.recover(ready) == [], "请求仍在进行"
    assert "另一处" in paused(run.ping, ready).message
    (fake.home / "go").touch()
    assert [s["outcome"] for s in settle(ready)] == ["done"]
    assert run.ping(ready)["step"]["reused"]
    assert len(fake.calls) == 1


def test_a_request_that_died_too_is_recorded_as_lost(ready, fake):
    fake.script("slow", "ok")
    caller = start(ready, fake)
    child = subprocess.run(["pgrep", "-P", str(caller.pid)], capture_output=True, text=True).stdout.split()
    caller.kill()
    os.kill(int(child[0]), signal.SIGKILL)
    caller.wait()
    assert [s["outcome"] for s in settle(ready)] == ["lost"]
    assert run.spent(ready)["used"]["unknown"] == 1
    assert run.ping(ready)["step"]["attempt"].endswith("-2")


def test_stopping_by_hand_stops_the_request(ready, fake):
    fake.script("slow")
    caller = start(ready, fake)
    caller.send_signal(signal.SIGINT)
    caller.wait(20)
    assert ready.attempts()[0]["receipt"]["outcome"] == "stopped"


def test_dying_before_the_receipt_is_saved_submits_once(loan, fake, monkeypatch):
    library, packet = loan
    fake.replies(reply(packet, PEOPLE, [BORROW, REPAY]))

    def die(*_):
        raise RuntimeError

    with monkeypatch.context() as patch:
        patch.setattr(library, "end_attempt", die)
        with pytest.raises(RuntimeError):
            run.remember(library, "b", ["c1"])
    assert library.attempts()[0]["receipt"] is None
    assert run.remember(library, "b", ["c1"])["steps"]["extract"]["reused"]
    assert len(fake.calls) == 2


# ---- 授权与套餐余量 ----


def test_nothing_is_sent_without_an_allowance(library, fake):
    assert "还没有设定用量上限" in paused(run.ping, library).message
    assert fake.calls == [] and library.attempts() == []


def test_the_allowance_is_checked_against_the_most_a_call_can_use(ready, fake):
    allow(ready, total=4000)
    error = paused(run.ping, ready)
    assert error.details["needed"] > 4000 and error.details["tokens"] == 4000
    allow(ready, total=6000)
    run.ping(ready)
    assert run.spent(ready)["left"]["tokens"] == 6000 - ONCE
    assert len(fake.calls) == 1


def test_the_number_of_calls_is_limited_until_allowed_again(ready, fake):
    allow(ready, calls=1)
    run.ping(ready)
    assert "调用次数" in paused(run.ping, ready, again=1).message
    allow(ready, calls=1)
    run.ping(ready, again=1)
    assert len(fake.calls) == 2


@pytest.mark.parametrize("edit", [{"total": 0}, {"calls": 0}, {"five_hour": 96}, {"weekly": 0}])
def test_an_allowance_must_leave_room(ready, edit):
    with pytest.raises(InvalidInput):
        allow(ready, **edit)


@pytest.mark.parametrize(
    ("windows", "stopped"),
    [
        ({"used": 49}, False),
        ({"used": 50}, True),
        ({"used": 1, "week": 50}, True),
        ({"used": 1, "seven_day_opus": 60}, True),
        ({"used": 1, "seven_day_sonnet": 60}, False),
    ],
)
def test_the_share_of_the_plan_is_checked_before_sending(ready, fake, windows, stopped):
    fake.room(**windows)
    if stopped:
        assert "没有发出" in paused(run.ping, ready).message
    else:
        run.ping(ready)
    assert len(fake.calls) == (0 if stopped else 1)


def test_the_last_receipt_stands_in_when_the_share_cannot_be_read(ready, fake):
    allow(ready, five_hour=30)
    run.ping(ready)
    assert paused(run.ping, ready, again=1).details["used"] == 31.0


def test_paid_overage_stops_everything_until_allowed_again(ready, fake):
    fake.script("overage", "ok")
    assert run.ping(ready)["step"]["paid"] is True
    assert "付费用量" in paused(run.ping, ready, again=1).message
    allow(ready)
    run.ping(ready, again=1)
    assert len(fake.calls) == 2


@pytest.mark.parametrize(
    "login",
    [
        {"loggedIn": False, "authMethod": "none", "apiProvider": "firstParty"},
        {"loggedIn": True, "authMethod": "api_key", "apiProvider": "firstParty", "apiKeySource": "x"},
        {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "bedrock"},
    ],
)
def test_only_a_plan_login_is_used(ready, fake, login):
    fake.login(**login)
    paused(run.ping, ready)
    assert fake.calls == [] and ready.attempts() == []


def test_keys_and_other_providers_never_reach_the_program(ready, fake, monkeypatch):
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDECODE"):
        monkeypatch.setenv(name, "x")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/elsewhere")
    run.ping(ready)
    call = fake.calls[0]
    given = {k for k in call["environment"] if k.startswith(("ANTHROPIC", "CLAUDE"))}
    assert given == {
        *("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_DISABLE_REFUSAL_FALLBACK"),
        *("CLAUDE_CODE_MAX_RETRIES", "CLAUDE_CODE_MAX_OUTPUT_TOKENS"),
    }
    assert call["arguments"][call["arguments"].index("--tools") + 1] == ""
    assert "--fallback-model" not in call["arguments"] and "--bare" not in call["arguments"]


def test_a_missing_program_is_explained(ready, monkeypatch):
    monkeypatch.setenv("NOCELAIOS_CLAUDE", "/nowhere/claude")
    assert "没有找到" in paused(run.ping, ready).message


# ---- 命令行 ----


def test_the_commands_from_limit_to_usage(tmp_path, fake, capsys):
    def call(*args, code=0):
        assert main(["--db", str(tmp_path / "db.sqlite"), *map(str, args)]) == code
        output = capsys.readouterr()
        return json.loads(output.err if code else output.out)

    call("init")
    assert call("run", "ping", code=4)["error"] == "paused"
    given = ("--five-hour", 40, "--by", "wilson", "--words", "可以")
    limits = call("run", "limit", "--tokens", 900000, *given)["allowance"]
    assert (limits["five_hour"], limits["weekly"], limits["calls"]) == (40, 50, None)
    assert call("run", "account")["plan"] == "max"
    ping = call("run", "ping")
    assert call("run", "show", ping["step"]["attempt"])["purpose"] == "ping"
    assert call("run", "limit")["used"]["calls"] == 1

    (tmp_path / "c1.txt").write_text(LOAN, encoding="utf-8")
    call("save-text", "b", "c1", tmp_path / "c1.txt", "--chapter", 1, "--activate")
    call("run", "model", "b", "extract", "--effort", "high", "--by", "wilson")
    purposes = call("run", "model", "b")["purposes"]
    assert (purposes["extract"]["effort"], purposes["write"]["effort"]) == ("high", "medium")

    with Library.open(tmp_path / "db.sqlite") as library:
        packet = memory.brief(library, "b", ["c1"])[0]
    fake.replies(reply(packet, PEOPLE, [BORROW, REPAY]))
    assert call("run", "memory", "b", "--scene", "c1")["counts"]["accepted"] == 2
    assert call("run", "recover") == {"settled": []}

    asked = {"book": "b", "goal": "林岑去见陶宁。", "through": "c1"}
    (tmp_path / "ask.json").write_text(json.dumps(asked), encoding="utf-8")
    built = call("context", "build", tmp_path / "ask.json", "--out", tmp_path / "built")
    fake.replies("他推开了门。")
    sent = call("run", "context", built["context"], "--out", tmp_path / "answers")
    assert Path(sent["file"]).read_text(encoding="utf-8") == "他推开了门。"

    value = {"book": "b", "by": "主创", "why": "开局", "through": "c1", "base": None}
    fake.replies(json.dumps({**value, "edits": [put("a", "line", "还清旧账")]}))
    assert call("run", "plan", "b")["plan"].startswith("n-")
    assert set(call("run", "usage", "b")["purposes"]) == {"extract", "audit", "write", "plan"}


# ---- 查看与保存 ----


def test_the_report_compares_the_estimate_with_the_real_input(loan, fake):
    library, packet = loan
    fake.replies(reply(packet, PEOPLE, [BORROW, REPAY]))
    run.remember(library, "b", ["c1"])
    row = run.report(library, "b")["purposes"]["extract"]
    assert row["outcomes"] == {"done": 1} and row["usage"]["output"] == 9
    assert row["actual_to_estimate"] == round(157 / row["estimated"], 3)
    assert run.report(library, "other")["purposes"] == {}


def test_a_job_shows_its_source_settings_and_receipts(ready, fake):
    attempt = run.ping(ready)["step"]["attempt"]
    shown = run.show(ready, attempt)
    assert shown["config"]["model"] == "claude-opus-5-6"
    assert run.show(ready, shown["job"]) == shown
    with pytest.raises(NotFound):
        run.show(ready, "t-none")


def test_receipts_cannot_be_rewritten_and_damage_is_found(ready):
    run.ping(ready)
    raw = sqlite3.connect(ready.path)
    with pytest.raises(sqlite3.IntegrityError):
        raw.execute("UPDATE receipts SET payload = '{}'")
    raw.execute("DROP TRIGGER receipts_no_update")
    raw.execute("UPDATE receipts SET payload = '{}'")
    raw.commit()
    raw.close()
    assert not ready.verify()["ok"]


def test_a_library_from_the_fourth_version_is_upgraded(tmp_path):
    path = tmp_path / "old.sqlite"
    old = sqlite3.connect(path)
    for script, _ in _UPGRADES[:4]:
        old.executescript(script)
    old.execute("INSERT INTO books VALUES ('b', '2026')")
    old.execute(f"PRAGMA application_id = {APPLICATION_ID}")
    old.execute("PRAGMA user_version = 4")
    old.commit()
    old.close()
    with Library.open(path) as library:
        assert library.books() == ["b"] and library.attempts() == [] and library.jobs() == []
        assert library.verify()["ok"]
    assert sqlite3.connect(path).execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
