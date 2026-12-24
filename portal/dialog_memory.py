"""Short lived, per-login working sets for the single-process portal. No chat text in the database."""
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field
import secrets
import threading
import time

from .db import pack, require

TTL = 30 * 60
LIMIT = 48 * 1024**2
_lock = threading.Lock()
_items = OrderedDict()


@dataclass
class Dialog:
    owner: tuple
    turns: list = field(default_factory=list)
    references: list = field(default_factory=list)
    search: dict | None = None
    pages: list = field(default_factory=list)
    file: tuple | None = None
    tables: dict = field(default_factory=dict)
    sequence: int = 0
    draft_ref: str = ""
    spec: dict | None = None
    mapping: dict = field(default_factory=dict)
    count: int = 0
    revision: int = 0

    def replace_file(self, attachment):
        self.file = attachment
        self.mapping = {}
        self.tables.clear()
        self.draft_ref = ""
        self.spec = None
        self.count = 0

    @property
    def artifact(self):
        return next(reversed(self.tables.values()), None)

    def publish(self, artifact):
        self.sequence += 1
        ref = f"t{self.sequence}"
        self.tables[ref] = {**artifact, "ref": ref}
        if len(self.tables) > 4:
            # An open review needs the exact input and draft, even after further calculations.
            protected = {self.draft_ref, self.mapping.get("source")} if self.spec else set()
            oldest = next(key for key in self.tables if key not in protected)
            del self.tables[oldest]
        return self.tables[ref]

    def add(self, turn):
        self.turns.append(turn)
        while len(self.turns) > 20 or (len(self.turns) > 1 and len(pack(self.turns)) > 56000):
            self.turns.pop(0)


def _get(handle, owner):
    now = time.monotonic()
    while _items and next(iter(_items.values()))[0] <= now:
        _items.popitem(last=False)
    record = _items.get(handle)
    if record and record[2].owner == owner:
        return record[2]


def read(handle, owner):
    if not handle:
        return Dialog(owner)
    with _lock:
        existing = _get(handle, owner)
        require(existing, "Диалог истёк или доступ изменился. Начните новый диалог.", 409)
        return deepcopy(existing)


def save(handle, work):
    size = (len(work.file[1]) if work.file else 0) + 4 * len(pack(
        [work.turns, work.references, work.pages, work.search, work.tables, work.spec, work.mapping]))
    require(size <= LIMIT, "Для этого диалога слишком много данных. Сократите таблицу.", 413)
    with _lock:
        existing = _get(handle, work.owner)
        require(not handle or existing and existing.revision == work.revision,
                "Диалог изменился во время ответа. Повторите запрос.", 409)
        if handle:
            del _items[handle]
        else:
            handle = secrets.token_urlsafe(24)
        while _items and (len(_items) >= 48 or size + sum(v[1] for v in _items.values()) > LIMIT):
            _items.popitem(last=False)
        work.revision += 1
        _items[handle] = (time.monotonic()+TTL, size, work)
        return handle


def forget(handle, owner):
    with _lock:
        if _get(handle, owner):
            del _items[handle]


def receipt(handle, owner, tool, outcome):
    """Called only after the transaction commits. Never copy tickets, permits or IAM details."""
    with _lock:
        work = _get(handle, owner)
        if not work:
            return
        work.add({"портал": {"действие":tool, "итог":outcome["state"],
                             "записей":len(outcome.get("results", [])), "добавлено штук":outcome.get("imported")}})
        work.spec = None
        work.draft_ref = ""
        work.revision += 1
        # Do not re-use stale search data after changing a record.
        changed = {row["id"] for row in outcome.get("results", ())}
        if changed.intersection(r["id"] for r in work.references):
            work.references.clear()
            work.search = None
            work.turns = [work.turns[-1]]
