"""测试用的故事和计划写法。"""

from memory_helpers import change, entity, person, remember, save

from nocelaios import longline, plan

QUIET = "街上的人来来往往，茶馆里照旧坐满了闲谈的客人。"


def tell(library):
    """六章：借伞并答应还，埋下一封信，闲笔，铺子的事，再次看到伞，还伞并改了主意。"""
    save(library, "c1", f"林岑向陶宁借走了雨伞。\n林岑答应陶宁，天晴就把雨伞送回来。\n{QUIET}", 1)
    save(library, "c2", f"陶宁抽屉里压着一封没拆的信。\n{QUIET}", 2)
    save(library, "c3", f"{QUIET}\n傍晚起了风。", 3)
    save(library, "c4", f"陶宁在铺子里记账。\n{QUIET}", 4)
    save(library, "c5", f"雨伞还靠在林岑门后。\n{QUIET}", 5)
    lin, tao = person("lin", "林岑", "c1/p1"), person("tao", "陶宁", "c1/p1")
    umbrella = entity("umbrella", ("雨伞", "c1/p1"), kind="item")
    remember(
        *(library, "c1", [lin, tao, umbrella]),
        change(
            "a", "hold", "c1/p1", "林岑向陶宁借走了雨伞", item="umbrella", from_="tao", to="lin", how="lend"
        ),
        change(
            "b", "promise", "c1/p2", "天晴就把雨伞送回来", who="lin", to="tao", what="送回雨伞", op="made"
        ),
    )
    remember(
        *(library, "c2", []),
        change("a", "thread", "c2/p1", "陶宁抽屉里压着一封没拆的信", what="没拆的信", op="planted"),
    )
    remember(library, "c3", [])
    remember(
        *(library, "c4", []),
        change("a", "state", "c4/p1", "陶宁在铺子里记账", who="tao", aspect="处境", value="守着铺子"),
    )
    remember(library, "c5", [])
    return library


def give_back(library, *, consequence=True):
    """第六章还伞。consequence 为假时只有还伞本身，没有人因此改变。"""
    after = "陶宁把铺子的钥匙交给了林岑。" if consequence else QUIET
    save(library, "c6", f"林岑把雨伞还给了陶宁。\n{after}", 6)
    ref = opening(library, "送回雨伞")
    changes = [
        change(
            *("a", "promise", "c6/p1", "林岑把雨伞还给了陶宁"),
            **{"who": "lin", "to": "tao", "what": "送回雨伞", "op": "kept", "ref": ref},
        )
    ]
    entities = []
    if consequence:
        entities = [entity("key", ("钥匙", "c6/p2"), kind="item")]
        quote = "陶宁把铺子的钥匙交给了林岑"
        changes.append(change("b", "hold", "c6/p2", quote, item="key", from_="tao", to="lin", how="give"))
    remember(library, "c6", entities, *changes)


def opening(library, what, through=None):
    world = plan.World.at(library, "b", through or library.scenes("b")[-1].id)
    return next(o["id"] for o in world.openings.values() if o["what"] == what)


def put(item_id, kind, text="一句话", **fields):
    fields = {k.rstrip("_"): v for k, v in fields.items()}
    return {"op": "set", "id": item_id, "kind": kind, "text": text, **fields}


def propose(library, *edits, through="c5", base=None, **extra):
    value = {"book": "b", "by": "主创", "why": "测试", "through": through, "base": base, "edits": list(edits)}
    return plan.propose(library, {**value, **extra})[0]


def adopt(library, *edits, **extra):
    """在当前计划上改一版并选定。"""
    choices = library.plan_choices("b") if "b" in library.books() else []
    extra.setdefault("base", choices[-1]["plan"] if choices else None)
    made = propose(library, *edits, **extra)
    plan.choose(library, made, "wilson")
    return made


def found(library, *kinds, **scope):
    """指定种类的提醒，给出涉及的编号。"""
    result = longline.remind(library, "b", **scope)["reminders"]
    return [(r["kind"], r.get("id", r.get("ref"))) for r in result if not kinds or r["kind"] in kinds]


def only(library, kind, **scope):
    matching = [r for r in longline.remind(library, "b", **scope)["reminders"] if r["kind"] == kind]
    assert len(matching) == 1, matching
    return matching[0]
