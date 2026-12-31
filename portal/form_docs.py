"""Personal profiles, consent for document fields and client-encrypted signatures."""
from base64 import b64decode
import json
from typing import Annotated, Literal

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from io import BytesIO
from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from . import iam, identity, participants, transfers, word_forms as word, word_preview
from .access import from_row
from .config import demo
from .db import Problem, digest, epoch, now, pack, require, transaction, uid

router = APIRouter(prefix="/api/v1/forms", tags=["Документы и подписи"])
KEY_LIST = "roomkeyslistv1"
MAX_FIELDS = 97
WORKPLACE = "Место работы"
DEFAULT = {"fio": "ФИО", "role": "Должность", "course": "Курс", "direction": "Направление",
           "phone": "Мобильный телефон", "workphone": "Служебный телефон", "note": "Примечание"}
Label = Annotated[str, Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f\u202a-\u202e]+$")]
Key = Annotated[str, Field(pattern="^" + word.NAME + "$")]
BioValue = Annotated[str, Field(max_length=500, pattern=r"^[^\x00-\x1f\u202a-\u202e⟦⟧]*$")]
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
    layout: Literal[1, 2] = 1
    public: str = Field(max_length=1024)
    revision: int = Field(ge=0)
    salt: str = Field(max_length=28)
    iv: str = Field(max_length=20)
    data: str = Field(max_length=365000)


class VaultReset(Strict):
    vault: Vault
    stamp: str = Field(min_length=64, max_length=64)
    confirmed: Literal[True]


class BioFields(Strict):
    revision: int = Field(ge=0)
    values: dict[Key, BioValue] = Field(max_length=MAX_FIELDS)


class Bio(BioFields):
    migrated_vault: Vault | None = None


class Document(Strict):
    title: Label
    template: Label
    people: list[Label] = Field(default_factory=list, max_length=50)
    values: dict[Key, Value] = Field(default_factory=dict, max_length=64)
    rows: list[dict[Key, Value]] = Field(default_factory=list, max_length=200)
    id: str = Field(default="", max_length=40)
    revision: int = Field(default=0, ge=0)
    send: bool = False


class Revision(Strict):
    revision: int = Field(ge=1)


class TemplateRemoval(Strict):
    confirmed: bool


class DocumentRemoval(Strict):
    stamp: str = Field(pattern="^[0-9a-f]{64}$")
    # Older tabs send the confirmation under its 1.41.3 name.
    confirmed: bool = Field(validation_alias=AliasChoices("confirmed", "confirmed_test"))


class Consent(Strict):
    binding: str = Field(max_length=64)
    choice: Literal["approve", "decline", "withdraw"]
    bio_revision: int | None = Field(default=None, ge=0)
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


def visitor(s, request, write=False, *, admin=False, refresh=False):
    a = identity.actor(s, request, force=write or refresh)
    require(a.channel == "web" and a.scope is None and a.human and
            (iam.is_admin(a) if admin else member(a)), "Нужен личный вход с правом на раздел", 403)
    if write:
        require(request.headers.get("x-portal-actor") == a.id, "Обновите страницу перед подтверждением", 409)
    return a


def workplace_code(labels):
    # Older installations could already have this field under a custom code.
    for code, label in labels.items():
        if " ".join(label.casefold().split()) == WORKPLACE.casefold():
            return code
    code = "workplace"
    suffix = 2
    while code in labels:
        code = f"workplace_{suffix}"
        suffix += 1
    return code


def categories(s):
    labels = {**DEFAULT, **{v["code"]: v["label"] for v in s.rows("SELECT code,label FROM personal_fields ORDER BY label")}}
    labels.setdefault(workplace_code(labels), WORKPLACE)
    return labels


def personal_session(a):
    return a.channel == "web" and a.scope is None and a.human


def bio_visitor(s, request, *, team=False, write=False):
    a = identity.actor(s, request, force=True)
    require(personal_session(a) and (not team or a.chief), "Нет доступа к анкете", 403)
    if write:
        require(request.headers.get("x-portal-actor") == a.id, "Обновите страницу перед сохранением", 409)
    return a


def bio_for(s, account):
    row = s.one("SELECT revision,fields_json FROM participant_bios WHERE account=?", (account,))
    if not row:
        return {"revision": 0, "values": {}}
    return {"revision": row["revision"], "values": json.loads(row["fields_json"])}


def roster_fields(bio, workplace):
    # The roster exposes just one number. Keep its original type in documents.
    phone = "phone" if bio.get("phone") else "workphone"
    return {key:bio.get(key, "") for key in ("fio", phone, workplace, "course", "direction")}


def store_bio(s, actor, account, body, *, team=False):
    require(set(body.values) <= categories(s).keys() and "signature" not in body.values,
            "Проверьте список полей анкеты")
    current = bio_for(s, account)
    require(current["revision"] == body.revision, "Анкета изменилась. Откройте её заново", 409)
    fields = current["values"] | body.values if team else body.values
    values = {k: v for k, v in fields.items() if v}
    revision = body.revision + 1
    table = "pending_bios" if account.startswith("iam-") else "personal_bios"
    s.run(f"""INSERT INTO {table}(account,revision,fields_json) VALUES(?,?,?)
              ON CONFLICT(account) DO UPDATE SET revision=excluded.revision,fields_json=excluded.fields_json""",
          (account, revision, pack(values)))
    s.audit(actor.id, "forms.bio.team" if team else "forms.bio", account, {"revision": revision})
    return {"revision": revision, "values": values}


@router.get("/bio")
def my_bio(request: Request):
    with transaction() as s:
        a = bio_visitor(s, request)
        vault = s.one("SELECT sealed FROM personal_vaults WHERE account=?", (a.id,))
        return {**bio_for(s, a.id), "account": a.id, "labels": categories(s),
                "hasVault": bool(vault), "legacy": bool(vault and json.loads(vault["sealed"]).get("layout", 1) == 1),
                "documents": member(a), "admin": iam.is_admin(a)}


@router.post("/bio")
def save_bio(request: Request, body: Bio):
    with transaction() as s:
        a = bio_visitor(s, request, write=True)
        result = store_bio(s, a, a.id, body)
        if body.migrated_vault is not None:
            require(member(a) and body.migrated_vault.layout == 2 and body.migrated_vault.revision > 0,
                    "Перенос доступен владельцу прежнего профиля с доступом к документам", 403)
            store_vault(s, a.id, body.migrated_vault)
        return result


@router.get("/bio/team")
def team_bios(request: Request):
    with transaction() as s:
        a = bio_visitor(s, request, team=True)
        people = participants.directory(s)
        filled = {row["account"] for row in s.rows("SELECT account FROM participant_bios WHERE fields_json<>'{}'")}
        return {"labels": categories(s), "people": [
            {"id": ident, "name": name, "filled": ident in filled}
            for ident, name in participants.labels(people, a).items()]}


def bio_target(s, ident):
    person = participants.by_reference(participants.directory(s)).get(ident)
    require(person, "Анкета недоступна", 404)
    return person.id


@router.get("/bio/team/{ident}", summary="Анкета Bio участника и её ревизия")
def participant_bio(request: Request, ident: str):
    with transaction() as s:
        a = bio_visitor(s, request, team=True)
        target = bio_target(s, ident)
        info = bio_for(s, target)
        s.audit(a.id, "forms.bio.read", target, {"revision": info["revision"]})
        return info


@router.post("/bio/team/{ident}", summary="Заполнить или исправить поля Bio участника от имени главы техгруппы")
def save_participant_bio(request: Request, ident: str, body: BioFields):
    """Передайте текущую revision и изменённые поля values. Пустая строка очищает поле."""
    with transaction() as s:
        a = bio_visitor(s, request, team=True, write=True)
        return store_bio(s, a, bio_target(s, ident), body, team=True)


def templates(s, viewer=None):
    rows = s.rows("""SELECT t.id,t.title,t.fields,t.creator FROM word_templates t
                     WHERE t.id<>? AND t.deleted=0 AND NOT EXISTS (
                       SELECT 1 FROM word_template_revisions v WHERE v.previous_id=t.id)
                     ORDER BY t.created DESC,t.id""", (KEY_LIST,))
    result = []
    for row in rows:
        owner = row.pop("creator")
        row["fields"] = json.loads(row["fields"])
        if viewer:
            row["can_update"] = owner == viewer.id or viewer.chief
        result.append(row)
    return result


def directory(s):
    return {key:p for key,p in participants.directory(s).items() if not p.actor or member(p.actor)}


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
        require(len(labels) < MAX_FIELDS, f"Доступно до {MAX_FIELDS} категорий")
        s.run("INSERT INTO personal_fields VALUES (?,?)", (field.code, field.label))
        s.audit(a.id, "forms.category", field.code)
        return categories(s)


@router.get("/vault")
def read_vault(request: Request, document: str = ""):
    with transaction() as s:
        a = visitor(s, request)
        revision = None
        if document:
            doc = draft(s, document, a.id)
            check_list(s, a, doc)
            require(doc["phase"] in ("waiting", "issued"), "Откройте документ заново", 409)
            revision = doc["archived_vault"]
        if revision:
            row = s.one("SELECT * FROM word_vault_archive WHERE account=? AND revision=?",
                        (a.id, revision))
            require(row, "Для документа недоступен прежний ключ", 409)
        else:
            row = s.one("SELECT * FROM personal_vaults WHERE account=?", (a.id,))
        return {"account":a.id, "revision":0} if not row else {
            "account":a.id, "revision":row["revision"], "public":row["public_key"], **json.loads(row["sealed"])}


def validate_vault(body):
    binary(body.iv, 12)
    binary(body.salt, 16)
    binary(body.data)
    try:
        public = serialization.load_der_public_key(binary(body.public))
        require(isinstance(public, RSAPublicKey) and public.key_size == 2048, "Требуется ключ RSA-2048")
    except (TypeError, ValueError):
        raise Problem(422, "Недопустимый ключ") from None
    return pack(body.model_dump(include={"layout","iv","salt","data"}))


def store_vault(s, account, body):
    sealed = validate_vault(body)
    old = s.one("SELECT revision,public_key FROM personal_vaults WHERE account=?", (account,))
    require((old and old["revision"] == body.revision and old["public_key"] == body.public)
            or (not old and body.revision == 0), "Профиль изменён, откройте его заново", 409)
    s.run("""INSERT INTO personal_vaults VALUES(?,?,?,?) ON CONFLICT(account)
             DO UPDATE SET revision=excluded.revision, sealed=excluded.sealed""",
          (account, body.revision+1, body.public, sealed))
    return {"revision":body.revision+1}


@router.post("/vault")
def save_vault(request: Request, body: Vault):
    with transaction() as s:
        a = visitor(s, request, True)
        return store_vault(s, a.id, body)


def reset_session(s, request, account):
    key = identity.credential_digest("session", request.cookies.get("portal_session", ""))
    session = s.one("SELECT digest,binding FROM sessions WHERE digest=? AND principal=? AND channel='web' AND expires>?",
                    (key, account, epoch()))
    require(session, "Повторите вход", 401)
    return session


def reset_info(s, request, account):
    old = s.one("SELECT * FROM personal_vaults WHERE account=?", (account,))
    require(old, "Подпись ещё не настроена", 409)
    session = reset_session(s, request, account)
    revision = old["revision"]
    prefix = f"signature-reset:{revision}:"
    expires = session["binding"].removeprefix(prefix)
    ready = session["binding"].startswith(prefix) and expires.isdigit() and int(expires) > epoch()
    affected = []
    for row in s.rows("""SELECT id,phase,body FROM word_drafts WHERE author=? AND archived_vault IS NULL
                         AND phase IN ('waiting','issued') ORDER BY id""", (account,)):
        data = json.loads(row["body"])
        if data["people"] and not data.get("bio_only"):
            affected.append((row["id"], row["phase"]))
    waiting = sum(phase == "waiting" for _, phase in affected)
    stamp = digest(pack([account, session["digest"], revision, affected]))
    return ({"account":account, "revision":revision, "ready":ready, "stamp":stamp,
             "waiting":waiting, "issued":len(affected)-waiting,
             "legacy":json.loads(old["sealed"]).get("layout", 1) == 1}, affected, old, session)


@router.get("/vault/reset", include_in_schema=False)
def reset_preview(request: Request):
    with transaction() as s:
        a = visitor(s, request, refresh=True)
        return reset_info(s, request, a.id)[0]


@router.post("/vault/reset/login", include_in_schema=False)
def reset_login(request: Request, body: Revision):
    with transaction() as s:
        a = visitor(s, request, True)
        current = s.one("SELECT revision FROM personal_vaults WHERE account=?", (a.id,))
        require(current and current["revision"] == body.revision, "Обновите страницу подписи", 409)
        if demo() and s.one("SELECT issuer FROM principals WHERE id=?", (a.id,))["issuer"] == "local-demo":
            session = reset_session(s, request, a.id)
            s.run("UPDATE sessions SET binding=? WHERE digest=?",
                  (identity.reset_binding(body.revision), session["digest"]))
            return {"url":"/#/documents/wf-profile-reset"}
        url, state = identity.login_url(s, signature_reset={"account":a.id, "revision":body.revision})
        response = JSONResponse({"url":url})
        response.set_cookie("oidc_state", state, max_age=300, secure=True, httponly=True,
                            samesite="lax", path="/auth/callback")
        return response


@router.post("/vault/reset", include_in_schema=False)
def reset_vault(request: Request, body: VaultReset):
    with transaction() as s:
        a = visitor(s, request, True)
        info, affected, old, session = reset_info(s, request, a.id)
        new = body.vault
        require(new.revision == old["revision"] and body.stamp == info["stamp"],
                "Профиль или список документов изменился. Повторите сброс.", 409)
        require(info["ready"], "Подтвердите вход в Authentik заново.", 403)
        sealed = validate_vault(new)
        require(new.layout == 2 and new.public != old["public_key"], "Создайте новый ключ подписи.")
        if affected:
            s.run("""INSERT INTO word_vault_archive(account, revision, public_key, sealed)
                     SELECT account, revision, public_key, sealed FROM personal_vaults WHERE account=?""", (a.id,))
            for ident, _ in affected:
                s.run("UPDATE word_drafts SET archived_vault=? WHERE id=? AND author=?", (new.revision, ident, a.id))
        s.run("UPDATE personal_vaults SET revision=?,public_key=?,sealed=? WHERE account=?",
              (new.revision+1, new.public, sealed, a.id))
        s.run("UPDATE sessions SET binding='' WHERE digest=?", (session["digest"],))
        s.audit(a.id, "forms.vault.reset", a.id, {"revision":new.revision+1, "documents":len(affected)})
        return {"revision":new.revision+1}


@router.get("")
def home(request: Request):
    with transaction() as s:
        a = visitor(s, request)
        write = "document.save" in a.actions()
        mine = s.rows("""SELECT d.id,d.title,d.phase,d.updated,d.revision,t.title AS form,
                  (SELECT count(*) FROM word_consents WHERE draft=d.id AND decision='approve') AS signed,
                  (SELECT count(*) FROM word_consents WHERE draft=d.id)
                    + (SELECT count(*) FROM word_pending WHERE draft=d.id) AS total
                  FROM word_drafts d JOIN word_templates t ON d.template=t.id
                  WHERE d.author=? AND (d.template<>? OR ?) ORDER BY d.updated DESC,d.id""",
                      (a.id, KEY_LIST, a.key_manager)) if write else []
        inbox = s.rows("""SELECT d.id,d.title,d.phase,d.updated,c.decision,p.name AS author
                     FROM word_consents c JOIN word_drafts d ON d.id=c.draft JOIN principals p ON d.author=p.id
                     WHERE c.account=? AND d.phase IN ('waiting','issued') AND (d.template<>? OR ?)
                     ORDER BY d.updated DESC""", (a.id, KEY_LIST, a.key_manager))
        return {"labels":categories(s), "admin":iam.is_admin(a), "write":write, "mine":mine, "inbox":inbox,
                "people":participants.choices(directory(s), a, documents=True) if write else [],
                "templates":templates(s, a) if write else [],
                "hasVault":bool(s.one("SELECT account FROM personal_vaults WHERE account=?", (a.id,)))}


@router.post("/templates")
def add_template(request: Request, title: Label = Form(...), file: UploadFile = File(...),
                 previous: str = Form("", max_length=40)):
    with transaction() as s:
        visitor(s, request, True).action("document.save")
    require(title.strip() and len(title) <= 160 and (file.filename or "").lower().endswith(".docx"),
            "Укажите название и файл DOCX")
    source = word.load_template(file.file.read())
    return register(request, title, source, previous)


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


def register(request, title, source, previous=""):
    with transaction() as s:
        spec = word.scan(source, categories(s))
    # Validate the filled path, including signature placement, before publishing.
    word.render(source, {"values":dict.fromkeys(spec["doc"],"1"), "people":["test"], "rows":[{}]}, export=True)
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        owner = a.id
        if previous:
            owner = editable_template_owner(s, a, previous)
        ident = uid()
        s.run("INSERT INTO word_templates(id,title,creator,source,fields,created) VALUES(?,?,?,?,?,?)",
              (ident, title.strip(), owner, source, pack(spec), now()))
        if previous:
            s.run("INSERT INTO word_template_revisions(previous_id,next_id) VALUES(?,?)", (previous,ident))
        s.audit(a.id, "forms.template", ident, {"previous":previous} if previous else None)
        return {"id":ident, "fields":spec, "title":title}


def editable_template_owner(s, actor, ident):
    row = s.one("SELECT creator FROM word_templates WHERE id=? AND deleted=0", (ident,))
    require(row, "Шаблон не найден", 404)
    require(ident != KEY_LIST and (row["creator"] == actor.id or actor.chief),
            "Изменить или удалить шаблон может его автор или глава техгруппы.", 403)
    require(not s.one("SELECT 1 FROM word_template_revisions WHERE previous_id=?", (ident,)),
            "Уже загружена новая версия. Обновите список шаблонов.", 409)
    return row["creator"]


def prune_deleted_templates(s):
    s.run("""DELETE FROM word_templates WHERE deleted=1 AND NOT EXISTS (
             SELECT 1 FROM word_drafts WHERE template=word_templates.id)""")


@router.post("/templates/{ident}/delete", include_in_schema=False)
def delete_template(request: Request, ident: str, body: TemplateRemoval):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        editable_template_owner(s, a, ident)
        require(body.confirmed, "Подтвердите удаление шаблона.")
        # Remove the entire chain from the picker. A document pins only its own version.
        s.run("""WITH RECURSIVE versions(id) AS (
                     SELECT id FROM word_templates WHERE id=?
                     UNION
                     SELECT r.previous_id FROM word_template_revisions r JOIN versions v ON v.id=r.next_id
                 )
                 UPDATE word_templates SET deleted=1 WHERE id IN (SELECT id FROM versions)""", (ident,))
        s.run("""DELETE FROM word_template_revisions WHERE next_id IN (
                 SELECT id FROM word_templates WHERE deleted=1)""")
        prune_deleted_templates(s)
        s.audit(a.id, "forms.template.delete", ident)
        return {"id":ident, "deleted":True}


def template(s, ident, *, document=None):
    row = s.one("SELECT * FROM word_templates WHERE id=?", (ident,))
    require(row and (not row["deleted"] or (document and document["template"] == ident)),
            "Шаблон не найден", 404)
    return row, json.loads(row["fields"])


def document_template(s, doc):
    return template(s, doc["template"], document=doc)


def sample(source, spec, labels):
    data = {"people":["sample"] if spec["person"] else [],
            "values":{key:"{{ doc." + key + " }}" for key in spec["doc"]},
            "rows":[{key:"{{ row." + key + " }}" for key in spec["row"]}]}
    return word_preview.pages(source, data, {"sample":labels})


@router.post("/templates/preview", include_in_schema=False)
def inspect_upload(request: Request, file: UploadFile = File(...)):
    with transaction() as s:
        visitor(s, request, True).action("document.save")
        labels = categories(s)
    require((file.filename or "").lower().endswith(".docx"), "Выберите файл DOCX")
    source = word.load_template(file.file.read())
    return sample(source, word.scan(source, labels), labels)


@router.get("/templates/{ident}/pages", include_in_schema=False)
def inspect_template(request: Request, ident: str):
    with transaction() as s:
        visitor(s, request).action("document.save")
        row, spec = template(s, ident)
        labels = categories(s)
    return sample(row["source"], spec, labels)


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
    row["body"]["people"] = [s.participant_id(key) for key in row["body"]["people"]]
    return row


def verified(s, body, document):
    form, fields = template(s, body.template, document=document)
    data = body.model_dump(include={"values", "people", "rows"})
    choices = participants.by_reference(directory(s)) if body.people else {}
    require(set(body.people) <= choices.keys(), "Проверьте список участников")
    data["people"] = [choices[key].id for key in body.people]
    require(len(set(data["people"])) == len(body.people), "Участник указан несколько раз")
    require(not body.people or fields["person"], "В шаблоне нет полей участника")
    require(not fields["single"] or len(body.people) <= 1, "Для нескольких участников перенесите личные поля в таблицу")
    require(set(body.values) <= set(fields["doc"]) and all(set(r) <= set(fields["row"]) for r in body.rows)
            and (not body.rows or fields["row"]), "В документе указаны лишние поля")
    require(len(pack(data)) <= 90000, "Слишком большой документ")
    require(not fields["row"] or len(body.rows) * len(fields["row"]) <= 1200, "Слишком много ячеек в таблице")
    if body.send:
        require(not fields["person"] or body.people, "Добавьте участников")
        require(not fields["row"] or body.rows, "Добавьте строки таблицы")
    return form, data, fields, choices


@router.post("/drafts")
def save(request: Request, body: Document):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        return persist(s, a, body)


def persist(s, a, body, *, key_list=None):
    require((body.template == KEY_LIST) == (key_list is not None),
            "Сформируйте список для вахты в разделе «Ключи»", 403)
    old = draft(s, body.id, a.id) if body.id else None
    form, data, fields, choices = verified(s, body, old)
    if key_list is not None:
        data["key_list"] = key_list
    ident = body.id or uid()
    require((old and old["phase"] == "draft" and old["revision"] == body.revision)
            or (not old and not body.revision), "Черновик уже отправлен или изменён", 409)
    if body.send and old:
        require(old["body"] == data and old["title"] == body.title and old["template"] == body.template,
                "Сохраните изменённый черновик и проверьте новую версию",409)
    phase = "waiting" if body.send else "draft"
    key = ""
    # Only new unsigned requests use a Bio snapshot. Existing envelopes keep
    # their original binding and require the author's original private key.
    if body.send and body.people and "signature" not in fields["person"]:
        data["bio_only"] = True
    elif body.send and body.people:
        vault = s.one("SELECT public_key FROM personal_vaults WHERE account=?", (a.id,))
        require(vault, "Для первого запроса подписи задайте парольную фразу автора в форме отправки.")
        key = vault["public_key"]
    revision = body.revision + 1
    binding = digest(pack([ident, revision, body.title, form["id"], digest(form["source"]), data, key]))
    preview = word.render(form["source"], data)
    s.run("""INSERT INTO word_drafts(id,title,author,template,revision,phase,body,binding,updated)
             VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
             title=excluded.title,template=excluded.template,revision=excluded.revision,phase=excluded.phase,
             body=excluded.body,binding=excluded.binding,updated=excluded.updated""",
          (ident, body.title, a.id, body.template, revision, phase, pack(data), binding, now()))
    if old and old["template"] != body.template:
        prune_deleted_templates(s)
    if body.send:
        for key in data["people"]:
            person = choices[key]
            if person.account:
                s.run("INSERT INTO word_consents VALUES(?,?,?,?,?)", (ident,key,"pending","",now()))
            else:
                s.run("INSERT INTO word_pending(draft,ref,name) VALUES(?,?,?)", (ident,key,person.name))
    s.audit(a.id, "forms.send" if body.send else "forms.save", ident, {"revision":revision})
    return {"id":ident, "revision":revision, "phase":phase, "preview":preview}


def check_list(s, a, doc, *, validate=False):
    if doc["template"] == KEY_LIST:
        if not validate and iam.managed():
            a = from_row(identity.fresh_person(s, a.id, force=True))
        require(a.key_manager and member(a), "Для просмотра списка нужны права на ключи помещений и документы", 403)
        if validate:
            from .room_keys import verify_signed_list
            verify_signed_list(s, a, doc)


@router.post("/drafts/{ident}/delete", summary="Удалить свой неотправленный черновик DOCX")
def delete_draft(request: Request, ident: str, body: Revision):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        doc = draft(s, ident, a.id)
        check_list(s, a, doc)
        require(doc["phase"] == "draft", "Удалить можно только черновик до отправки.", 409)
        deleted = s.run("""DELETE FROM word_drafts
                           WHERE id=? AND author=? AND phase='draft' AND revision=?""",
                        (ident, a.id, body.revision))
        require(deleted.rowcount == 1, "Черновик изменился. Обновите список и проверьте его ещё раз.", 409)
        prune_deleted_templates(s)
        s.audit(a.id, "forms.delete", ident, {"revision":body.revision})
        return {"id":ident, "deleted":True}


def release_archived_vault(s, doc):
    revision = doc["archived_vault"]
    if revision is not None:
        s.run("""DELETE FROM word_vault_archive WHERE account=? AND revision=?
                 AND NOT EXISTS (SELECT 1 FROM word_drafts WHERE author=? AND archived_vault=?)""",
              (doc["author"], revision, doc["author"], revision))


def removal_snapshot(s, a, ident):
    a.action("document.save")
    doc = draft(s, ident, a.id)
    check_list(s, a, doc)
    require(doc["phase"] in ("waiting", "cancelled", "issued"), "Обновите список черновиков.", 409)
    # Sending fixes the document revision. Decisions and issuance can still
    # change while the confirmation dialog is open.
    decisions = s.rows("""SELECT account,decision,updated FROM word_consents WHERE draft=?
                          UNION ALL SELECT ref,'invited','' FROM word_pending WHERE draft=?
                          ORDER BY account""", (ident, ident))
    stamp = digest(pack([a.id, ident, doc["binding"], doc["phase"], doc["updated"], decisions]))
    return doc, {"title":doc["title"], "phase":doc["phase"], "updated":doc["updated"],
                 "version":doc["binding"][:10], "stamp":stamp, "total":len(decisions),
                 "signed":sum(row["decision"] == "approve" for row in decisions)}


@router.get("/drafts/{ident}/delete-test", include_in_schema=False)
@router.get("/drafts/{ident}/remove", include_in_schema=False)
def preview_removal(request: Request, ident: str):
    with transaction() as s:
        a = visitor(s, request, refresh=True)
        _, info = removal_snapshot(s, a, ident)
        return info


@router.post("/drafts/{ident}/delete-test", include_in_schema=False)
@router.post("/drafts/{ident}/remove", include_in_schema=False)
def remove_document(request: Request, ident: str, body: DocumentRemoval):
    with transaction() as s:
        a = visitor(s, request, True)
        doc, info = removal_snapshot(s, a, ident)
        require(body.confirmed, "Подтвердите удаление документа.")
        require(body.stamp == info["stamp"], "Этап или ответы изменились. Откройте удаление заново.", 409)
        s.run("DELETE FROM word_pending WHERE draft=?", (ident,))
        s.run("DELETE FROM word_consents WHERE draft=?", (ident,))
        deleted = s.run("""DELETE FROM word_drafts WHERE id=? AND author=? AND phase=? AND revision=?""",
                        (ident, a.id, doc["phase"], doc["revision"]))
        require(deleted.rowcount == 1, "Документ изменился. Обновите список.", 409)
        release_archived_vault(s, doc)
        prune_deleted_templates(s)
        s.audit(a.id, "forms.delete", ident, {"revision":doc["revision"], "phase":doc["phase"]})
        return {"id":ident, "deleted":True}


@router.get("/drafts/{ident}")
def detail(request: Request, ident: str):
    with transaction() as s:
        a = visitor(s, request)
        a.action("document.save")
        doc = draft(s, ident, a.id)
        check_list(s, a, doc)
        form, spec = document_template(s, doc)
        consents = s.rows("""SELECT c.account,c.decision,c.updated,p.name FROM word_consents c
                             JOIN principals p ON p.id=c.account WHERE c.draft=?""", (ident,))
        consents.extend(s.rows("""SELECT ref AS account,'invited' AS decision,'' AS updated,name
                                 FROM word_pending WHERE draft=?""", (ident,)))
        return {**doc, **doc["body"], "decisions":consents, "preview":word.render(form["source"], doc["body"]),
                "form":{"id":form["id"],"title":form["title"],"fields":spec,"deleted":bool(form["deleted"])}}


def review_draft(s, a, ident):
    row = s.one("SELECT decision FROM word_consents WHERE draft=? AND account=?", (ident,a.id))
    require(row, "Запрос не найден", 404)
    doc = draft(s, ident)
    require(doc["phase"] in ("waiting","issued"), "Запрос закрыт", 409)
    check_list(s, a, doc)
    require(a.id in doc["body"]["people"], "Состав документа изменился.", 409)
    return doc, row["decision"]


def proof_fields(s, viewer, data, people, keys, *, issued_snapshot=None):
    """Project only the requested fields for a private, read-only preview."""
    requested = set(keys) - {"signature"}
    if not requested or not data["people"]:
        return {}, {}
    fields = {}
    missing = {}
    restricted = set()
    directory_names = False
    workplace = workplace_code(categories(s))
    snapshots = {}
    if issued_snapshot:
        # Only the author of an issued, Bio-only document can reach this path.
        snapshots = {r["account"]:json.loads(r["envelope"])["values"] for r in s.rows(
            "SELECT account,envelope FROM word_consents WHERE draft=? AND decision='approve'",
            (issued_snapshot,))}
    reads = 0
    for index, ref in enumerate(data["people"], 1):
        person = people.get(ref)
        row = {}
        if issued_snapshot:
            row = snapshots.get(ref, {})
        elif person and (person.id == viewer.id or viewer.chief or viewer.roster_reader):
            bio = bio_for(s, person.id)["values"]
            reads += 1
            if person.id == viewer.id or viewer.chief:
                row = {key:bio.get(key, "") for key in requested}
            else:
                row = roster_fields(bio, workplace)
                # An absent mobile is never a request for the work number.
                row.setdefault("phone", "")
        elif person:
            row = {"fio":person.name}
            directory_names = directory_names or "fio" in requested
        restricted.update(requested - row.keys())
        for key in requested.intersection(row):
            if not row[key]:
                missing.setdefault(key, []).append(index)
        fields[ref] = {key:row.get(key, "") for key in requested}
    if reads:
        s.audit(viewer.id, "forms.preview.bio", "documents", {"count":reads})
    return fields, {"missing":missing, "restricted":sorted(restricted), "snapshot":bool(issued_snapshot),
                    "directory_names":directory_names}


def author_proof(source, data, fields, info):
    result = word_preview.pages(source, data, fields)
    return {**result, "bio":info}


def prepare_copy(request, body, *, paper=False):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        require(body.template != KEY_LIST, "Откройте список в разделе «Ключи».", 403)
        saved = draft(s, body.id, a.id) if body.id else None
        form, data, spec, people = verified(s, body, saved)
        fields, info = proof_fields(s, a, data, people, spec["person"])
        if paper:
            s.audit(a.id, "forms.print", form["id"], {"count":len(data["people"])})
    return form["source"], data, fields, info


@router.post("/pages", include_in_schema=False)
def unsaved_pages(request: Request, body: Document):
    return author_proof(*prepare_copy(request, body))


@router.post("/download", include_in_schema=False)
def download_paper(request: Request, body: Document):
    require(not body.send, "Для отправки на подпись откройте черновик.")
    source, data, fields, _ = prepare_copy(request, body, paper=True)
    content = word.render(source, data, export="paper", proof=fields)
    return Response(content, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition":'attachment; filename="print.docx"', "Cache-Control":"no-store"})


@router.get("/drafts/{ident}/pages", include_in_schema=False)
def author_pages(request: Request, ident: str, revision: int):
    with transaction() as s:
        a = visitor(s, request, refresh=True)
        a.action("document.save")
        doc = draft(s, ident, a.id)
        check_list(s, a, doc)
        require(revision == doc["revision"], "Обновите изменённый документ.", 409)
        form, spec = document_template(s, doc)
        snapshot = ident if doc["phase"] == "issued" and doc["body"].get("bio_only") else None
        fields, info = proof_fields(s, a, doc["body"], participants.by_reference(directory(s)),
                                    spec["person"], issued_snapshot=snapshot)
    return author_proof(form["source"], doc["body"], fields, info)


@router.get("/inbox/{ident}/pages", include_in_schema=False)
def signer_pages(request: Request, ident: str, binding: str, bio_revision: int | None = None):
    with transaction() as s:
        a = visitor(s, request, refresh=True)
        doc, _ = review_draft(s, a, ident)
        require(binding == doc["binding"], "Откройте текущую версию документа.", 409)
        form, spec = document_template(s, doc)
        personal = bio_for(s, a.id)
        if bio_revision is not None:
            require(personal["revision"] == bio_revision, "Анкета изменилась. Откройте её заново.", 409)
        fields = {key:personal["values"].get(key, "") for key in spec["person"] if key != "signature"}
    return word_preview.pages(form["source"], doc["body"], {a.id:fields}, participant=a.id,
                              signature=bio_revision is not None and "signature" in spec["person"])


@router.get("/inbox/{ident}")
def review(request: Request, ident: str):
    with transaction() as s:
        a = visitor(s, request)
        doc, decision = review_draft(s, a, ident)
        form, spec = document_template(s, doc)
        owner = s.one("""SELECT p.name, v.public_key FROM principals p
                         LEFT JOIN personal_vaults v ON p.id=v.account WHERE p.id=?""", (doc["author"],))
        if doc["archived_vault"]:
            key = s.one("SELECT public_key FROM word_vault_archive WHERE account=? AND revision=?",
                        (doc["author"], doc["archived_vault"]))
            require(key, "Автору нужно создать новый запрос.", 409)
            owner["public_key"] = key["public_key"]
        return {"title":doc["title"], "binding":doc["binding"], "phase":doc["phase"], "decision":decision,
                "author":owner["name"], "public":owner["public_key"], "required":spec["person"],
                "bio_only":doc["body"].get("bio_only", False),
                "key_list":doc["template"] == KEY_LIST,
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
            check_list(s, a, doc, validate=True)
            if doc["body"].get("bio_only"):
                _, spec = document_template(s, doc)
                require("signature" not in spec["person"] and not (body.key or body.iv or body.data),
                        "Проверьте тип подтверждения")
                bio = bio_for(s, a.id)
                require(body.bio_revision == bio["revision"] and bio["revision"] > 0,
                        "Анкета изменилась. Проверьте свою строку заново", 409)
                envelope = pack({"values": {k: bio["values"].get(k, "") for k in spec["person"]}})
            else:
                require(body.bio_revision is None, "Для этой версии нужен зашифрованный ответ")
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
        s.run("UPDATE word_drafts SET phase='cancelled',archived_vault=NULL,updated=? WHERE id=?", (now(),ident))
        release_archived_vault(s, doc)
        s.run("UPDATE word_consents SET envelope='' WHERE draft=?",(ident,))
        s.run("DELETE FROM word_pending WHERE draft=?", (ident,))
        s.audit(a.id,"forms.cancel",ident)
        return {"phase":"cancelled"}


@router.post("/issue/{ident}")
def issue(request: Request, ident: str):
    with transaction() as s:
        a = visitor(s, request, True)
        a.action("document.save")
        doc = draft(s, ident, a.id)
        require(doc["phase"] in ("waiting","issued"), "Подтвердите черновик")
        check_list(s, a, doc, validate=True)
        form, _ = document_template(s, doc)
        entries = {r["account"]:r for r in s.rows("SELECT * FROM word_consents WHERE draft=?", (ident,))}
        rows = []
        for person in doc["body"]["people"]:
            row = entries.get(person)
            require(row and row["decision"] == "approve", "Не все участники подтвердили документ", 409)
            rows.append({"account":person, **json.loads(row["envelope"])})
        package = word.render(form["source"], doc["body"], export=True)
        s.run("UPDATE word_drafts SET phase='issued', updated=? WHERE id=?", (now(),ident))
        s.audit(a.id, "forms.issue", ident)
        return {"package":package, "rows":rows, "binding":doc["binding"],
                "bio_only":doc["body"].get("bio_only", False)}
