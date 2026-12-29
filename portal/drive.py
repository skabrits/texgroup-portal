"""Session-only shared files. The top-level folder owns the ACL for its entire tree."""
import json
import os
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from . import iam, identity, workspace
from .config import data_dir
from .db import Problem, now, pack, require, transaction, uid
from .fields import name

router = APIRouter(prefix="/api/v1/drive", tags=["Диск"])


def upload_limit():
    return int(os.environ.get("DRIVE_MAX_MB", "1024")) * 1024**2


def actor_for(s, request, op="read"):
    actor = identity.actor(s, request, True)
    require("drive." + op in workspace.drive_permissions(actor), "Нет доступа к Диску", 403)
    return actor


def clean_name(value):
    title = name(value, "Название", 230)
    require(title not in (".", "..") and not re.search(r'[/\\\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', title),
            "Проверьте имя файла или папки")
    return title


def entries(s, actor):
    rows = s.rows("""SELECT e.*, v.bytes FROM drive_entries e LEFT JOIN drive_versions v
                     ON e.id=v.entry AND e.revision=v.revision ORDER BY e.updated DESC,e.id""")
    groups = workspace.member_ids(s, actor)
    permissions = workspace.drive_permissions(actor)
    visible = {}
    children = {}
    for row in rows:
        children.setdefault(row["parent"], []).append(row)
    for root in children.get("", []):
        mine = root["owner"] == actor.id
        readers, editors = json.loads(root["readers"]), json.loads(root["editors"])
        writable = mine or bool(groups.intersection(editors))
        if not writable and not groups.intersection(readers):
            continue
        stack = [root]
        while stack:
            row = stack.pop()
            row["root"] = root["id"]
            row["write"] = writable and "drive.write" in permissions
            row["share"] = mine and row is root and "drive.share" in permissions
            row["shared"] = bool(readers or editors)
            if row["share"]:
                row.update(readers=readers, editors=editors)
            else:
                row.pop("readers")
                row.pop("editors")
            visible[row["id"]] = row
            if not row["removed"]:
                stack.extend(children.get(row["id"], []))
    return visible


def find(items, key, *, write=False, trash=False, version=None):
    require(isinstance(key, str), "Некорректная ссылка")
    row = items.get(key)
    require(row and bool(row["removed"]) == trash, "Файл или папка недоступны", 404)
    require(not write or row["write"], "Для этой папки доступно только чтение", 403)
    if write or version is not None:
        require(row["version"] == version, "Запись изменена. Обновите страницу", 409)
    return row


def folder(items, key):
    if key == "":
        return None
    row = find(items, key)
    require(row["kind"] == "folder" and row["write"], "Папка недоступна для записи", 403)
    return row


def unique(items, parent, title, skip=""):
    require(not any(row["parent"] == parent and not row["removed"] and row["id"] != skip
                    and row["name"].casefold() == title.casefold() for row in items.values()),
            "Имя уже занято. Выберите другое или загрузите новую версию", 409)


def create(s, actor, items, kind, parent, title):
    folder(items, parent)
    title = clean_name(title)
    unique(items, parent, title)
    key = uid()
    s.run("INSERT INTO drive_entries VALUES(?,?,?,?,?,'[]','[]',0,1,0,?)",
          (key, parent, actor.id, title, kind, now()))
    s.audit(actor.id, "drive." + kind, key)
    return key


def append_version(s, actor, key, revision, blob, size):
    s.run("INSERT INTO drive_versions VALUES(?,?,?,?,?,?)", (key, revision, actor.id, now(), blob, size))
    s.run("UPDATE drive_entries SET revision=?,version=version+1,updated=? WHERE id=?", (revision, now(), key))
    s.audit(actor.id, "drive.version", key, {"revision": revision, "bytes": size})


def version_row(s, row, revision):
    require(row["kind"] == "file" and type(revision) is int, "Нужен номер версии файла")
    record = s.one("SELECT * FROM drive_versions WHERE entry=? AND revision=?", (row["id"], revision))
    require(record, "Версия недоступна", 404)
    return record


@router.get("")
def listing(request: Request, item: str = ""):
    with transaction() as s:
        actor = actor_for(s, request)
        items = entries(s, actor)
        history = []
        if item:
            row = find(items, item)
            if row["kind"] == "file":
                history = s.rows("""SELECT v.revision,v.bytes,v.created,p.name AS author FROM drive_versions v
                                    LEFT JOIN principals p ON p.id=v.author WHERE entry=? ORDER BY revision DESC""", (item,))
        return {"items": list(items.values()), "history": history, "limit": upload_limit()}


@router.post("/change")
def change(request: Request, data: dict):
    op = data.get("action")
    with transaction() as s:
        actor = actor_for(s, request, "share" if op == "share" else "write")
        items = entries(s, actor)
        parent = data.get("parent", "")
        if op == "folder":
            return {"id": create(s, actor, items, "folder", parent, data.get("name"))}
        key = data.get("id")
        require(type(data.get("version")) is int, "Обновите страницу", 409)
        row = find(items, key, write=op != "share", trash=op == "restore", version=data["version"])
        if op == "share":
            require(row["share"], "Доступ определяет владелец корневого объекта", 403)
            groups = workspace.directory(s)
            readers = iam.selection(data.get("readers"), groups)
            editors = iam.selection(data.get("editors"), groups)
            readers = sorted(set(readers) - set(editors))
            s.run("UPDATE drive_entries SET readers=?,editors=? WHERE id=?", (pack(readers), pack(editors), key))
        elif op == "rename":
            title = clean_name(data.get("name"))
            unique(items, row["parent"], title, key)
            s.run("UPDATE drive_entries SET name=? WHERE id=?", (title, key))
        elif op == "move":
            target = folder(items, parent)
            if (target and target["root"] != row["root"]) or not target:
                current = items[row["root"]]
                require(current["owner"] == actor.id and not current["shared"]
                        and (not target or (items[target["root"]]["owner"] == actor.id and not target["shared"])),
                        "Между разными папками верхнего уровня можно переносить только свои личные материалы", 403)
            ancestor = target
            while ancestor:
                require(ancestor["id"] != key, "Папку нельзя вложить в себя")
                ancestor = items.get(ancestor["parent"])
            unique(items, parent, row["name"], key)
            s.run("UPDATE drive_entries SET parent=? WHERE id=?", (parent, key))
        elif op in ("trash", "restore"):
            title = row["name"]
            if op == "restore":
                title = clean_name(data.get("name", title))
                unique(items, row["parent"], title, key)
            s.run("UPDATE drive_entries SET removed=?,name=? WHERE id=?", (int(op == "trash"), title, key))
        elif op == "revert":
            saved = version_row(s, row, data.get("revision"))
            append_version(s, actor, key, row["revision"]+1, saved["blob"], saved["bytes"])
            return {"id": key}
        else:
            raise Problem(422, "Неизвестная операция")
        s.run("UPDATE drive_entries SET version=version+1,updated=? WHERE id=?", (now(), key))
        details = {"readers": readers, "editors": editors} if op == "share" else {}
        s.audit(actor.id, "drive." + op, key, details)
        return {"id": key}


def store_attachment(request, user, title, raw):
    """Create a private Drive file once. Never append to a shared tree or replace an earlier upload."""
    from . import agent_tools
    title = clean_name(title)
    require(0 < len(raw) <= upload_limit(), "Проверьте размер файла для Диска", 413)
    root = data_dir() / "drive"
    path = None
    try:
        with transaction() as s:
            actor = agent_tools.principal(s, request, "attach", force=True)
            require(actor.id == user and "drive.write" in workspace.drive_permissions(actor),
                    "Нет доступа к записи на Диск", 403)
            items = entries(s, actor)
            roots = {r["name"].casefold(): r for r in items.values() if not r["parent"] and not r["removed"]}
            parent = "Файлы помощника"
            index = 1
            while (folder_row := roots.get(parent.casefold())):
                if (folder_row["kind"] == "folder" and folder_row["owner"] == user and
                        not folder_row["shared"] and folder_row["write"]):
                    break
                index += 1
                parent = f"Файлы помощника ({index})"
            if not folder_row:
                key = create(s, actor, items, "folder", "", parent)
                items = entries(s, actor)
            else:
                key = folder_row["id"]
            children = {r["name"].casefold(): r for r in items.values() if r["parent"] == key and not r["removed"]}
            candidate = title
            index = 1
            while (entry := children.get(candidate.casefold())):
                if entry["kind"] == "file" and entry["owner"] == user and entry["bytes"] == len(raw):
                    original = root / version_row(s, entry, entry["revision"])["blob"]
                    if (original.parent == root and not original.is_symlink() and original.is_file()
                            and original.read_bytes() == raw):
                        return {k:entry[k] for k in ("id","name","version","revision")}
                index += 1
                ext = Path(title).suffix
                tail = f" ({index})" + ext
                candidate = Path(title).stem[:230-len(tail)] + tail
            root.mkdir(exist_ok=True, parents=True)
            with NamedTemporaryFile(dir=root, prefix="file-", delete=False) as target:
                path = Path(target.name)
                target.write(raw)
                target.flush()
                os.fsync(target.fileno())
            entry_id = create(s, actor, items, "file", key, candidate)
            append_version(s, actor, entry_id, 1, path.name, len(raw))
            result = s.one("SELECT id,name,version,revision FROM drive_entries WHERE id=?", (entry_id,))
        path = None
        return result
    except OSError as exc:
        raise Problem(507, "Не удалось записать вложение на Диск") from exc
    finally:
        if path:
            path.unlink(missing_ok=True)


def upload_target(request, parent, title, key, version, stored=None):
    with transaction() as s:
        actor = actor_for(s, request, "write")
        items = entries(s, actor)
        if key:
            row = find(items, key, write=True, version=version)
            require(row["kind"] == "file", "Нужен файл")
            revision = row["revision"] + 1
        else:
            folder(items, parent)
            unique(items, parent, clean_name(title))
            revision = 1
        if stored is None:
            return actor.id
        owner, blob, size = stored
        require(actor.id == owner, "Аккаунт сменился", 409)
        if not key:
            key = create(s, actor, items, "file", parent, title)
        append_version(s, actor, key, revision, blob, size)
        return {"id": key, "revision": revision}


@router.post("/upload")
async def upload(request: Request, parent: str = "", name: str = "", item: str = "", version: int = 0):
    # Recheck membership, version and destination after streaming without holding the DB lock.
    args = (request, parent, name, item, version)
    owner = await run_in_threadpool(upload_target, *args)
    directory = data_dir() / "drive"
    directory.mkdir(exist_ok=True, parents=True)
    size = 0
    path = None
    try:
        with NamedTemporaryFile(dir=directory, prefix="file-", delete=False) as target:
            path = Path(target.name)
            async for chunk in request.stream():
                size += len(chunk)
                require(size <= upload_limit(), "Файл слишком велик", 413)
                await run_in_threadpool(target.write, chunk)
            target.flush()
            await run_in_threadpool(os.fsync, target.fileno())
        result = await run_in_threadpool(upload_target, *args, (owner, path.name, size))
        path = None
        return result
    except OSError as exc:
        raise Problem(507, "Не удалось записать файл. Проверьте свободное место на Диске") from exc
    finally:
        if path:
            path.unlink(missing_ok=True)


@router.get("/{key}/download/{revision}")
def download(request: Request, key: str, revision: int):
    with transaction() as s:
        actor = actor_for(s, request)
        row = find(entries(s, actor), key)
        saved = version_row(s, row, revision)
        path = data_dir() / "drive" / saved["blob"]
        require(path.parent == data_dir() / "drive" and not path.is_symlink() and path.is_file(),
                "Версия отсутствует в хранилище", 404)
        return FileResponse(path, filename=row["name"], media_type="application/octet-stream",
                            headers={"Content-Security-Policy": "default-src 'none'; sandbox"})
