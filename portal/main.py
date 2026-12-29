import hashlib
import hmac
import io
import json
import os
from html import escape
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from fastapi import FastAPI, Request, Body, File, UploadFile, Query
from fastapi.responses import JSONResponse, Response, RedirectResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import account_removal, dialog_memory, personal_apps, machines, permissions, commands, events, files, iam, identity, sources, stock, telegram, wiki
from . import apps, assistant, agent, registry, access_help, access_preview, workspace, drive, transfers, form_docs, qr_print, room_keys, roster
from .access import can_read, readable, present, from_row
from .config import SOURCE_OPERATIONS, source_limits, cfg, demo, data_dir, enabled, secret, base_url, check_runtime
from .db import transaction, Problem, require, digest, uid, now, pack, epoch

app=FastAPI(title="Техгруппа физфака",version="1.37.0",docs_url=None,redoc_url=None,openapi_url="/api/v1/openapi.json",
    description="Права владельца и области программного ключа проверяются для каждой команды. Все интервалы — ISO 8601 с часовым поясом.")
STATIC=Path(__file__).with_name("static")
app.mount("/static",StaticFiles(directory=STATIC),name="static")
app.include_router(wiki.router)
app.include_router(apps.router)
app.include_router(assistant.router)
app.include_router(agent.router)
app.include_router(drive.router)
app.include_router(form_docs.router)
app.include_router(room_keys.router)
app.include_router(qr_print.router)


@app.exception_handler(Problem)
async def problem(request,exc):
    return JSONResponse({"detail":exc.message},status_code=exc.status)


@app.middleware("http")
async def guard(request,call_next):
    if request.method not in {"GET","HEAD","OPTIONS"}:
        if request.url.path.startswith(("/api/","/auth/")) and not request.headers.get("authorization"):
            if request.headers.get("origin","")!=base_url():
                return JSONResponse({"detail":"Неизвестный источник запроса"},status_code=403)
        maximum=(cfg().max_upload_mb+1)*1024**2 if request.url.path=="/api/v1/files" else 2*1024**2
        if request.url.path == "/api/v1/drive/upload":
            maximum = drive.upload_limit()
        if request.url.path in ("/api/v1/agent/ask", "/api/v1/agent/attachments"):
            maximum = 9 * 1024**2
        size=request.headers.get("content-length","")
        if size and (not size.isdigit() or int(size)>maximum):
            return JSONResponse({"detail":"Запрос слишком велик"},status_code=413)
        # Include chunked requests before multipart/JSON parsing.
        total=0
        original=request._receive
        async def bounded():
            nonlocal total
            part=await original()
            total+=len(part.get("body",b""))
            if total>maximum:
                from starlette.exceptions import HTTPException
                raise HTTPException(413,"Запрос слишком велик")
            return part
        request._receive=bounded
    response=await call_next(request)
    response.headers["X-Content-Type-Options"]="nosniff"
    # Same-origin POSTs from the account screen need a non-null Origin.
    sensitive = request.url.path.startswith("/auth/") and request.url.path != "/auth/switch"
    response.headers["Referrer-Policy"]="no-referrer" if sensitive else "same-origin"
    response.headers["Cache-Control"]="no-store" if not request.url.path.startswith("/static/") else "no-cache"
    camera = "(self)" if request.url.path in {"/", "/static/index.html"} else "()"
    response.headers["Permissions-Policy"]=f"camera={camera}, microphone=(), geolocation=()"
    if response.headers.get("content-type","").startswith("text/html"):
        response.headers["Content-Security-Policy"]=("default-src 'self'; script-src 'self' https://telegram.org; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org")
    return response


@app.get("/",include_in_schema=False)
def index():
    return FileResponse(STATIC/"index.html")


@app.get("/healthz",include_in_schema=False)
def health():
    with transaction(False) as s: s.one("SELECT name FROM schema_migrations LIMIT 1")
    return {"status":"ok"}


def set_session(response,value):
    response.set_cookie("portal_session",value,max_age=43200,httponly=True,secure=not demo(),samesite="lax",path="/")
    return response


@app.get("/auth/login", include_in_schema=False)
def login(equipment: str = "", room: str = "", page: str = ""):
    with transaction() as s:
        try:
            url, state = identity.login_url(s, equipment, room, page)
        except Problem as exc:
            if exc.status != 503:
                raise
            return RedirectResponse("/?login=unavailable", 303)
    response=RedirectResponse(url,303)
    response.set_cookie("oidc_state",state,max_age=300,secure=not demo(),httponly=True,samesite="lax",path="/auth/callback")
    return response


@app.get("/auth/switch", include_in_schema=False)
def account_screen(request: Request, equipment: str = "", room: str = "", page: str = "", denied: bool = False):
    """Works even with a stale app bundle, blocked JS, or failed OIDC discovery."""
    destination = identity.login_destination(equipment, room, page)
    path = identity.switch_url(destination)
    if request.cookies.get("portal_session"):
        content = f"""
        <p>Сначала завершите текущую сессию портала в этом браузере.</p>
        <form method="post" action="{escape(path)}">
          <button class="btn primary" type="submit">Выйти из портала и продолжить</button>
          <a class="btn" href="/">Отмена</a>
        </form>"""
    else:
        origin = escape(identity.authentik_origin())
        login_path = escape(path.replace("/auth/switch", "/auth/login", 1))
        message = ("У выбранной учётной записи нет доступа к порталу. Используйте адрес из приглашения TeXgroup."
                   if denied else "Войдите под другой учётной записью TeXgroup.")
        content = f"""
        <p>{message}</p>
        <script defer src="/static/switch.js"></script>
        <section>
          <h2>1. Завершите предыдущий вход</h2>
          <p>В новой вкладке подтвердите выход из Authentik, если потребуется.
             Это может затронуть другие приложения с единым входом.</p>
          <a class="btn" href="{origin}/flows/-/cancel/" target="_blank"
             rel="noopener noreferrer">Сбросить вход и выйти из Authentik ↗</a>
          <p class="fallback">Если сеанс ещё открыт, <a href="{origin}/flows/-/default/invalidation/"
             target="_blank" rel="noopener noreferrer">выйдите напрямую</a>.</p>
        </section>
        <section>
          <h2>2. Если входите через Mail.ru</h2>
          <p>Почта запоминает выбранный ящик отдельно. Откройте её в этом же браузере,
             нажмите на аватар и выберите адрес из приглашения, включая домен.
             Если снова открывается старый ящик, выйдите из него в Почте.</p>
          <a class="btn" href="https://e.mail.ru/inbox/" target="_blank"
             rel="noopener noreferrer">Выбрать ящик в Почте ↗</a>
        </section>
        <section>
          <h2>3. Начните новый вход</h2>
          <p>Вернитесь сюда и выберите свой сервис входа. Обновление страницы с отказом повторяет старый запрос.</p>
          <a class="btn primary" href="{login_path}">Продолжить вход</a>
        </section>"""
    return HTMLResponse(f"""<!doctype html>
    <html lang="ru"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Смена аккаунта · TeXgroup</title>
    <script src="/static/theme.js"></script>
    <link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/theme.css"></head>
    <body class="switch-screen"><main>
      <a class="switch-home" href="/">← Портал TeXgroup</a>
      <h1>Смена аккаунта</h1>{content}
    </main></body></html>""")


@app.post("/auth/switch", include_in_schema=False)
def switch_account(request: Request, equipment: str = "", room: str = "", page: str = ""):
    require(request.headers.get("origin") == base_url(), "Неизвестный источник запроса", 403)
    destination = identity.login_destination(equipment, room, page)
    with transaction() as s:
        identity.end_browser_session(s, request)
    response = RedirectResponse(identity.switch_url(destination), 303)
    response.delete_cookie("portal_session", path="/")
    response.delete_cookie("oidc_state", path="/auth/callback")
    return response


@app.get("/auth/callback",include_in_schema=False)
def callback(request: Request, code: str = "", state: str = "", error: str = ""):
    # Commit consumption before exchange. A stale callback must not clear a newer
    # login in another tab, even when a provider reuses the same browser session.
    try:
        with transaction() as s:
            info = identity.consume_login(s, state, request.cookies.get("oidc_state", ""))
            identity.end_browser_session(s, request)
    except Problem:
        return RedirectResponse("/?login=stale", 303)

    try:
        if error == "access_denied":
            raise Problem(403, "Сервис входа отказал в доступе")
        require(code and not error, "Вход отменён", 400)
        with transaction() as s:
            value, destination = identity.finish_login(s, code, info, with_destination=True)
        response = set_session(RedirectResponse(destination, 303), value)
    except Problem as exc:
        reason = {400: "cancelled", 403: "denied", 503: "unavailable"}.get(exc.status, "stale")
        if isinstance(exc, identity.InvalidLogin):
            reason = "verification"
        destination = info.get("destination", "/")
        route = destination[1:] if destination.startswith("/#/") else ""
        if reason == "denied":
            response = RedirectResponse(identity.switch_url(destination, denied=True), 303)
        else:
            response = RedirectResponse("/?login=" + reason + route, 303)
        response.delete_cookie("portal_session", path="/")
    response.delete_cookie("oidc_state",path="/auth/callback")
    return response


@app.get("/auth/demo/{persona}",include_in_schema=False)
def demo_login(persona:str, equipment:str="", room:str="", page:str=""):
    require(demo(),"Недоступно",404)
    destination = identity.login_destination(equipment, room, page)
    with transaction() as s:
        row=s.one("SELECT * FROM principals WHERE issuer='local-demo' AND subject=?",(persona,))
        require(row,"Сначала выполните seed",404)
        val=identity.session(s,row["id"])
    return set_session(RedirectResponse(destination,303),val)


class MiniInput(BaseModel):
    init_data:str


@app.post("/auth/telegram",include_in_schema=False)
def mini(body:MiniInput):
    with transaction() as s: val=identity.mini_user(s,body.init_data)
    return set_session(JSONResponse({"ok":True,"mini_session":val}),val)


@app.post("/auth/logout",include_in_schema=False)
def logout(request:Request):
    with transaction() as s:
        value=request.headers.get("x-mini-session") or request.cookies.get("portal_session","")
        s.run("DELETE FROM sessions WHERE digest=?",(identity.credential_digest("session",value),))
    resp=JSONResponse({"ok":True})
    resp.delete_cookie("portal_session",path="/")
    resp.delete_cookie("oidc_state",path="/auth/callback")
    return resp


@app.get("/api/v1/public",tags=["Вход"])
def public(request: Request):
    return {"demo":demo(),"bot_name":os.environ.get("BOT_NAME",""),"timezone":cfg().timezone,
            "has_session_cookie": bool(request.cookies.get("portal_session"))}


def onboarding_state(s, actor, request):
    if not form_docs.personal_session(actor):
        return None
    row = s.one("""SELECT o.account, o.first_session,
                          EXISTS(SELECT 1 FROM personal_bios WHERE account=? AND fields_json<>'{}') AS bio
                   FROM principals p LEFT JOIN onboarding o ON o.account=p.id WHERE p.id=?""",
                (actor.id, actor.id))
    state = "closed"
    if not row["account"]:
        state = "new"
    elif row["first_session"] and row["first_session"] == identity.credential_digest("session", request.cookies["portal_session"]):
        state = "open"
    return {"state": state, "bio": bool(row["bio"])}


@app.post("/api/v1/onboarding/{action}", tags=["Вход"])
def onboarding(request: Request, action: Literal["start", "dismiss"]):
    with transaction() as s:
        a = identity.actor(s, request)
        require(form_docs.personal_session(a), "Войдите в портал через браузер", 403)
        require(request.headers.get("x-portal-actor") == a.id, "Обновите страницу", 409)
        if action == "start":
            # Only the first dashboard visit claims the offer. QR and app sign-ins can bypass it.
            session_id = identity.credential_digest("session", request.cookies["portal_session"])
            s.run("""INSERT INTO onboarding(account,first_session) VALUES(?,?)
                     ON CONFLICT(account) DO NOTHING""", (a.id, session_id))
        else:
            s.run("""INSERT INTO onboarding(account) VALUES(?)
                     ON CONFLICT(account) DO UPDATE SET first_session=NULL""", (a.id,))
        return onboarding_state(s, a, request)


@app.get("/api/v1/forms/roster", tags=["Команда"], summary="Состав команды, контакты, группы и действующие доступы")
def team_roster(request: Request, edit: bool = False):
    with transaction() as s:
        actor = identity.actor(s, request, force=True)
        require(actor.roster_reader, "Нужно право «Просмотр состава»", 403)
        require(not edit or actor.chief, "Редактировать анкеты может глава техгруппы", 403)
        people = roster.listing(s, edit=edit)
        s.audit(actor.id, "roster.read", "team", {"count": len(people)})
        result = {"people": people}
        if edit:
            result["labels"] = form_docs.categories(s)
        return result


@app.get("/api/v1/me",tags=["Вход"])
def me(request:Request):
    with transaction() as s:
        a=identity.actor(s,request)
        config=cfg()
        services=[v.model_dump() for v in sorted(config.services,key=lambda v:v.order) if not v.groups or a.groups & set(v.groups)]
        applications = registry.catalog(s)
        services = apps.dashboard(a, services, applications)
        titles = iam.roles(applications)
        return {**workspace.options(s, a), "id":a.id,"name":a.name,"iam_admin":iam.is_admin(a),"groups":sorted(g for g in a.groups if not g.startswith(permissions.LIMIT)),"directions":sorted(a.directions()),"permissions":sorted(a.operations()),
            "actions":sorted(a.actions()),
            "iam_access":iam.is_admin(a) or bool(iam.delegation(a)),
            "onboarding": onboarding_state(s, a, request),
            "wiki":wiki.spaces(a), "agent":agent.profile(a), "agent_context":assistant.local_context(),
            "resources":sorted(k for k in permissions.RESOURCE_KINDS if a.allows_kind(k)),
            "registries":{"warehouse":a.stock,"finance":a.finance,"integrations":a.integrations,"team":a.team,
                          "room_keys":room_keys.available(a),"key_manager":a.key_manager,
                          "roster":a.roster_reader,
                          "bio":form_docs.personal_session(a),"team_bios":form_docs.personal_session(a) and a.chief},
            "decisions":{op.split(".")[1]:sorted(a.directions("decisions", op)) for op in permissions.DECISIONS} if a.trusted else {},
            "access_help": access_help.personal(a, titles, applications),
            "portal_roles": [title for key, title in titles.items() if key in a.groups] if iam.managed() or demo() else None,
            "reply_directions":sorted(a.directions("replies")) if a.trusted else [],
            "decision_directions":sorted(a.directions("decisions")) if a.trusted else [],
            "services":services,"timezone":config.timezone,"demo":demo(),"telegram_id":a.telegram_id,
            "public_url":base_url(), "qr_print":qr_print.permitted(a),
            "telegram_enabled":enabled("TELEGRAM_ENABLED") or demo(),
            "telegram_chats":telegram.chat_options(a),
            "config":{"source_operations":SOURCE_OPERATIONS,"new_source_operations":sorted(source_limits("")),"owner_categories":[k for k,v in config.categories.items() if v.approval=="owner"],"directions":{k:v.name for k,v in config.directions.items()},"categories":{k:v.name for k,v in config.categories.items()}}}


@app.get("/api/v1/buildings", tags=["Помещения"])
def buildings(request: Request):
    with transaction() as s:
        return transfers.directory(s, identity.actor(s, request))


@app.post("/api/v1/buildings", tags=["Помещения"])
def add_building(request: Request, title: Annotated[str, Body(embed=True, max_length=100)]):
    with transaction() as s:
        return {"title":transfers.register(s, identity.actor(s, request, True), title)}


class OrderDraft(BaseModel):
    refs: list[str]
    target: str = ""


@app.post("/api/v1/stock/order-draft", tags=["Склад"])
def order_draft(request: Request, data: OrderDraft):
    with transaction() as s:
        actor = identity.actor(s, request, True)
        rows = transfers.draft_rows(s, actor, data.refs, data.target)
    return Response(transfers.order_file(rows, actor.name if data.target else "_____________________"),
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    headers={"Content-Disposition":"attachment; filename=order-draft.docx"})


@app.post("/api/v1/task-directions", tags=["Центр доступа"])
def task_direction(request: Request, data: dict):
    with transaction() as s:
        return workspace.save_direction(s, identity.actor(s, request, True), data)


class IAMCommand(BaseModel):
    key: str
    revision: int
    action: str
    data: dict


@app.get("/api/v1/iam", tags=["Центр доступа"])
def iam_directory(request: Request):
    with transaction() as s:
        actor = identity.actor(s, request, True)
        require(iam.is_admin(actor) or iam.delegation(actor), "Требуется доступ к центру", 403)
        directory = iam.view(s, actor)
        if iam.is_admin(actor):
            directory["services"] = machines.directory(s)
            directory["removals"] = {row["person"]: row for row in s.rows(
                "SELECT person,phase,error FROM iam_removals")}
        return directory


class RemovalRequest(BaseModel):
    id: str


class RemovalConfirmation(RemovalRequest):
    plan: str
    email: str


@app.post("/api/v1/iam/removals/preview", include_in_schema=False)
def removal_preview(request: Request, body: RemovalRequest):
    with transaction() as s:
        actor = identity.actor(s, request, True)
        return account_removal.preview(s, actor, body.id, identity.issuer())[0]


@app.post("/api/v1/iam/removals/confirm", status_code=202, include_in_schema=False)
def removal_confirm(request: Request, body: RemovalConfirmation):
    with transaction() as s:
        actor = identity.actor(s, request, True)
        result = account_removal.confirm(s, actor, body.id, identity.issuer(), body.plan, body.email)
    user = result.pop("local", None)
    if user:
        dialog_memory.forget_user(user)
        personal_apps.forget_user(user)
    return result


@app.post("/api/v1/iam/effective", tags=["Центр доступа"], openapi_extra={"x-agent-read": True})
def iam_effective(request: Request, selection: access_preview.Selection):
    """Рассчитать вклад ролей одной группы в права участника до сохранения."""
    with transaction() as s:
        return access_preview.evaluate(s, identity.actor(s, request), selection)


@app.post("/api/v1/iam/commands", tags=["Центр доступа"], status_code=202,
          openapi_extra={"x-agent-table":{
              "action":"membership", "relation":"groups", "person":"id", "summary":"Добавить участников в группы IAM с сохранением текущих групп",
              "fields":{"id":"email или ФИО", "groups":"названия групп или несколько столбцов отметок через запятую"}},
              "x-agent-actions": {
              **{action:sorted(fields) for action,fields in iam.COMMAND_FIELDS.items()},
              "groups.create":["entries"],"service.save":["id","version","name","groups","enabled"]}})
def iam_command(request: Request, body: IAMCommand):
    with transaction() as s:
        actor = identity.actor(s, request, True)
        if body.action.startswith("application."):
            return registry.submit(s, actor, body.action, body.data, body.revision, body.key)
        if body.action.startswith("service."):
            return machines.submit(s, actor, body.action, body.data, body.revision, body.key)
        return iam.submit(s, actor, body.action, body.data, body.revision, body.key)


@app.get("/api/v1/people",tags=["Задачи"])
def people(request:Request):
    with transaction() as s:
        a=identity.actor(s,request)
        require(a.team and a.scope is None,"Требуется членство в команде",403)
        return [{"id":r["id"],"name":r["name"]} for r in s.rows("SELECT * FROM principals WHERE active=1") if from_row(r).team]


@app.get("/api/v1/people/{purpose}",tags=["Заявки"])
def candidates(purpose:str, request:Request):
    with transaction() as s:
        a=identity.actor(s,request)
        require(a.scope is None and purpose in {"readers", "owners"}, "Выбор недоступен", 403)
        a.operation("request.create" if purpose=="readers" else "equipment.save")
        people = [from_row(row) for row in s.rows("SELECT * FROM principals WHERE active=1 ORDER BY name")]
        return [{"id":p.id, "name":p.name} for p in people if p.human and (purpose=="owners" or p.team)]


@app.get("/api/v1/calendar",tags=["Календарь"])
def calendar(request:Request,start:str|None=None,end:str|None=None,layers:str|None=None):
    t=datetime.now(timezone.utc)
    with transaction() as s:
        a=identity.actor(s,request)
        return events.calendar(s,a,start or (t-timedelta(days=31)).isoformat(),end or (t+timedelta(days=366)).isoformat(),
            set(layers.split(",")) if layers is not None else None)


@app.get("/api/v1/requests/{ident}/history",tags=["Заявки"])
def history(ident:str,request:Request):
    with transaction() as s:
        a=identity.actor(s,request); r=readable(s,a,ident,"requests")
        return [{"version":h["version"],"at":h["at"],"actor":h["actor"],"data":present(s,a,json.loads(h["data_json"]))}
            for h in s.rows("SELECT * FROM history WHERE target=? ORDER BY version",(r["id"],))
            if can_read(s,a,json.loads(h["data_json"]))]


@app.get("/api/v1/records/{ident}/audit",tags=["Журнал"])
def audit(ident:str,request:Request):
    with transaction() as s:
        a=identity.actor(s,request); r=readable(s,a,ident)
        return [{"at":v["at"],"actor":v["actor"],"action":v["action"]} for v in s.rows("SELECT * FROM audit WHERE target=? ORDER BY at,id",(ident,))]


@app.get("/api/v1/files/{ident}/download",tags=["Вложения"])
def download(ident:str,request:Request):
    from adapters import attachments
    with transaction() as s: r=readable(s,identity.actor(s,request),ident,"files")
    return Response(attachments.get(r["storage_key"]),media_type=r["mime"],headers={"Content-Disposition":"attachment; filename*=UTF-8''"+quote(r["title"],safe="")})


@app.get("/api/v1/documents/{ident}/export",tags=["Документы"])
def export(ident:str,request:Request):
    from docx import Document
    with transaction() as s: r=readable(s,identity.actor(s,request),ident,"documents")
    doc=Document(); doc.add_heading(r["title"],level=1)
    for line in r["text"].splitlines(): doc.add_paragraph(line)
    content=io.BytesIO(); doc.save(content)
    return Response(content.getvalue(),media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition":"attachment; filename*=UTF-8''"+quote(r["title"]+".docx",safe="")})


@app.post("/api/v1/files",tags=["Вложения"])
def upload(request:Request,kind:str,id:str,file:UploadFile=File(...)):
    with transaction() as s:
        a=identity.actor(s,request,True)
        return files.upload(s,a,kind,id,file.filename,file.file.read(cfg().max_upload_mb*1024**2+1))


@app.post("/api/v1/sources/{ident}/code",tags=["Источники"])
def source_code(ident:str,request:Request,file:UploadFile=File(...)):
    with transaction() as s:
        a=identity.actor(s,request,True)
        a.operation("source.code")
        src=readable(s,a,ident,"sources")
        sources.permit(src,"source.code")
        require(src["adapter"]=="python" and (file.filename or "").endswith(".py"),"Ожидается файл Python")
        data=file.file.read(262145)
        require(0<len(data)<=262144,"Максимальный размер кода 256 КиБ",413)
        try:
            import ast
            tree=ast.parse(data.decode("utf-8"))
            require(any(isinstance(fn,ast.FunctionDef) and fn.name=="pull" for fn in tree.body),"Требуется функция pull")
        except (UnicodeError,SyntaxError,ValueError,RecursionError): raise Problem(422,"Некорректный модуль Python") from None
        sha=hashlib.sha256(data).hexdigest()
        folder=data_dir()/"code"; folder.mkdir(parents=True,exist_ok=True)
        path=folder/sha
        if not path.exists():
            temp=folder/uid()
            temp.write_bytes(data); os.replace(temp,path)
        s.update(src,pending_code=sha)
        s.audit(a.id,"source.code",ident,{"sha256":sha})
        return {"id":ident,"sha256":sha,"status":"pending"}


@app.get("/api/v1/telegram/finance-recipients", tags=["Telegram"])
def finance_recipients(request: Request):
    from .work import finance_recipient
    with transaction() as s:
        actor = identity.actor(s, request, True)
        actor.operation("compensation.send")
        require(actor.human and not actor.scope and actor.group_allows("files"), "Нет доступа к чекам", 403)
        users = s.rows("SELECT id FROM principals WHERE telegram_id IS NOT NULL ORDER BY name,id")
        return [{"id": target.id, "name": target.name} for entry in users
                if (target := finance_recipient(s, entry["id"]))]


@app.post("/api/v1/telegram/chats/{chat_id}/invite", tags=["Telegram"])
def chat_invitation(chat_id: str, request: Request):
    from . import delivery
    with transaction() as s:
        actor = identity.actor(s, request, True)
        require(any(row["id"] == chat_id for row in telegram.chat_options(actor)),
                "Проверьте привязку Telegram и доступ к группе", 403)
    try:
        link = delivery.invite_link(chat_id)
    except (delivery.Uncertain, delivery.Retry, delivery.Disabled, OSError, ValueError) as exc:
        raise Problem(503, "Проверьте доступность бота. Ссылку можно запросить ещё раз.") from exc
    return {"url": link, "expires_in": 3600}


@app.post("/hooks/telegram",tags=["Вебхуки"])
def tg_hook(request:Request,update:dict=Body(...)):
    require(os.getenv("TELEGRAM_UPDATES", "webhook") == "webhook", "Приём webhook выключен", 404)
    key=secret("TELEGRAM_WEBHOOK_SECRET")
    require((enabled("TELEGRAM_ENABLED") or demo()) and key and hmac.compare_digest(key,request.headers.get("x-telegram-bot-api-secret-token","")),"Недействительный webhook",403)
    with transaction() as s: return telegram.process(s,update)


@app.post("/hooks/sources/{ident}",tags=["Вебхуки"])
async def inbound(ident:str,request:Request):
    raw=await request.body()
    with transaction() as s: return sources.incoming(s,ident,request.headers,raw)


@app.get("/api/v1/events/{ident}/state",tags=["Автоматизация"])
def event_state(ident:str,request:Request):
    """Актуальные резервы и выдачи, открытые задачи, документы, закупки и версии к рассмотрению в пределах доступа."""
    from .state import overview
    with transaction() as s:
        return overview(s,identity.actor(s,request),ident)


@app.get("/api/v1/changes",tags=["Автоматизация"])
def changes(request:Request,after:int=Query(0,ge=0),limit:int=Query(100,ge=1,le=500),kind:str="",project:str=""):
    """Изменения в порядке фиксации. Продолжайте с next_cursor, в том числе после пустой страницы."""
    from .changes import feed
    require(not kind or kind in commands.KINDS-{"jobs","tokens"},"Неизвестный реестр")
    with transaction() as s:
        return feed(s,identity.actor(s,request),after,limit,kind,project)


def retrieve_list(s,a,kind,project):
    require(kind in commands.KINDS,"Раздел не найден",404)
    require(a.allows_kind(kind),"Раздел вне области ключа",403)
    if kind=="tokens":
        return [{**{k:v for k,v in r.items() if k not in {"digest","scopes"}},"title":r["name"],**json.loads(r["scopes"])}
            for r in s.rows("SELECT id,name,created,scopes FROM tokens WHERE owner=?",(a.id,))]
    if kind=="jobs":
        require(a.integrations,"Требуются права администратора интеграций",403)
        return [{**r,"title":r["kind"]} for r in s.rows("SELECT id,kind,status,attempts,error,next_at FROM outbox ORDER BY next_at DESC,id LIMIT 500")]
    values=s.all(kind,project)
    if kind == "equipment":
        by_item = defaultdict(list)
        for booking in s.all("bookings"):
            if booking["status"] in stock.ACTIVE:
                by_item[booking["item"]].append(booking)
        result = [present(s, a, stock.summary(s, row, by_item[row["id"]], actor=a)) for row in values if can_read(s, a, row)]
    else:
        result = [present(s, a, row) for row in values if can_read(s, a, row)]
    if kind == "bookings" and project is not None:
        result = [record for record in result if record.get("project") == project]
    if kind not in {"external","sources"} and project is None:
        for r in s.all("external"):
            if r["status"]=="active" and sources.ENTITY_KIND.get(r["entity"])==kind and can_read(s,a,r):
                result.append(present(s,a,r))
    return result


def make_list(kind):
    def list_kind(request:Request,project:str|None=None,q:str="",status:str="",direction:str="",item:str=""):
        with transaction() as s:
            a=identity.actor(s,request)
            rows=retrieve_list(s,a,kind,project)
            if item and kind in {"bookings", "movements"}:
                rows = [r for r in rows if r.get("item") == item]
            if q and kind == "equipment":
                rows = stock.search(s, a, rows, q)
                q = ""
            return [r for r in rows if (not status or r.get("status")==status) and (not direction or direction in r.get("directions",[]))
                and (not q or q.casefold() in (r.get("title","")+" "+r.get("description","")).casefold())]
    return list_kind


for _kind in sorted(commands.KINDS):
    app.add_api_route("/api/v1/"+_kind,make_list(_kind),methods=["GET"],tags=["Реестры"],operation_id="list_"+_kind)


@app.get("/api/v1/{kind}/{ident}",tags=["Реестры"])
def detail(kind:str,ident:str,request:Request):
    require(kind in commands.KINDS,"Раздел не найден",404)
    with transaction() as s:
        a=identity.actor(s,request)
        r=readable(s,a,ident)
        require(r["kind"]==kind or r["kind"]=="external" and sources.ENTITY_KIND.get(r["entity"])==kind and a.allows_kind(kind),"Запись не найдена",404)
        return present(s,a,stock.summary(s,r,actor=a) if r["kind"]=="equipment" else r)


def make_command(action):
    def call(request:Request,p:dict=Body(default={})):
        with transaction() as s:
            a=identity.actor(s,request,True)
            key=request.headers.get("idempotency-key")
            safe_key=bool(key and action not in {"token.create","telegram.link"})
            if safe_key:
                require(len(key)<=120,"Слишком длинный ключ повтора")
                reference=a.id+":"+a.channel+":"+((a.scope["token_id"]+":") if a.scope else "")+key
                fp=digest(json.dumps([action,p],ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False))
                old=s.one("SELECT result FROM receipts WHERE domain='api' AND reference=?",(reference,))
                if not old and a.scope:
                    # v1.0 used an owner-wide namespace. Avoid executing a previous write twice on upgrade.
                    old=s.one("SELECT result FROM receipts WHERE domain='api' AND reference=?",(a.id+":api:"+key,))
                if old:
                    entry=json.loads(old["result"])
                    require(entry["hash"] in {fp,digest(pack([action,p]))},"Ключ уже использован для иной команды",409)
                    effective=entry["action"]
                    a.operation(effective)
                    require(a.allows_kind(commands.ACTIONS[effective]),"Ключ вне области",403)
                    commands.check_payload(a, effective, p)
                    if effective=="request.decide":
                        row=readable(s,a,entry["result_id"],"requests")
                        require(set(row["directions"]) <= a.directions("decisions", "request."+p["decision"]),
                                "Право решения отозвано",403)
                    if entry.get("result_id"):
                        return present(s,a,readable(s,a,entry["result_id"]))
                    return entry["body"]
            try: result=commands.execute(s,a,action,p)
            except (KeyError,TypeError,AttributeError,ValueError,OverflowError) as exc:
                raise Problem(422,"Некорректные поля команды ("+type(exc).__name__+")") from None
            if safe_key:
                effective="message.reply" if action=="message.send" and result.get("as_team") else action
                raw={"hash":fp,"action":effective,"body":None if result.get("kind") else result,"result_id":result.get("id") if result.get("kind") else None}
                s.run("INSERT INTO receipts VALUES('api',?,?)",(reference,pack(raw)))
            return result
    return call


for _action in sorted(commands.ACTIONS):
    app.add_api_route("/api/v1/commands/"+_action,make_command(_action),methods=["POST"],tags=[_action.split(".")[0]],
        operation_id=_action.replace(".","_"))


@app.get("/api/v1/docs",include_in_schema=False)
@app.get("/docs",include_in_schema=False)
def docs():
    return FileResponse(STATIC/"api.html")


from .api_schema import install as install_openapi
install_openapi(app,commands.ACTIONS)
