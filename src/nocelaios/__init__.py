"""NocelAIOS：给 AI 主创用的长篇书稿库与测试台。"""

from .errors import (
    AmbiguousQuote,
    Conflict,
    CrossBook,
    Damaged,
    InvalidInput,
    NocelError,
    NotFound,
    OverBudget,
    QuoteNotFound,
    StaleSource,
)
from .library import READER, Library
from .materials import Handoff, Request, build, check_handoff, compile_handoff, render, require_usable

__all__ = [
    "READER",
    "AmbiguousQuote",
    "Conflict",
    "CrossBook",
    "Damaged",
    "Handoff",
    "InvalidInput",
    "Library",
    "NocelError",
    "NotFound",
    "OverBudget",
    "QuoteNotFound",
    "Request",
    "StaleSource",
    "build",
    "check_handoff",
    "compile_handoff",
    "render",
    "require_usable",
]
