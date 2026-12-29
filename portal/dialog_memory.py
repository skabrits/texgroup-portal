"""Durable, versioned conversations. Login credentials and approval tickets stay out of state."""
from dataclasses import dataclass, field, fields
import json
import secrets

from .db import digest, now, pack, require, transaction

LIMIT = 48 * 1024**2


@dataclass
class Dialog:
    owner: tuple
    turns: list = field(default_factory=list)
    first_dependent: int | None = None
    references: list = field(default_factory=list)
    search: dict | None = None
    pending_web: dict | None = None
    pending: dict | None = None
    paused: dict | None = None
    plan: dict | None = None
    answers: list = field(default_factory=list)
    uploaded: bool = False
    web: dict | None = None
    pages: list = field(default_factory=list)
    file: str = ""
    origin: dict | None = None
    content: dict = field(default_factory=dict)
    resolutions: dict = field(default_factory=dict)
    reviews: list = field(default_factory=list)
    tables: dict = field(default_factory=dict)
    sequence: int = 0
    draft_ref: str = ""
    spec: dict | None = None
    additional: list = field(default_factory=list)
    mapping: dict = field(default_factory=dict)
    row_recipes: list = field(default_factory=list)
    count: int = 0
    revision: int = 0

    def replace_file(self, attachment, *, uploaded=False, origin=None):
        self.file = attachment or ""
        self.origin = origin
        self.content.clear()
        self.resolutions.clear()
        self.reviews.clear()
        self.uploaded = bool(attachment and uploaded)
        self.pending = None
        self.paused = None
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
        if len(self.tables) > 8:
            # An open review needs the exact input and draft, even after further calculations.
            protected = {self.draft_ref, self.mapping.get("source")} if self.spec else set()
            oldest = next(key for key in self.tables if key not in protected)
            del self.tables[oldest]
        return self.tables[ref]

    def add(self, turn):
        if self.first_dependent is None and (self.references or self.pages):
            self.first_dependent = len(self.turns)
        self.turns.append(turn)

    def independent_turns(self):
        """Keep unrelated exchanges and user input, discard text inferred from stale sources."""
        if self.first_dependent is None:
            return list(self.turns)
        keep = self.turns[:self.first_dependent]
        for turn in self.turns[self.first_dependent:]:
            public = {k:turn[k] for k in ("пользователь", "портал") if k in turn}
            keep.append(public)
        return keep


def listing(s, owner):
    return s.rows("""SELECT id,title,updated FROM agent_dialogs
                     WHERE owner=? AND rights=? ORDER BY updated DESC,id DESC""", owner[1:])


def require_live(handle, owner):
    with transaction(False) as s:
        require(s.one("SELECT id FROM agent_dialogs WHERE id=? AND owner=? AND rights=?",
                      (handle,*owner[1:])), "Диалог завершён. Подтвердите действие вручную.", 409)


def _get(s, handle, owner):
    row = s.one("SELECT revision,state_json FROM agent_dialogs WHERE id=? AND owner=? AND rights=?",
                (handle,*owner[1:]))
    if row:
        data = json.loads(row["state_json"])
        if data.get("pending_web") and data["pending_web"].get("login") != digest(owner[0]):
            data["pending_web"] = None
        return Dialog(owner, revision=row["revision"], **data)


def read(handle, owner):
    if not handle:
        return Dialog(owner)
    with transaction(False) as s:
        work = _get(s, handle, owner)
        require(work, "Диалог недоступен или изменились права. Выберите другой диалог.", 409)
        return work


def consume_web(handle, work, nonce):
    """Consume before sending, even if generation fails or the browser disconnects."""
    with transaction() as s:
        current = _get(s, handle, work.owner)
        require(current and current.revision == work.revision and current.pending_web
                and current.pending_web["id"] == nonce, "Поиск уже подтверждён или диалог изменился.", 409)
        current.pending_web = None
        _save(s, handle, current)
        work.revision = current.revision


def _save(s, handle, work):
    data = {f.name:getattr(work, f.name) for f in fields(work) if f.name not in ("owner", "revision")}
    if work.pending_web:
        data["pending_web"] = {**work.pending_web, "login":digest(work.owner[0])}
    state = pack(data)
    require(len(state.encode()) <= LIMIT, "В этом диалоге слишком много данных. Начните новый диалог.", 413)
    if handle:
        changed = s.run("""UPDATE agent_dialogs SET state_json=?,updated=?,revision=revision+1
                           WHERE id=? AND owner=? AND rights=? AND revision=?""",
                        (state,now(),handle,*work.owner[1:],work.revision))
        require(changed.rowcount == 1, "Диалог изменился во время ответа. Откройте его из истории.", 409)
    else:
        handle = secrets.token_urlsafe(24)
        title = next((t["пользователь"] for t in work.turns if t.get("пользователь")), "Диалог")
        if work.file:
            title = work.file + " · " + title
        s.run("""INSERT INTO agent_dialogs(id,owner,rights,revision,updated,title,state_json)
                 VALUES(?,?,?,1,?,?,?)""", (handle,*work.owner[1:],now()," ".join(title.split())[:100],state))
    work.revision += 1
    return handle


def save(handle, work):
    with transaction() as s:
        return _save(s, handle, work)


def forget_user(user):
    with transaction() as s:
        s.run("DELETE FROM agent_dialogs WHERE owner=?", (user,))


def forget(handle, owner):
    with transaction() as s:
        s.run("DELETE FROM agent_dialogs WHERE id=? AND owner=?", (handle,owner[1]))


def refresh(handle, owner, revision, *, keep_origin=False):
    """Never restore a stale result, attachment or draft after a source changed."""
    current = read(handle, owner)
    require(current.revision == revision, "Диалог уже изменён.", 409)
    work = Dialog(owner, turns=current.independent_turns(), revision=current.revision,
                  sequence=current.sequence)
    if keep_origin and current.origin:
        work.replace_file(current.file, origin=current.origin)
        work.references = [current.origin]
        work.content = current.content
    elif current.uploaded and not current.origin:
        work.replace_file(current.file, uploaded=True)
        work.content = current.content
    return save(handle, work)


def receipt(handle, owner, tool, outcome, spec=None):
    """Commit with the action. Never copy tickets, permits or IAM details."""
    with transaction() as s:
        work = _get(s, handle, owner)
        if not work:
            return
        receipt = {"действие":outcome.get("operation",tool), "итог":outcome["state"],
                   "записей":len(outcome.get("results", [])), "добавлено штук":outcome.get("imported")}
        if tool == "invite" and work.pending and work.pending.get("tool") == "invite":
            work.pending = None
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
            work.reviews = [item for item in work.reviews if item["spec"] != spec]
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
        # Do not re-use stale search data after changing a record.
        changed = {row["id"] for row in outcome.get("results", ())}
        if outcome["state"] in {"done","queued"} and (changed.intersection(r["id"] for r in work.references)
                or any(r["kind"]=="api" for r in work.references)):
            work.references = [ref for ref in work.references if ref["id"] not in changed and ref["kind"]!="api"]
            work.search = None
            work.answers.clear()
            work.turns = work.independent_turns()
            work.first_dependent = None
        _save(s, handle, work)
        outcome["dialog_revision"] = work.revision
