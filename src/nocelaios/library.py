"""书稿库：保存书、章、场和全部修订。

规则：
- 修订只增不改。改一个字也是新修订，旧修订一直可读。
- 每场只有一个当前修订。保存新修订不会让它自动生效，切换要单独进行并留下记录。
- 记录是原文上的一段区间，附带当时能读到它的人。原文只存一份。
- 一次保存要么全部成功，要么什么都没发生。
- 故事记忆的材料、AI 原始回件、候选变化，上下文包和补查记录，以及各版计划也只增不改，与有效历史分表存放。
- 模型任务、每次尝试和回执、按书和用途选的模型、用量授权同样只增不改。
- 创作过程逐步留底，候选稿存在其中，选定之前不进书稿，选定之后也不会自动生效。
- 核验过程同样逐步留底。文学盲读另存一处，创作和核验都不读它。
- 每次生效、定稿、复核和撤回各留一条记录。一本书有了这种记录以后，不能再绕过它直接切换当前修订。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .errors import Conflict, Damaged, InvalidInput, NotFound
from .text import Span, canonical, check_text, digest, occurrences, paragraphs

READER = "reader"

# 可见范围的可信程度
CONFIRMED = "confirmed"  # 针对这一修订标注过
CARRIED = "carried"  # 改稿时从上一修订沿用，周围文字可能已改变谁在场
UNLABELLED = "unlabelled"  # 只确认读者可见

SCHEMA_VERSION = 8
APPLICATION_ID = 0x4E4F4345  # "NOCE"

_ID = re.compile(r"[^\s/\\\x00-\x1f]{1,120}")

_SCHEMA_1 = """
CREATE TABLE books(
    book_id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
) STRICT, WITHOUT ROWID;

CREATE TABLE chapters(
    book_id TEXT NOT NULL REFERENCES books,
    number INTEGER NOT NULL CHECK(number > 0),
    title TEXT,
    PRIMARY KEY(book_id, number)
) STRICT, WITHOUT ROWID;

CREATE TABLE scenes(
    book_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    chapter INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    PRIMARY KEY(book_id, scene_id),
    UNIQUE(book_id, chapter, ordinal),
    FOREIGN KEY(book_id, chapter) REFERENCES chapters(book_id, number)
) STRICT, WITHOUT ROWID;

CREATE TABLE revisions(
    book_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    parent_id TEXT,
    text TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(book_id, scene_id, revision_id),
    UNIQUE(book_id, scene_id, seq),
    FOREIGN KEY(book_id, scene_id) REFERENCES scenes(book_id, scene_id),
    FOREIGN KEY(book_id, scene_id, parent_id) REFERENCES revisions(book_id, scene_id, revision_id)
) STRICT;

CREATE TABLE records(
    book_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    start INTEGER NOT NULL,
    end INTEGER NOT NULL,
    label TEXT NOT NULL CHECK(label IN ('confirmed', 'carried', 'unlabelled')),
    PRIMARY KEY(book_id, scene_id, revision_id, record_id),
    UNIQUE(book_id, scene_id, revision_id, seq),
    FOREIGN KEY(book_id, scene_id, revision_id) REFERENCES revisions(book_id, scene_id, revision_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE visibility(
    book_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    record_id TEXT NOT NULL,
    viewer TEXT NOT NULL,
    PRIMARY KEY(book_id, viewer, scene_id, revision_id, record_id),
    FOREIGN KEY(book_id, scene_id, revision_id, record_id)
        REFERENCES records(book_id, scene_id, revision_id, record_id)
) STRICT, WITHOUT ROWID;

CREATE INDEX visibility_by_record ON visibility(book_id, scene_id, revision_id, record_id);

CREATE TABLE activations(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT NOT NULL,
    scene_id TEXT NOT NULL,
    revision_id TEXT NOT NULL,
    previous_id TEXT,
    activated_at TEXT NOT NULL,
    FOREIGN KEY(book_id, scene_id, revision_id) REFERENCES revisions(book_id, scene_id, revision_id)
) STRICT;

CREATE INDEX activations_by_scene ON activations(book_id, scene_id, seq);

CREATE TABLE proposals(
    book_id TEXT NOT NULL REFERENCES books,
    proposal_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('plan', 'guess')),
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(book_id, proposal_id)
) STRICT, WITHOUT ROWID;

CREATE TABLE handoffs(
    handoff_id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books,
    payload TEXT NOT NULL,
    digest TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;
"""

# 第二版起保存故事记忆。候选变化只登记由哪些回件得出，内容每次从原始回件和当前原文重算。
_SCHEMA_2 = """
CREATE TABLE memory_packets(
    packet_id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE memory_replies(
    reply_id TEXT PRIMARY KEY,
    packet_id TEXT NOT NULL REFERENCES memory_packets,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE memory_sets(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    set_id TEXT NOT NULL UNIQUE,
    packet_id TEXT NOT NULL REFERENCES memory_packets,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;
"""

# 第三版起保存上下文包和补查记录。原文只记位置，不重复存放。
_SCHEMA_3 = """
CREATE TABLE contexts(
    context_id TEXT PRIMARY KEY,
    book_id TEXT NOT NULL REFERENCES books,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE context_lookups(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    lookup_id TEXT NOT NULL UNIQUE,
    context_id TEXT NOT NULL REFERENCES contexts,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;
"""

# 第四版起保存计划。每版只记对上一版的改动，选定哪一版另外留记录。
_SCHEMA_4 = """
CREATE TABLE plans(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_id TEXT NOT NULL UNIQUE,
    book_id TEXT NOT NULL REFERENCES books,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE plan_choices(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT NOT NULL REFERENCES books,
    plan_id TEXT NOT NULL REFERENCES plans(plan_id),
    previous_id TEXT,
    chosen_by TEXT NOT NULL,
    chosen_at TEXT NOT NULL
) STRICT;
"""

# 第五版起保存模型任务。先登记一次尝试再发出，结束时另记回执，中断后能看出哪一次没有下文。
_SCHEMA_5 = """
CREATE TABLE jobs(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL UNIQUE,
    book_id TEXT REFERENCES books,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE allowances(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    payload TEXT NOT NULL,
    set_by TEXT NOT NULL,
    set_at TEXT NOT NULL
) STRICT;

CREATE TABLE attempts(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id TEXT NOT NULL UNIQUE,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    allowance INTEGER NOT NULL REFERENCES allowances(seq),
    reserved INTEGER NOT NULL,
    started_at TEXT NOT NULL
) STRICT;

CREATE TABLE receipts(
    attempt_id TEXT PRIMARY KEY REFERENCES attempts(attempt_id),
    payload TEXT NOT NULL,
    digest TEXT NOT NULL,
    ended_at TEXT NOT NULL
) STRICT;

CREATE TABLE run_settings(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT NOT NULL REFERENCES books,
    purpose TEXT NOT NULL,
    payload TEXT NOT NULL,
    set_by TEXT NOT NULL,
    set_at TEXT NOT NULL
) STRICT;
"""

# 第六版起保存创作过程。一项创作由若干步组成，后一步只能接在已有的最后一步之后。
_SCHEMA_6 = """
CREATE TABLE works(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    work_id TEXT NOT NULL UNIQUE,
    book_id TEXT NOT NULL REFERENCES books,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE work_steps(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    step_id TEXT NOT NULL UNIQUE,
    work_id TEXT NOT NULL REFERENCES works(work_id),
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;
"""

# 第七版起保存核验过程和文学盲读。盲读单独存放，只有明确回传时才另写成一条审稿意见。
_SCHEMA_7 = """
CREATE TABLE checks(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    check_id TEXT NOT NULL UNIQUE,
    book_id TEXT NOT NULL REFERENCES books,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE check_steps(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    step_id TEXT NOT NULL UNIQUE,
    check_id TEXT NOT NULL REFERENCES checks(check_id),
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE readings(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    reading_id TEXT NOT NULL UNIQUE,
    work_id TEXT NOT NULL REFERENCES works(work_id),
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;
"""

# 第八版起保存生效记录，以及每场定下时依据了什么。每场现在用哪一稿、是否暂停，由记录依次推出。
_SCHEMA_8 = """
CREATE TABLE bases(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    basis_id TEXT NOT NULL UNIQUE,
    book_id TEXT NOT NULL REFERENCES books,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT;

CREATE TABLE commits(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    commit_id TEXT NOT NULL UNIQUE,
    book_id TEXT NOT NULL REFERENCES books,
    request TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(book_id, request)
) STRICT;
"""

# 每次升级要建的表，以及其中只增不改的
_UPGRADES = (
    (_SCHEMA_1, ("revisions", "records", "visibility", "activations", "handoffs")),
    (_SCHEMA_2, ("memory_packets", "memory_replies", "memory_sets")),
    (_SCHEMA_3, ("contexts", "context_lookups")),
    (_SCHEMA_4, ("plans", "plan_choices")),
    (_SCHEMA_5, ("jobs", "allowances", "attempts", "receipts", "run_settings")),
    (_SCHEMA_6, ("works", "work_steps")),
    (_SCHEMA_7, ("checks", "check_steps", "readings")),
    (_SCHEMA_8, ("bases", "commits")),
)

# 按内容编号存放的资料：表名、主键列、编号前缀和所属对象的列
_ENTRIES = {
    "packet": ("memory_packets", "packet_id", "k-", "book_id"),
    "reply": ("memory_replies", "reply_id", "a-", "packet_id"),
    "set": ("memory_sets", "set_id", "m-", "packet_id"),
    "context": ("contexts", "context_id", "x-", "book_id"),
    "lookup": ("context_lookups", "lookup_id", "l-", "context_id"),
    "plan": ("plans", "plan_id", "n-", "book_id"),
    "job": ("jobs", "job_id", "j-", "book_id"),
    "work": ("works", "work_id", "w-", "book_id"),
    "step": ("work_steps", "step_id", "s-", "work_id"),
    "check": ("checks", "check_id", "v-", "book_id"),
    "check_step": ("check_steps", "step_id", "e-", "check_id"),
    "reading": ("readings", "reading_id", "g-", "work_id"),
    "basis": ("bases", "basis_id", "b-", "book_id"),
    "commit": ("commits", "commit_id", "c-", "book_id"),
}


@dataclass(frozen=True)
class Record:
    id: str
    start: int
    end: int
    visible_to: frozenset[str]
    label: str = CONFIRMED

    def identity(self) -> list[Any]:
        return [self.id, self.start, self.end, self.label, sorted(self.visible_to)]


@dataclass(frozen=True)
class Revision:
    book: str
    scene: str
    id: str
    parent: str | None
    text: str
    records: tuple[Record, ...]

    @property
    def digest(self) -> str:
        return digest({"text": self.text, "records": [r.identity() for r in self.records]})

    def record(self, record_id: str) -> Record | None:
        return next((r for r in self.records if r.id == record_id), None)

    def same_text(self, other: Revision) -> bool:
        """原文和分段都相同，可见范围可以不同。"""
        spans = [[(r.id, r.start, r.end) for r in revision.records] for revision in (self, other)]
        return self.text == other.text and spans[0] == spans[1]

    def text_of(self, record: Record) -> str:
        return self.text[record.start : record.end]


@dataclass(frozen=True)
class SceneInfo:
    book: str
    id: str
    chapter: int
    ordinal: int
    active: str | None


def check_id(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value) or value in {".", ".."}:
        raise InvalidInput(f"{what}不合规：须为 1 至 120 个字符，不含空白和斜杠", value=value)
    return value


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _check_records(text: str, records: Sequence[Record]) -> None:
    """记录须按顺序、不重叠，并覆盖全部非空白文字，否则会有原文悄悄对所有人消失。"""
    seen: set[str] = set()
    cursor = 0
    for record in records:
        check_id(record.id, "记录编号")
        if record.id in seen:
            raise InvalidInput("同一修订内记录编号重复", record=record.id)
        seen.add(record.id)
        for viewer in record.visible_to:
            check_id(viewer, "可见对象编号")
        if not (cursor <= record.start < record.end <= len(text)):
            raise InvalidInput("记录位置越界、重叠或顺序错误", record=record.id)
        if text[cursor : record.start].strip():
            raise InvalidInput("有原文没有归入任何记录", before=record.id)
        cursor = record.end
    if not records or text[cursor:].strip():
        raise InvalidInput("有原文没有归入任何记录")


class Library:
    def __init__(self, connection: sqlite3.Connection, path: Path) -> None:
        self._db = connection
        self.path = path
        self._undone = 0  # 撤销过几次事务
        self._log: dict[str, tuple[Any, list[dict[str, Any]]]] = {}  # 最近一次读到的生效记录

    # ---- 打开与事务 ----

    @classmethod
    def create(cls, path: str | Path) -> Library:
        path = Path(path)
        if path.exists() and path.stat().st_size:
            raise Conflict("文件已存在，不覆盖", path=str(path))
        path.parent.mkdir(parents=True, exist_ok=True)
        library = cls(cls._connect(path), path)
        try:
            with library.transaction():
                if library._db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                    raise Conflict("文件已存在，不覆盖", path=str(path))
                library._upgrade(0)
                library._db.execute(f"PRAGMA application_id = {APPLICATION_ID}")
        except BaseException:
            library.close()
            raise
        return library

    @classmethod
    def open(cls, path: str | Path) -> Library:
        path = Path(path)
        if not path.is_file():
            raise NotFound("书稿库不存在，请先运行 init", path=str(path))
        connection = sqlite3.connect(path)
        try:
            application = connection.execute("PRAGMA application_id").fetchone()[0]
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError as error:
            raise Damaged("文件不是可读的书稿库", path=str(path), reason=str(error)) from None
        finally:
            connection.close()
        if application != APPLICATION_ID or not 1 <= version <= SCHEMA_VERSION:
            raise InvalidInput(
                "文件不是书稿库，或由其他版本的程序创建",
                path=str(path),
                found=version,
                expected=SCHEMA_VERSION,
            )
        library = cls(cls._connect(path), path)
        if version < SCHEMA_VERSION:
            try:
                with library.transaction():
                    library._upgrade(library._db.execute("PRAGMA user_version").fetchone()[0])
            except BaseException:
                library.close()
                raise
        return library

    def _upgrade(self, version: int) -> None:
        """依次补建较新版本的表，不改动已有内容。"""
        for schema, frozen in _UPGRADES[version:]:
            for statement in schema.split(";\n"):
                if statement.strip():
                    self._db.execute(statement)
            for table in frozen:
                for action in ("UPDATE", "DELETE"):
                    self._db.execute(
                        f"CREATE TRIGGER {table}_no_{action.lower()} BEFORE {action} ON {table} "
                        f"BEGIN SELECT RAISE(ABORT, '历史只增不改'); END"
                    )
        self._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    @staticmethod
    def _connect(path: Path) -> sqlite3.Connection:
        connection = sqlite3.connect(path, isolation_level=None, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA synchronous = FULL")
        return connection

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> Library:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    @contextmanager
    def transaction(self, *, write: bool = True) -> Iterator[None]:
        """已在事务内时直接并入外层，保证整批操作一起生效或一起撤销。"""
        if self._db.in_transaction:
            yield
            return
        self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            yield
            self._db.execute("COMMIT")
        except BaseException:
            self._undone += 1
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise

    # ---- 写入 ----

    def add_revision(
        self,
        book: str,
        scene: str,
        revision_id: str,
        text: str,
        records: Sequence[Record],
        parent: str | None,
    ) -> bool:
        """登记一个修订。同编号同内容视为重复提交，返回 False；同编号不同内容拒绝。"""
        check_id(revision_id, "修订编号")
        check_text(text, "原文")
        _check_records(text, records)
        revision = Revision(book, scene, revision_id, parent, text, tuple(records))
        with self.transaction():
            self.scene(book, scene)
            existing = self._load(book, scene, revision_id)
            if existing is not None:
                if existing.digest == revision.digest and existing.parent == parent:
                    return False
                raise Conflict("修订编号已用于不同内容", book=book, scene=scene, revision=revision_id)
            if parent is not None and self._load(book, scene, parent) is None:
                raise NotFound("前序修订不存在", book=book, scene=scene, revision=parent)
            key = (book, scene, revision_id)
            seq = self._db.execute(
                "SELECT coalesce(max(seq), 0) + 1 FROM revisions WHERE book_id = ? AND scene_id = ?", key[:2]
            ).fetchone()[0]
            self._db.execute(
                "INSERT INTO revisions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (*key, seq, parent, text, revision.digest, _now()),
            )
            self._db.executemany(
                "INSERT INTO records VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(*key, r.id, i, r.start, r.end, r.label) for i, r in enumerate(records)],
            )
            self._db.executemany(
                "INSERT INTO visibility VALUES (?, ?, ?, ?, ?)",
                [(*key, r.id, viewer) for r in records for viewer in sorted(r.visible_to)],
            )
        return True

    def add_scene(
        self, book: str, scene: str, chapter: int, *, title: str | None = None, ordinal: int | None = None
    ) -> bool:
        """登记场的位置。已存在时核对章号和场序，不移动。"""
        check_id(book, "书编号")
        check_id(scene, "场编号")
        if not isinstance(chapter, int) or isinstance(chapter, bool) or chapter < 1:
            raise InvalidInput("章号须为正整数", chapter=chapter)
        with self.transaction():
            self._db.execute("INSERT OR IGNORE INTO books VALUES (?, ?)", (book, _now()))
            row = self._db.execute(
                "SELECT title FROM chapters WHERE book_id = ? AND number = ?", (book, chapter)
            ).fetchone()
            if row is None:
                self._db.execute("INSERT INTO chapters VALUES (?, ?, ?)", (book, chapter, title))
            elif title is not None and row["title"] is None:
                self._db.execute(
                    "UPDATE chapters SET title = ? WHERE book_id = ? AND number = ?", (title, book, chapter)
                )
            elif title is not None and row["title"] != title:
                raise Conflict("该章已有不同的章名", chapter=chapter, current=row["title"])
            existing = self._find_scene(book, scene)
            if existing is not None:
                if existing.chapter != chapter or (ordinal is not None and existing.ordinal != ordinal):
                    raise Conflict(
                        "该场已登记在其他位置",
                        scene=scene,
                        chapter=existing.chapter,
                        ordinal=existing.ordinal,
                    )
                return False
            if ordinal is None:
                ordinal = self._db.execute(
                    "SELECT coalesce(max(ordinal), 0) + 1 FROM scenes WHERE book_id = ? AND chapter = ?",
                    (book, chapter),
                ).fetchone()[0]
            elif self._db.execute(
                "SELECT 1 FROM scenes WHERE book_id = ? AND chapter = ? AND ordinal = ?",
                (book, chapter, ordinal),
            ).fetchone():
                raise Conflict("该位置已有其他场", chapter=chapter, ordinal=ordinal)
            self._db.execute("INSERT INTO scenes VALUES (?, ?, ?, ?)", (book, scene, chapter, ordinal))
        return True

    def activate(
        self, book: str, scene: str, revision_id: str, *, expect: str | None = None
    ) -> dict[str, Any]:
        """切换当前修订。给出 expect 时，只有当前仍是它才切换，防止覆盖别人刚做的切换。

        只供导入已有的书和测试使用。由生效入口管理的书要走 commit.py，那里会登记依据并暂停受影响的后文。
        """
        with self.transaction():
            current = self.scene(book, scene).active
            if self._load(book, scene, revision_id) is None:
                raise NotFound("修订不存在", book=book, scene=scene, revision=revision_id)
            if current == revision_id:
                return {"previous": current, "active": revision_id, "changed": False}
            if expect is not None and current != expect:
                raise Conflict("当前修订已变化，未切换", expected=expect, active=current)
            if self.commits(book):
                raise Conflict("这本书由生效入口管理，不能直接切换当前修订", book=book, scene=scene)
            self._switch(book, scene, revision_id, current)
        return {"previous": current, "active": revision_id, "changed": True}

    def _switch(self, book: str, scene: str, revision_id: str, current: str | None) -> None:
        self._db.execute(
            "INSERT INTO activations(book_id, scene_id, revision_id, previous_id, activated_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (book, scene, revision_id, current, _now()),
        )

    def relabel(self, book: str, scene: str, revision_id: str, labels: Sequence[Iterable[str] | None]) -> str:
        """给一个修订补上可见范围，另存成原文相同的修订。None 表示保留原来的标注。"""
        with self.transaction():
            base = self.revision(book, scene, revision_id)
            if len(labels) != len(base.records):
                raise InvalidInput(
                    "可见范围的数量与段落数不一致", labels=len(labels), paragraphs=len(base.records)
                )
            records = tuple(
                r if label is None else _labelled(r.id, (r.start, r.end), label)
                for r, label in zip(base.records, labels, strict=True)
            )
            if records == base.records:
                return base.id
            same = self._same_child(book, scene, base.id, base.text, records)
            if same is None:
                same = f"r{self._next_number(book, scene, 'revisions', 'revision_id', 'r')}"
                self.add_revision(book, scene, same, base.text, records, base.id)
        return same

    def add_commit(
        self,
        book: str,
        request: str,
        payload: Mapping[str, Any],
        switches: Sequence[tuple[str, str | None, str]] = (),
    ) -> dict[str, Any]:
        """登记一条生效记录，并在同一事务里切换各场的当前修订。

        switches 逐场写明场、切换前应有的修订和切换后的修订，对不上就整批拒绝。
        """
        with self.transaction():
            for scene, expect, revision_id in switches:
                current = self.scene(book, scene).active
                if current != expect:
                    raise Conflict("当前修订已变化，未切换", scene=scene, expected=expect, active=current)
                if self._load(book, scene, revision_id) is None:
                    raise NotFound("修订不存在", book=book, scene=scene, revision=revision_id)
                if current != revision_id:
                    self._switch(book, scene, revision_id, current)
            entry = {"request": request, "number": len(self.commits(book)) + 1, **payload}
            content = canonical(entry)
            identifier = _ENTRIES["commit"][2] + digest(content)[:32]
            self._db.execute(
                "INSERT INTO commits(commit_id, book_id, request, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                (identifier, book, request, content, _now()),
            )
            return self.commits(book)[-1]

    def import_scene(
        self, bundle: Mapping[str, Any], chapter: int, *, title: str | None = None, ordinal: int | None = None
    ) -> dict[str, Any]:
        """导入一场的结构化修订，格式见 docs/06 的公开样例。重复导入不产生新内容。

        首次导入按 active_revision 设定当前修订。场已有当前修订时只补充修订，不改变当前选择。
        """
        _keys(
            bundle, "场", {"book_id", "scene_id", "revisions"}, frozenset({"active_revision", "next_scene"})
        )
        book, scene = bundle["book_id"], bundle["scene_id"]
        if not isinstance(bundle["revisions"], list) or not bundle["revisions"]:
            raise InvalidInput("revisions 须为非空列表")
        added = []
        with self.transaction():
            self.add_scene(book, scene, chapter, title=title, ordinal=ordinal)
            for item in bundle["revisions"]:
                _keys(item, "修订", {"id", "parent", "records"})
                text, records = _compose(item["records"])
                if self.add_revision(book, scene, item["id"], text, records, item["parent"]):
                    added.append(item["id"])
            wanted = bundle.get("active_revision")
            if wanted is not None and self.scene(book, scene).active is None:
                self.activate(book, scene, wanted)
            active = self.scene(book, scene).active
        return {"book": book, "scene": scene, "added": added, "active": active}

    def save_text(
        self,
        book: str,
        scene: str,
        text: str,
        *,
        chapter: int | None = None,
        title: str | None = None,
        base: str | None = None,
        labels: Sequence[Iterable[str] | None] | None = None,
        activate: bool = False,
    ) -> dict[str, Any]:
        """保存纯文本的一场，每个非空行成为一条记录。

        已有当前修订时须用 base 说明改的是哪一版。未改动的段落沿用原编号和可见范围，并记为待复核；
        改过或新增的段落只确认读者可见，其余人物是否知情留作待标注。
        labels 按段落顺序给出可见对象，None 表示该段仍待标注。
        """
        check_text(text, "原文")
        spans = paragraphs(text)
        if labels is not None and len(labels) != len(spans):
            raise InvalidInput("可见范围的数量与段落数不一致", labels=len(labels), paragraphs=len(spans))
        with self.transaction():
            if self._find_scene(book, scene) is None:
                if chapter is None:
                    raise InvalidInput("新场须指明章号", scene=scene)
                self.add_scene(book, scene, chapter, title=title)
            elif chapter is not None:
                self.add_scene(book, scene, chapter, title=title)
            active = self.scene(book, scene).active
            current = self._load(book, scene, active) if active else None
            if current is not None and current.text == text:
                records = self._relabel(current.records, spans, labels)
                if records == current.records:
                    return {"revision": current.id, "created": False, "active": active}
            if active != base:
                raise Conflict("依据的修订不是当前修订，请先对照再保存", base=base, active=active)
            records = self._align(book, scene, current, text, spans, labels)
            revision_id = self._same_child(book, scene, base, text, records)
            created = revision_id is None
            if revision_id is None:
                revision_id = f"r{self._next_number(book, scene, 'revisions', 'revision_id', 'r')}"
                self.add_revision(book, scene, revision_id, text, records, base)
            if activate:
                active = self.activate(book, scene, revision_id)["active"]
        return {"revision": revision_id, "created": created, "active": active}

    def add_proposal(self, book: str, proposal_id: str, kind: str, text: str) -> bool:
        """保存未采纳的方案或猜测。它们只供查阅，不进入任何既成事实的材料。"""
        check_id(proposal_id, "方案编号")
        check_text(text, "方案")
        if kind not in {"plan", "guess"}:
            raise InvalidInput("方案类型只能是 plan 或 guess", kind=kind)
        with self.transaction():
            self._require_book(book)
            row = self._db.execute(
                "SELECT kind, text FROM proposals WHERE book_id = ? AND proposal_id = ?", (book, proposal_id)
            ).fetchone()
            if row is not None:
                if (row["kind"], row["text"]) == (kind, text):
                    return False
                raise Conflict("方案编号已用于不同内容", proposal=proposal_id)
            self._db.execute(
                "INSERT INTO proposals VALUES (?, ?, ?, ?, ?)", (book, proposal_id, kind, text, _now())
            )
        return True

    def save_handoff(self, handoff_id: str, book: str, payload: str) -> bool:
        with self.transaction():
            row = self._db.execute(
                "SELECT digest FROM handoffs WHERE handoff_id = ?", (handoff_id,)
            ).fetchone()
            if row is not None:
                if row["digest"] != digest(payload):
                    raise Conflict("交接编号已用于不同内容", handoff=handoff_id)
                return False
            self._db.execute(
                "INSERT INTO handoffs VALUES (?, ?, ?, ?, ?)",
                (handoff_id, book, payload, digest(payload), _now()),
            )
        return True

    def save_entry(self, kind: str, owner: str | None, payload: Any) -> tuple[str, bool]:
        """保存一份提取材料、原始回件、候选变化、上下文包、补查记录、计划、模型任务、创作或核验步骤、依据。

        编号由内容算出，重复保存不产生新行。
        """
        table, column, prefix, owned_by = _ENTRIES[kind]
        content = canonical(payload)
        identifier = prefix + digest(content)[:32]
        with self.transaction():
            created = self._db.execute(
                f"INSERT INTO {table}({column}, {owned_by}, payload, created_at) VALUES (?, ?, ?, ?) "
                f"ON CONFLICT({column}) DO NOTHING",
                (identifier, owner, content, _now()),
            ).rowcount
        return identifier, bool(created)

    def choose_plan(self, book: str, plan_id: str, by: str, *, expect: str | None) -> bool:
        """选定一版计划。expect 是调用者看到的当前版本，已经不是它就拒绝。"""
        with self.transaction():
            choices = self.plan_choices(book)
            current = choices[-1]["plan"] if choices else None
            if current != expect:
                raise Conflict("选定的计划已变化，未切换", expected=expect, chosen=current)
            if current == plan_id:
                return False
            self._db.execute(
                "INSERT INTO plan_choices(book_id, plan_id, previous_id, chosen_by, chosen_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (book, plan_id, current, by, _now()),
            )
        return True

    def add_book(self, book: str) -> None:
        """登记一本还没有正文的书，供首章开写前编制上下文。"""
        check_id(book, "书编号")
        with self.transaction():
            self._db.execute("INSERT OR IGNORE INTO books VALUES (?, ?)", (book, _now()))

    def set_allowance(self, payload: Any, by: str) -> int:
        """登记一次用量授权，之后的尝试都记在它名下。"""
        with self.transaction():
            return self._db.execute(
                "INSERT INTO allowances(payload, set_by, set_at) VALUES (?, ?, ?)",
                (canonical(payload), by, _now()),
            ).lastrowid

    def set_run_setting(self, book: str, purpose: str, payload: Any, by: str) -> None:
        with self.transaction():
            self._require_book(book)
            self._db.execute(
                "INSERT INTO run_settings(book_id, purpose, payload, set_by, set_at) VALUES (?, ?, ?, ?, ?)",
                (book, purpose, canonical(payload), by, _now()),
            )

    def begin_attempt(self, job: str, allowance: int, reserved: int) -> str:
        """发出前登记。同一任务还有一次没有结果时拒绝，避免重复调用。"""
        with self.transaction():
            earlier = self.attempts(job)
            if any(a["receipt"] is None for a in earlier):
                raise Conflict("这项任务还有一次调用没有结果，不能重复发出", job=job)
            attempt = f"t-{job[2:12]}-{len(earlier) + 1}"
            self._db.execute(
                "INSERT INTO attempts(attempt_id, job_id, allowance, reserved, started_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (attempt, job, allowance, reserved, _now()),
            )
        return attempt

    def end_attempt(self, attempt: str, receipt: Any) -> bool:
        """登记回执。已有回执时不覆盖，返回 False。"""
        content = canonical(receipt)
        with self.transaction():
            return bool(
                self._db.execute(
                    "INSERT INTO receipts VALUES (?, ?, ?, ?) ON CONFLICT(attempt_id) DO NOTHING",
                    (attempt, content, digest(content), _now()),
                ).rowcount
            )

    # ---- 读取 ----

    def allowance(self) -> dict[str, Any] | None:
        """现行的用量授权。"""
        row = self._db.execute(
            "SELECT seq AS id, payload, set_by AS by, set_at FROM allowances ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        return None if row is None else {**json.loads(row["payload"]), "id": row["id"], "by": row["by"]}

    def run_setting(self, book: str, purpose: str) -> dict[str, Any] | None:
        row = self._db.execute(
            "SELECT payload FROM run_settings WHERE book_id = ? AND purpose = ? ORDER BY seq DESC LIMIT 1",
            (book, purpose),
        ).fetchone()
        return None if row is None else json.loads(row["payload"])

    def jobs(self, book: str | None = None) -> list[str]:
        """按先后列出模型任务。"""
        rows = self._db.execute(
            "SELECT job_id FROM jobs WHERE ?1 IS NULL OR book_id = ?1 ORDER BY seq", (book,)
        )
        return [row[0] for row in rows]

    def attempts(self, job: str | None = None) -> list[dict[str, Any]]:
        """按先后列出每次尝试。receipt 为 None 表示还没有结果。"""
        rows = self._db.execute(
            "SELECT a.attempt_id AS id, a.job_id AS job, a.allowance, a.reserved, a.started_at, "
            "r.ended_at, r.payload AS receipt, r.digest FROM attempts a LEFT JOIN receipts r USING(attempt_id) "
            "WHERE ?1 IS NULL OR a.job_id = ?1 ORDER BY a.seq",
            (job,),
        )
        found = []
        for row in rows:
            entry = dict(row)
            recorded = entry.pop("digest")
            if entry["receipt"] is not None:
                if digest(entry["receipt"]) != recorded:
                    raise Damaged("回执与入库时不一致", attempt=entry["id"])
                entry["receipt"] = json.loads(entry["receipt"])
            found.append(entry)
        return found

    def load_entry(self, kind: str, identifier: str) -> Any:
        table, column, prefix, _ = _ENTRIES[kind]
        row = self._db.execute(f"SELECT payload FROM {table} WHERE {column} = ?", (identifier,)).fetchone()
        if row is None:
            raise NotFound("没有这份资料", id=identifier)
        if prefix + digest(row["payload"])[:32] != identifier:
            raise Damaged("资料与入库时不一致", id=identifier)
        return json.loads(row["payload"])

    def memory_sets(self, book: str) -> list[str]:
        """按登记顺序列出一本书的候选变化。"""
        rows = self._db.execute(
            "SELECT s.set_id FROM memory_sets s JOIN memory_packets p USING(packet_id) "
            "WHERE p.book_id = ? ORDER BY s.seq",
            (book,),
        )
        return [row[0] for row in rows]

    def plans(self, book: str) -> list[dict[str, str]]:
        """按保存先后列出一本书的全部计划，包括没有选用的。"""
        rows = self._db.execute(
            "SELECT plan_id AS plan, created_at FROM plans WHERE book_id = ? ORDER BY seq", (book,)
        )
        return [dict(row) for row in rows]

    def plan_choices(self, book: str) -> list[dict[str, str]]:
        """按先后列出每次选定了哪一版计划。"""
        rows = self._db.execute(
            "SELECT plan_id AS plan, previous_id AS previous, chosen_by AS by, chosen_at "
            "FROM plan_choices WHERE book_id = ? ORDER BY seq",
            (book,),
        )
        return [dict(row) for row in rows]

    def lookups(self, context_id: str) -> list[str]:
        """按先后列出一份上下文包的补查记录。"""
        rows = self._db.execute(
            "SELECT lookup_id FROM context_lookups WHERE context_id = ? ORDER BY seq", (context_id,)
        )
        return [row[0] for row in rows]

    def stamp(self) -> tuple[int, int, int]:
        """切换修订和新增场都会让它改变，用来判断载入过的前文是否仍是最新。

        撤销后序号会被重新使用，所以撤销也算改变。
        """
        row = self._db.execute(
            "SELECT (SELECT coalesce(max(seq), 0) FROM activations), (SELECT count(*) FROM scenes)"
        ).fetchone()
        return (row[0], row[1], self._undone)

    def works(self, book: str) -> list[str]:
        """按先后列出一本书的创作。"""
        rows = self._db.execute("SELECT work_id FROM works WHERE book_id = ? ORDER BY seq", (book,))
        return [row[0] for row in rows]

    def add_step(self, work: str, step: dict[str, Any]) -> dict[str, Any]:
        """接在最后一步之后，返回补上序号的这一步。"""
        with self.transaction():
            step = {"work": work, "number": len(self.work_steps(work)) + 1, **step}
            self.save_entry("step", work, step)
        return step

    def work_steps(self, work: str) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT step_id FROM work_steps WHERE work_id = ? ORDER BY seq", (work,))
        return [self.load_entry("step", row[0]) for row in rows.fetchall()]

    def checks(self, book: str) -> list[str]:
        """按先后列出一本书的核验。"""
        rows = self._db.execute("SELECT check_id FROM checks WHERE book_id = ? ORDER BY seq", (book,))
        return [row[0] for row in rows]

    def add_check_step(self, check: str, step: dict[str, Any]) -> dict[str, Any]:
        with self.transaction():
            step = {"check": check, "number": len(self.check_steps(check)) + 1, **step}
            self.save_entry("check_step", check, step)
        return step

    def check_steps(self, check: str) -> list[dict[str, Any]]:
        rows = self._db.execute("SELECT step_id FROM check_steps WHERE check_id = ? ORDER BY seq", (check,))
        return [self.load_entry("check_step", row[0]) for row in rows.fetchall()]

    def readings(self, work: str) -> list[str]:
        """按先后列出一项创作的文学盲读。"""
        rows = self._db.execute("SELECT reading_id FROM readings WHERE work_id = ? ORDER BY seq", (work,))
        return [row[0] for row in rows]

    def commits(self, book: str) -> list[dict[str, Any]]:
        """按先后列出一本书的生效记录，附上编号和时间。调用者不要改动返回的内容。"""
        last = self._db.execute("SELECT max(seq) FROM commits WHERE book_id = ?", (book,)).fetchone()[0]
        if last is None:
            return []
        kept = self._log.get(book)
        if kept is None or kept[0] != (last, self._undone):
            rows = self._db.execute(
                "SELECT commit_id, created_at FROM commits WHERE book_id = ? ORDER BY seq", (book,)
            ).fetchall()
            entries = [{**self.load_entry("commit", i), "commit": i, "at": at} for i, at in rows]
            kept = self._log[book] = ((last, self._undone), entries)
        return list(kept[1])

    def mark(self) -> tuple[int, int, int]:
        """书稿库里有任何改动都会变，用来判断事务外算好的结果在事务内是否仍然有效。"""
        version = self._db.execute("PRAGMA data_version").fetchone()[0]  # 别的连接有没有写过
        return (version, self._db.total_changes, self._undone)

    def books(self) -> list[str]:
        return [row[0] for row in self._db.execute("SELECT book_id FROM books ORDER BY book_id")]

    def scene(self, book: str, scene: str) -> SceneInfo:
        found = self._find_scene(book, scene)
        if found is None:
            raise NotFound("场不存在", book=book, scene=scene)
        return found

    def scenes(self, book: str) -> list[SceneInfo]:
        """按章号和场序列出全书的场。"""
        self._require_book(book)
        return [
            SceneInfo(*row)
            for row in self._db.execute(self._SCENES + " ORDER BY s.chapter, s.ordinal", (book,))
        ]

    def chapter_titles(self, book: str) -> dict[int, str | None]:
        rows = self._db.execute(
            "SELECT number, title FROM chapters WHERE book_id = ? ORDER BY number", (book,)
        )
        return {row["number"]: row["title"] for row in rows}

    def revision(self, book: str, scene: str, revision_id: str | None = None) -> Revision:
        """读取一个修订，默认当前修订。旧修订同样可读。"""
        info = self.scene(book, scene)
        wanted = revision_id or info.active
        if wanted is None:
            raise NotFound("该场还没有当前修订", book=book, scene=scene)
        found = self._load(book, scene, wanted)
        if found is None:
            raise NotFound("修订不存在", book=book, scene=scene, revision=wanted)
        return found

    def history(self, book: str, scene: str) -> dict[str, Any]:
        info = self.scene(book, scene)
        revisions = self._db.execute(
            "SELECT revision_id AS id, parent_id AS parent, digest, length(text) AS characters, created_at "
            "FROM revisions WHERE book_id = ? AND scene_id = ? ORDER BY seq",
            (book, scene),
        )
        activations = self._db.execute(
            "SELECT revision_id AS active, previous_id AS previous, activated_at "
            "FROM activations WHERE book_id = ? AND scene_id = ? ORDER BY seq",
            (book, scene),
        )
        return {
            "book": book,
            "scene": scene,
            "chapter": info.chapter,
            "active": info.active,
            "revisions": [dict(row) for row in revisions],
            "activations": [dict(row) for row in activations],
        }

    def find(self, book: str, quote: str, *, through: str | None = None) -> list[dict[str, Any]]:
        """在全书当前修订中逐字查找。跨越多条记录的引文 record 为 None。

        给出 through 时先限定到全书开头至该场，再查找，后文不参与。
        """
        check_text(quote, "引文")
        self._require_book(book)
        limit = self.scene(book, through) if through is not None else None
        rows = self._db.execute(
            "SELECT s.scene_id, s.chapter, s.ordinal, a.revision_id FROM scenes s JOIN activations a ON a.seq = ("
            "  SELECT max(seq) FROM activations WHERE book_id = s.book_id AND scene_id = s.scene_id)"
            " JOIN revisions r ON r.book_id = s.book_id AND r.scene_id = s.scene_id"
            "  AND r.revision_id = a.revision_id"
            " WHERE s.book_id = ? AND instr(r.text, ?) > 0 ORDER BY s.chapter, s.ordinal",
            (book, quote),
        ).fetchall()
        hits = []
        for row in rows:
            if limit is not None and (row["chapter"], row["ordinal"]) > (limit.chapter, limit.ordinal):
                break
            revision = self.revision(book, row["scene_id"], row["revision_id"])
            for start, end in occurrences(revision.text, quote):
                record = next((r for r in revision.records if r.start <= start and end <= r.end), None)
                hits.append(
                    {
                        "book": book,
                        "chapter": row["chapter"],
                        "scene": revision.scene,
                        "revision": revision.id,
                        "record": record.id if record else None,
                        "span": [start - record.start, end - record.start] if record else None,
                        "scene_span": [start, end],
                    }
                )
        return hits

    def knows_viewer(self, book: str, viewer: str) -> bool:
        return (
            self._db.execute(
                "SELECT 1 FROM visibility WHERE book_id = ? AND viewer = ? LIMIT 1", (book, viewer)
            ).fetchone()
            is not None
        )

    def viewers(self, book: str) -> list[str]:
        rows = self._db.execute(
            "SELECT DISTINCT viewer FROM visibility WHERE book_id = ? ORDER BY viewer", (book,)
        )
        return [row[0] for row in rows]

    def proposals(self, book: str) -> list[dict[str, str]]:
        rows = self._db.execute(
            "SELECT proposal_id AS id, kind, text FROM proposals WHERE book_id = ? ORDER BY proposal_id",
            (book,),
        )
        return [dict(row) for row in rows]

    def load_handoff(self, handoff_id: str) -> str:
        row = self._db.execute(
            "SELECT payload, digest FROM handoffs WHERE handoff_id = ?", (handoff_id,)
        ).fetchone()
        if row is None:
            raise NotFound("交接不存在", handoff=handoff_id)
        if digest(row["payload"]) != row["digest"]:
            raise Damaged("交接内容与入库时不一致", handoff=handoff_id)
        return str(row["payload"])

    # ---- 备份与检查 ----

    def verify(self) -> dict[str, Any]:
        """逐个修订重算内容标识，并运行数据库自检。"""
        problems: list[str] = []
        with self.transaction(write=False):
            for row in self._db.execute("PRAGMA integrity_check"):
                if row[0] != "ok":
                    problems.append(f"数据库：{row[0]}")
            for row in self._db.execute("PRAGMA foreign_key_check"):
                problems.append(f"引用缺失：{row[0]}")
            keys = self._db.execute("SELECT book_id, scene_id, revision_id FROM revisions").fetchall()
            for book, scene, revision_id in keys:
                try:
                    self._load(book, scene, revision_id)
                except Damaged as error:
                    problems.append(f"{error.message}：{book}/{scene}/{revision_id}")
            handoffs = self._db.execute("SELECT handoff_id FROM handoffs").fetchall()
            for (handoff_id,) in handoffs:
                try:
                    self.load_handoff(handoff_id)
                except Damaged as error:
                    problems.append(f"{error.message}：{handoff_id}")
            entries = [
                (kind, identifier)
                for kind, (table, column, *_) in _ENTRIES.items()
                for (identifier,) in self._db.execute(f"SELECT {column} FROM {table}").fetchall()
            ]
            for kind, identifier in entries:
                try:
                    self.load_entry(kind, identifier)
                except Damaged as error:
                    problems.append(f"{error.message}：{identifier}")
            try:
                self.attempts()
            except Damaged as error:
                problems.append(f"{error.message}：{error.details['attempt']}")
        return {
            "ok": not problems,
            "revisions": len(keys),
            "handoffs": len(handoffs),
            "entries": len(entries),
            "problems": problems,
        }

    def backup(self, target: str | Path) -> Path:
        """生成包含全部历史的完整副本。目标已存在时拒绝。"""
        target = Path(target)
        if target.exists():
            raise Conflict("备份文件已存在，不覆盖", path=str(target))
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".partial.sqlite")
        partial.unlink(missing_ok=True)
        copy = sqlite3.connect(partial)
        try:
            self._db.backup(copy)
        finally:
            copy.close()
        partial.replace(target)
        return target

    # ---- 内部 ----

    _SCENES = (
        "SELECT s.book_id, s.scene_id, s.chapter, s.ordinal, ("
        "  SELECT a.revision_id FROM activations a"
        "  WHERE a.book_id = s.book_id AND a.scene_id = s.scene_id ORDER BY a.seq DESC LIMIT 1)"
        " FROM scenes s WHERE s.book_id = ?"
    )

    def _require_book(self, book: str) -> None:
        if self._db.execute("SELECT 1 FROM books WHERE book_id = ?", (book,)).fetchone() is None:
            raise NotFound("书不存在", book=book)

    def _find_scene(self, book: str, scene: str) -> SceneInfo | None:
        row = self._db.execute(self._SCENES + " AND s.scene_id = ?", (book, scene)).fetchone()
        return SceneInfo(*row) if row else None

    def _load(self, book: str, scene: str, revision_id: str) -> Revision | None:
        key = (book, scene, revision_id)
        where = "WHERE book_id = ? AND scene_id = ? AND revision_id = ?"
        row = self._db.execute(f"SELECT parent_id, text, digest FROM revisions {where}", key).fetchone()
        if row is None:
            return None
        visible: dict[str, set[str]] = {}
        for record_id, viewer in self._db.execute(f"SELECT record_id, viewer FROM visibility {where}", key):
            visible.setdefault(record_id, set()).add(viewer)
        records = tuple(
            Record(
                r["record_id"],
                r["start"],
                r["end"],
                frozenset(visible.get(r["record_id"], ())),
                r["label"],
            )
            for r in self._db.execute(f"SELECT * FROM records {where} ORDER BY seq", key)
        )
        revision = Revision(book, scene, revision_id, row["parent_id"], row["text"], records)
        if revision.digest != row["digest"]:
            raise Damaged("修订内容与入库时不一致", book=book, scene=scene, revision=revision_id)
        return revision

    def _next_number(self, book: str, scene: str, table: str, column: str, prefix: str) -> int:
        rows = self._db.execute(
            f"SELECT DISTINCT {column} FROM {table} WHERE book_id = ? AND scene_id = ?", (book, scene)
        )
        numbers = [int(row[0][1:]) for row in rows if re.fullmatch(prefix + r"[0-9]{1,9}", row[0])]
        return max(numbers, default=0) + 1

    def _same_child(
        self, book: str, scene: str, parent: str | None, text: str, records: Sequence[Record]
    ) -> str | None:
        """同一依据、同样内容已经保存过时返回它的编号，新段落的编号差异不算不同内容。"""
        rows = self._db.execute(
            "SELECT revision_id FROM revisions WHERE book_id = ? AND scene_id = ? AND parent_id IS ? AND text = ? "
            "ORDER BY seq",
            (book, scene, parent, text),
        ).fetchall()
        wanted = [r.identity()[1:] for r in records]
        for (revision_id,) in rows:
            found = self._load(book, scene, revision_id)
            if found is not None and [r.identity()[1:] for r in found.records] == wanted:
                return str(revision_id)
        return None

    @staticmethod
    def _relabel(
        records: tuple[Record, ...], spans: Sequence[Span], labels: Sequence[Iterable[str] | None] | None
    ) -> tuple[Record, ...]:
        if labels is None:
            return records
        if [(r.start, r.end) for r in records] != list(spans):
            return ()
        return tuple(
            _labelled(r.id, (r.start, r.end), label) for r, label in zip(records, labels, strict=True)
        )

    def _align(
        self,
        book: str,
        scene: str,
        base: Revision | None,
        text: str,
        spans: Sequence[Span],
        labels: Sequence[Iterable[str] | None] | None,
    ) -> tuple[Record, ...]:
        kept: dict[int, Record] = {}
        renamed: dict[int, str] = {}
        audiences: dict[str, set[frozenset[str]]] = {}
        if base is not None:
            old = [base.text_of(r) for r in base.records]
            new = [text[a:b] for a, b in spans]
            for record, content in zip(base.records, old, strict=True):
                audiences.setdefault(content, set()).add(record.visible_to)
            for tag, i1, i2, j1, j2 in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
                if tag == "equal":
                    kept.update({j1 + k: base.records[i1 + k] for k in range(i2 - i1)})
                elif tag == "replace" and i2 - i1 == j2 - j1:
                    renamed.update({j1 + k: base.records[i1 + k].id for k in range(i2 - i1)})
        number = self._next_number(book, scene, "records", "record_id", "p")
        records = []
        for index, span in enumerate(spans):
            source = kept.get(index)
            record_id = source.id if source else renamed.get(index)
            if record_id is None:
                record_id = f"p{number}"
                number += 1
            if labels is not None:
                records.append(_labelled(record_id, span, labels[index]))
            elif source is not None and len(audiences[text[slice(*span)]]) == 1:
                label = UNLABELLED if source.label == UNLABELLED else CARRIED
                records.append(Record(record_id, *span, source.visible_to, label))
            else:  # 新段落、改过的段落，以及同一句话原本由不同的人听到、改稿后分不清是哪一处的
                records.append(_labelled(record_id, span, None))
        return tuple(records)


class Preview(Library):
    """把几场候选稿当作已经生效来读，用来在生效之前推算状态。

    与原来的书稿库共用连接，看到的是同一份数据。候选稿并没有真的生效，也不能通过这里改书稿。
    """

    def __init__(self, library: Library, book: str, drafts: Mapping[str, str]) -> None:
        """drafts 是各场要当作当前修订的编号。"""
        super().__init__(library._db, library.path)
        self._library, self._book, self._drafts = library, book, dict(drafts)
        for scene, revision_id in drafts.items():
            library.revision(book, scene, revision_id)

    def close(self) -> None:
        """连接属于原来的书稿库，由它关闭。"""

    def stamp(self) -> tuple[int, int, int]:
        return self._library.stamp()

    def commits(self, book: str) -> list[dict[str, Any]]:
        return self._library.commits(book)

    def scenes(self, book: str) -> list[SceneInfo]:
        return [self._as_draft(s) for s in super().scenes(book)]

    def _find_scene(self, book: str, scene: str) -> SceneInfo | None:
        found = super()._find_scene(book, scene)
        return None if found is None else self._as_draft(found)

    def _as_draft(self, info: SceneInfo) -> SceneInfo:
        draft = self._drafts.get(info.id) if info.book == self._book else None
        return replace(info, active=draft) if draft else info

    def add_revision(self, *_: Any, **__: Any) -> bool:
        raise Conflict("预览里不能改书稿")

    def activate(self, *_: Any, **__: Any) -> dict[str, Any]:
        raise Conflict("预览里不能切换当前修订")

    def add_commit(self, *_: Any, **__: Any) -> dict[str, Any]:
        raise Conflict("预览里不能生效")

    def find(self, *_: Any, **__: Any) -> list[dict[str, Any]]:
        raise Conflict("逐字查找只认已经生效的修订，预览里不能用")


def _labelled(record_id: str, span: Span, label: Iterable[str] | None) -> Record:
    if label is None:
        return Record(record_id, *span, frozenset({READER}), UNLABELLED)
    if not isinstance(label, (list, tuple, set, frozenset)):
        raise InvalidInput("可见范围须为编号列表", value=label)
    return Record(record_id, *span, frozenset(label))


def _keys(value: Any, what: str, required: set[str], optional: frozenset[str] = frozenset()) -> None:
    if not isinstance(value, Mapping):
        raise InvalidInput(f"{what}须为对象")
    missing = sorted(required - set(value))
    unknown = sorted(set(value) - required - optional)
    if missing or unknown:
        raise InvalidInput(f"{what}的字段不符合格式", missing=missing, unknown=unknown)


def _compose(items: Any) -> tuple[str, tuple[Record, ...]]:
    """把逐条给出的记录按原序拼成场文本，记录之间以换行分隔。"""
    if not isinstance(items, list) or not items:
        raise InvalidInput("records 须为非空列表")
    parts, records, cursor = [], [], 0
    for item in items:
        _keys(item, "记录", {"id", "visible_to", "text"})
        text = check_text(item["text"], "记录原文")
        viewers = item["visible_to"]
        if not isinstance(viewers, list) or not all(isinstance(v, str) for v in viewers):
            raise InvalidInput("visible_to 须为编号列表", record=item["id"])
        records.append(Record(item["id"], cursor, cursor + len(text), frozenset(viewers)))
        parts.append(text)
        cursor += len(text) + 1
    return "\n".join(parts), tuple(records)
