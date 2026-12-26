"""测试用的回件写法：用“场/记录”定位，自动补上最常用的字段。"""

import json

from nocelaios import memory


def entity(entity_id, *names, kind="person"):
    return {"id": entity_id, "kind": kind, "names": [{"name": n, "at": at} for n, at in names]}


def change(change_id, kind, at, quote, basis="shown", **fields):
    fields = {k.rstrip("_"): v for k, v in fields.items()}
    return {"id": change_id, "kind": kind, "at": at, "quote": quote, "basis": basis, **fields}


def reply(packet, entities, changes, visibility=()):
    value = {"packet": packet, "entities": entities, "changes": changes, "visibility": list(visibility)}
    return json.dumps(value, ensure_ascii=False)


def send(library, packet, raw, role="extract", run=None, **extra):
    return memory.submit(
        library, packet, raw, role=role, model="固定回件", run=run or role, fixed=True, **extra
    )[0]


def twice(library, packet, raw):
    """两次提取内容相同的回件。"""
    return send(library, packet, raw, "extract"), send(library, packet, raw, "audit")


def save(library, scene, text, chapter, book="b", **extra):
    return library.save_text(book, scene, text, chapter=chapter, activate=True, **extra)["revision"]
