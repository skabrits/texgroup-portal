import hashlib
import base64
import binascii
import hmac
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from adapters import demo as demo_adapter, calendar_feed
from .access import readable, source_access
from .config import cfg, data_dir, demo, enabled, ROOT, secret, source_limits, source_operations
from .db import require, uid, now, epoch, pack, Problem
from .fields import directions, name, short, stamp

ENTITY_KIND={"equipment":"equipment","stock":"movements","room":"rooms","calendar":"calendar","event":"events",
    "request":"requests","task":"tasks","purchase":"purchases","document":"documents","message":"messages"}
ALLOWED={
    "equipment":{"title","description","category","unit","inventory","condition","location","links"},
    "room":{"title","description","location","capacity"},
    "stock":{"title","description","quantity","unit","location","item_ref"},
    "calendar":{"title","start","end","all_day","private","uid","recurrence_id","description","location","transparent"},
    "event":{"title","start","end","description","location","private"},
    "request":{"title","description","state","event_ref"},
    "task":{"title","description","state","start","end","event_ref","assignee_ref"},
    "purchase":{"title","description","amount","currency","date","event_ref"},
    "document":{"title","description","text","event_ref"},
    "message":{"title","text","direction","event_ref","description"}}


class Envelope(BaseModel):
    model_config=ConfigDict(extra="forbid")
    entity: str
    external_id: str = Field(min_length=1,max_length=512)
    version: str|int
    data: dict = {}
    deleted: bool=False
    url: str=""
    owner_ref: str = Field(default="",max_length=256)
    attachments: list[dict] = Field(default_factory=list,max_length=12)


class Batch(BaseModel):
    model_config=ConfigDict(extra="forbid")
    records: list[Envelope]=Field(max_length=20000)
    cursor: str|None=Field(default=None,max_length=65536)
    complete: bool=False


def declared(s):
    for key,entry in cfg().sources.items():
        if not s.get(key,required=False):
            s.put("sources",dict(adapter=entry.adapter or "ics",entities=entry.entities,visibility=entry.visibility,room=entry.room,
                impact=entry.impact,url=entry.url,interval_minutes=entry.interval_minutes,slot=entry.slot,
                config={},cursor=None,last_success=None,last_error="",active_code="",pending_code=""),
                key=key,owner=entry.owner,title=entry.title or key,directions=entry.directions)


def permit(src, op):
    require(op in source_operations(src), "Операция отключена для этого источника", 403)


def check_job(s, src, job):
    body = json.loads(job["body"])
    if job["dedupe"].startswith("hook:"):
        op = "hook.sync"
    elif job["dedupe"].startswith("schedule:"):
        op = "source.scheduled"
        require(src.get("interval_minutes"), "Расписание отключено", 403)
    else:
        op = "source.sync"
    permit(src, op)
    if body.get("actor"):
        from .identity import job_actor
        actor = job_actor(s, body, op)
        readable(s, actor, src["id"], "sources")


def save(s,a,p):
    row=readable(s,a,p["id"],"sources") if p.get("id") else {}
    v={**row,**p}
    key=row.get("id") or uid()
    entry=cfg().sources.get(key)
    adapter=v.get("adapter","demo")
    require(adapter in {"demo","ics","caldav","python"},"Неизвестный тип адаптера")
    entities=v.get("entities") or (["calendar"] if adapter in {"ics","caldav"} else ["equipment","calendar"])
    require(isinstance(entities,list) and set(entities)<=ENTITY_KIND.keys(),"Неизвестный тип импорта")
    visibility=v.get("visibility","team")
    impact=v.get("impact","info")
    require(visibility in {"public","team","private"} and impact in {"info","warn","block"},"Неверная видимость или режим")
    room=v.get("room") or ""
    if room: s.get(room,"rooms")
    require(impact!="block" or room,"Для блокировки задайте помещение")
    url=v.get("url","")
    if url:
        fixed=entry and url==entry.url and (url.startswith("https://") or adapter=="python" and url.startswith("source://"))
        shared=adapter in {"ics","caldav"} and url in cfg().calendar_urls and url.startswith("https://")
        require(fixed or shared,"Внешний адрес должен совпасть с разрешённым URL в YAML")
    slot=v.get("slot","")
    if slot:
        require(entry and slot==entry.slot and slot in cfg().runner_slots and sum(1 for x in cfg().sources.values() if x.slot==slot)==1,
            "Закрепите отдельный слот источника в YAML")
    interval=v.get("interval_minutes",0)
    require(type(interval) is int and 0<=interval<=525600,"Некорректный интервал обновления")
    dirs=directions(v.get("directions",[]))
    if entry:
        require(set(entities)<=set(entry.entities) and (not entry.directions or set(dirs)<=set(entry.directions) and dirs),
            "Превышена область разрешений источника",403)
    limits = source_limits(key)
    selected = p.get("operations", sorted(limits.intersection(row.get("operations", limits))))
    require(isinstance(selected, list) and all(isinstance(op, str) and op in limits for op in selected),
            "Операция вне разрешений источника", 403)
    require(not interval or "source.scheduled" in selected, "Включите обновление по расписанию либо укажите 0 минут")
    values=dict(adapter=adapter,entities=entities,operations=sorted(set(selected)),visibility=visibility,room=room,impact=impact,url=url,
        interval_minutes=interval,slot=slot,cursor=None,
        config=v.get("config",{}),last_success=row.get("last_success"),last_error="",active_code=row.get("active_code",""),pending_code=row.get("pending_code",""))
    require(isinstance(values["config"],dict) and len(pack(values["config"]).encode())<=262144
            and (adapter=="python" or set(values["config"])<={"timezone","day","content","window_start","window_end"}),
            "Недопустимые параметры адаптера")
    if "content" in values["config"]:
        require(isinstance(values["config"]["content"],str) and len(values["config"]["content"])<=262144,"Слишком большой календарь")
    meta=dict(title=name(v.get("title")),directions=dirs)
    return s.update(row,**values,**meta) if row else s.put("sources",values,owner=a.id,key=key,**meta)


def fetch_for(src):
    entry=cfg().sources.get(src["id"])
    def fetch(method,url,*,headers=None,body=None):
        fixed=entry and entry.url==url
        shared=src.get("adapter") in {"ics","caldav"} and url in cfg().calendar_urls
        require((fixed or shared) and url==src.get("url") and url.startswith("https://") and method in {"GET","REPORT"},"Маршрут источника не разрешён",403)
        token=secret(entry.secret_ref) if fixed and entry.secret_ref else ""
        opts={"headers":dict(headers or {}),"content":body,"timeout":12,"follow_redirects":False}
        if token:
            if entry.username: opts["auth"]=(entry.username,token)
            else: opts["headers"]["Authorization"]="Bearer "+token
        with httpx.stream(method,url,**opts) as resp:
            resp.raise_for_status()
            parts=bytearray()
            for chunk in resp.iter_bytes():
                parts.extend(chunk)
                require(len(parts)<=8*1024*1024,"Ответ источника слишком велик")
            return bytes(parts)
    return fetch


def load_batch(src,full=False):
    params=dict(src.get("config",{}))
    now_dt=datetime.now(timezone.utc)
    params.setdefault("window_start",(now_dt-timedelta(days=31)).date().isoformat())
    params.setdefault("window_end",(now_dt+timedelta(days=cfg().calendar_window_days)).date().isoformat())
    params.update(kind=src["adapter"],timezone=params.get("timezone",cfg().timezone))
    if src.get("url"): params["url"]=src["url"]
    cursor=None if full else src.get("cursor")
    fn=fetch_for(src)
    if src["adapter"]=="python":
        entry=cfg().sources.get(src["id"])
        require(entry and entry.slot==src.get("slot") and entry.slot in cfg().runner_slots and set(src["entities"])<=set(entry.entities),"Разрешение на слот или сущности источника отозвано",403)
        require(enabled("RUNNER_ENABLED") and src.get("active_code") and src.get("slot"),"Изолированный исполнитель не настроен",503)
        from runner.client import run
        return run(Path(os.environ.get("RUNNER_DIR",str(data_dir()/"runner")))/src["slot"],
            (data_dir()/"code"/src["active_code"]).read_bytes(),params,cursor,timeout=75)
    if src["adapter"]=="demo": return demo_adapter.pull(params,cursor,fn)
    return calendar_feed.pull(params,cursor,fn)


def checked(src,batch):
    entry=cfg().sources.get(src["id"])
    if entry:
        require(set(src["entities"])<=set(entry.entities) and (not entry.directions or bool(src["directions"]) and set(src["directions"])<=set(entry.directions)),"Область источника отозвана",403)
    try: result=Batch.model_validate(batch)
    except ValidationError: raise Problem(422,"Пакет не соответствует API адаптера v1") from None
    unique=set()
    for row in result.records:
        require(row.entity in src["entities"],"Сущность вне области источника",403)
        key=row.entity,row.external_id
        require(key not in unique,"Повтор внешнего ID в пакете")
        unique.add(key)
        require(len(str(row.version))<=256 and (not row.url or urlsplit(row.url).scheme=="https"),"Некорректные метаданные записи")
        require(set(row.data)<=ALLOWED[row.entity],"Неизвестное поле внешней записи")
        if row.deleted: continue
        name(row.data.get("title"))
        for field,value in row.data.items():
            if field in {"private","all_day","transparent"}:
                require(isinstance(value,bool),"Неверное логическое значение")
            elif field in {"start","end"}:
                row.data[field]=stamp(value)
            elif field=="links":
                from .fields import urls
                urls(value)
            elif field in {"amount","quantity","capacity"}:
                from .fields import number
                require(number(value,positive=False)>=0,"Ожидается неотрицательное число")
            else: short(value,100000 if field=="text" else 12000)
        if row.entity in {"calendar","event"}:
            require(row.data.get("start") and row.data.get("end") and row.data["start"]<=row.data["end"],"Некорректный интервал источника")
        if row.entity=="message" and row.data.get("direction"):
            require(row.data["direction"] in src["directions"],"Направление вне области источника",403)
        for file in row.attachments:
            require(set(file)=={"name","base64"} and isinstance(file["base64"],str) and len(file["base64"])<=2*1024*1024,"Некорректное вложение источника")
            name(file["name"],"Имя файла",180)
            require(file["name"]==Path(file["name"]).name and all(ord(c)>=32 for c in file["name"]),"Недопустимое имя файла")
            from .files import check_type
            try: content=base64.b64decode(file["base64"],validate=True)
            except (ValueError,binascii.Error): raise Problem(422,"Некорректное кодирование вложения") from None
            check_type(file["name"],content)
    return result


def attach_external(s,src,row,files):
    from adapters import attachments
    from .files import check_type
    existing={f["id"]:f for f in s.all("files") if f["parent"]==row["id"]}
    retained=[]
    for file in files:
        data=base64.b64decode(file["base64"],validate=True)
        key=hashlib.sha256(data).hexdigest()
        old=next((f for f in existing.values() if f["storage_key"]==key and f["title"]==file["name"]),None)
        if old: retained.append(old["id"]); continue
        attachments.put(key,data)
        r=s.put("files",dict(parent=row["id"],parent_kind="external",storage_key=key,size=len(data),mime=check_type(file["name"],data)),
            directions=src["directions"],source=src["id"],owner=row["owner"],title=file["name"])
        retained.append(r["id"])
    for key,entry in existing.items():
        if key not in retained:
            s.run("DELETE FROM records WHERE id=?",(key,))
            s.enqueue("file.delete","file.delete:"+key,key,{"key":entry["storage_key"]})
    if row.get("files",[])!=retained: s.update(row,files=retained)


def apply(s,src,raw,preview=False):
    batch=checked(src,raw)
    counts={"created":0,"changed":0,"deleted":0,"unchanged":0}
    seen=set()
    for ext in batch.records:
        link=s.one("SELECT target FROM external_keys WHERE source=? AND entity=? AND external_id=?",(src["id"],ext.entity,ext.external_id))
        old=s.get(link["target"]) if link else None
        if old: seen.add(old["id"])
        if ext.deleted:
            if old and old["status"]!="deleted":
                counts["deleted"]+=1
                if not preview: s.update(old,status="deleted",source_version=str(ext.version),last_sync=now())
            continue
        content=dict(ext.data)
        title=content.pop("title")
        binding=cfg().sources.get(src["id"])
        owner=binding.owners.get(ext.owner_ref,"") if binding and ext.owner_ref else ""
        linked={k:binding.links[v] for k,v in content.items() if k in {"item_ref","event_ref","assignee_ref"} and binding and v in binding.links}
        changes=dict(entity=ext.entity,external_id=ext.external_id,source_version=str(ext.version),original_url=ext.url,
            last_sync=now(),mapped_links=linked,imported_fields=list(content),**content)
        handled=old
        if old:
            same=old["source_version"]==str(ext.version) and old["status"]=="active" and old["owner"]==owner and old.get("mapped_links",{})==linked and old["title"]==title and old["directions"]==src["directions"] and old.get("original_url")==ext.url and set(old.get("imported_fields",[]))==set(content) and all(old.get(k)==v for k,v in content.items())
            counts["unchanged" if same else "changed"]+=1
            if not preview and not same:
                removed={k:None for k in old.get("imported_fields",[]) if k not in content}
                handled=s.update(old,**removed,**changes,title=title,status="active",owner=owner,directions=src["directions"])
        else:
            counts["created"]+=1
            if not preview:
                new=s.put("external",{**changes,"local_note":"","local_links":[]},source=src["id"],
                    title=title,owner=owner,directions=src["directions"])
                handled=new
                seen.add(new["id"])
                s.run("INSERT INTO external_keys VALUES(?,?,?,?)",(src["id"],ext.entity,ext.external_id,new["id"]))
        if not preview and handled and (ext.attachments or handled.get("files")):
            attach_external(s,src,handled,ext.attachments)
    if batch.complete:
        for old in s.all("external"):
            if old["source"]==src["id"] and old["id"] not in seen and old["status"]=="active":
                counts["deleted"]+=1
                if not preview: s.update(old,status="deleted",last_sync=now())
    if not preview:
        s.update(src,cursor=batch.cursor,last_success=now(),last_error="",last_attempt=epoch(),last_counts=counts)
    return counts


def command(s,a,op,p):
    if op=="source.save": return save(s,a,p)
    src=readable(s,a,p.get("id",""),"sources")
    permit(src, op)
    if op=="source.activate":
        require(src["adapter"]=="python" and src.get("slot") and src.get("pending_code"),"Требуются файл и выделенный слот")
        return s.update(src,active_code=src["pending_code"],pending_code="",cursor=None)
    if op=="source.sync":
        s.enqueue("source.sync","manual:"+uid(),src["id"],{"full":bool(p.get("full")),"actor":a.id,"token_id":(a.scope or {}).get("token_id")})
        return {"id":src["id"],"status":"queued"}
    try:
        raw=load_batch(src,True)
        counts=apply(s,src,raw,preview=True)
        from .access import can_read
        visible=[]
        for item in checked(src,raw).records:
            if item.deleted: continue
            hypothetical={"id":"","kind":"external","entity":item.entity,"owner":"","directions":src["directions"],"project":"",
                          "source":src["id"],"private":item.data.get("private",False)}
            if can_read(s,a,hypothetical): visible.append({"entity":item.entity,"title":item.data["title"]})
            if len(visible)==10: break
        return {"id":src["id"],"counts":counts,"sample":visible,"status":"ok"}
    except (ValueError,KeyError,httpx.HTTPError,OSError) as error:
        raise Problem(422,"Проверка источника не пройдена ("+type(error).__name__+")") from None


def signature(key,ts,delivery,body):
    return "sha256="+hmac.new(key.encode(),ts.encode()+b"."+delivery.encode()+b"."+body,hashlib.sha256).hexdigest()


def incoming(s,source,headers,body):
    src=s.get(source,"sources")
    entry=cfg().sources.get(source)
    require(entry and entry.hook_secret_ref and secret(entry.hook_secret_ref),"Вебхук отключён",403)
    ts=headers.get("x-timestamp","")
    delivery=headers.get("x-delivery-id","")
    require(ts.isdigit() and len(ts)<=12 and abs(epoch()-int(ts))<=300 and 0<len(delivery)<=120,"Устаревшая или некорректная доставка",403)
    require(hmac.compare_digest(signature(secret(entry.hook_secret_ref),ts,delivery,body),headers.get("x-signature","")),
        "Недействительная подпись",403)
    key=source+":"+delivery
    fp=hashlib.sha256(body).hexdigest()
    prev=s.one("SELECT result FROM receipts WHERE domain='hook' AND reference=?",(key,))
    if prev:
        require(prev["result"]==fp,"Идентификатор доставки уже использован",409)
        return {"duplicate":True}
    try: obj=json.loads(body)
    except ValueError: raise Problem(422,"Некорректный JSON") from None
    require(isinstance(obj,dict),"Некорректный пакет")
    if obj=={"action":"sync"}:
        permit(src,"hook.sync")
        s.enqueue("source.sync","hook:"+key,source,{})
    else:
        require(obj.get("action")=="import" and set(obj)=={"action","batch"},"Неизвестная операция вебхука")
        permit(src,"hook.import")
        counts = apply(s,src,obj["batch"])
        s.audit("source:"+source,"source.import",source,counts)
    s.run("INSERT INTO receipts VALUES('hook',?,?)",(key,fp))
    s.audit("source:"+source,"hook.accept",source,{"delivery":delivery})
    return {"accepted":True}
