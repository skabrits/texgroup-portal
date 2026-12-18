import hashlib
import hmac
import io
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated
from urllib.parse import quote
from fastapi import FastAPI, Request, Body, File, UploadFile, Query
from fastapi.responses import JSONResponse, Response, RedirectResponse, FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from . import commands, events, files, identity, sources, stock, telegram
from .access import can_read, readable, present, from_row
from .config import cfg, demo, data_dir, enabled, secret, base_url, check_runtime
from .db import transaction, Problem, require, digest, uid, now, pack, epoch

app=FastAPI(title="Техгруппа физфака",version="1.1.0",docs_url=None,redoc_url=None,openapi_url="/api/v1/openapi.json",
    description="Права владельца и области программного ключа проверяются для каждой команды. Все интервалы — ISO 8601 с часовым поясом.")
STATIC=Path(__file__).with_name("static")
app.mount("/static",StaticFiles(directory=STATIC),name="static")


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
    response.headers["Referrer-Policy"]="same-origin"
    response.headers["Cache-Control"]="no-store" if not request.url.path.startswith("/static/") else "no-cache"
    response.headers["Permissions-Policy"]="camera=(), microphone=(), geolocation=()"
    if response.headers.get("content-type","").startswith("text/html"):
        response.headers["Content-Security-Policy"]=("default-src 'self'; script-src 'self' https://telegram.org; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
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


@app.get("/auth/login",include_in_schema=False)
def login():
    with transaction() as s: url,state=identity.login_url(s)
    response=RedirectResponse(url,303)
    response.set_cookie("oidc_state",state,max_age=300,secure=not demo(),httponly=True,samesite="lax",path="/auth/callback")
    return response


@app.get("/auth/callback",include_in_schema=False)
def callback(request:Request,code:str,state:str):
    with transaction() as s: value=identity.callback(s,code,state,request.cookies.get("oidc_state",""))
    response=set_session(RedirectResponse("/",303),value)
    response.delete_cookie("oidc_state",path="/auth/callback")
    return response


@app.get("/auth/demo/{persona}",include_in_schema=False)
def demo_login(persona:str):
    require(demo(),"Недоступно",404)
    with transaction() as s:
        row=s.one("SELECT * FROM principals WHERE issuer='local-demo' AND subject=?",(persona,))
        require(row,"Сначала выполните seed",404)
        val=identity.session(s,row["id"])
    return set_session(RedirectResponse("/",303),val)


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
    return resp


@app.get("/api/v1/public",tags=["Вход"])
def public():
    return {"demo":demo(),"bot_name":os.environ.get("BOT_NAME",""),"timezone":cfg().timezone}


@app.get("/api/v1/me",tags=["Вход"])
def me(request:Request):
    with transaction() as s:
        a=identity.actor(s,request)
        config=cfg()
        services=[v.model_dump() for v in sorted(config.services,key=lambda v:v.order) if not v.groups or a.groups & set(v.groups)]
        return {"id":a.id,"name":a.name,"groups":sorted(a.groups),"directions":sorted(a.directions()),"permissions":sorted(a.operations()),
            "reply_directions":sorted(a.directions("replies")) if a.trusted else [],
            "decision_directions":sorted(a.directions("decisions")) if a.trusted else [],
            "services":services,"timezone":config.timezone,"demo":demo(),"telegram_id":a.telegram_id,
            "config":{"directions":{k:v.name for k,v in config.directions.items()},"categories":{k:v.name for k,v in config.categories.items()}}}


@app.get("/api/v1/people",tags=["Задачи"])
def people(request:Request):
    with transaction() as s:
        a=identity.actor(s,request)
        require(a.team and a.scope is None,"Требуется членство в команде",403)
        return [{"id":r["id"],"name":r["name"]} for r in s.rows("SELECT * FROM principals WHERE active=1") if from_row(r).team]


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


@app.post("/hooks/telegram",tags=["Вебхуки"])
def tg_hook(request:Request,update:dict=Body(...)):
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
    result=[present(s,a,stock.summary(s,r) if kind=="equipment" else r) for r in values if can_read(s,a,r)]
    if kind not in {"external","sources"} and project is None:
        for r in s.all("external"):
            if r["status"]=="active" and sources.ENTITY_KIND.get(r["entity"])==kind and can_read(s,a,r):
                result.append(present(s,a,r))
    return result


def make_list(kind):
    def list_kind(request:Request,project:str|None=None,q:str="",status:str="",direction:str=""):
        with transaction() as s:
            a=identity.actor(s,request)
            rows=retrieve_list(s,a,kind,project)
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
        return present(s,a,stock.summary(s,r) if r["kind"]=="equipment" else r)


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
