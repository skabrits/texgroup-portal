import hashlib
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from .config import ROOT, cfg, data_dir, demo, secret


def uid():
    return uuid.uuid4().hex[:20]


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def epoch():
    return int(time.time())


def pack(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


class Problem(Exception):
    def __init__(self, status, message):
        self.status = status
        self.message = message
        super().__init__(message)


def require(ok, message, status=422):
    if not ok:
        raise Problem(status, message)


class Store:
    def __init__(self, conn, pg):
        self.conn, self.pg = conn, pg
        self.batch, self.dirty = uid(), False
        self.participant_accounts = None

    def registered_participant(self, ident):
        if not isinstance(ident, str) or not ident.startswith("iam-"):
            return None
        if self.participant_accounts is None:
            rows = self.rows("""SELECT a.ref,a.account,p.name FROM participant_accounts a
                                JOIN principals p ON p.id=a.account""")
            self.participant_accounts = {row["ref"]:row for row in rows}
        return self.participant_accounts.get(ident)

    def participant_id(self, ident):
        person = self.registered_participant(ident)
        return person["account"] if person else ident

    def record(self, row):
        # Resolve structured references, never rewrite history, arbitrary text or signed payloads.
        item = unpack(row)
        if item["kind"] == "equipment" and item.get("owner_id"):
            owner = self.registered_participant(item["owner_id"])
            if owner:
                item["owner_id"] = owner["account"]
                item["owner_name"] = owner["name"] or item.get("owner_name", "")
        if item["kind"] in ("tasks", "documents", "requests", "series"):
            data = item.get("pattern", {}) if item["kind"] == "series" else item
            for field in ("assignees", "readers"):
                if isinstance(data.get(field), list):
                    data[field] = [self.participant_id(key) for key in data[field]]
        return item

    def run(self, query, args=()):
        return self.conn.execute(query.replace("?", "%s") if self.pg else query, args)

    def rows(self, query, args=()):
        return [dict(row) for row in self.run(query, args).fetchall()]

    def one(self, query, args=()):
        row = self.run(query, args).fetchone()
        return dict(row) if row is not None else None

    def get(self, key, kind=None, required=True):
        row = self.one("SELECT * FROM records WHERE id=?", (key,))
        if not row or (kind and row["kind"] != kind):
            if required:
                raise Problem(404, "Запись не найдена")
            return None
        return self.record(row)

    def all(self, kind, project=None):
        query = "SELECT * FROM records WHERE kind=?"
        args = [kind]
        if project is not None:
            query += " AND project=?"
            args.append(project)
        return [self.record(r) for r in self.rows(query + " ORDER BY updated DESC,id", args)]

    def put(self, kind, data, *, owner="", project="", directions=(), title="", status="active", source="", key=None):
        key = key or uid()
        stamp = now()
        self.run("""INSERT INTO records(id,kind,owner,project,directions,title,status,version,source,data_json,updated)
                 VALUES(?,?,?,?,?,?,?,1,?,?,?)""",
                 (key,kind,owner,project,pack(list(directions)),title,status,source,pack(data),stamp))
        from .changes import track
        row = self.get(key)
        track(self, row, True)
        return row

    def update(self, row, **changes):
        merged = {**row, **changes, "version": row["version"] + 1, "updated": now()}
        extra = {k:v for k,v in merged.items() if k not in CORE}
        self.run("""UPDATE records SET owner=?,project=?,directions=?,title=?,status=?,version=?,
                 source=?,data_json=?,updated=? WHERE id=?""",
                 (merged["owner"],merged["project"],pack(merged["directions"]),merged["title"],
                  merged["status"],merged["version"],merged["source"],pack(extra),merged["updated"],row["id"]))
        from .changes import track
        track(self, merged, False)
        return merged

    def audit(self, actor, action, target, detail=None):
        self.run("INSERT INTO audit VALUES(?,?,?,?,?,?)",(uid(),now(),actor,action,target,pack(detail or {})))

    def enqueue(self, kind, key, target, body):
        self.run("""INSERT INTO outbox(id,dedupe,kind,target,body,status,position) VALUES(?,?,?,?,?,'queued',
                 (SELECT COALESCE(MAX(position),0)+1 FROM outbox))
                 ON CONFLICT(dedupe) DO NOTHING""",(uid(),key,kind,target,pack(body)))

    def snapshot(self, row, actor):
        self.run("INSERT INTO history VALUES(?,?,?,?,?,?)",(uid(),row["id"],row["version"],actor,now(),pack(row)))


CORE = {"id","kind","owner","project","directions","title","status","version","source","updated"}


def unpack(row):
    extra = json.loads(row.pop("data_json"))
    row["directions"] = json.loads(row["directions"])
    return {**extra, **row}


_local_request = ContextVar("portal_local_request", default=None)


@contextmanager
def join_request(store):
    """One awaited, in-process API request shares the caller's transaction and ticket lock."""
    token = _local_request.set(store)
    try:
        yield
    finally:
        _local_request.reset(token)


@contextmanager
def transaction(write=True, *, threaded=False):
    shared = _local_request.get()
    if shared is not None:
        yield shared
        return
    url = os.environ.get("DATABASE_URL","")
    pg = url.startswith(("postgres://","postgresql://")) or (not url and bool(os.environ.get("POSTGRES_HOST")))
    if pg:
        import psycopg
        from psycopg.rows import dict_row
        params = {} if url else dict(host=os.environ["POSTGRES_HOST"], port=os.environ.get("POSTGRES_PORT",5432),
               dbname=os.environ.get("POSTGRES_DB","texgroup"),user=os.environ.get("POSTGRES_USER","texgroup_app"),
               password=secret("POSTGRES_PASSWORD"))
        conn = psycopg.connect(url or "",row_factory=dict_row,**params)
    else:
        require(demo(), "Для production требуется PostgreSQL", 503)
        data_dir().mkdir(parents=True,exist_ok=True)
        path = url.removeprefix("sqlite:///") if url else str(data_dir() / "demo.sqlite3")
        conn = sqlite3.connect(path,timeout=25,isolation_level=None,check_same_thread=not threaded)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
    try:
        s = Store(conn, pg)
        if pg and write:
            s.run("SELECT pg_advisory_xact_lock(7149301605)")
        elif not pg:
            s.run("BEGIN IMMEDIATE" if write else "BEGIN")
        yield s
        if s.dirty:
            from .changes import notify
            notify(s)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def migrate():
    with transaction() as s:
        s.run("CREATE TABLE IF NOT EXISTS schema_migrations(name TEXT PRIMARY KEY, applied TEXT NOT NULL)")
        for path in sorted((ROOT/"migrations").glob("*.sql")):
            if not s.one("SELECT name FROM schema_migrations WHERE name=?", (path.name,)):
                for statement in path.read_text().split(";"):
                    if statement.strip():
                        s.run(statement)
                if path.name=="003_series_changes.sql":
                    from .upgrade import project_links
                    project_links(s)
                if path.name=="006_custody.sql":
                    from .upgrade import open_loans
                    open_loans(s)
                if path.name=="007_responsibility.sql":
                    from .upgrade import responsibility
                    responsibility(s)
                if path.name == "013_buildings.sql":
                    from .upgrade import internal_loans
                    internal_loans(s)
                s.run("INSERT INTO schema_migrations VALUES(?,?)",(path.name,now()))
        from .wiki import update_pages
        update_pages(s)
        for room in cfg().rooms:
            if not s.get(room.id,required=False):
                warehouse = room.id == "store" if room.warehouse is None else room.warehouse
                s.put("rooms",{"visible":room.visible,"warehouse":warehouse},key=room.id,title=room.title)
