"""Explicit publication of local events to a separately enabled CalDAV collection."""
from datetime import datetime, timezone
from urllib.parse import urlsplit
import httpx
from .access import readable
from .config import cfg, secret
from .db import require, pack, now, epoch, Problem
from .fields import stamp


def field(text):
    return str(text).replace("\\","\\\\").replace("\r","").replace("\n","\\n").replace(";","\\;").replace(",","\\,")


def icaldate(t):
    return datetime.fromisoformat(stamp(t)).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def fold(line):
    chunks=[""]
    for c in line:
        if len((chunks[-1]+c).encode())>75: chunks.append(" ")
        chunks[-1]+=c
    return "\r\n".join(chunks)


def render(ev):
    uid="techgroup-"+ev["id"]+"@portal"
    lines=["BEGIN:VCALENDAR","VERSION:2.0","PRODID:-//Techgroup//Portal 1//RU","BEGIN:VEVENT","UID:"+uid,
        "DTSTAMP:"+icaldate(ev["updated"]),"DTSTART:"+icaldate(ev["start"]),"DTEND:"+icaldate(ev["end"]),
        "SEQUENCE:"+str(ev["version"]),"SUMMARY:"+field(ev["title"]),"CLASS:PRIVATE","END:VEVENT","END:VCALENDAR"]
    return ("\r\n".join(fold(x) for x in lines)+"\r\n").encode()


def queue(s,a,p):
    ev=readable(s,a,p.get("id",""),"events")
    src=readable(s,a,p.get("source_id",""),"sources")
    entry=cfg().sources.get(src["id"])
    require(a.trusted and set(ev["directions"])<=a.directions("decisions"),"Требуется право решения по событию",403)
    require(ev["status"]=="confirmed" and ev.get("event_type") in {"event","rehearsal"},"Публикуется подтверждённое событие")
    require(entry and entry.writeback_calendar and src["adapter"]=="caldav" and (not src["directions"] or set(ev["directions"])<=set(src["directions"])),
        "Запись в эту коллекцию не разрешена",403)
    root=s.get(ev["project"],"requests")
    require(not root.get("readers"),"Индивидуально закрытое мероприятие нельзя публиковать в общем календаре",403)
    s.enqueue("calendar.export",f"calout:{src['id']}:{ev['id']}:{ev['version']}",ev["id"],
        {"source":src["id"],"actor":a.id,"version":ev["version"]})
    return {"id":ev["id"],"status":"queued"}


def send(s,ev,body):
    from .identity import fresh_person
    from .access import from_row
    a=from_row(fresh_person(s,body["actor"],True))
    src=s.get(body["source"],"sources")
    e=cfg().sources.get(src["id"])
    root=s.get(ev["project"],"requests")
    require(e and e.writeback_calendar and src["adapter"]=="caldav" and src["url"]==e.url and e.url.startswith("https://")
        and not urlsplit(e.url).query and not urlsplit(e.url).fragment,"Не настроена коллекция для записи",403)
    require(a.trusted and set(ev["directions"])<=a.directions("decisions") and
        (not src["directions"] or set(ev["directions"])<=set(src["directions"])) and not root.get("readers"),"Право публикации отозвано",403)
    if ev["status"]!="confirmed" or ev["version"]!=body["version"]: return
    url=e.url.rstrip("/")+"/techgroup-"+ev["id"]+".ics"
    raw=render(ev)
    ref=src["id"]+":"+ev["id"]
    prior=s.one("SELECT result FROM receipts WHERE domain='caldav-etag' AND reference=?",(ref,))
    headers={"Content-Type":"text/calendar; charset=utf-8"}
    headers["If-Match" if prior else "If-None-Match"]=prior["result"] if prior else "*"
    token=secret(e.secret_ref) if e.secret_ref else ""
    opts={"timeout":10,"follow_redirects":False}
    if token:
        if e.username: opts["auth"]=(e.username,token)
        else: headers["Authorization"]="Bearer "+token
    reply=httpx.put(url,headers=headers,content=raw,**opts)
    if reply.status_code==412 or reply.is_success and not reply.headers.get("etag"):
        # A repeated PUT after an unknown response may have already written these exact bytes.
        read_headers={k:v for k,v in headers.items() if k=="Authorization"}
        current=httpx.get(url,headers=read_headers,**opts)
        require(current.is_success and current.content==raw,"Внешняя версия изменилась. Требуется сверка",409)
        reply=current
    if reply.status_code>=500: raise Problem(503,"CalDAV временно недоступен")
    require(reply.is_success and reply.headers.get("etag"),"CalDAV не подтвердил ETag ресурса",409)
    s.run("INSERT INTO receipts VALUES('caldav-etag',?,?) ON CONFLICT(domain,reference) DO UPDATE SET result=excluded.result",(ref,reply.headers["etag"]))
