"""测试核验用的写法：写好一场候选稿，交回预先写好的回件。"""

from memory_helpers import change, reply
from test_writing import FIXED, packed

from nocelaios import vetting, writing

NONE = "【没有问题】"
PEOPLE = [{"id": "lin", "names": ["林岑"]}, {"id": "tao", "names": ["陶宁"]}]


def draft(library, text, scene="c6", through="c5", after=None, again=0, **ask):
    """写好并选定一场候选稿。"""
    options = {"again": again, **({"after": after} if after else {})}
    package = packed(library, **{"through": through, **ask})
    work = writing.start(library, package, scene, **options)
    writing.record(library, following(library, work), f"【正文】\n{text}", FIXED)
    writing.settle(library, work)
    return work


def following(library, work):
    return {"work": work, **writing.next_move(library, writing.load(library, work))}


def move(library, vet):
    return {"vet": vet, **vetting.next_move(library, vetting.load(library, vet))}


def do(library, vet):
    return move(library, vet)["do"]


def give(library, vet, *replies):
    """依次交回下一步的回件，返回每一步发出的文字。"""
    sent = []
    for text in replies:
        now = move(library, vet)
        sent.append(vetting.brief(library, now))
        run = {**FIXED, "run": f"{now['do']}{now.get('after', '')}"}
        vetting.record(library, now, text, run)
    return sent


def checked(library, text, *changes, entities=(), work=None, **fields):
    """写一场候选稿，两次提取说法相同，程序检查完毕。返回核验编号和程序的发现。"""
    vet = vetting.start(library, work or draft(library, text), **fields)
    packet = vetting.load(library, vet).payload["packet"]
    raw = reply(packet, list(entities), list(changes))
    give(library, vet, raw, raw)
    if do(library, vet) == "review":
        result = vetting.assessed(library, vetting.load(library, vet))
        rows = [{"id": i["id"], "decision": "accept"} for i in result["items"] if i["status"] == "pending"]
        give(library, vet, vetting.canonical({"packet": packet, "decisions": rows}))
    vetting.prepare(library, vet)
    return vet, [(f["kind"], f["level"], f["at"]) for f in vetting.load(library, vet).findings]


def know(change_id, at, quote, who, what, via="unknown", **fields):
    return change(change_id, "know", at, quote, who=who, what=what, via=via, stance="knows", **fields)


def issue(kind, at, quote, why="前文没有人告诉过他", evidence=(), searched=()):
    rows = [f"【问题】{kind}", f"原句={at} {quote}", *(f"依据={e}" for e in evidence)]
    return "\n".join([*rows, *(f"查过={s}" for s in searched), f"说明={why}"])


LETTER = "林岑说：“抽屉里那封没拆的信，你打算压到什么时候？”"
SAID = "抽屉里那封没拆的信，你打算压到什么时候？"
UNTOLD = issue("知情", "c6/p1", SAID, searched=["信 林岑"])


def work_of(library, vet):
    return vetting.load(library, vet).parts[-1]["work"]
