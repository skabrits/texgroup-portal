"""Key permissions are separate from room records, loans and portal roles."""
from datetime import date, datetime
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import Field

from . import form_docs, identity, key_sheet, participants, word_forms, word_preview
from .access import can_read, readable
from .config import cfg
from .db import digest, now, pack, require, transaction, uid

router = APIRouter(prefix="/api/v1/room-keys", tags=["Ключи помещений"])
Ids = Annotated[list[form_docs.Label], Field(min_length=1, max_length=200)]


class Term(form_docs.Strict):
    starts: str = Field(max_length=10)
    ends: str = Field(default="", max_length=10)
    note: str = Field(default="", max_length=240, pattern=r"^[^\x00-\x1f\u202a-\u202e⟦⟧]*$")


class Grant(Term):
    rooms: Ids
    people: Ids


class Version(form_docs.Strict):
    id: form_docs.Label
    revision: int = Field(ge=1)


class Change(Term, Version):
    pass


def today():
    return datetime.now(ZoneInfo(cfg().timezone)).date().isoformat()


def check_date(value):
    try:
        valid = date.fromisoformat(value).isoformat() == value
    except ValueError:
        valid = False
    require(valid, "Выберите дату в календаре")


def check_term(body):
    check_date(body.starts)
    if body.ends:
        check_date(body.ends)
        require(body.ends >= body.starts, "Окончание допуска раньше начала")


def status(row, day):
    if row["starts"] > day:
        return "upcoming"
    if row["ends"] and row["ends"] < day:
        return "expired"
    return "active"


def available(a):
    return (a.channel == "web" and a.scope is None and a.human and a.allows_kind("rooms")
            and (a.team or a.stock or a.key_manager))


def visitor(s, request, *, write=False):
    a = identity.actor(s, request, force=True)
    require(available(a), "Нужен личный вход и доступ к помещениям команды", 403)
    if write:
        require(a.key_manager, "Нужно право на управление ключами помещений", 403)
        require(request.headers.get("x-portal-actor") == a.id, "Обновите страницу перед подтверждением", 409)
    return a


def can_sign(person):
    if not person:
        return False
    candidate = person.eligibility
    return candidate.key_role and form_docs.member(candidate)


def choices(people, viewer):
    return {key: {"name": people[key].name, "label": label, "signer": can_sign(people[key])}
            for key, label in participants.labels(people, viewer).items()}


def rooms_for(s, a):
    return {room["id"]: room for room in s.all("rooms") if not room.get("source") and can_read(s, a, room)}


def grants(s, rooms, people, person="", *, document=False):
    sql = """SELECT g.id,g.room,g.person,g.starts,g.ends,g.note,g.revision,g.iam_ref,
                    COALESCE(NULLIF(g.recipient_name,''),p.name) AS former_name
             FROM room_key_grants g LEFT JOIN principals p ON p.id=g.person WHERE g.revoked=''"""
    args = ()
    if person:
        if person not in people:
            return []
        sql += " AND (g.person=? OR g.iam_ref=?)"
        args = (person, people[person].iam_ref)
    linked = {p.iam_ref: p.id for p in people.values() if p.iam_ref}
    result = []
    for row in s.rows(sql + " ORDER BY g.room,g.person", args):
        if row["room"] not in rooms:
            continue
        ref = row.pop("iam_ref")
        if ref:
            row["person"] = linked.get(ref, ref)
            if document:
                row["stable_person"] = ref
        if person and row["person"] != person:
            continue
        if row["person"] in people:
            del row["former_name"]
        result.append(row)
    return result


@router.get("")
def listing(request: Request):
    with transaction() as s:
        a = visitor(s, request)
        day = today()
        rooms = rooms_for(s, a)
        people = participants.directory(s)
        records = grants(s, rooms, people, "" if a.key_manager else a.id)
        for entry in records:
            entry["status"] = status(entry, day) if entry["person"] in people else "disabled"
        if not a.key_manager:
            return {"manage": False, "today": day, "grants": [r for r in records if r["status"] != "expired"]}
        return {"manage": True, "today": day, "grants": records, "people": choices(people, a),
                "can_send": form_docs.member(a) and "document.save" in a.actions(),
                "has_vault": bool(s.one("SELECT account FROM personal_vaults WHERE account=?", (a.id,)))}


@router.post("/grant", openapi_extra={"x-agent-table":{
    "relation":"rooms", "person":"people", "summary":"Выдать участникам допуск к ключам помещений",
    "fields":{"people":"email или ФИО", "rooms":"помещения или несколько столбцов отметок через запятую",
              "starts":"дата начала, если указана", "ends":"последний день, если указан"}}})
def grant(request: Request, body: Grant):
    with transaction() as s:
        a = visitor(s, request, write=True)
        return grant_in_session(s, a, body, participants.directory(s))


def grant_in_session(s, a, body, people):
    require(available(a) and a.key_manager, "Нужно право на управление ключами помещений", 403)
    check_term(body)
    # An IAM participant may have signed in while the dialog was open.
    recipients = participants.by_reference(people)
    require(set(body.people) <= recipients.keys(), "Состав участников изменился. Обновите список получателей")
    targets = {recipients[key].id: recipients[key] for key in body.people}
    require(len(targets) * len(set(body.rooms)) <= 500, "Выберите до 500 сочетаний людей и помещений")
    created = []
    for room in dict.fromkeys(body.rooms):
        place = readable(s, a, room, "rooms")
        require(not place.get("source"), "Выберите помещение портала")
        for person, target in targets.items():
            old = s.one("""SELECT starts,ends,note FROM room_key_grants
                           WHERE room=? AND (person=? OR iam_ref=?) AND revoked=''""",
                        (room, target.account, target.iam_ref))
            if old:
                require(old == body.model_dump(include={"starts", "ends", "note"}),
                        f"Уже есть допуск с другими условиями · {target.name} · {place['title']}. Измените его отдельно.", 409)
                continue
            ident = uid()
            s.run("""INSERT INTO room_key_grants
                     (id,room,person,iam_ref,recipient_name,starts,ends,note,updated_by,updated)
                     VALUES(?,?,?,?,?,?,?,?,?,?)""",
                  (ident, room, target.account, target.iam_ref, target.name,
                   body.starts, body.ends, body.note, a.id, now()))
            s.audit(a.id, "room.keys.grant", ident, {"room":room, "person":person,
                                                    "starts":body.starts, "ends":body.ends})
            created.append(ident)
    return {"created": created}


def current(s, a, body):
    row = s.one("SELECT * FROM room_key_grants WHERE id=? AND revoked=''", (body.id,))
    require(row and row["revision"] == body.revision, "Допуск изменился. Обновите страницу", 409)
    readable(s, a, row["room"], "rooms")
    return row


@router.post("/change")
def change(request: Request, body: Change):
    with transaction() as s:
        a = visitor(s, request, write=True)
        row = current(s, a, body)
        check_term(body)
        s.run("""UPDATE room_key_grants SET starts=?,ends=?,note=?,revision=revision+1,updated_by=?,updated=?
                 WHERE id=?""", (body.starts, body.ends, body.note, a.id, now(), body.id))
        s.audit(a.id, "room.keys.change", body.id, {"revision":body.revision+1, "room":row["room"],
                                                 "starts":body.starts, "ends":body.ends})
        return {"revision": body.revision + 1}


@router.post("/revoke")
def revoke(request: Request, body: Version):
    with transaction() as s:
        a = visitor(s, request, write=True)
        row = current(s, a, body)
        stamp = now()
        s.run("UPDATE room_key_grants SET revoked=?,revision=revision+1,updated=?,updated_by=? WHERE id=?",
              (stamp, stamp, a.id, body.id))
        s.audit(a.id, "room.keys.revoke", body.id, {"room":row["room"], "revision":body.revision+1})
        return {"revoked": True}


class Selection(form_docs.Strict):
    grants: Ids
    day: str = Field(max_length=10)
    recipient: form_docs.Label
    signer: str = Field(default="", max_length=80)


class Confirm(Selection):
    stamp: str = Field(pattern=r"^[a-f0-9]{64}$")
    nonce: str = Field(min_length=8, max_length=100)


def ru_date(value):
    return date.fromisoformat(value).strftime("%d.%m.%Y")


def sheet(s, a, selection, author=None, *, legacy_names=False):
    """Rebuild using the selected grants, never a product of the people and rooms."""
    check_date(selection.day)
    people = participants.directory(s)
    if author:
        require(can_sign(people.get(author)), "У автора больше нет прав на список для вахты", 409)
    rooms = rooms_for(s, a)
    chosen = set(selection.grants)
    day = today()
    current = [r for r in grants(s, rooms, people, document=True) if r["id"] in chosen and r["person"] in people
               and status(r, selection.day) == "active" and status(r, day) != "expired"]
    require(len(current) == len(chosen), "Допуски или состав команды изменились. Заново выберите строки списка", 409)
    signer_name = None
    if selection.signer:
        signer = participants.by_reference(people).get(selection.signer)
        require(can_sign(signer),
                "Ответственный должен иметь доступ к реестру ключей и документам", 409)
        signer_name = signer.iam_ref if selection.signer == signer.iam_ref else signer.name
    # The signer verifies the author's selection. Legacy lists used the directory name only.
    creator = people[author].actor if author else a
    names = {}
    for key in {r["person"] for r in current}:
        person = people[key]
        fio = ""
        if creator and creator.roster_reader and (not legacy_names or person.invitation_name is not None):
            fio = form_docs.bio_for(s, key)["values"].get("fio", "")
        require(fio or person.named, "Укажите имя в приглашении перед печатью списка для вахты · " + person.name, 409)
        names[key] = fio or person.invitation_name or person.name
    current.sort(key=lambda r: (names[r["person"]].casefold(), r.get("stable_person", r["person"]),
                                rooms[r["room"]].get("building", ""), rooms[r["room"]]["title"], r["room"]))
    by_term = {}
    for grant in current:
        room = rooms[grant["room"]]
        term = (grant["person"], grant["starts"], grant["ends"], grant["note"])
        by_term.setdefault(term, []).append(" · ".join(filter(None, (room.get("building"), room["title"]))))
    rows = []
    for (person, start, end, note), labels in by_term.items():
        period = "с " + ru_date(start)
        period += " по " + ru_date(end) if end else " бессрочно"
        rows.append({"name": names[person], "room":"\n".join(labels),
                     "term": "\n".join(filter(None, (period, note)))})
    require(all(len(row["room"]) <= 3000 for row in rows), "Слишком много помещений в строке. Разделите список")
    values = {"recipient": selection.recipient, "date": "Список на " + ru_date(selection.day),
              "count": str(len({r["person"] for r in current})), "rooms": str(len({r["room"] for r in current}))}
    data = {"rows": rows, "values": values, "people": [selection.signer] if selection.signer else []}
    require(len(pack(data)) <= 90000, "Слишком большой список. Разделите его по помещениям")
    require(all(all(ch.isprintable() or ch == "\n" for ch in v) and "⟦" not in v and "⟧" not in v for v in
                [selection.recipient, *(value for row in rows for value in row.values())]),
            "Уберите служебные символы из имён, названий помещений или условий выдачи")
    source = key_sheet.layout(bool(selection.signer))
    # The first portal login must not invalidate an otherwise unchanged signed list.
    for entry in current:
        entry["person"] = entry.pop("stable_person", entry["person"])
    stamp = digest(pack([current, data, signer_name, digest(source)]))
    return data, source, stamp


def verify_signed_list(s, a, doc):
    meta = doc["body"]["key_list"]
    selection = Selection.model_validate(meta["selection"])
    _, _, stamp = sheet(s, a, selection, doc["author"], legacy_names=not meta.get("bio_names"))
    require(stamp == meta["stamp"], "Список для вахты изменился. Сформируйте новый документ", 409)


@router.post("/preview")
def preview(request: Request, body: Selection):
    with transaction() as s:
        a = visitor(s, request, write=True)
        if body.signer:
            a.action("document.save")
        data, source, stamp = sheet(s, a, body)
        return {"stamp": stamp, "preview": word_forms.render(source, data)}


@router.post("/pages", include_in_schema=False)
def pages(request: Request, body: Selection, stamp: str):
    with transaction() as s:
        a = visitor(s, request, write=True)
        if body.signer:
            a.action("document.save")
        data, source, current = sheet(s, a, body)
        require(stamp == current, "Допуски изменились. Проверьте список заново.", 409)
        fields, info = form_docs.proof_fields(s, a, data, participants.by_reference(participants.directory(s)), ["fio"])
    return form_docs.author_proof(source, data, fields, info)


@router.post("/document")
def document(request: Request, body: Confirm):
    with transaction() as s:
        a = visitor(s, request, write=True)
        selection = Selection.model_validate(body.model_dump(exclude={"stamp","nonce"}))
        data, source, stamp = sheet(s, a, selection)
        require(stamp == body.stamp, "Список изменился. Откройте новый предпросмотр", 409)
        if not body.signer:
            content = word_forms.render(source, data, export="paper")
            s.audit(a.id, "room.keys.print", stamp, {"count":len(data["rows"]), "date":body.day})
            return Response(content, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                            headers={"Content-Disposition":f'attachment; filename="keys-{body.day}.docx"'})
        require(form_docs.member(a), "Требуется доступ к документам", 403)
        a.action("document.save")
        domain = "room.keys.send/" + a.id
        receipt = s.one("SELECT result FROM receipts WHERE domain=? AND reference=?", (domain, body.nonce))
        if receipt:
            previous, _, ident = receipt["result"].partition("/")
            require(previous == stamp, "Повторная отправка с другими данными", 409)
            require(s.one("SELECT 1 FROM word_drafts WHERE id=? AND author=?", (ident, a.id)),
                    "Этот список удалён. Сформируйте новый запрос.", 409)
            return {"id": ident}
        spec = word_forms.scan(source, form_docs.categories(s))
        s.run("""INSERT INTO word_templates(id,title,creator,source,fields,created)
                 VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
              (form_docs.KEY_LIST, "Список для вахты", a.id, source, pack(spec), now()))
        require(form_docs.template(s, form_docs.KEY_LIST)[0]["source"] == source,
                "Обновите встроенный шаблон списка для вахты", 409)
        doc = form_docs.Document(title="Выдача ключей · " + ru_date(body.day), template=form_docs.KEY_LIST,
                                 send=True, **data)
        result = form_docs.persist(s, a, doc, key_list={"stamp":stamp, "selection":selection.model_dump(), "bio_names":True})
        s.run("INSERT INTO receipts VALUES(?,?,?)", (domain, body.nonce, stamp + "/" + result["id"]))
        return {"id":result["id"]}
