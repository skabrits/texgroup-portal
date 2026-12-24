"""Equipment QR aliases, authenticated plate previews and single-use print approvals."""
import base64
import hashlib
import os
import re
from dataclasses import asdict

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from . import apps, identity, registry
from .access import readable
from .config import base_url
from .db import Problem, digest, epoch, pack, require, transaction
from .qr_models import Plate, layout, stl

router = APIRouter(tags=["Склад"])
ROOT = "/api/v1/qr-print"
KIND = "qr-print"
CODE = r"TG-[A-Z2-7]{16}"


def permitted(actor):
    return ((actor.team or actor.stock) and apps.allowed(actor, "bambuddy") and "portal:app:bambuddy:qr-print" in actor.groups
            and actor.allows_kind("equipment") and registry.builtin("bambuddy")["enabled"])


def editor(s, request, printing=False):
    actor = identity.actor(s, request, True)
    if permitted(actor):
        apps.application(s, "bambuddy")
    else:
        require(not printing and actor.human and actor.scope is None, "Нужно право печати бирок в Bambuddy", 403)
        actor.action("equipment.save")
    return actor


def check_item(s, actor, item, instance):
    card = readable(s, actor, item, "equipment")
    require(not card["source"] and card["status"] == "active", "Нужна действующая карточка портала", 409)
    valid = instance in card["instances"] if card["tracking"] == "serial" else instance == ""
    require(valid, "Обновите список экземпляров", 409)
    return card


def register(s, actor, plate):
    labels = []
    for tag in plate.tags:
        card = check_item(s, actor, tag.item, tag.instance)
        raw = hashlib.sha256((tag.item + "/" + tag.instance).encode()).digest()[:10]
        code = "TG-" + base64.b32encode(raw).decode()
        s.run("INSERT INTO equipment_qr VALUES(?,?,?) ON CONFLICT DO NOTHING", (code,tag.item,tag.instance))
        match = s.one("SELECT code FROM equipment_qr WHERE item=? AND instance=?", (tag.item,tag.instance))
        require(match, "Не удалось выделить уникальный номер бирки", 409)
        labels.append({"code": match["code"], "title": card["title"], "inventory": card.get("inventory",""),
                       "number": (tag.instance or tag.item)[-6:].upper()})
    return labels


def payloads(plate, labels):
    if not plate.link:
        return [t["code"] for t in labels]
    scheme, _, host = base_url().partition("://")
    require(scheme in ("https", "http") and re.fullmatch(r"[A-Z0-9.:-]+", host.upper()),
            "Для QR со ссылкой нужен PUBLIC_URL без вложенного пути")
    return [scheme + "://" + host.upper() + "/Q/" + t["code"] for t in labels]


def resolve(s, code):
    require(re.fullmatch(CODE, code), "Неверный номер бирки")
    match = s.one("SELECT item,instance FROM equipment_qr WHERE code=?", (code,))
    require(match, "Бирка отсутствует в этом каталоге", 404)
    return match


@router.get("/Q/{code}", include_in_schema=False)
def phone(code: str):
    with transaction(False) as s:
        tag = resolve(s, code)
    # Just a deep link. The portal checks access after login, as for paper labels.
    return RedirectResponse(identity.equipment_route("/".join(filter(None, [tag["item"],tag["instance"]]))), 303)


@router.get(ROOT + "/resolve/{code}")
def scan(request: Request, code: str):
    with transaction() as s:
        actor = identity.actor(s, request)
        require(actor.human and actor.scope is None, "Откройте сканер портала", 403)
        match = resolve(s, code)
        check_item(s, actor, **match)
        return match


def bridge(path, **options):
    socket = os.getenv("QR_PRINT_SOCKET")
    require(socket, "Для подключения A1 выполните qr-print на сервере", 503)
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds=socket, retries=0),
                          trust_env=False, timeout=35) as client:
            method = "POST" if "content" in options else "GET"
            response = client.request(method, "http://qr" + path, **options)
            value = response.json()
            require(isinstance(value, dict), "Некорректный ответ службы печати", 502)
            if response.status_code != 200:
                raise Problem(502, str(value.get("detail") or "Служба печати недоступна")[:220])
            return value
    except (httpx.HTTPError, ValueError):
        raise Problem(503, "Служба печати не ответила. Проверьте qr-printer и Bambuddy.") from None


@router.post(ROOT + "/preview")
def preview(request: Request, plate: Plate):
    with transaction() as s:
        actor = editor(s, request)
        labels = register(s, actor, plate)
    shapes, bed = layout(plate, payloads(plate, labels))
    reply = dict(labels=labels, models=[asdict(t) for t in shapes], bed=bed)
    if permitted(actor):
        try:
            profile = bridge("/profile")
        except Problem as exc:
            reply["problem"] = exc.message
        else:
            approval = {"actor": actor.id, "session": session_id(request), "plate": plate.model_dump(),
                        "labels": labels, "profile": profile, "origin": base_url()}
            with transaction() as s:
                reply["token"] = identity.challenge(s, KIND, approval, 600)
            reply["profile"] = profile
    else:
        reply["problem"] = "Для отправки нужны вход в Bambuddy и право «Печатать QR-бирки»."
    return reply


@router.post(ROOT + "/stl", response_class=Response)
def download(request: Request, plate: Plate):
    with transaction() as s:
        labels = register(s, editor(s, request), plate)
    data = stl(*layout(plate, payloads(plate, labels)))
    return Response(data, media_type="model/stl", headers={"Content-Disposition": "attachment; filename=texgroup-qr.stl"})


def session_id(request):
    return identity.credential_digest("session", request.cookies.get("portal_session",""))


class Approval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(min_length=40, max_length=40)
    autostart: bool = Field(strict=True)


def order(s, actor, key):
    return s.one("SELECT id,quantity,created,status,file_id,run_id,detail FROM qr_orders WHERE owner=? AND id=?",
                 (actor.id,key))


@router.post(ROOT + "/jobs")
def dispatch(request: Request, data: Approval):
    require(data.autostart, "Подтвердите автозапуск в очереди")
    key = digest(data.token)[:24]
    with transaction() as s:
        actor = editor(s, request, True)
        previous = order(s,actor,key)
        if previous:
            return previous
        approved = identity.take(s, KIND, data.token)
        require(actor.id == approved["actor"] and approved["session"] == session_id(request),
                "Откройте предварительный просмотр в текущей сессии", 403)
        plate = Plate.model_validate(approved["plate"])
        require(not plate.link or approved["origin"] == base_url(), "Сменился адрес портала. Повторите проверку.", 409)
        labels = register(s, actor, plate)
        require(labels == approved["labels"], "Изменилась карточка. Повторите проверку.", 409)
        fingerprint = digest(pack(approved["plate"]))
        recent = s.one("""SELECT id FROM qr_orders WHERE owner=? AND fingerprint=? AND created>?
                          AND status NOT IN ('failed','cancelled') ORDER BY created DESC LIMIT 1""",
                       (actor.id, fingerprint, epoch()-120))
        if recent:
            return order(s, actor, recent["id"])
        count = sum(t.copies for t in plate.tags)
        s.run("""INSERT INTO qr_orders VALUES(?,?,?,?,?,'sending',NULL,NULL,'')""",
              (key,actor.id,fingerprint,epoch(),count))
        s.audit(actor.id, "qr.approve", key, {"count": count, "printer":approved["profile"]["printer"],
                "codes":[label["code"] for label in labels]})

    # Commit the one-use intent before network I/O. A lost response must never trigger a second print.
    try:
        content = stl(*layout(plate, payloads(plate, labels)))
        result = bridge("/dispatch/" + key, content=content,
                        headers={"X-QR-Profile": approved["profile"]["revision"]})
    except Problem as exc:
        result = {"status":"uncertain", "detail":exc.message}
    with transaction() as s:
        s.run("UPDATE qr_orders SET status=?,file_id=?,run_id=?,detail=? WHERE id=?",
              (result["status"],result.get("file_id"),result.get("run_id"),result.get("detail",""),key))
        s.audit(actor.id, "qr.dispatch", key, result)
        return order(s,actor,key)


@router.get(ROOT + "/jobs")
def jobs(request: Request):
    with transaction() as s:
        actor = editor(s, request, True)
        rows = s.rows("""SELECT id,quantity,created,status,file_id,run_id,detail FROM qr_orders
                         WHERE owner=? ORDER BY created DESC LIMIT 8""", (actor.id,))
    # On an interrupted request the operator can reconcile the unique STL name in Bambuddy.
    for row in rows:
        if row["status"] == "sending" and epoch() - row["created"] > 90:
            row.update(status="uncertain", detail="Проверьте файл и очередь в Bambuddy.")
    return rows


@router.get(ROOT + "/jobs/{key}")
def progress(request: Request, key: str):
    with transaction() as s:
        actor = editor(s, request, True)
        row = order(s,actor,key)
    require(row, "Партия не найдена", 404)
    if row["run_id"] and row["status"] not in {"failed","completed","cancelled","partial_failure"}:
        result = bridge("/runs/" + str(row["run_id"]))
        with transaction() as s:
            s.run("UPDATE qr_orders SET status=?,detail=? WHERE id=? AND status=?",
                  (result["status"],result.get("detail",""),key,row["status"]))
            row = order(s,actor,key)
    return row
