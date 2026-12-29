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
HISTORY_CHARS = 384000
_lock = threading.Lock()
_items = OrderedDict()


@dataclass
class Dialog:
    owner: tuple
    turns: list = field(default_factory=list)
    first_dependent: int | None = None
    references: list = field(default_factory=list)
    search: dict | None = None
    pending_web: dict | None = None
    pending: dict | None = None
    plan: dict | None = None
    answers: list = field(default_factory=list)
    uploaded: bool = False
    web: dict | None = None
    pages: list = field(default_factory=list)
    file: tuple | None = None
    tables: dict = field(default_factory=dict)
    sequence: int = 0
    draft_ref: str = ""
    spec: dict | None = None
    additional: list = field(default_factory=list)
    mapping: dict = field(default_factory=dict)
    row_recipes: list = field(default_factory=list)
    count: int = 0
    revision: int = 0

    def replace_file(self, attachment, *, uploaded=False):
        self.file = attachment
        self.uploaded = bool(attachment and uploaded)
        self.pending = None
        self.plan = None
        self.answers.clear()
        self.mapping = {}
        self.row_recipes.clear()
        self.tables.clear()
        self.draft_ref = ""
        self.spec = None
        self.additional.clear()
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
        if self.first_dependent is None and (self.references or self.pages):
            self.first_dependent = len(self.turns)
        self.turns.append(turn)
        # Keep the initial request as an anchor. The inference window is sized independently.
        size = len(pack(self.turns))
        while len(self.turns) > 2 and size > HISTORY_CHARS:
            size -= len(pack(self.turns.pop(1))) + 1
            if self.first_dependent is not None and self.first_dependent > 1:
                self.first_dependent -= 1

    def independent_turns(self):
        """Keep unrelated exchanges and user input, discard text inferred from stale sources."""
        if self.first_dependent is None:
            return list(self.turns)
        keep = self.turns[:self.first_dependent]
        for turn in self.turns[self.first_dependent:]:
            public = {k:turn[k] for k in ("пользователь", "портал") if k in turn}
            if public:
                keep.append(public)
        return keep


def _get(handle, owner):
    now = time.monotonic()
    while _items and next(iter(_items.values()))[0] <= now:
        _items.popitem(last=False)
    record = _items.get(handle)
    if record and record[2].owner == owner:
        return record[2]


def require_live(handle, owner):
    with _lock:
        require(_get(handle, owner), "Диалог завершён. Подтвердите действие вручную.", 409)


def read(handle, owner):
    if not handle:
        return Dialog(owner)
    with _lock:
        existing = _get(handle, owner)
        require(existing, "Диалог истёк или доступ изменился. Начните новый диалог.", 409)
        return deepcopy(existing)


def consume_web(handle, work, nonce):
    """Consume before sending, even if generation fails or the browser disconnects."""
    with _lock:
        current = _get(handle, work.owner)
        require(current and current.revision == work.revision and current.pending_web
                and current.pending_web["id"] == nonce, "Поиск уже подтверждён или диалог изменился.", 409)
        current.pending_web = None
        current.revision += 1
        work.revision = current.revision


def save(handle, work):
    size = (len(work.file[1]) if work.file else 0) + 4 * len(pack(
        [work.turns, work.references, work.pages, work.search, work.tables, work.spec, work.mapping, work.row_recipes,
         work.pending_web, work.web, work.pending, work.plan, work.answers, work.additional]))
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


def forget_user(user):
    with _lock:
        for handle, (_, _, dialog) in list(_items.items()):
            if dialog.owner[1] == user:
                del _items[handle]


def forget(handle, owner):
    with _lock:
        if _get(handle, owner):
            del _items[handle]


def refresh(handle, owner, revision):
    """A stale source must not force a new conversation or restore an outdated draft."""
    current = read(handle, owner)
    require(current.revision == revision, "Диалог уже изменён.", 409)
    work = Dialog(owner, turns=current.independent_turns(), revision=current.revision,
                  sequence=current.sequence)
    if current.uploaded:
        work.replace_file(current.file, uploaded=True)
    return save(handle, work)


def receipt(handle, owner, tool, outcome, spec=None):
    """Called only after the transaction commits. Never copy tickets, permits or IAM details."""
    with _lock:
        work = _get(handle, owner)
        if not work:
            return
        receipt = {"действие":outcome.get("operation",tool), "итог":outcome["state"],
                   "записей":len(outcome.get("results", [])), "добавлено штук":outcome.get("imported")}
        if outcome.get("invite_count"):
            receipt.update({"записей": outcome["invite_count"], "ревизия": outcome["revision"]})
        if tool == "iam.group.create":
            receipt.update({"записей": outcome["group_count"], "ревизия": outcome["revision"]})
        if "row_count" in outcome:
            receipt["записей"] = outcome["row_count"]
        if "link_count" in outcome:
            receipt["записей"] = outcome["link_count"]
        # Each review is independent. Advance only after every proposal for this step has a receipt.
        if spec and (work.spec == spec or spec in work.additional):
            if work.spec == spec:
                work.spec = work.additional.pop(0) if work.additional else None
                work.draft_ref = ""
            else:
                work.additional.remove(spec)
            if outcome["state"] == "rejected":
                work.plan = None
            elif work.plan and not work.spec and outcome["state"] in ("done", "queued"):
                receipt["этап"] = work.plan["steps"].pop(0)
                if work.plan["steps"]:
                    outcome["next_step"] = work.plan["steps"][0]
                else:
                    work.plan = None
        work.add({"портал": receipt})
        work.revision += 1
        # Do not re-use stale search data after changing a record.
        changed = {row["id"] for row in outcome.get("results", ())}
        if outcome["state"] in {"done","queued"} and (changed.intersection(r["id"] for r in work.references)
                or any(r["kind"]=="api" for r in work.references)):
            work.references = [ref for ref in work.references if ref["id"] not in changed and ref["kind"]!="api"]
            work.search = None
            work.answers.clear()
            work.turns = work.independent_turns()
            work.first_dependent = None
