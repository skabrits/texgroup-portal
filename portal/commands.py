import json
import os
import secrets
from . import events, sources, stock, work
from .access import STOCK, FINANCE, INTEGRATE, readable, can_read, present
from .config import cfg, demo
from .db import Problem, require, digest, uid, now, pack
from .fields import directions, name, short, interval
from .identity import challenge, credential_digest

ACTIONS={
 "series.create":"series","series.generate":"series","series.skip":"series","series.update":"series",
 "request.create":"requests","request.edit":"requests","request.submit":"requests","request.change":"requests","request.decide":"requests",
 "message.send":"messages","message.reply":"messages","room.save":"rooms","equipment.save":"equipment","calendar.block":"events","calendar.unblock":"events",
 "stock.reserve":"bookings","stock.approval":"bookings","stock.issue":"bookings","stock.return":"bookings","stock.consume":"bookings",
 "stock.move":"bookings","stock.cancel":"bookings","task.save":"tasks","task.comment":"tasks","document.save":"documents",
 "purchase.save":"purchases","purchase.receive":"purchases","purchase.correct":"purchases","compensation.create":"compensations",
 "compensation.send":"compensations","event.archive":"events","event.restore":"events","event.delete":"events",
 "source.save":"sources","source.activate":"sources","source.test":"sources","source.preview":"sources","source.sync":"sources",
 "external.convert":"external","external.note":"external","telegram.link":"profile","telegram.unlink":"profile",
 "token.create":"tokens","token.revoke":"tokens","job.retry":"jobs","job.resolve":"jobs","calendar.export":"events"}
KINDS={"series","rooms","equipment","requests","events","bookings","tasks","documents","purchases","compensations","sources","external","messages","movements","files","jobs","tokens"}


def token(s,a,p):
    if p.get("id"):
        count=s.run("DELETE FROM tokens WHERE id=? AND owner=?",(p["id"],a.id)).rowcount
        require(count,"Ключ не найден",404)
        return {"id":p["id"],"status":"revoked"}
    ops=p.get("operations",[])
    kinds=p.get("entities",[])
    dirs=directions(p.get("directions",[]))
    require(isinstance(ops,list) and set(ops)<=a.operations()-{"token.create","token.revoke","telegram.link","telegram.unlink"} and set(ops)<=set(ACTIONS)|{"source.code"},
        "Ключ не может получить эти операции",403)
    require(isinstance(kinds,list) and kinds and set(kinds)<=KINDS-{"tokens","jobs"},"Некорректные сущности ключа")
    require(not dirs or set(dirs)<=a.directions(),"Область ключа выходит за направления владельца",403)
    raw=secrets.token_urlsafe(40)
    key=uid()
    scopes={"operations":ops,"entities":kinds,"directions":dirs}
    s.run("INSERT INTO tokens VALUES(?,?,?,?,?,?)",(key,credential_digest("api",raw),a.id,name(p.get("name")),pack(scopes),now()))
    return {"id":key,"token":raw,**scopes}


def publish(s,a,op,row):
    ident=row.get("id","")
    version=row.get("version",0)
    s.audit(a.id,op,ident,{"version":version,"channel":a.channel})
    if row.get("kind") in KINDS:
        project=row.get("project")
        for t in cfg().task_templates:
            if t.trigger!=op or not project: continue
            key=f"operation:{op}:{ident}:{version}:{t.key}"
            if s.one("SELECT reference FROM receipts WHERE domain='template' AND reference=?",(key,)): continue
            s.put("tasks",dict(description="",assignees=[],equipment=[],priority=t.priority,start=None,end=None,checklist=[],subtasks=[],comments=[],links=[],template=t.key),
                title=t.title.format(title=row["title"]),project=project,owner=a.id,directions=t.directions or row["directions"],status="todo")
            s.run("INSERT INTO receipts VALUES('template',?,?)",(key,"{}"))
        for key,sub in cfg().webhooks.items():
            if op in sub.events and row["kind"] in sub.entities:
                s.enqueue("webhook",f"hook:{key}:{op}:{ident}:{version}",ident,{"key":key,"action":op,"version":version})
        if op in {"message.send","message.reply"} and a.channel!="mattermost":
            for d,entry in cfg().mattermost.items():
                if d==row.get("direction") and entry.channel:
                    s.enqueue("mattermost","mm:"+row["id"],row["id"],{"direction":d})


def execute(s,a,op,p):
    require(op in ACTIONS,"Операция не найдена",404)
    require(isinstance(p,dict),"Ожидается JSON-объект")
    if op=="message.send":
        # Transport name cannot downgrade a team reply into an organizer message.
        root=s.get(p.get("id",""),"requests")
        if root["owner"]!=a.id or p.get("as_team"): op="message.reply"
    a.operation(op)
    require(a.allows_kind(ACTIONS[op]),"Сущность вне области ключа",403)
    if a.scope and a.scope.get("directions"):
        dirs=p.get("directions")
        if not dirs and p.get("id"):
            target=s.get(p["id"],required=False)
            if target: dirs=target["directions"]
        if not dirs and p.get("project"):
            dirs=s.get(p["project"],"requests")["directions"]
        require(a.scope_dirs(dirs or []),"Операция вне области направлений ключа",403)
        if op in {"event.archive","event.restore","event.delete"}:
            event=readable(s,a,p["id"],"events")
            require(all(a.scope_dirs(x["directions"]) for x in s.all("events",event["project"])),
                    "Часть проекта выходит за область ключа",403)
    if op in {"task.save","document.save","purchase.save","equipment.save","room.save","event.archive","event.restore","event.delete"} and p.get("id") and "version" in p:
        from .fields import expect
        expect(readable(s,a,p["id"],ACTIONS[op]),p)
    if op.startswith("series."):
        from .annual import command
        row=command(s,a,op,p)
    elif op=="request.decide": row=events.decide(s,a,p)
    elif op.startswith("request."): row=events.change_request(s,a,op,p)
    elif op.startswith("message."): row=events.message(s,a,{**p,"as_team":op=="message.reply"})
    elif op=="calendar.block":
        start,end=interval(p.get("start"),p.get("end"))
        dirs=directions(p.get("directions",[]))
        room=p.get("room") or ""
        if room: s.get(room,"rooms")
        events.calendar_conflicts(s,{"setup_start":start,"teardown_end":end,"room":room,"directions":dirs})
        row=s.put("events",dict(start=start,end=end,setup_start=start,teardown_end=end,room=room,event_type="unavailable"),
            owner=a.id,directions=dirs,title=name(p.get("title","Команда занята")),status="confirmed")
    elif op=="calendar.unblock":
        blocked=readable(s,a,p.get("id",""),"events")
        require(blocked.get("event_type")=="unavailable" and blocked["status"]=="confirmed","Этот интервал не заблокирован",409)
        require(a.chief or blocked["owner"]==a.id,"Снять ограничение может создатель или глава",403)
        row=s.update(blocked,status="cancelled")
    elif op=="calendar.export":
        from .writeback import queue
        row=queue(s,a,p)
    elif op in STOCK: row=stock.change(s,a,op,p)
    elif op.startswith("event."): row=events.lifecycle(s,a,op,p)
    elif op.startswith("task."): row=work.task(s,a,op,p)
    elif op=="document.save": row=work.document(s,a,p)
    elif op=="purchase.save": row=work.purchase(s,a,p)
    elif op.startswith("purchase."): row=work.receive(s,a,p,op=="purchase.correct")
    elif op.startswith("compensation."): row=work.compensation(s,a,op,p)
    elif op.startswith("source."): row=sources.command(s,a,op,p)
    elif op=="external.note":
        old=readable(s,a,p.get("id",""),"external")
        links=[]
        for target in p.get("local_links",[]):
            links.append(readable(s,a,target)["id"])
        row=s.update(old,local_note=short(p.get("note","")),local_links=links)
    elif op=="external.convert":
        a.operation("request.create")
        require(a.allows_kind("requests"),"Требуется доступ к заявкам",403)
        old=readable(s,a,p.get("id",""),"external")
        require(old["entity"]=="calendar" and old["status"]=="active","Выберите календарное событие")
        src=s.get(old["source"],"sources")
        require(not any(r.get("external_origin")==old["id"] and r["status"] not in {"rejected","skipped"} for r in s.all("requests")),
                "По этому событию уже создана заявка",409)
        row=events.change_request(s,a,"request.create",{"title":old["title"],"start":old["start"],"end":old["end"],
            "room":p.get("room") or src.get("room"),"directions":p.get("directions") or src["directions"],"note":p.get("note","")})
        row=s.update(row,external_origin=old["id"])
        s.snapshot(row,a.id)
    elif op=="telegram.link":
        value=challenge(s,"telegram",{"person":a.id},300)
        bot=os.environ.get("BOT_NAME","").lstrip("@")
        require(bot or demo(),"Укажите BOT_NAME",503)
        row={"url":f"https://t.me/{bot or 'demo_portal_bot'}?start={value}","code":value,"expires_in":300}
    elif op=="telegram.unlink":
        if a.telegram_id:
            from .telegram import revoke_membership
            revoke_membership(s,a.telegram_id,a.id)
        s.run("UPDATE principals SET telegram_id=NULL WHERE id=?",(a.id,))
        s.run("DELETE FROM sessions WHERE principal=? AND channel='mini'",(a.id,))
        for link in s.rows("SELECT digest,payload FROM challenges WHERE kind IN ('telegram','tg-confirm')"):
            if json.loads(link["payload"]).get("person")==a.id:
                s.run("DELETE FROM challenges WHERE digest=?",(link["digest"],))
        row={"status":"unlinked"}
    elif op.startswith("token."):
        if op=="token.revoke": require(p.get("id"),"Нужен ID ключа")
        else: require(not p.get("id"),"Некорректный запрос")
        row=token(s,a,p)
    else:
        job=s.one("SELECT * FROM outbox WHERE id=?",(p.get("id",""),))
        require(job and job["status"] in {"uncertain","failed","disabled"},"Задание не требует восстановления",409)
        if op=="job.resolve":
            require(job["status"]=="uncertain","Сначала проверьте неопределённую внешнюю доставку",409)
            if job["kind"]=="compensation": require(a.finance,"Сверка финансовой отправки требует права закупок",403)
            from .delivery import resolved
            resolved(s,job,p.get("external_id",""))
            row={"id":job["id"],"status":"done"}
            publish(s,a,op,row)
            return row
        require(job["status"]!="uncertain" or p.get("confirm") is True,"Сверьте внешнюю доставку и подтвердите повтор",409)
        s.run("UPDATE outbox SET status='queued',attempts=0,next_at=0,error='' WHERE id=?",(job["id"],))
        row={"id":job["id"],"status":"queued"}
    if row.get("kind") in KINDS and a.scope:
        require(a.scope_dirs(row["directions"]),"Результат вне области направлений ключа",403)
    if row.get("kind")=="tasks" and op in {"task.save","task.comment"}:
        s.snapshot(row,a.id)
    publish(s,a,op,row)
    return present(s,a,row) if row.get("kind") in KINDS else row
