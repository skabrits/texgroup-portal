"""Private document workflow. Only public form data and opaque envelopes cross this API."""
from base64 import b64decode
import json
from typing import Annotated, Literal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import Response
from io import BytesIO
from pydantic import BaseModel, ConfigDict, Field

from . import iam, identity, transfers, word_forms as word
from .access import from_row
from .db import Problem, digest, now, pack, require, transaction, uid

router = APIRouter(prefix="/api/v1/forms", tags=["Документы и подписи"])
DEFAULT = {"fio": "ФИО", "role": "Должность", "course": "Курс", "direction": "Направление",
           "phone": "Мобильный телефон", "workphone": "Служебный телефон", "note": "Примечание"}
Label = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\u202a-\u202e]+$")]
Key = Annotated[str, Field(pattern="^" + word.NAME + "$")]
Value = Annotated[str, Field(max_length=3000, pattern=r"^[^\x00-\x08\x0b-\x1f\u202a-\u202e⟦⟧]*$")]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Blueprint(Strict):
    title: Label
    body: Value = Field(min_length=1)


class Crossing(Strict):
    refs: list[Label] = Field(min_length=1,max_length=200)
    target: str = Field(default="", max_length=80)


class Category(Strict):
    code: Key
    label: Label


class Vault(Strict):
    public: str = Field(max_length=1024)
    revision: int = Field(ge=0)
    salt: str = Field(max_length=28)
    iv: str = Field(max_length=20)
    data: str = Field(max_length=365000)


class Document(Strict):
    title: Label
    template: Label
    people: list[Label] = Field(default_factory=list, max_length=50)
    values: dict[Key, Value] = Field(default_factory=dict, max_length=64)
    rows: list[dict[Key, Value]] = Field(default_factory=list, max_length=200)
    id: str = Field(default="", max_length=40)
    revision: int = Field(default=0, ge=0)
    send: bool = False


class Consent(Strict):
    binding: str = Field(max_length=64)
    choice: Literal["approve", "decline", "withdraw"]
    key: str = Field(default="", max_length=520)
    iv: str = Field(default="", max_length=20)
    data: str = Field(default="", max_length=350000)


def binary(value, length=None):
    try:
        raw = b64decode(value, validate=True)
        require(len(raw) == length if length else len(raw) > 16, "Неверный размер шифротекста")
        return raw
    except ValueError:
        raise Problem(422, "Неверный формат зашифрованных данных") from None


def member(a):
    return a.human and a.scope is None and a.team and a.allows_kind("documents")


def visitor(s, request, write=False, *, admin=False):
    a = identity.actor(s, request, write)
    require(a.channel == "web" and a.scope is None and a.human and
            (iam.is_admin(a) if admin else member(a)), "Нужен личный вход с правом на раздел", 403)
    if write:
        require(request.headers.get("x-portal-actor") == a.id, "Обновите страницу перед подтверждением", 409)
    return a


def categories(s):
    return {**DEFAULT, **{v["code"]: v["label"] for v in s.rows("SELECT code,label FROM personal_fields ORDER BY label")}}


def templates(s):
    return [{**r, "fields": json.loads(r["fields"])} for r in
            s.rows("SELECT id,title,fields FROM word_templates ORDER BY created DESC,id")]


def directory(s):
    return [{"id": p["id"], "name": p["name"]} for p in s.rows("SELECT * FROM principals WHERE active=1 ORDER BY name,id")
            if member(from_row(p))]


@router.get("/fields")
def fields(request: Request):
    with transaction() as s:
        a = identity.actor(s, request)
        require(a.human and a.scope is None and a.channel == "web" and (member(a) or iam.is_admin(a)), "Нет доступа", 403)
        return {"labels":categories(s), "admin":iam.is_admin(a)}


@router.post("/fields")
def add_field(request: Request, field: Category):
    with transaction() as s:
        a = visitor(s, request, True, admin=True)
        labels = categories(s)
        require(field.code not in {*labels, "signature", "constructor", "prototype", "then"} and
                field.label.casefold() not in {v.casefold() for v in [*labels.values(), "Подпись"]},
                "Имя или код заняты", 409)
        require(len(labels) < 96, "Доступно до 96 категорий")
        s.run("INSERT INTO personal_fields VALUES (?,?)", (field.code, field.label))
        s.audit(a.id, "forms.category", field.code)
        return categories(s)


@router.get("/vault")
def read_vault(request: Request):
    with transaction() as s:
        a = visitor(s, request)
        row = s.one("SELECT * FROM personal_vaults WHERE account=?", (a.id,))
        return {"account":a.id, "revision":0} if not row else {
            "account":a.id, "revision":row["revision"], "public":row["public_key"], **json.loads(row["sealed"])}


@router.post("/vault")
def save_vault(request: Request, body: Vault):
    binary(body.iv, 12)
    binary(body.salt, 16)
    binary(body.data)
    try:
        public = serialization.load_der_public_key(binary(body.public))
        require(isinstance(public, RSAPublicKey) and public.key_size == 2048, "Требуется ключ RSA-2048")
    except (TypeError, ValueError):
        raise Problem(422, "Недопустимый ключ") from None
    with transaction() as s:
        a = visitor(s, request, True)
        old = s.one("SELECT revision,public_key FROM personal_vaults WHERE account=?", (a.id,))
        require((old and old["revision"] == body.revision and old["public_key"] == body.public)
                or (not old and body.revision == 0), "Профиль изменён, откройте его заново", 409)
        sealed = pack(body.model_dump(include={"iv","salt","data"}))
        s.run("""INSERT INTO personal_vaults VALUES(?,?,?,?) ON CONFLICT(account)
                 DO UPDATE SET revision=excluded.revision, sealed=excluded.sealed""",
              (a.id, body.revision+1, body.public, sealed))
        return {"revision":body.revision+1}


@router.get("")
def home(request: Request):
    with transaction() as s:
        a = visitor(s, request)
        write = "document.save" in a.actions()
        mine = s.rows("""SELECT d.id,d.title,d.phase,d.updated,d.revision,t.title AS form,
                  (SELECT count(*) FROM word_consents WHERE draft=d.id AND decision='approve') AS signed,
                  (SELECT count(*) FROM word_consents WHERE draft=d.id) AS total
                  FROM word_drafts d JOIN word_templates t ON d.template=t.id
                  WHERE d.author=? ORDER BY d.updated DESC,d.id""", (a.id,)) if write else []
        inbox = s.rows("""SELECT d.id,d.title,d.phase,d.updated,c.decision,p.name AS author
                     FROM word_consents c JOIN word_drafts d ON d.id=c.draft JOIN principals p ON d.author=p.id
                     WHERE c.account=? AND d.phase IN ('waiting','issued') ORDER BY d.updated DESC""", (a.id,))
        return {"labels":categories(s), "admin":iam.is_admin(a), "write":write, "mine":mine, "inbox":inbox,
                "people":directory(s) if write else [], "templates":templates(s) if write else [],
                "hasVault":bool(s.one("SELECT account FROM personal_vaults WHERE account=?", (a.id,)))}


@router.post("/templates")
def add_template(request: Request, title: Label = Form(...), file: UploadFile = File(...)):
    with transaction() as s:
        visitor(s, request, True).action("document.save")
    require(title.strip() and len(title) <= 160 and (file.filename or "").lower().endswith(".docx"),
            "Укажите название и файл DOCX")
    source = word.load_template(file.file.read())
    return register(request, title, source)


@router.post("/outline")
def outline(request: Request, body: Blueprint, download: bool = False):
    with transaction() as s:
        visitor(s, request, True).action("document.save")
    source = word.from_text(body.title, body.body)
    if download:
        with transaction() as s:
            word.scan(source,categories(s))
        output = BytesIO()
        word.document(source).save(output)
        return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition":'attachment; filename="template.docx"'})
    return register(request,body.title,source)


def register(request, title, source):
    with transaction() as s:
        spec = word.scan(source, categories(s))
    # Validate the filled path, including signature placement, before publishing.
    word.render(source, {"values":dict.fromkeys(spec["doc"],"1"), "people":["test"], "rows":[{}]}, export=True)
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        ident = uid()
        s.run("INSERT INTO word_templates VALUES(?,?,?,?,?,?)", (ident, title.strip(), a.id, source, pack(spec), now()))
        s.audit(a.id, "forms.template", ident)
        return {"id":ident, "fields":spec, "title":title}


def template(s, ident):
    row = s.one("SELECT * FROM word_templates WHERE id=?", (ident,))
    require(row, "Шаблон не найден", 404)
    return row, json.loads(row["fields"])


@router.get("/templates/{ident}")
def download_template(request: Request, ident: str):
    with transaction() as s:
        visitor(s, request).action("document.save")
        form, _ = template(s, ident)
    output = BytesIO()
    word.document(form["source"]).save(output)
    return Response(output.getvalue(), media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition":'attachment; filename="template.docx"'})


@router.post("/transfer")
def transfer(request: Request, body: Crossing):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        rows = transfers.draft_rows(s,a,body.refs,body.target)
        require(len(rows) <= 200, "Разделите приказ на части до 200 строк")
        applicable = [t for t in templates(s) if "title" in t["fields"]["row"]]
        return {"templates":applicable,
                "rows":[dict(zip(("title","inventory","qty","route"),row)) for row in rows]}


def draft(s, ident, author=None):
    row = s.one("SELECT * FROM word_drafts WHERE id=?", (ident,))
    require(row and (author is None or author == row["author"]), "Документ не найден", 404)
    row["body"] = json.loads(row["body"])
    return row


def verified(s, body):
    form, fields = template(s, body.template)
    data = body.model_dump(include={"values", "people", "rows"})
    require(len(set(body.people)) == len(body.people) and
            set(body.people) <= {p["id"] for p in directory(s)}, "Проверьте список участников")
    require(not body.people or fields["person"], "В шаблоне нет полей участника")
    require(not fields["single"] or len(body.people) <= 1, "Для нескольких участников перенесите личные поля в таблицу")
    require(set(body.values) <= set(fields["doc"]) and all(set(r) <= set(fields["row"]) for r in body.rows)
            and (not body.rows or fields["row"]), "В документе указаны лишние поля")
    require(len(pack(data)) <= 90000, "Слишком большой документ")
    require(not fields["row"] or len(body.rows) * len(fields["row"]) <= 1200, "Слишком много ячеек в таблице")
    if body.send:
        require(not fields["person"] or body.people, "Добавьте участников")
        require(not fields["row"] or body.rows, "Добавьте строки таблицы")
    return form, data


@router.post("/drafts")
def save(request: Request, body: Document):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        form, data = verified(s, body)
        ident = body.id or uid()
        old = draft(s, ident, a.id) if body.id else None
        require((old and old["phase"] == "draft" and old["revision"] == body.revision)
                or (not old and not body.revision), "Черновик уже отправлен или изменён", 409)
        if body.send and old:
            require(old["body"] == data and old["title"] == body.title and old["template"] == body.template,
                    "Сохраните изменённый черновик и проверьте новую версию",409)
        phase = "waiting" if body.send else "draft"
        key = ""
        if body.send and body.people:
            vault = s.one("SELECT public_key FROM personal_vaults WHERE account=?", (a.id,))
            require(vault, "Сначала создайте профиль «Мои данные» для получения ответов")
            key = vault["public_key"]
        revision = body.revision + 1
        binding = digest(pack([ident, revision, body.title, form["id"], digest(form["source"]), data, key]))
        preview = word.render(form["source"], data)
        s.run("""INSERT INTO word_drafts VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                 title=excluded.title,template=excluded.template,revision=excluded.revision,phase=excluded.phase,
                 body=excluded.body,binding=excluded.binding,updated=excluded.updated""",
              (ident, body.title, a.id, body.template, revision, phase, pack(data), binding, now()))
        if body.send:
            for person in body.people:
                s.run("INSERT INTO word_consents VALUES(?,?,?,?,?)", (ident,person,"pending","",now()))
        s.audit(a.id, "forms.send" if body.send else "forms.save", ident, {"revision":revision})
        return {"id":ident, "revision":revision, "phase":phase, "preview":preview}


@router.get("/drafts/{ident}")
def detail(request: Request, ident: str):
    with transaction() as s:
        a = visitor(s, request)
        a.action("document.save")
        doc = draft(s, ident, a.id)
        form, _ = template(s, doc["template"])
        consents = s.rows("""SELECT c.account,c.decision,c.updated,p.name FROM word_consents c
                             JOIN principals p ON p.id=c.account WHERE c.draft=?""", (ident,))
        return {**doc, **doc["body"], "decisions":consents, "preview":word.render(form["source"], doc["body"])}


@router.get("/inbox/{ident}")
def review(request: Request, ident: str):
    with transaction() as s:
        a = visitor(s, request)
        row = s.one("SELECT decision FROM word_consents WHERE draft=? AND account=?", (ident,a.id))
        require(row, "Запрос не найден", 404)
        doc = draft(s, ident)
        require(doc["phase"] in ("waiting","issued"), "Запрос закрыт", 409)
        form, spec = template(s, doc["template"])
        owner = s.one("""SELECT p.name,v.public_key FROM principals p JOIN personal_vaults v ON p.id=v.account
                         WHERE p.id=?""", (doc["author"],))
        return {"title":doc["title"], "binding":doc["binding"], "phase":doc["phase"], "decision":row["decision"],
                "author":owner["name"], "public":owner["public_key"], "required":spec["person"],
                "preview":word.render(form["source"], doc["body"], participant=a.id)}


@router.post("/inbox/{ident}")
def respond(request: Request, ident: str, body: Consent):
    with transaction() as s:
        a = visitor(s, request, True)
        row = s.one("SELECT decision FROM word_consents WHERE draft=? AND account=?", (ident,a.id))
        require(row, "Запрос не найден", 404)
        doc = draft(s, ident)
        require(doc["phase"] == "waiting" and body.binding == doc["binding"], "Версия уже закрыта", 409)
        require((row["decision"] == "approve") == (body.choice == "withdraw"),
                "Решение уже записано. Обновите страницу", 409)
        envelope = ""
        if body.choice == "approve":
            binary(body.key, 256)
            binary(body.iv, 12)
            binary(body.data)
            envelope = pack(body.model_dump(include={"key","iv","data"}))
        s.run("UPDATE word_consents SET decision=?, envelope=?, updated=? WHERE draft=? AND account=?",
              (body.choice,envelope,now(),ident,a.id))
        s.audit(a.id, "forms."+body.choice, ident, {"binding":body.binding})
        return {"decision":body.choice}


@router.post("/cancel/{ident}")
def cancel(request: Request, ident: str, body: dict):
    with transaction() as s:
        a = visitor(s,request,True)
        a.action("document.save")
        doc = draft(s,ident,a.id)
        require(doc["phase"] == "waiting" and body.get("binding") == doc["binding"],
                "Запрос уже закрыт",409)
        s.run("UPDATE word_drafts SET phase='cancelled',updated=? WHERE id=?",(now(),ident))
        s.run("UPDATE word_consents SET envelope='' WHERE draft=?",(ident,))
        s.audit(a.id,"forms.cancel",ident)
        return {"phase":"cancelled"}


@router.post("/issue/{ident}")
def issue(request: Request, ident: str):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        doc = draft(s, ident, a.id)
        require(doc["phase"] in ("waiting","issued"), "Подтвердите черновик")
        form, _ = template(s, doc["template"])
        entries = {r["account"]:r for r in s.rows("SELECT * FROM word_consents WHERE draft=?", (ident,))}
        rows = []
        for person in doc["body"]["people"]:
            row = entries.get(person)
            require(row and row["decision"] == "approve", "Не все участники подтвердили документ", 409)
            rows.append({"account":person, **json.loads(row["envelope"])})
        package = word.render(form["source"], doc["body"], export=True)
        s.run("UPDATE word_drafts SET phase='issued', updated=? WHERE id=?", (now(),ident))
        s.audit(a.id, "forms.issue", ident)
        return {"package":package, "rows":rows, "binding":doc["binding"]}
