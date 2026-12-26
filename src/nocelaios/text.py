"""原文位置与内容标识。

位置一律按 Unicode 码点，从零开始，左闭右开。原文不做任何规范化。
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from decimal import Decimal
from typing import Any

from .errors import AmbiguousQuote, InvalidInput, QuoteNotFound

Span = tuple[int, int]

_PARAGRAPH = re.compile(r"\S[^\r\n]*")


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    raw = value if isinstance(value, str) else canonical(value)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def check_text(text: Any, what: str) -> str:
    if not isinstance(text, str) or not text.strip():
        raise InvalidInput(f"{what}不能为空")
    if "\x00" in text:
        raise InvalidInput(f"{what}含有空字符，无法安全保存")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise InvalidInput(f"{what}含有无法编码的字符", position=error.start) from None
    return text


def occurrences(text: str, quote: str) -> list[Span]:
    """找出全部出现位置，相互重叠的也算。"""
    found: list[Span] = []
    start = text.find(quote)
    while start >= 0:
        found.append((start, start + len(quote)))
        start = text.find(quote, start + 1)
    return found


def locate(text: str, quote: str, span: Span | None = None) -> Span:
    """在一条记录内定位原句。有歧义时拒绝，不替调用者挑第一处。"""
    check_text(quote, "引文")
    if span is not None:
        start, end = span
        if not (0 <= start < end <= len(text)) or text[start:end] != quote:
            raise QuoteNotFound("给出的位置与引文不一致", quote=quote, span=[start, end])
        return (start, end)
    found = occurrences(text, quote)
    if not found:
        raise QuoteNotFound("记录中没有这句原文", quote=quote)
    if len(found) > 1:
        raise AmbiguousQuote(
            "引文在同一条记录中出现多次，需要给出位置", quote=quote, spans=[list(s) for s in found]
        )
    return found[0]


def paragraphs(text: str) -> list[Span]:
    """每个非空行是一段，首尾空白留在段外，原文本身不变。"""
    spans = []
    for match in _PARAGRAPH.finditer(text):
        spans.append((match.start(), match.start() + len(match.group().rstrip())))
    return spans


# ---- 用量 ----

TOKENS = "estimate-1"  # 换用实际计数时改掉，旧的上下文包随之需要重编
_NARROW = re.compile(r"[\u0000-\u2e7f]+")


def tokens(text: str) -> int:
    """估算占用的 token。中日韩文字和全角标点每个计 1.5，其余每个计 0.4。

    这是偏多的粗估，没有用官方计数接口核对。分词方法随模型变化，正式调用前须以实际计数为准。
    """
    wide = len(_NARROW.sub("", text))
    return -(-(wide * 15 + (len(text) - wide) * 4) // 10)


# ---- 数目 ----

_FORMAL = str.maketrans("壹贰叁肆伍陆柒捌玖拾佰仟萬億〇两", "一二三四五六七八九十百千万亿零二")
_DIGITS = {c: i for i, c in enumerate("零一二三四五六七八九")}
_UNITS = {"十": 10, "百": 100, "千": 1000, "万": 10**4, "亿": 10**8}
_TAELS = re.compile(r"(?<=[\d一二三四五六七八九十百千万几])两")  # “三两银子”的两是单位
_ARABIC = re.compile(r"\d+(?:\.\d+)?")
_CHINESE = re.compile(f"[{''.join(_DIGITS)}{''.join(_UNITS)}廿卅]+")


def numbers(text: str) -> set[Decimal]:
    """原文写出的全部数目，中文数字与阿拉伯数字都认，用来核对记录里的数有没有出处。"""
    text = unicodedata.normalize("NFKC", text)
    text = _TAELS.sub(" ", text).translate(_FORMAL)
    text = re.sub(r"(?<=\d),(?=\d{3})", "", text)
    matches = [(m, Decimal(m[0])) for m in _ARABIC.finditer(text)]
    matches += [(m, Decimal(_chinese(m[0]))) for m in _CHINESE.finditer(text)]
    found = {value for _, value in matches}
    # “两块半”“一斤半”
    found |= {value + Decimal("0.5") for m, value in matches if text[m.end() + 1 : m.end() + 2] == "半"}
    return found | ({Decimal("0.5")} if "半" in text else set())


def _chinese(run: str) -> int:
    run = run.replace("廿", "二十").replace("卅", "三十")
    if not any(c in _UNITS for c in run):
        return int("".join(str(_DIGITS[c]) for c in run))
    total = section = number = 0
    previous = 1  # 紧挨在前面的单位，“一百五”的五是五十
    for c in run:
        if c in _DIGITS:
            number = _DIGITS[c]
            previous = previous if number else 1
            continue
        unit = _UNITS[c]
        if unit < 10**4:
            section += (number or 1) * unit
        else:
            total = (total + section + number or 1) * unit
            section = 0
        number, previous = 0, unit
    return total + section + (number * previous // 10 if previous >= 100 else number)
