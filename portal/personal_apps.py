"""Personal application grants. No service credential, API key or sign-in URL is part of a model prompt."""
from collections import OrderedDict
import re
import threading
import time

import httpx
from fastapi import APIRouter, Request

from . import agent_tools as tools, apps, iam, identity, registry, workspace
from .config import cfg, demo, enabled
from .db import Problem, digest, pack, require, transaction

router = APIRouter(prefix="/api/v1/agent/apps",tags=["Помощник"])
KEYS = OrderedDict()
LOCK = threading.Lock()
KIND = "agent-bb-cancel"
READS = {"printers","queue","pipelines","library","archives","projects"}


def forget_user(user):
    with LOCK:
        for owner in list(KEYS):
            if owner[1] == user:
                del KEYS[owner]


def key_for(owner, value=None):
    with LOCK:
        now = time.monotonic()
        while KEYS and next(iter(KEYS.values()))[0] <= now:
            KEYS.popitem(last=False)
        if value is not None:
            KEYS.pop(owner,None)
            if value:
                KEYS[owner]=(now+900,value)
                while len(KEYS)>64:
                    KEYS.popitem(last=False)
        return KEYS.get(owner,(0,None))[1]


def vault(s,actor):
    service=next((item for item in cfg().services if item.name.casefold()=="vaultwarden"
                  and set(item.groups)&actor.groups),None)
    if not service:
        return None
    state=iam.load(s)
    labels=set()
    if state:
        for group in workspace.member_ids(s,actor):
            def grants(kind):
                data=state[kind]["groups"].get(group,{})
                return {c["id"] for c in data.get("collections",[])}
            for key in grants("desired") & grants("published"):
                name=state["desired"]["collections"].get(key)
                if name and name==state["published"]["collections"].get(key):
                    labels.add(name)
    return {"name":"Vaultwarden","url":str(service.url),"collections":sorted(labels)}


def directory(s,actor):
    result={}
    if iam.managed() or demo():
        for slug,app in registry.catalog(s).items():
            if app["enabled"] and apps.allowed(actor,slug):
                result[slug]={"name":app["name"],"url":registry.origin(app["origin"])+"/"}
    info=vault(s,actor)
    if info:
        result["vaultwarden"]=info
    return result


def help_text(s,actor):
    names = list(directory(s,actor))
    if not names:
        return ""
    text="Приложения IAM. app=list или одно из "+", ".join(names)+". Для Vaultwarden только коллекции IAM."
    if "bambuddy" in names and enabled("PORTAL_PERSONAL_BB"):
        text+=" Для bambuddy укажи resource="+"/".join(sorted(READS))
        if tools.capabilities(actor)["propose"]:
            text+=". Для предложения отменить ожидающее задание resource=cancel и job=номер из запроса."
    return text


def authorize(s,request,*,write=False):
    actor=tools.principal(s,request,"apps",force=True)
    caps=tools.turn_grants(actor)
    require(enabled("PORTAL_PERSONAL_BB") and apps.allowed(actor,"bambuddy"),"Bambuddy недоступен",403)
    apps.application(s,"bambuddy")
    require(not write or caps["propose"],"Поручения отключены",403)
    uuid=s.one("SELECT iam_uuid FROM principals WHERE id=?",(actor.id,))["iam_uuid"]
    require(uuid,"Нужен профиль IAM.",403)
    return tools.dialog_owner(request,actor.id,caps), uuid


def remote(uuid,key,resource,**options):
    require(key,"Подключите личный ключ через «Приложения» в помощнике.")
    try:
        with httpx.Client(transport=httpx.HTTPTransport(uds="/bb/agent.sock"),
                          base_url="http://local",trust_env=False,timeout=20) as client:
            response=client.post("/access",headers={"X-API-Key":key},
                                 json={"uuid":uuid,"resource":resource,**options})
            if response.status_code==412:
                raise Problem(422,"Администратор должен привязать пользователя IAM к номеру аккаунта Bambuddy.")
            if response.status_code in (401,403):
                raise Problem(403,"Проверьте владельца и разрешения личного ключа Bambuddy.")
            if response.status_code==409:
                raise Problem(409,"Задание изменилось. Сверьте очередь заново.")
            return response.raise_for_status().json()
    except (ValueError,httpx.HTTPError):
        raise Problem(502,"Связь с Bambuddy прервалась. Проверьте актуальное состояние в приложении.") from None


@router.get("")
def connections(request:Request):
    with transaction() as s:
        actor=tools.principal(s,request,"apps",force=True)
        services=directory(s,actor)
        owner=tools.dialog_owner(request,actor.id,tools.turn_grants(actor))
        return {"services":services,"personal":enabled("PORTAL_PERSONAL_BB") and "bambuddy" in services,
                "connected":bool(key_for(owner))}


@router.post("/key")
def connect(request:Request,body:dict):
    key=body.get("key")
    require(isinstance(key,str) and (not key or re.fullmatch(r"[!-~]{12,512}",key)),"Проверьте формат ключа.")
    with transaction() as s:
        owner,uuid=authorize(s,request)
    profile=remote(uuid,key,"me") if key else {}
    with transaction() as s:
        require((owner,uuid)==authorize(s,request),"Профиль изменился",409)
        key_for(owner,key)
        s.audit(owner[1],"agent.bambuddy.connection","bambuddy",{"enabled":bool(key)})
    return {"connected":bool(key),"username":profile.get("username","")}


def consult(request,user,caps,args):
    app=args.get("app","list").casefold()
    resource=args.get("resource","printers")
    with transaction() as s:
        actor=tools.principal(s,request,"apps",force=True)
        require(actor.id==user and tools.turn_grants(actor)==caps,"Профиль изменился",409)
        available=directory(s,actor)
        require(app=="list" or app in available,"Это приложение недоступно.",403)
        entries=available if app=="list" else {app:available[app]}
        links=list(entries.values())
        public={k:{name:v for name,v in item.items() if name!="url"} for k,item in entries.items()}
        if app!="bambuddy" or not enabled("PORTAL_PERSONAL_BB"):
            return public,{"app_links":links}
        owner,uuid=authorize(s,request,write=resource=="cancel")
    key=key_for(owner)
    if not key:
        return {},{"state":"connection","answer":"Подключите личный API-ключ Bambuddy и повторите запрос.",
                   "app_links":links}
    require(resource in READS|{"cancel"},"Уточните раздел Bambuddy.")
    rows=remote(uuid,key,"queue" if resource=="cancel" else resource)["rows"]
    with transaction() as s:
        require((owner,uuid)==authorize(s,request,write=resource=="cancel") and key_for(owner)==key,
                "Сеанс подключения изменился",409)
        s.audit(user,"agent.bambuddy.read",resource,{"count":len(rows)})
        if resource=="cancel":
            selected=next((r for r in rows if str(r.get("id"))==args.get("job")),None)
            require(selected and selected.get("status") in ("pending","queued","scheduled"),
                    "Уточните номер ожидающего задания из очереди Bambuddy.")
            token=identity.challenge(s,KIND,{"owner":list(owner),"uuid":uuid,"key":digest(key),
                                           "row":selected},180)
            return {},{"state":"external_review","app_links":links,"cancel_job":{"token":token,"row":selected}}
    query=args.get("query","").strip().casefold()
    matches=[r for r in rows if query in pack(r).casefold()]
    return {"раздел":resource,"проверено":len(rows),"доступная выборка":matches[:20]}, {"app_links":links}


@router.post("/decision")
def decision(request:Request,body:dict):
    token=body.get("token")
    require(isinstance(token,str) and len(token)==40 and type(body.get("confirm")) is bool,"Проверьте подтверждение.")
    with transaction() as s:
        owner,uuid=authorize(s,request,write=True)
        ticket=identity.take(s,KIND,token)
        key=key_for(owner)
        require(ticket["owner"]==list(owner) and ticket["uuid"]==uuid and key and ticket["key"]==digest(key),
                "Подключение изменилось. Проверьте очередь заново.",403)
        row=ticket["row"]
        s.audit(owner[1],"agent.bambuddy.confirm" if body["confirm"] else "agent.bambuddy.reject",str(row["id"]))
    # Commit token consumption before sending. An ambiguous timeout must never replay a write.
    if body["confirm"]:
        remote(uuid,key,"cancel",job=row["id"],expected=row)
        with transaction() as s:
            s.audit(owner[1],"agent.bambuddy.cancel",str(row["id"]))
    return {"confirmed":body["confirm"]}
