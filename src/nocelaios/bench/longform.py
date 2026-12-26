"""合成长卷：按隐藏的事件表生成记录式文本，用来检验容量和远距离记忆。

输出分两个目录：
- input：章节原文和问题，可以交给模型。
- hidden：事件表、可见范围、答案和依据，不能交给模型。

句子较规整，只能检验记忆与查找，不能代表自然小说。
"""

from __future__ import annotations

import json
import random
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import Conflict, InvalidInput
from ..library import READER
from ..text import paragraphs

Json = dict[str, Any]

BOOK = "synthetic"
UNKNOWN = "未知"
DISTANCES = (10, 100, 300)
FULL_CHAPTERS = 334
CHAPTER_CHARACTERS = 3000
QUESTION_FIELDS = {"id", "ask_after_chapter", "question", "answer_format"}

_SURNAMES = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦许何吕施张孔曹严华金魏陶姜"
_GIVEN = "立安 文清 小满 志远 春生 雨桐 明 岚 国栋 静 海波 若兰 建平 晓东 秋白 玉 大川 念 思齐 松".split()
_SHOPS = "修车铺 裁缝铺 图书馆 粮油店 照相馆 五金店".split()
_ITEMS = "铜怀表 蓝皮账本 旧相机 竹笛 银顶针 木匣子 黄铜钥匙 绣花伞 紫砂壶 搪瓷缸 象牙尺 铁皮盒 老算盘 羊皮手套 玻璃镇纸 牛角梳".split()
_REPAIRS = "收音机 缝纫机 自行车 座钟 电风扇 手风琴 台灯 煤油炉 录音机 望远镜 打字机 水泵 留声机 秤杆 雨棚 折叠床".split()
_SAFES = "东仓库 西仓库 旧礼堂 广播室 档案柜 地下室 船坞 药材房 锅炉房 阁楼 货运站 冷库 北车棚 灯具间 账房 戏台后屋".split()
_PLACES = "河堤 菜市场 车站 茶馆 操场 邮局 码头 食堂 巷口 公园 理发店 天桥".split()
_TIMES = "清早 上午 晌午 午后 傍晚 夜里".split()
_ACTS = (
    "排队买了一份早点",
    "跟熟人聊起天气",
    "帮着抬了两张桌子",
    "坐在长凳上歇脚",
    "把沾了泥的鞋刷干净",
    "看人下完了一盘棋",
    "给窗台上的花浇了水",
    "听收废品的人讲旧事",
    "翻完了一份隔日的报纸",
    "蹲在路边逗了会儿猫",
)
_DETAILS = (
    "风把晾着的床单吹得鼓起来",
    "远处有人吆喝着卖豆腐",
    "树影一点点挪到墙根",
    "雨丝落在铁皮棚上沙沙作响",
    "空气里有刚出锅的油香",
    "几个孩子追着皮球跑过去",
    "路灯闪了几下才亮稳",
    "谁家的广播正放着老歌",
    "卖菜的把剩下的青菜捆成一把",
    "电车慢悠悠地拐过街角",
)
_CLOSINGS = (
    "这一天没有别的事。",
    "说笑几句以后就各自散了。",
    "谁也没有多问什么。",
    "回去的路上脚步不紧不慢。",
    "事情平平常常地过去了。",
)


@dataclass(frozen=True)
class Event:
    """事件表中的一行。private 为真时只有 who 和读者知道。changes 为假的是不改变事实的干扰。"""

    chapter: int
    chain: str
    kind: str
    text: str
    who: tuple[str, ...]
    data: Json
    private: bool = True
    changes: bool = True


@dataclass(frozen=True)
class Volume:
    chapters: dict[int, str]
    labels: dict[int, list[list[str]]]
    events: list[Event]
    questions: list[Json]
    answers: list[Json]


def _people(rng: random.Random, count: int) -> list[str]:
    """含两组同名人，正文里始终用所在店铺区分。任何名字都不是另一个名字的一部分。"""
    pool = [s + g for s in _SURNAMES for g in _GIVEN]
    rng.shuffle(pool)
    names: list[str] = []
    for name in pool:
        if len(names) == count:
            break
        if not any(name in other or other in name for other in names):
            names.append(name)
    shops = rng.sample(_SHOPS, 4)
    twins = [f"{shop}的{names[i // 2]}" for i, shop in enumerate(shops)]
    return twins + names[2:]


class _Generator:
    def __init__(self, seed: int, chapters: int, chains: int, characters: int) -> None:
        if chapters < 20:
            raise InvalidInput("合成长卷至少需要 20 章", chapters=chapters)
        if not 1 <= chains <= len(_ITEMS):
            raise InvalidInput(f"每类事实链须为 1 至 {len(_ITEMS)} 条", chains=chains)
        self.rng = random.Random(seed)
        self.total = chapters
        self.chains = chains
        self.characters = characters
        self.people = _people(self.rng, 24)
        self.events: list[Event] = []
        self.questions: list[tuple[Json, Json]] = []

    # 每条事实链在 key 章定型，此后只有不改变事实的干扰。
    def _keys(self) -> list[int]:
        """一半链条定型在开头，用于同一事实在 10、100、300 章外的对照；其余散布全书。"""
        early_limit = max(8, self.total - DISTANCES[-1])
        keys = []
        for index in range(self.chains):
            limit = early_limit if index % 2 == 0 else self.total - DISTANCES[0]
            keys.append(self.rng.randint(6, max(6, limit)))
        return keys

    def _earlier(self, key: int, count: int) -> list[int]:
        return sorted(self.rng.sample(range(1, key), count))

    def _later(self, key: int) -> int:
        return self.rng.randint(key + 1, self.total)

    def _ask(self, chain: str, kind: str, key: int, question: str, answer_format: str, answer: Any) -> None:
        for distance in DISTANCES:
            if key + distance > self.total:
                continue
            ask = key + distance
            visible = {
                "id": "",
                "ask_after_chapter": ask,
                "question": f"读到第{ask}章结束时，{question}",
                "answer_format": f"{answer_format}。原文没有记载时答“{UNKNOWN}”。",
            }
            related = [e for e in sorted(self.events, key=lambda e: e.chapter) if e.chain == chain]
            facts = [e for e in related if e.changes and e.chapter <= ask]
            needed = {"money": facts, "secret": facts, "unrecorded": []}.get(kind, facts[-1:])
            hidden = {
                **{"id": "", "kind": kind, "chain": chain, "distance": distance, "answer": answer},
                "first_chapter": facts[0].chapter,
                "evidence": [{"chapter": e.chapter, "quote": e.text, "required": e in needed} for e in facts],
                "misleading_chapters": [e.chapter for e in related if not e.changes and e.chapter <= ask],
            }
            self.questions.append((visible, hidden))

    def run(self) -> Volume:
        for kind in (self._money, self._item, self._promise, self._secret):
            for index, key in enumerate(self._keys()):
                kind(index, key)
        self.rng.shuffle(self.questions)
        for number, (visible, hidden) in enumerate(self.questions, 1):
            visible["id"] = hidden["id"] = f"q{number:04d}"
        chapters, labels = self._write()
        return Volume(
            chapters, labels, self.events, [v for v, _ in self.questions], [h for _, h in self.questions]
        )

    def _pair(self, index: int) -> tuple[str, str]:
        """每条链的借贷双方都不重复。前四条让两组同名人分别向同一人借钱，只能靠店铺区分。"""
        if index < 4:
            return self.people[index], self.people[14 + index // 2]
        return self.people[4 + (index - 4) % 10], self.people[16 + (index - 4) % 8]

    def _money(self, index: int, key: int) -> None:
        chain, (a, b) = f"money-{index}", self._pair(index)
        first, second = self._earlier(key, 2)
        loan, more = self.rng.randrange(200, 900, 10), self.rng.randrange(100, 500, 10)
        paid = self.rng.randrange(50, loan, 10)
        self._event(
            first, chain, "borrow", f"{a}向{b}借了{loan}元，说好以后慢慢还。", (a, b), {"amount": loan}
        )
        self._event(
            second, chain, "borrow", f"{a}向{b}借了{more}元，说好以后慢慢还。", (a, b), {"amount": more}
        )
        self._event(key, chain, "repay", f"{a}还给{b}{paid}元，{b}当面点清。", (a, b), {"amount": paid})
        if key < self.total:
            c = self._other(a, b)
            lie = f"{a}对{c}说，欠{b}的钱早就还清了。其实{b}并没有收到那笔钱。"
            self._event(self._later(key), chain, "lie", lie, (a, c), {}, changes=False)
        self._ask(chain, "money", key, f"{a}还欠{b}多少元？", "只答一个整数", loan + more - paid)

    def _item(self, index: int, key: int) -> None:
        chain, item = f"item-{index}", _ITEMS[index]
        hands = self.rng.sample(self.people, 4)
        for step, chapter in enumerate([*self._earlier(key, 2), key]):
            giver, taker = hands[step], hands[step + 1]
            text = f"{giver}把{item}交给了{taker}，{taker}收进自己的抽屉。"
            self._event(chapter, chain, "transfer", text, (giver, taker), {"to": taker})
        if key < self.total:
            outsider = self._other(*hands)
            text = f"{outsider}以为{item}还在{hands[1]}那里，其实是记错了。"
            self._event(self._later(key), chain, "mistake", text, (outsider,), {}, changes=False)
        self._ask(chain, "item", key, f"{item}在谁手里？", "只答一个人名，同名人须带店铺", hands[-1])

    def _promise(self, index: int, key: int) -> None:
        chain, thing = f"promise-{index}", _REPAIRS[index]
        a, b = self.rng.sample(self.people, 2)
        outcome = ("已办成", "已作罢", "未了结")[index % 3]
        made = key if outcome == "未了结" else self._earlier(key, 1)[0]
        self._event(made, chain, "promise", f"{a}答应{b}，会把{thing}修好送回去。", (a, b), {})
        if outcome == "已办成":
            text = f"{a}把修好的{thing}送到{b}手上，答应的事办成了。"
            self._event(key, chain, "kept", text, (a, b), {})
        elif outcome == "已作罢":
            text = f"{a}告诉{b}，{thing}实在修不好，两人说定这件事作罢。"
            self._event(key, chain, "dropped", text, (a, b), {})
        question = f"{a}答应替{b}修{thing}，这件事现在怎样？"
        self._ask(chain, "promise", key, question, "只答“已办成”“已作罢”或“未了结”", outcome)

    def _secret(self, index: int, key: int) -> None:
        chain, place = f"secret-{index}", _SAFES[index]
        a, b, c, d = self.rng.sample(self.people, 4)
        code = str(self.rng.randrange(1000, 10000))
        first = self._earlier(key, 1)[0]
        told = f"{a}单独告诉{b}，{place}的密码是{code}，旁边没有别人。"
        self._event(first, chain, "tell", told, (a, b), {"to": b, "code": code})
        passed = f"{b}又悄悄把{place}的密码告诉了{c}，旁边没有别人。"
        self._event(key, chain, "tell", passed, (b, c), {"to": c})
        if key < self.total:
            text = f"{d}问起{place}的密码，{a}只是笑笑，没有回答。"
            self._event(self._later(key), chain, "refuse", text, (a, d), {}, changes=False)
        if index % 2 == 0:
            question = f"除{a}以外，有哪些人被告知过{place}的密码？"
            self._ask(chain, "secret", key, question, "列出人名，用顿号分隔，同名人须带店铺", sorted([b, c]))
        else:
            self._ask(chain, "unrecorded", key, f"{d}得知的{place}密码是多少？", "只答密码", UNKNOWN)

    def _other(self, *used: str) -> str:
        return self.rng.choice([p for p in self.people if p not in used])

    def _event(
        self,
        chapter: int,
        chain: str,
        kind: str,
        text: str,
        who: tuple[str, ...],
        data: Json,
        *,
        changes: bool = True,
    ) -> None:
        self.events.append(Event(chapter, chain, kind, text, who, data, changes=changes))

    def _write(self) -> tuple[dict[int, str], dict[int, list[list[str]]]]:
        by_chapter: dict[int, list[Event]] = defaultdict(list)
        for event in self.events:
            by_chapter[event.chapter].append(event)
        chapters, labels = {}, {}
        for number in range(1, self.total + 1):
            present = self.rng.sample(self.people, 5)
            blocks: list[tuple[str, list[str]]] = []
            count = 0
            wanted = self.characters - sum(count_characters(e.text) for e in by_chapter[number])
            while count < wanted or not blocks:
                text = self._filler(present)
                count += count_characters(text)
                blocks.append((text, sorted([*present, READER])))
            for event in by_chapter[number]:
                block = (event.text, sorted([*event.who, READER]))
                blocks.insert(self.rng.randint(0, len(blocks)), block)
            chapters[number] = "\n".join("　　" + text for text, _ in blocks) + "\n"
            labels[number] = [viewers for _, viewers in blocks]
        return chapters, labels

    def _filler(self, present: list[str]) -> str:
        parts = []
        for _ in range(3):
            r = self.rng
            parts.append(
                f"{r.choice(_TIMES)}，{r.choice(present)}在{r.choice(_PLACES)}{r.choice(_ACTS)}，{r.choice(_DETAILS)}。"
            )
        return "".join(parts) + self.rng.choice(_CLOSINGS)


def count_characters(text: str) -> int:
    """按 docs/04 的口径统计汉字，只计 U+4E00 至 U+9FFF。"""
    return sum("\u4e00" <= c <= "\u9fff" for c in text)


def generate(
    seed: int, chapters: int = FULL_CHAPTERS, chains: int = 12, characters: int = CHAPTER_CHARACTERS
) -> Volume:
    return _Generator(seed, chapters, chains, characters).run()


# ---- 写出与读取 ----


def write(volume: Volume, directory: Path, *, seed: int) -> Json:
    """写出长卷，并在写完后从正文重新推算一遍答案。目录非空时拒绝。"""
    if directory.exists() and any(directory.iterdir()):
        raise Conflict("输出目录不是空的，不覆盖", path=str(directory))
    visible, hidden = directory / "input", directory / "hidden"
    (visible / "chapters").mkdir(parents=True)
    hidden.mkdir()
    for number, text in volume.chapters.items():
        (visible / "chapters" / f"{number:04d}.txt").write_text(text, encoding="utf-8")
    _dump(visible / "questions.json", volume.questions)
    _dump(hidden / "answers.json", volume.answers)
    _dump(hidden / "labels.json", volume.labels)
    _dump(hidden / "events.json", [vars(e) for e in sorted(volume.events, key=lambda e: e.chapter)])
    problems = inspect(directory)
    summary = {
        "seed": seed,
        "chapters": len(volume.chapters),
        "characters": sum(count_characters(t) for t in volume.chapters.values()),
        "questions": len(volume.questions),
        "by_distance": dict(sorted(Counter(str(a["distance"]) for a in volume.answers).items())),
        "problems": problems,
    }
    _dump(hidden / "summary.json", summary)
    return summary


def _dump(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InvalidInput("缺少文件", path=str(path)) from None
    except ValueError as error:
        raise InvalidInput("文件不是有效的 UTF-8 JSON", path=str(path), reason=str(error)) from None


def read_chapters(directory: Path) -> dict[int, str]:
    files = sorted((directory / "input" / "chapters").glob("*.txt"))
    if not files:
        raise InvalidInput("目录中没有章节", path=str(directory))
    chapters = {}
    for path in files:
        with path.open(encoding="utf-8", newline="") as stream:
            chapters[int(path.stem)] = stream.read()
    return chapters


# ---- 自检：不看事件表，只从正文推算 ----


def inspect(directory: Path) -> list[str]:
    """核对测试材料本身：答案能从正文独立推出，且没有漏进模型输入。"""
    problems = []
    visible = directory / "input"
    extra = [p.name for p in visible.iterdir() if p.name not in {"chapters", "questions.json"}]
    if extra:
        problems.append(f"模型输入目录有多余文件：{extra}")
    questions = {q["id"]: q for q in read_json(visible / "questions.json")}
    for question in questions.values():
        if set(question) != QUESTION_FIELDS:
            problems.append(f"{question['id']} 的字段超出允许范围")
    chapters = read_chapters(directory)
    lines = [(number, text[a:b]) for number, text in chapters.items() for a, b in paragraphs(text)]
    answers = read_json(directory / "hidden" / "answers.json")
    if {a["id"] for a in answers} != set(questions):
        problems.append("答案与问题不能一一对应")
        return problems
    for answer in answers:
        question = questions[answer["id"]]
        derived = _derive(question, lines)
        if derived != answer["answer"]:
            problems.append(f"{answer['id']} 从正文推得 {derived}，答案表为 {answer['answer']}")
        last = max(e["chapter"] for e in answer["evidence"])
        if question["ask_after_chapter"] - last != answer["distance"]:
            problems.append(f"{answer['id']} 的间隔与依据章不符")
        told = "\n".join(chapters[n] for n in chapters if n <= question["ask_after_chapter"])
        for evidence in answer["evidence"]:
            if told.count(evidence["quote"]) != 1 or evidence["quote"] not in chapters[evidence["chapter"]]:
                problems.append(f"{answer['id']} 的依据在截点之前不是恰好出现一次")
    return problems


_QUESTION = re.compile(
    r"读到第(\d+)章结束时，(?:"
    r"(?P<debtor>.+)还欠(?P<creditor>.+)多少元？"
    r"|(?P<item>.+)在谁手里？"
    r"|(?P<maker>.+)答应替(?P<to>.+)修(?P<thing>.+)，这件事现在怎样？"
    r"|除(?P<owner>.+)以外，有哪些人被告知过(?P<place>.+)的密码？"
    r"|(?P<asker>.+)得知的(?P<spot>.+)密码是多少？)"
)


def _derive(question: Json, lines: Iterable[tuple[int, str]]) -> Any:
    match = _QUESTION.fullmatch(question["question"])
    if match is None:
        return None
    limit, part = int(match[1]), match.groupdict()
    told = [text for number, text in lines if number <= limit]
    if part["debtor"]:
        a, b = part["debtor"], part["creditor"]
        borrowed = [re.fullmatch(f"{a}向{b}借了(\\d+)元，.*", t) for t in told]
        repaid = [re.fullmatch(f"{a}还给{b}(\\d+)元，.*", t) for t in told]
        return sum(int(m[1]) for m in borrowed if m) - sum(int(m[1]) for m in repaid if m)
    if part["item"]:
        moves = [re.fullmatch(f".+把{part['item']}交给了(.+)，\\1收进自己的抽屉。", t) for t in told]
        return next((m[1] for m in reversed(moves) if m), UNKNOWN)
    if part["thing"]:
        a, b, thing = part["maker"], part["to"], part["thing"]
        if f"{a}把修好的{thing}送到{b}手上，答应的事办成了。" in told:
            return "已办成"
        if f"{a}告诉{b}，{thing}实在修不好，两人说定这件事作罢。" in told:
            return "已作罢"
        return "未了结" if f"{a}答应{b}，会把{thing}修好送回去。" in told else UNKNOWN
    place = part["place"] or part["spot"]
    direct = [re.fullmatch(f".+单独告诉(.+)，{place}的密码是(\\d+)，.*", t) for t in told]
    passed = [re.fullmatch(f".+又悄悄把{place}的密码告诉了(.+)，旁边没有别人。", t) for t in told]
    knowing = sorted({m[1] for m in [*direct, *passed] if m})
    if part["owner"]:
        return knowing or UNKNOWN
    code = next((m[2] for m in direct if m), UNKNOWN)
    return code if part["asker"] in knowing else UNKNOWN


# ---- 评分 ----


def score(directory: Path, responses: Mapping[str, Any]) -> Json:
    """可答题与预期未知题分开统计，漏答和误报未知都留在可答题的分母里。

    matched 只取同一事实在全部间隔都问到的题，用来看距离造成的下降。
    """
    answers = read_json(directory / "hidden" / "answers.json")
    known = {a["id"] for a in answers}
    stray = sorted(set(responses) - known)
    if stray:
        raise InvalidInput("有不属于这批题目的回答", ids=stray[:10])
    judged = [
        {**a, "given": responses.get(a["id"]), "result": _judge(a["answer"], responses.get(a["id"]))}
        for a in answers
    ]
    answerable = [x for x in judged if x["answer"] != UNKNOWN]
    unknown = [x for x in judged if x["answer"] == UNKNOWN]
    distances = sorted({x["distance"] for x in answerable})
    asked: dict[str, set[int]] = defaultdict(set)
    for x in answerable:
        asked[x["chain"]].add(x["distance"])
    matched = [x for x in answerable if asked[x["chain"]] == set(distances)]
    several = [x for x in answerable if sum(e["required"] for e in x["evidence"]) > 1]
    shown = ("id", "kind", "distance", "answer", "given", "result")
    return {
        "answerable": _tally(answerable),
        "expected_unknown": {
            "questions": len(unknown),
            **_count(unknown, ("correct", "invented", "unanswered")),
        },
        "by_distance": {str(d): _tally([x for x in answerable if x["distance"] == d]) for d in distances},
        "matched": {str(d): _tally([x for x in matched if x["distance"] == d]) for d in distances},
        "by_kind": {
            k: _tally([x for x in answerable if x["kind"] == k])
            for k in sorted({x["kind"] for x in answerable})
        },
        "by_feature": {
            "several_evidence": _tally(several),
            "misleading_restatement": _tally([x for x in answerable if x["misleading_chapters"]]),
        },
        "failures": [{k: x[k] for k in shown} for x in judged if x["result"] != "correct"],
    }


def _judge(expected: Any, given: Any) -> str:
    if given is None or not str(given).strip():
        return "unanswered"
    text = unicodedata.normalize("NFKC", str(given)).strip().rstrip("。.").strip()
    if expected == UNKNOWN:
        return "correct" if text == UNKNOWN else "invented"
    if text == UNKNOWN:
        return "missed"
    if isinstance(expected, list):
        parts = given if isinstance(given, list) else re.split(r"[、,;\s]+", text)
        return "correct" if sorted({str(p) for p in parts if p}) == sorted(expected) else "wrong"
    if isinstance(expected, int):
        number = re.fullmatch(r"(-?\d+)\s*元?", text.replace(",", ""))
        return "correct" if number and int(number[1]) == expected else "wrong"
    return "correct" if text == expected else "wrong"


def _count(judged: list[Json], results: Iterable[str]) -> Json:
    counts = Counter(x["result"] for x in judged)
    return {name: counts[name] for name in results}


def _tally(judged: list[Json]) -> Json:
    counts = _count(judged, ("correct", "wrong", "missed", "unanswered"))
    total = len(judged)
    return {"questions": total, **counts, "accuracy": round(counts["correct"] / total, 4) if total else None}
