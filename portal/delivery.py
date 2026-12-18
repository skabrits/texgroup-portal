import hashlib
import io
import json
import os
import time
from datetime import datetime, timezone
import httpx
from . import sources
from .access import from_row, can_read
from .config import cfg, demo, enabled, secret, base_url
from .db import transaction, Problem, require, epoch, now, uid, pack
from .identity import fresh_person, telegram_actor


class Retry(Exception):
    pass


class Uncertain(Exception):
    pass


class Disabled(Exception):
    pass


def tg(method,args,document=None):
    if demo() and not enabled("TELEGRAM_ENABLED"):
        n=int(uid()[:8],16)
        return {"message_id":n,"message_thread_id":n} if method!="getFile" else {"file_path":""}
    if not enabled("TELEGRAM_ENABLED") or not secret("BOT_TOKEN"):
        raise Disabled("Telegram выключен")
    url="https://api.telegram.org/bot"+secret("BOT_TOKEN")+"/"+method
    try:
        if document:
            r=httpx.post(url,data=args,files={"document":document},timeout=15)
        else: r=httpx.post(url,json=args,timeout=12)
    except (httpx.ConnectError,httpx.ConnectTimeout,httpx.PoolTimeout):
        raise Retry("Нет соединения с Telegram") from None
    except httpx.TransportError:
        raise Uncertain("Telegram мог принять запрос. Сверьте результат") from None
    if r.status_code==429: raise Retry("Telegram ограничил частоту")
    if r.status_code>=500: raise Uncertain("Неопределённый ответ Telegram")
    try: obj=r.json()
    except ValueError: raise Uncertain("Неопределённый ответ Telegram") from None
    if not obj.get("ok"): raise Problem(422,"Bot API отклонил действие, код "+str(r.status_code))
    return obj["result"]


def project_for(s,target):
    return s.get(target["project"],"requests",False) if target else None


def accessible_person(s,key,target):
    try: person=fresh_person(s,key,True)
    except Problem as e:
        if e.status<500: return None
        raise
    return person if can_read(s,from_row(person),target) else None


def send_file(s,chat,thread,file):
    from adapters import attachments
    args={"chat_id":chat}
    if thread: args["message_thread_id"]=int(thread)
    return tg("sendDocument",args,(file["title"],attachments.get(file["storage_key"]),file["mime"]))


def remember(s,chat,result,root,d):
    if isinstance(result,dict) and "message_id" in result:
        s.run("INSERT INTO bot_messages VALUES(?,?,?,?) ON CONFLICT(chat,message) DO NOTHING",
            (str(chat),str(result["message_id"]),root,d))


def deliver(s,j):
    kind=j["kind"]; body=json.loads(j["body"])
    target=s.get(j["target"],required=False)
    from .telegram import routes_for
    if kind=="tg.raw": return tg(body["method"],body["args"])
    if kind=="dm.queue":
        a=telegram_actor(s,body["chat"],True)
        if not a.team or a.id!=j["target"]: return
        rows=[r for r in s.all("requests") if r["status"]=="submitted" and can_read(s,a,r)]
        text="\n".join(f"{r['title']} · v{r['version']} · {r['id']}" for r in rows[:30]) or "Очередь пуста"
        return tg("sendMessage",{"chat_id":body["chat"],"text":text[:4000]})
    if kind in {"member.remove","member.join","member.unban"}:
        try: allowed=body["chat"] in routes_for(telegram_actor(s,body["tgid"],True))
        except Problem as exc:
            if exc.status>=500: raise
            allowed=False
        args={"chat_id":body["chat"],"user_id":int(body["tgid"])}
        if kind=="member.join": return tg("approveChatJoinRequest" if allowed and body["allow"] else "declineChatJoinRequest",args)
        if kind=="member.unban": return tg("unbanChatMember",{**args,"only_if_banned":True})
        if not allowed:
            result=tg("banChatMember",args)
            s.enqueue("member.unban","unban:"+j["id"],j["target"],body)
            return result
        return
    if kind=="file.delete":
        from adapters import attachments
        if not any(f["storage_key"]==body["key"] for f in s.all("files")): attachments.delete(body["key"])
        return
    if kind=="message.delete":
        return tg("deleteMessage",{"chat_id":body["chat"],"message_id":int(body["message"])})
    if kind in {"event.archive","event.restore","event.delete"}:
        expected={"event.archive":"archived","event.restore":"confirmed","event.delete":"deleted"}[kind]
        if not target or target["status"]!=expected: return
        method={"event.archive":"closeForumTopic","event.restore":"reopenForumTopic","event.delete":"deleteForumTopic"}[kind]
        result=tg(method,{"chat_id":body["chat"],"message_thread_id":int(body["thread"])})
        if kind=="event.delete": s.run("DELETE FROM topic_map WHERE project=? AND direction=?",(body["project"],body["direction"]))
        return result
    if not target: return
    if kind=="calendar.export":
        from .writeback import send
        return send(s,target,body)
    if kind=="webhook":
        sub=cfg().webhooks.get(body["key"])
        if not sub or not sub.url.startswith("https://") or not sub.secret_ref or body["action"] not in sub.events or target["kind"] not in sub.entities: return
        directions=target.get("current_directions",target["directions"])
        if sub.directions and (not directions or not set(directions)<=set(sub.directions)): return
        person=accessible_person(s,sub.owner,target)
        if not person: return
        raw=pack({"delivery":j["id"],"action":body["action"],"event_version":body["version"],
            "record":{k:target[k] for k in ("id","kind","version","status","title")}}).encode()
        ts=str(epoch()); key=secret(sub.secret_ref)
        require(key,"Нет секрета подписки",503)
        r=httpx.post(sub.url,content=raw,headers={"Content-Type":"application/json","X-Delivery-Id":j["id"],"X-Timestamp":ts,
             "X-Signature":sources.signature(key,ts,j["id"],raw)},timeout=8,follow_redirects=False)
        if r.status_code>=500 or r.status_code==429: raise Retry("Получатель временно недоступен")
        require(r.is_success,"Получатель отклонил событие",422)
        return
    if kind=="queue":
        r=target
        if r["status"]!="submitted" or r["version"]!=body["version"]: return
        conf=cfg().telegram
        if not conf.queue_chat and not demo(): raise Disabled("Не настроена тема очереди")
        args={"chat_id":conf.queue_chat or -1,"text":f"В очереди заявка · версия {r['version']}. Подробности доступны в портале.",
              "reply_markup":{"inline_keyboard":[[{"text":label,"callback_data":f"{d}|{r['id']}|{r['version']}"}
              for d,label in (("approve","Одобрить"),("revise","На доработку"))],[{"text":"Открыть заявку","url":base_url()+"/#/requests/"+r["id"]}]]}}
        if conf.queue_thread: args["message_thread_id"]=conf.queue_thread
        result=tg("sendMessage",args)
        remember(s,args["chat_id"],result,r["project"],"")
        return result
    if kind=="compensation":
        from .access import from_row
        who=from_row(fresh_person(s,body["actor"],True))
        require(who.finance,"Право финансовой отправки отозвано",403)
        conf=cfg().telegram; chat=conf.finance_chat
        if not chat and not demo(): raise Disabled("Не настроен финансовый чат")
        if body["part"]=="text":
            args={"chat_id":chat or -2,"text":target["text"]}
            if conf.finance_thread: args["message_thread_id"]=conf.finance_thread
            return tg("sendMessage",args)
        return send_file(s,chat or -2,conf.finance_thread,s.get(body["part"],"files"))
    if kind=="mattermost":
        from adapters import mattermost
        d=body["direction"]; conf=cfg().mattermost.get(d); root=project_for(s,target)
        if not conf or not root or root.get("readers"): return
        event=s.get(root.get("event",""),"events",False)
        if event and (event["status"]!="confirmed" or d not in {*event["directions"],"general"}): return
        if not secret(conf.secret_ref): raise Disabled("Не задан токен Mattermost")
        ref=root["id"]+":"+d
        thread=s.one("SELECT result FROM receipts WHERE domain='mm-thread' AND reference=?",(ref,))
        try: post=mattermost.post(conf.url,secret(conf.secret_ref),conf.channel,target["author"]+"\n"+target["text"],thread["result"] if thread else "")
        except Exception: raise Uncertain("Сверьте доставку в Mattermost") from None
        if not thread: s.run("INSERT INTO receipts VALUES('mm-thread',?,?)",(ref,post))
        return
    if kind=="notice" or kind=="notice.file" or kind=="direct":
        msg=s.get(body["message"]) if kind=="notice.file" else target
        root=project_for(s,msg)
        if not root: return
        if body.get("annual_year") and msg["status"]!="draft": return
        person=accessible_person(s,body.get("person") or root["owner"],msg)
        if not person or not person["telegram_id"]: return
        chat=person["telegram_id"]
        if kind=="notice.file": result=send_file(s,chat,None,target)
        else:
            text=msg["author"]+"\n"+msg["text"] if msg["kind"]=="messages" else "Заявка «"+msg["title"]+"» · "+msg["status"]+"\n"+msg.get("reason","")
            if body.get("annual_year"):
                text=f"Подготовлен черновик на {body['annual_year']} год · {msg['title']}\n{base_url()}/#/requests/{msg['id']}"
            result=tg("sendMessage",{"chat_id":chat,"text":text[:4050]})
        remember(s,chat,result,root["id"],msg.get("direction",""))
        return result
    if kind=="tg.download":
        from .files import upload
        a=telegram_actor(s,body["tgid"],True)
        require(a.id==body["actor"] and can_read(s,a,target),"Право вложения отозвано",403)
        if demo() and not enabled("TELEGRAM_ENABLED"): return
        entry=tg("getFile",{"file_id":body["file"]})
        require(entry.get("file_path") and entry.get("file_size",0)<=cfg().max_upload_mb*1024**2,"Файл Telegram недоступен или слишком велик")
        url="https://api.telegram.org/file/bot"+secret("BOT_TOKEN")+"/"+entry["file_path"]
        data=bytearray()
        with httpx.stream("GET",url,timeout=15) as res:
            res.raise_for_status()
            for chunk in res.iter_bytes():
                data.extend(chunk)
                require(len(data)<=cfg().max_upload_mb*1024**2,"Файл слишком велик",413)
        upload(s,a,"messages",target["id"],body["filename"],bytes(data))
        return
    if kind in {"topic","topic.file","topic.ensure"}:
        msg=s.get(body["message"]) if kind=="topic.file" else target
        root=project_for(s,msg)
        if not root: return
        event=s.get(root.get("event",""),"events",False)
        if event and event["status"]!="confirmed": return
        d=msg["direction"]
        if event and d not in {*event["directions"],"general"}: return
        route=cfg().telegram.routes.get(d)
        if root.get("readers") or not route:
            if kind!="topic.ensure":
                for person in s.rows("SELECT id FROM principals WHERE telegram_id IS NOT NULL"):
                    if person["id"]!=root["owner"] and accessible_person(s,person["id"],msg):
                        newkind="notice.file" if kind=="topic.file" else "direct"
                        s.enqueue(newkind,"dm:"+j["id"]+":"+person["id"],target["id"],{"person":person["id"],"message":msg["id"]})
            return
        mapped=s.one("SELECT * FROM topic_map WHERE project=? AND direction=?",(root["id"],d))
        if kind=="topic.ensure":
            if not mapped:
                result=tg("createForumTopic",{"chat_id":route,"name":(event or root)["title"][:100]})
                s.run("INSERT INTO topic_map VALUES(?,?,?,?)",(root["id"],d,str(route),str(result["message_thread_id"])))
            return
        if not mapped:
            s.enqueue("topic.ensure","topic:"+root["id"]+":"+d,msg["id"],{})
            return "defer"
        if kind=="topic.file": result=send_file(s,route,mapped["thread"],target)
        else: result=tg("sendMessage",{"chat_id":route,"message_thread_id":int(mapped["thread"]),"text":(msg["author"]+"\n"+msg["text"])[:4050]})
        remember(s,route,result,root["id"],d)
        return result
    raise Problem(422,"Неизвестный тип задания")


def mark(s,j,status,message="",delay=0):
    s.run("UPDATE outbox SET status=?,error=?,next_at=?,lease=0 WHERE id=?",(status,message,epoch()+delay,j["id"]))
    if j["kind"]=="source.sync" and status in {"failed","retry","disabled"}:
        src=s.get(j["target"],"sources",False)
        if src: s.update(src,last_error=message,last_attempt=epoch())


def completed(s,j):
    mark(s,j,"done")
    if j["kind"]=="compensation" and not s.one("SELECT id FROM outbox WHERE kind='compensation' AND target=? AND status!='done'",(j["target"],)):
        row=s.update(s.get(j["target"]),status="sent")
        for ident in row["purchases"]: s.update(s.get(ident),compensation_status="sent")


def resolved(s,j,external_id):
    body=json.loads(j["body"])
    if j["kind"] in {"topic.ensure","topic","topic.file","direct","notice","notice.file","queue"}:
        require(str(external_id).isdigit() and int(external_id)>0,"Введите сверенный Telegram ID сообщения или темы")
        target=s.get(j["target"])
        if j["kind"] in {"topic.file","notice.file"}: target=s.get(body["message"])
        root=project_for(s,target)
        d=target.get("direction","")
        if j["kind"]=="topic.ensure":
            s.run("INSERT INTO topic_map VALUES(?,?,?,?) ON CONFLICT(project,direction) DO NOTHING",
                (root["id"],d,str(cfg().telegram.routes[d]),str(external_id)))
        else:
            if j["kind"]=="queue": chat=cfg().telegram.queue_chat
            elif j["kind"].startswith("topic"): chat=cfg().telegram.routes[d]
            else:
                person=s.one("SELECT telegram_id FROM principals WHERE id=?",(body.get("person") or root["owner"],))
                require(person and person["telegram_id"],"Не найден адресат")
                chat=person["telegram_id"]
            remember(s,chat,{"message_id":int(external_id)},root["id"],d)
    elif j["kind"]=="event.delete":
        s.run("DELETE FROM topic_map WHERE project=? AND direction=?",(body["project"],body["direction"]))
    completed(s,j)


def once():
    with transaction() as s:
        s.run("UPDATE outbox SET status='uncertain',error='Истекла аренда. Сверьте результат' WHERE status='running' AND lease<?",(epoch(),))
        job=s.one("SELECT * FROM outbox WHERE status IN ('queued','retry') AND next_at<=? ORDER BY position,id LIMIT 1",(epoch(),))
        if not job: return False
        s.run("UPDATE outbox SET status='running',lease=?,attempts=attempts+1 WHERE id=?",(epoch()+180,job["id"]))
    try:
        if job["kind"]=="source.sync":
            with transaction(False) as s: initial=s.get(job["target"],"sources")
            raw=sources.load_batch(initial,json.loads(job["body"]).get("full",False))
            with transaction() as s:
                current=s.get(initial["id"],"sources")
                if current["version"]!=initial["version"]: raise Retry("Конфигурация или курсор изменились")
                counts=sources.apply(s,current,raw)
                s.audit("source:"+current["id"],"source.import",current["id"],counts)
                mark(s,job,"done")
            return True
        with transaction() as s:
            result=deliver(s,job)
            if result=="defer": mark(s,job,"retry",delay=2)
            else:
                completed(s,job)
    except Exception as exc:
        if isinstance(exc,Disabled): status="disabled"
        elif isinstance(exc,Uncertain): status="uncertain"
        elif isinstance(exc,(Retry,httpx.TransportError)) or isinstance(exc,Problem) and exc.status>=500:
            status="retry" if job["attempts"]<6 else "failed"
        else: status="failed"
        message=str(exc) if isinstance(exc,(Disabled,Retry,Uncertain,Problem)) else "Ошибка обработки: "+type(exc).__name__
        with transaction() as s: mark(s,job,status,message,min(600,2**min(job["attempts"]+1,8)))
    return True


def schedule():
    from . import events, annual
    from .access import Actor
    with transaction() as s:
        annual.schedule(s)
        for src in s.all("sources"):
            interval=src.get("interval_minutes",0)*60
            if interval and epoch()-src.get("last_attempt",0)>=interval:
                if not s.one("SELECT id FROM outbox WHERE kind='source.sync' AND target=? AND status IN ('queued','retry','running')",(src["id"],)):
                    s.enqueue("source.sync","schedule:"+src["id"]+":"+str(epoch()//interval),src["id"],{})
        for ev in s.all("events"):
            if ev["status"]=="archived" and (ev.get("archived_at") or epoch())<epoch()-cfg().retention_days*86400:
                actor=Actor("retention","Срок хранения",{cfg().auth.chief_group,cfg().auth.trusted_group})
                s.run("SAVEPOINT purge")
                try:
                    events.lifecycle(s,actor,"event.delete",{"id":ev["id"]})
                    s.audit("retention","event.delete",ev["id"])
                except Problem:
                    s.run("ROLLBACK TO SAVEPOINT purge")
                finally:
                    s.run("RELEASE SAVEPOINT purge")
        if enabled("TELEGRAM_ENABLED"):
            from .telegram import routes_for
            for r in s.rows("SELECT id,telegram_id FROM principals WHERE telegram_id IS NOT NULL"):
                try: allowed=routes_for(from_row(fresh_person(s,r["id"],True)))
                except Problem: allowed=set()
                known={str(v) for v in cfg().telegram.routes.values()} | {str(cfg().telegram.queue_chat),str(cfg().telegram.finance_chat)}
                for chat in known-allowed-{"0"}:
                    key=f"remove:{chat}:{r['telegram_id']}:{epoch()//300}"
                    s.enqueue("member.remove",key,r["id"],{"chat":chat,"tgid":r["telegram_id"]})
    if cfg().mattermost:
        poll_mattermost()


def poll_mattermost():
    from adapters.mattermost import read_replies, MattermostError
    from .commands import execute
    with transaction(False) as s:
        threads=s.rows("SELECT reference,result FROM receipts WHERE domain='mm-thread'")
    for thread in threads:
        project,direction=thread["reference"].split(":",1)
        conf=cfg().mattermost.get(direction)
        if not conf or not conf.secret_ref: continue
        with transaction(False) as s:
            root=s.get(project,"requests",False)
            last=s.one("SELECT result FROM receipts WHERE domain='mm-cursor' AND reference=?",(thread["reference"],))
        if not root or root.get("readers"): continue
        try:
            incoming=read_replies(conf.url,secret(conf.secret_ref),thread["result"],int(last["result"]) if last else 0)
        except MattermostError:
            with transaction() as s: s.audit("mattermost","mattermost.poll.failed",project,{"direction":direction})
            continue
        for msg in sorted(incoming,key=lambda x:(x["at"],x["id"])):
            if msg["channel_id"]!=conf.channel: continue
            owner=cfg().mattermost_users.get(msg["user_id"])
            with transaction() as s:
                if s.one("SELECT result FROM receipts WHERE domain='mm-in' AND reference=?",(msg["id"],)): continue
                if owner:
                    try:
                        person=from_row(fresh_person(s,owner,True),"mattermost")
                        execute(s,person,"message.reply",{"id":project,"direction":direction,"text":msg["text"]})
                    except Problem as exc:
                        if exc.status>=500: break
                s.run("INSERT INTO receipts VALUES('mm-in',?,?)",(msg["id"],"{}"))
                s.run("INSERT INTO receipts VALUES('mm-cursor',?,?) ON CONFLICT(domain,reference) DO UPDATE SET result=excluded.result",
                      (thread["reference"],str(msg["at"])))


def worker():
    next_schedule=0
    while True:
        if epoch()>=next_schedule:
            schedule()
            next_schedule=epoch()+max(5,min(60,cfg().auth.membership_ttl))
        if not once(): time.sleep(1)
