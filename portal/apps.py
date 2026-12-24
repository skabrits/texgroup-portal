"""Browser-only launch and revalidation for IAM-connected TeXgroup applications."""
import hashlib
import hmac
import json
from html import escape
import re
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse, HTMLResponse
from pydantic import BaseModel, Field

from . import identity, iam, registry
from .access import from_row
from .config import secret, demo
from .db import Problem, epoch, require, transaction

router = APIRouter(include_in_schema=False)


def application(s, app):
    require(iam.managed() or demo(), "Сервис отключён", 404)
    return registry.enabled_app(s, app)


def allowed(actor, app):
    return (actor.human and actor.channel == "web" and actor.scope is None
            and registry.role(app) in actor.groups)


def dashboard(actor, services, applications):
    if not (iam.managed() or demo()):
        return services
    aliases = {"fusion": {"fusion", "fusion 360", "autodesk fusion", "autodesk fusion 360"}}
    for app, entry in applications.items():
        if entry["builtin"] and not entry["origin"]:
            continue
        address = entry["origin"]
        names = aliases.get(app, {entry["name"].casefold()})
        services = [v for v in services if v["name"].strip().casefold() not in names
                    and v["url"].rstrip("/").lower() != address.lower()]
        if entry["enabled"] and allowed(actor, app):
            services.append(dict(name=entry["name"], url=registry.origin(address) + "/", icon="box", order=1))
    return services


@router.get("/auth/apps/{app}")
def launch(request: Request, app: str, state: str):
    require(re.fullmatch("[a-f0-9]{64}", state), "Недействительная сессия входа")
    with transaction() as s:
        entry = application(s, app)
        target = entry["origin"]
        try:
            actor = identity.actor(s, request, True)
        except Problem as exc:
            if exc.status != 401 or demo():
                raise
            url, challenge = identity.login_url(s, app_return=(app, state))
            response = RedirectResponse(url, 303)
            response.set_cookie("oidc_state", challenge, max_age=300, secure=True, httponly=True,
                                samesite="lax", path="/auth/callback")
            return response
        if not allowed(actor, app):
            return HTMLResponse('<meta charset="utf-8"><title>TeXgroup</title>'
                                f'<h2>Группы вашей учётной записи не дают доступ к {escape(entry["name"])}.</h2>'
                                '<p>Попросите администратора проверить роли в Центре доступа.</p>'
                                '<a href="/">Рабочий стол</a>', status_code=403)
        session = identity.credential_digest("session", request.cookies["portal_session"])
        code = identity.challenge(s, "launch:" + app, {"state": state, "session": session}, 60)
    return RedirectResponse(target + "/_texgroup/callback?" + urlencode({"code": code, "state": state}), 303)


class Exchange(BaseModel):
    code: str = Field(min_length=32, max_length=128)
    verifier: str = Field(min_length=32, max_length=128)


class Grant(BaseModel):
    grant: str = Field(min_length=32, max_length=128)


class Check(Grant):
    permission: str | None = Field(default=None, pattern=registry.CODE)
    model_config = {"extra": "forbid"}


def gateway(s, request, app):
    entry = application(s, app)
    supplied = request.headers.get("x-gateway-key", "")
    require(40 <= len(supplied) <= 256, "Неверный ключ шлюза", 403)
    if entry["builtin"]:
        key = secret(app.upper() + "_GATEWAY_KEY")
        expected = supplied
    else:
        key = s.one("SELECT key_digest FROM iam_applications WHERE slug=?", (app,))["key_digest"]
        expected = identity.credential_digest("gateway:" + app, supplied)
    require(key and hmac.compare_digest(expected.encode(), key.encode()), "Неверный ключ шлюза", 403)
    return entry


def current(s, app, entry, session):
    row = s.one("SELECT principal FROM sessions WHERE digest=? AND channel='web' AND expires>?", (session, epoch()))
    require(row, "Войдите снова", 401)
    actor = from_row(identity.fresh_person(s, row["principal"], force=not entry["builtin"]))
    identity.require_access(actor)
    require(allowed(actor, app), "Доступ отозван", 403)
    result = {"id": actor.id, "name": actor.name}
    if not entry["builtin"]:
        prefix = registry.role(app) + ":"
        result["permissions"] = [a["id"] for a in entry["actions"] if prefix + a["id"] in actor.groups]
    return result


@router.post("/internal/apps/{app}/exchange")
def exchange(request: Request, app: str, data: Exchange):
    with transaction() as s:
        entry = gateway(s, request, app)
        info = identity.take(s, "launch:" + app, data.code)
        proof = hashlib.sha256(data.verifier.encode()).hexdigest()
        require(hmac.compare_digest(info["state"], proof), "Вход открыт в другом браузере", 403)
        who = current(s, app, entry, info["session"])
        token = identity.challenge(s, "grant:" + app, {"session": info["session"]}, 43200)
        s.audit(who["id"], "app.launch", app, {})
        return {"grant": token, **who}


@router.post("/internal/apps/{app}/check")
def check(request: Request, app: str, data: Check):
    kind = "grant:" + app
    with transaction() as s:
        entry = gateway(s, request, app)
        row = s.one("SELECT payload FROM challenges WHERE digest=? AND kind=? AND expires>?",
                    (identity.credential_digest(kind, data.grant), kind, epoch()))
        require(row, "Сессия сервиса завершена", 401)
        result = current(s, app, entry, json.loads(row["payload"])["session"])
        if data.permission is not None:
            require(data.permission in result.get("permissions", []), "Действие приложения запрещено", 403)
        return result
