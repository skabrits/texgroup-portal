import json
import os
import secrets
from . import events, sources, stock, work
from .access import readable, present
from .permissions import ACTIONS, KINDS, SELF_SERVICE, STOCK
from .config import cfg, demo
from .db import Problem, require, digest, uid, now, pack
from .fields import directions, name, short, interval
from .identity import challenge, credential_digest


def token(s,a,p):
    if p.get("id"):
        count=s.run("DELETE FROM tokens WHERE id=? AND owner=?",(p["id"],a.id)).rowcount
        require(count,"Ключ не найден",404)
        return {"id":p["id"],"status":"revoked"}
    ops=p.get("operations",[])
    kinds=p.get("entities",[])
    dirs=p.get("directions",[])
    require(isinstance(dirs,list) and all(isinstance(d,str) for d in dirs), "Проверьте направления")
    require(isinstance(ops,list) and set(ops)<=a.operations()-{"token.create","token.revoke","telegram.link","telegram.unlink"} and set(ops)<=set(ACTIONS)|{"source.code"},
        "Ключ не может получить эти операции",403)
    require(isinstance(kinds,list) and kinds and set(kinds)<=KINDS-{"tokens","jobs"},"Некорректные сущности ключа")
    require(all(a.group_allows(k) for k in kinds),"Группы запрещают доступ к выбранным разделам",403)
    from .workspace import task_choices
    require(not dirs or set(dirs)<=a.directions().union(task_choices(s,a)),"Область ключа выходит за направления владельца",403)
    raw=secrets.token_urlsafe(40)
    key=uid()
    scopes={"operations":ops,"entities":kinds,"directions":dirs}
    s.run("INSERT INTO tokens VALUES(?,?,?,?,?,?)",(key,credential_digest("api",raw),a.id,name(p.get("name")),pack(scopes),now()))
    return {"id":key,"token":raw,**scopes}


def publish(s,a,op,row):
    ident=row.get("id","")
    version=row.get("version",0)
    detail = {"version": version, "channel": a.channel}
    if op == "equipment.autoapprove":
        detail["enabled"] = bool(row.get("auto_approval"))
    s.audit(a.id,op,ident,detail)
    if row.get("kind") in KINDS:
        project=row.get("project")
        for t in cfg().task_templates:
            if t.trigger!=op or not project: continue
            key=f"operation:{op}:{ident}:{version}:{t.key}"
            if s.one("SELECT reference FROM receipts WHERE domain='template' AND reference=?",(key,)): continue
            data = dict(description="", assignees=[], equipment=[], priority=t.priority, start=None, end=None,
                        checklist=[], subtasks=[], comments=[], links=[], template=t.key)
            target_dirs = t.directions or row["directions"]
            if row["kind"] == "tasks":
                # A template may quote the parent title. Keep its restricted audience.
                if row.get("visibility") == "groups":
                    data.update(visibility="groups", visibility_groups=row["visibility_groups"])
                elif any(d.startswith("internal-") for d in row["directions"]):
                    target_dirs = row["directions"]
            s.put("tasks", data, title=t.title.format(title=row["title"]), project=project,
                  owner=a.id, directions=target_dirs, status="todo")
            s.run("INSERT INTO receipts VALUES('template',?,?)",(key,"{}"))
        for key,sub in cfg().webhooks.items():
            if op in sub.events and row["kind"] in sub.entities:
                s.enqueue("webhook",f"hook:{key}:{op}:{ident}:{version}",ident,{"key":key,"action":op,"version":version})
        if op in {"message.send","message.reply"} and a.channel!="mattermost":
            for d,entry in cfg().mattermost.items():
                if d==row.get("direction") and entry.channel:
                    s.enqueue("mattermost","mm:"+row["id"],row["id"],{"direction":d})


def check_payload(actor, op, payload):
    if op == "request.change":
        actor.action("request.rehearsal" if payload.get("change_type") == "rehearsal" else op)
    elif op == "document.save":
        status = payload.get("status", "draft")
        if status in ("sent", "confirmed", "declined"):
            actor.action("document." + status)
        else:
            actor.action("document.save")


def execute(s,a,op,p):
    require(op in ACTIONS,"Операция не найдена",404)
    require(isinstance(p,dict),"Ожидается JSON-объект")
    if op=="message.send":
        # Transport name cannot downgrade a team reply into an organizer message.
        root=s.get(p.get("id",""),"requests")
        if root["owner"]!=a.id or p.get("as_team"): op="message.reply"
    a.operation(op)
    check_payload(a,op,p)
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
    elif op=="equipment.autoapprove": row=stock.set_auto_approval(s,a,p)
    elif op in SELF_SERVICE: row=stock.self_service(s,a,op,p)
    elif op in STOCK or op=="stock.consent": row=stock.change(s,a,op,p)
    elif op.startswith("event."): row=events.lifecycle(s,a,op,p)
    elif op.startswith("task."): row=work.task(s,a,op,p)
    elif op=="document.save": row=work.document(s,a,p)
    elif op=="purchase.save": row=work.purchase(s,a,p)
    elif op.startswith("purchase."): row=work.receive(s,a,p,op=="purchase.correct")
    elif op.startswith("compensation."): row=work.compensation(s,a,op,p)
    elif op.startswith("source."): row=sources.command(s,a,op,p)
    elif op=="external.note":
        old=readable(s,a,p.get("id",""),"external")
        sources.permit(s.get(old["source"],"sources"), op)
        links=[]
        for target in p.get("local_links",[]):
            links.append(readable(s,a,target)["id"])
        row=s.update(old,local_note=short(p.get("note","")),local_links=links)
    elif op=="external.convert":
        a.operation("request.create")
        require(a.allows_kind("requests"),"Требуется доступ к заявкам",403)
        old=readable(s,a,p.get("id",""),"external")
        sources.permit(s.get(old["source"],"sources"), op)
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
        if job["kind"]=="compensation": a.operation("compensation.send")
        if op=="job.resolve":
            require(job["status"]=="uncertain","Сначала проверьте неопределённую внешнюю доставку",409)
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
