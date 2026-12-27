"""所有可预期的拒绝都带固定代码，便于命令行和 AI 区分处理。"""

from __future__ import annotations

from typing import Any


class NocelError(Exception):
    code = "error"

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.message = message
        self.details = details

    def as_dict(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.message, **self.details}


class InvalidInput(NocelError):
    code = "invalid_input"


class NotFound(NocelError):
    code = "not_found"


class Conflict(NocelError):
    """同一标识对应不同内容，或依据的版本已经不是当前版本。"""

    code = "conflict"


class CrossBook(NocelError):
    code = "cross_book"


class StaleSource(NocelError):
    code = "stale_source"


class QuoteNotFound(NocelError):
    code = "quote_not_found"


class AmbiguousQuote(NocelError):
    code = "ambiguous_quote"


class OverBudget(NocelError):
    """放不进本次输入上限。不截断，也不自动扩大授权。"""

    code = "over_budget"


class Damaged(NocelError):
    """读到的内容与入库时的内容标识不一致。"""

    code = "damaged"


class Paused(NocelError):
    """现在不能调用模型，或这次调用没有得到可用的回件。处理后重跑同一条命令即可接着做。"""

    code = "paused"
