"""原文位置与内容标识。

位置一律按 Unicode 码点，从零开始，左闭右开。原文不做任何规范化。
"""

from __future__ import annotations

import hashlib
import json
import re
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
