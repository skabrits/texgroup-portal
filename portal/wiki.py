"""Portal handbooks. The database owns the editable copy after the first migration."""
import json
from pathlib import Path

import yaml
from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import identity, permissions
from .db import digest, now, pack, require, transaction, uid

router = APIRouter(prefix="/api/v1/wiki", tags=["База знаний"])
HOME = {"guide": "start", "dev": "dev-start"}


def spaces(actor):
    if not actor.human or actor.scope is not None or actor.channel not in {"web", "mini"}:
        return {}
    result = {}
    for space, home in HOME.items():
        role = permissions.GUIDE_EDITOR if space == "guide" else permissions.DEV_EDITOR
        if space == "dev" and not (actor.chief or actor.integrations or
                                    {role, permissions.DEV_READER} & actor.groups):
            continue
        editor = actor.chief or role in actor.groups
        rights = {"home": home}
        for action in ("create", "edit"):
            grant = permissions.LIMIT + f"wiki.{space}.{action}"
            rights[action] = editor and (permissions.LIMIT not in actor.groups or grant in actor.groups)
        result[space] = rights
    return result


def access(actor, space):
    rights = spaces(actor).get(space)
    require(rights, "Нет доступа к этому разделу базы знаний", 403)
    return rights


def save_snapshot(s, page):
    # Namespace the snapshots separately from requests and task records.
    s.snapshot({**page, "id": "wiki:" + page["id"]}, page["editor"])


def update_pages(s):
    """New and previously shipped articles follow the release until someone edits them."""
    for space, home in HOME.items():
        path = Path(__file__).with_name("handbook") / (space + ".yaml")
        pages = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert pages[0]["id"] == home
        for index, page in enumerate(pages):
            key = page["id"]
            old = s.one("SELECT * FROM wiki_pages WHERE id=?", (key,))
            if old:
                if old["space"] != space or old["editor"]:
                    continue
                if old["title"] == page["title"] and old["body"] == page["body"]:
                    continue
                # A local import or direct database change may not have set an editor.
                target = "wiki:" + key
                original = s.one("SELECT data_json FROM history WHERE target=? AND version=? AND actor=''",
                                 (target, old["version"]))
                if not original or json.loads(original["data_json"]) != {**old, "id": target}:
                    continue
                s.run("UPDATE wiki_pages SET title=?,body=?,version=version+1,updated=? WHERE id=?",
                      (page["title"], page["body"], now(), key))
            else:
                s.run("""INSERT INTO wiki_pages (id,space,parent,title,body,position,version,editor,updated)
                         VALUES (?,?,?,?,?,?,1,'',?)""",
                      (key, space, page.get("parent"), page["title"], page["body"], index, now()))
            save_snapshot(s, s.one("SELECT * FROM wiki_pages WHERE id=?", (key,)))


def get_page(s, space, ident):
    page = s.one("""SELECT w.*, p.name AS author FROM wiki_pages w
                    LEFT JOIN principals p ON w.editor=p.id WHERE w.id=? AND w.space=?""",
                 (ident, space))
    require(page, "Страница не найдена", 404)
    return page


@router.get("/{space}")
def read(space: str, request: Request, page: str = Query("", max_length=80),
         version: int | None = Query(None, ge=1, le=2147483647)):
    """Открывает страницу с деревом и списком версий. Пространства guide и dev."""
    with transaction() as s:
        actor = identity.actor(s, request)
        rights = access(actor, space)
        require("\x00" not in page, "Неверный адрес страницы")
        current = get_page(s, space, page or rights["home"])
        target = "wiki:" + current["id"]
        tree = s.rows("""SELECT id,parent,title FROM wiki_pages WHERE space=?
                         ORDER BY position,id""", (space,))
        history = s.rows("""SELECT h.version,h.at,p.name AS author FROM history h
                            LEFT JOIN principals p ON p.id=h.actor WHERE h.target=?
                            ORDER BY h.version DESC""", (target,))
        result = {"page": current, "tree": tree, "rights": rights, "history": history}
        if version is not None:
            entry = s.one("SELECT data_json FROM history WHERE target=? AND version=?", (target, version))
            require(entry, "Версия не найдена", 404)
            previous = json.loads(entry["data_json"])
            result["previous"] = {key: previous[key] for key in ("title", "body", "version")}
        return result


@router.get("/{space}/search")
def search(space: str, request: Request, q: str = Query(min_length=1, max_length=160)):
    """Поиск по заголовкам и тексту в пределах одного пространства."""
    with transaction() as s:
        access(identity.actor(s, request), space)
        term = q.casefold().strip()
        if not term:
            return []
        matches = []
        for page in s.rows("SELECT id,title,body FROM wiki_pages WHERE space=? ORDER BY position", (space,)):
            text = " ".join(page["body"].split())
            index = text.casefold().find(term)
            title_match = term in page["title"].casefold()
            if title_match or index >= 0:
                start = max(0, index - 42)
                matches.append({"id": page["id"], "title": page["title"],
                                "snippet": ("…" if start else "") + text[start:start+150]})
        return sorted(matches, key=lambda m: term not in m["title"].casefold())


class PageChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9_-]+$")
    id: str | None = Field(default=None, pattern=r"^[a-z0-9-]{1,80}$")
    version: int = Field(default=0, ge=0, strict=True)
    parent: str | None = Field(default=None, pattern=r"^[a-z0-9-]{1,80}$")
    title: str = Field(max_length=160)
    body: str = Field(max_length=100000)


def check_parent(s, space, ident, parent):
    require(ident != HOME[space] or parent is None, "Начальную страницу оставьте на верхнем уровне")
    if parent is None:
        return
    parents = {i["id"]: i["parent"] for i in s.rows(
        "SELECT id,parent FROM wiki_pages WHERE space=?", (space,))}
    seen = {ident}
    while parent is not None:
        require(parent in parents, "Родительская страница находится вне этого раздела")
        require(parent not in seen, "Нельзя перенести страницу в саму себя или свой подраздел")
        seen.add(parent)
        parent = parents[parent]


@router.post("/{space}")
def save(space: str, change: PageChange, request: Request):
    """Для новой страницы укажите key. При изменении добавьте id и текущую version."""
    with transaction() as s:
        actor = identity.actor(s, request, True)
        rights = access(actor, space)
        action = "edit" if change.id else "create"
        require(rights[action], "Недостаточно прав для этой операции со страницей", 403)
        title = change.title.strip()
        require(title and "\x00" not in title + change.body, "Проверьте заголовок и текст")
        reference = actor.id + ":" + space + ":" + change.key
        fingerprint = digest(pack(change.model_dump()))
        saved = s.one("SELECT result FROM receipts WHERE domain='wiki' AND reference=?", (reference,))
        if saved:
            previous = json.loads(saved["result"])
            require(previous["hash"] == fingerprint, "Ключ использован для другой правки", 409)
            return previous["result"]
        ident = change.id or uid()
        check_parent(s, space, ident, change.parent)
        if change.id:
            current = get_page(s, space, ident)
            require(current["version"] == change.version,
                    "Другой автор уже сохранил правку. Скопируйте свой текст и откройте свежую версию.", 409)
            s.run("""UPDATE wiki_pages SET parent=?,title=?,body=?,version=version+1,editor=?,updated=?
                     WHERE id=? AND space=?""", (change.parent, title, change.body, actor.id, now(), ident, space))
        else:
            require(change.version == 0, "Для новой страницы версия должна быть равна нулю")
            s.run("""INSERT INTO wiki_pages (id,space,parent,title,body,position,version,editor,updated)
                     VALUES (?,?,?,?,?,(SELECT COALESCE(MAX(position),0)+1 FROM wiki_pages WHERE space=?),1,?,?)""",
                  (ident, space, change.parent, title, change.body, space, actor.id, now()))
        page = get_page(s, space, ident)
        save_snapshot(s, page)
        result = {"id": ident, "version": page["version"]}
        s.audit(actor.id, f"wiki.{space}.{action}", ident, {"version": page["version"], "parent": page["parent"]})
        s.run("INSERT INTO receipts VALUES ('wiki',?,?)", (reference, pack({"hash": fingerprint, "result": result})))
        return result
