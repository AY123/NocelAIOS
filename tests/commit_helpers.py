"""测试生效用的写法：一章从动笔、核验到提交都用预先写好的回件走完。"""

from memory_helpers import change, reply
from test_writing import FIXED, packed
from vetting_helpers import NONE, following, give, move

from nocelaios import commit, vetting, writing

BY = "wilson"


def written(library, scene, text, through, *, looks=(), again=0, **ask):
    """写好并选定一场。looks 是动笔前查过的词或出处。"""
    work = writing.start(library, packed(library, through=through, **ask), scene, again=again)
    for line in looks:
        writing.record(library, following(library, work), f"【查原文】\n{line}", FIXED)
    writing.record(library, following(library, work), f"【正文】\n{text}", FIXED)
    name = list(writing.load(library, work).drafts)[-1]
    writing.choose(library, work, name, BY, "定这一稿")  # 改稿时有新旧两稿，不走盲选
    return work


def passed(library, work, *changes, entities=(), judged=(NONE,), visibility=()):
    """两次提取说法相同，通读没有发现问题。"""
    vet = vetting.start(library, work)
    if move(library, vet)["do"] == "extract":
        packet = vetting.load(library, vet).payload["packet"]
        known = {e["id"] for e in library.load_entry("packet", packet)["known"]}
        raw = reply(packet, [e for e in entities if e["id"] not in known], list(changes), visibility)
        give(library, vet, raw, raw)
    if move(library, vet)["do"] == "review":
        packet = vetting.load(library, vet).payload["packet"]
        items = vetting.assessed(library, vetting.load(library, vet))["items"]
        rows = [{"id": i["id"], "decision": "accept"} for i in items if i["status"] == "pending"]
        give(library, vet, vetting.canonical({"packet": packet, "decisions": rows}))
    vetting.prepare(library, vet)
    give(library, vet, *judged)
    assert move(library, vet)["do"] == "passed", vetting.load(library, vet).open
    return vet


def publish(library, scene, text, through, *changes, looks=(), entities=(), needs=None, **ask):
    """写、核验、提交一场，返回回执。"""
    vet = passed(
        library, written(library, scene, text, through, looks=looks, **ask), *changes, entities=entities
    )
    return commit.accept(library, vet, BY, needs=needs)


def paused(library):
    """暂停中的场，以及每一场是不是可以马上复核。"""
    return {row["scene"]: row["ready"] for row in commit.status(library, "b")["review"]}


def promise(change_id, at, quote, who, to, what, op="made", **fields):
    return change(change_id, "promise", at, quote, who=who, to=to, what=what, op=op, **fields)
