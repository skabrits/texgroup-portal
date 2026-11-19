from . import stock
from .access import can_read, readable, source_access
from .config import cfg
from .db import require, uid, now, epoch, pack
from .fields import directions, expect, interval, name, short, stamp


def proposal(s,a,p,old=None):
    v={**(old or {}),**p}
    title=name(v.get("title"))
    start,end=interval(v.get("start"),v.get("end"))
    setup=stamp(v["setup_start"]) if v.get("setup_start") else start
    teardown=stamp(v["teardown_end"]) if v.get("teardown_end") else end
    require(setup<=start and end<=teardown,"Монтаж и демонтаж должны охватывать событие")
    dirs=directions(v.get("directions",[]))
    require(dirs,"Выберите направление")
    room=readable(s,a,v.get("room",""),"rooms")
    items=[]
    ids=set()
    for line in v.get("equipment",[]):
        k=line.get("item")
        require(k not in ids,"Оборудование указано дважды")
        ids.add(k)
        item=readable(s,a,k,"equipment")
        qty=stock.number(line.get("qty",1))
        require(item["tracking"]!="serial" or qty%1000==0,"Укажите целое число экземпляров")
        items.append({"item":k,"qty":stock.display(qty),"note":short(line.get("note",""))})
    return dict(title=title,directions=dirs,start=start,end=end,setup_start=setup,teardown_end=teardown,
        room=room["id"],description=short(v.get("description","")),contacts=short(v.get("contacts",""),1000),
        note=short(v.get("note","")),equipment=items)


def data_fields(v):
    return {k:x for k,x in v.items() if k not in {"title","directions"}}


def announce(s,row):
    if cfg().notifications.queue:
        s.enqueue("queue",f"queue:{row['id']}:{row['version']}",row["id"],{"version":row["version"]})


def change_request(s,a,op,p):
    if op=="request.create":
        v=proposal(s,a,p)
        key=uid()
        readers=p.get("readers",[])
        require(isinstance(readers,list) and len(readers)<=200 and all(isinstance(i,str) and s.one("SELECT id FROM principals WHERE id=?",(i,)) for i in readers),"Некорректный список допущенных сотрудников")
        row=s.put("requests",{**data_fields(v),"readers":readers,"change_type":"initial","event":"","base_version":0},
            title=v["title"],directions=v["directions"],owner=a.id,project=key,key=key,status="draft")
    else:
        old=readable(s,a,p.get("id",""),"requests")
        require(old["owner"]==a.id,"Только организатор может редактировать свою заявку",403)
        require(a.scope_dirs(p.get("directions",old["directions"])),"Направление вне области ключа",403)
        if op=="request.change":
            root=s.get(old["project"],"requests")
            event=s.get(root.get("event",""),"events")
            require(event["status"]=="confirmed","Событие закрыто",409)
            change=p.get("change_type","change")
            require(change in {"change","rehearsal"},"Неизвестный вид изменения")
            defaults={**event}
            if change=="rehearsal": defaults.update(equipment=[],setup_start=None,teardown_end=None)
            elif "start" in p or "end" in p:
                defaults.update(setup_start=None,teardown_end=None)
            v=proposal(s,a,p,defaults)
            row=s.put("requests",{**data_fields(v),"change_type":change,"event":event["id"],"base_version":event["version"]},
                owner=a.id,project=root["id"],title=v["title"],directions=v["directions"],status="submitted")
            announce(s,row)
        else:
            expect(old,p)
            require(old["status"] in {"draft","revision","submitted"},"Заявка уже рассмотрена",409)
            if op=="request.submit":
                require(old["status"]!="submitted","Заявка уже отправлена",409)
                row=s.update(old,status="submitted")
            else:
                v=proposal(s,a,p,old)
                row=s.update(old,**v)
            if row["status"]=="submitted": announce(s,row)
    s.snapshot(row,a.id)
    return row


def calendar_conflicts(s,v,exclude=""):
    warnings=[]
    for e in s.all("events"):
        if e["id"]==exclude or e["status"]!="confirmed": continue
        if not stock.overlap(v["setup_start"],v["teardown_end"],e.get("setup_start",e["start"]),e.get("teardown_end",e["end"])): continue
        require(e["room"]!=v["room"] or not e["room"],"Помещение занято в этом интервале",409)
        if set(v["directions"]) & set(e["directions"]): warnings.append("Пересечение по загрузке команды")
    for e in s.all("external"):
        if e.get("entity")!="calendar" or e["status"]!="active" or e.get("transparent") or e.get("start")==e.get("end"): continue
        src=s.get(e["source"],"sources")
        if not stock.overlap(v["setup_start"],v["teardown_end"],e["start"],e["end"]): continue
        if src.get("room")==v["room"]:
            require(src.get("impact")!="block","Помещение занято по внешнему календарю",409)
            if src.get("impact")=="warn": warnings.append("Пересечение с внешним календарём")
    return list(dict.fromkeys(warnings))


def templates(s,a,v,trigger):
    items=[s.get(line["item"],"equipment") for line in v["equipment"]]
    for t in cfg().task_templates:
        if t.trigger!=trigger: continue
        reference=f"template:{v['id']}:{trigger}:{t.key}"
        if s.one("SELECT reference FROM receipts WHERE domain='template' AND reference=?",(reference,)): continue
        s.put("tasks",dict(description="",assignees=[],equipment=[item["id"] for item in items],priority=t.priority,
            start=None,end=v["setup_start"],checklist=[],subtasks=[],comments=[],links=[],template=t.key),
            title=t.title.format(title=v["title"]),project=v["project"],owner=a.id,directions=t.directions or v["directions"],status="todo")
        s.run("INSERT INTO receipts VALUES('template',?,?)",(reference,"{}"))
    for t in cfg().document_templates:
        matches=[i["title"] for i in items if i["category"] in t.categories]
        if not matches: continue
        selected=dict(v,equipment=", ".join(matches))
        s.put("documents",dict(text=t.text.format_map(selected),hint=t.hint,template=t.key,template_version=t.version,
            request_id=v["id"],data_version=v["version"],equipment=[i["id"] for i in items if i["category"] in t.categories]),
            owner=a.id,title=t.title,directions=v["directions"],project=v["project"],status="draft")


def commit_proposal(s,a,r):
    root=s.get(r["project"],"requests")
    change=r["change_type"]
    event=s.get(r["event"],"events") if change!="initial" else None
    if event:
        require(event["status"]=="confirmed","Событие закрыто",409)
        if change=="change":
            require(event["version"]==r["base_version"],"Утверждённая версия уже изменилась. Создайте новую заявку",409)
    warnings=calendar_conflicts(s,r,event["id"] if change=="change" else "")
    v={k:r[k] for k in ("start","end","setup_start","teardown_end","room","equipment","note","contacts","description")}
    if change=="change":
        ev=s.update(event,**v,title=r["title"],directions=r["directions"],warnings=warnings,request_version=r["version"])
        for b in s.all("bookings",root["id"]):
            if b.get("event_id")==ev["id"] and b["status"] in stock.ACTIVE:
                require(not stock.milli(b,"issued"),"Оборудование уже выдано. Завершите выдачу до переноса",409)
                s.update(b,status="cancelled")
                stock.log(s,a,s.get(b["item"]),"cancel",stock.milli(b,"qty"),b["status"],"cancelled",booking=b["id"],event=root["id"])
    else:
        ev=s.put("events",{**v,"event_type":"rehearsal" if change=="rehearsal" else "event","warnings":warnings,
            "request_version":r["version"]},owner=root["owner"],project=root["id"],title=r["title"],directions=r["directions"],status="confirmed")
    for line in r["equipment"]:
        b=stock.reserve(s,a,{**line,"start":r["setup_start"],"end":r["teardown_end"]},root=root,request_id=r["id"])
        s.update(b,event_id=ev["id"],directions=r["directions"])
    templates(s,a,r,{"initial":"approval","rehearsal":"rehearsal","change":"change"}[change])
    return ev


def decide(s,a,p):
    r=readable(s,a,p.get("id",""),"requests")
    decision=p.get("decision")
    require(decision in {"approve","reject","revise","clarify"},"Неизвестное решение")
    require(a.trusted and set(r["directions"])<=a.directions("decisions"),"Нет права решения по всем направлениям заявки",403)
    expect(r,p)
    require(r["status"]=="submitted","Заявка уже рассмотрена",409)
    reason=short(p.get("reason",""))
    require(decision=="approve" or reason.strip(),"Укажите причину или вопрос")
    target=r.get("event","")
    if decision=="approve":
        target=commit_proposal(s,a,r)["id"]
    status={"approve":"approved","reject":"rejected","revise":"revision","clarify":"submitted"}[decision]
    result=s.update(r,status=status,event=target,decision=decision,reason=reason,decided_by=a.id,decided_at=now(),decided_version=r["version"])
    s.snapshot(result,a.id)
    if cfg().notifications.status_to_organizer:
        s.enqueue("notice",f"decision:{r['id']}:{result['version']}",r["id"],{"person":r["owner"],"decision":decision})
    if decision=="clarify": announce(s,result)
    return result


def message(s,a,p):
    r=readable(s,a,p.get("id",""),"requests")
    root=s.get(r["project"],"requests")
    ev=s.get(root.get("event",""),"events",False)
    require(not ev or ev["status"]=="confirmed","Обсуждение закрыто",409)
    d=p.get("direction")
    require(d in set((ev or root)["directions"])|{"general"},"Направление не входит в заявку")
    require(a.scope_dirs([d]),"Направление вне области ключа",403)
    outbound=a.id!=root["owner"] or p.get("as_team") is True
    if outbound:
        a.operation("message.reply")
        require(a.trusted and d in a.directions("replies"),"Нет права ответа по этому направлению",403)
    else:
        a.operation("message.send")
    text=short(p.get("text",""))
    files=p.get("files",[])
    require(text.strip() or files,"Напишите сообщение или приложите файл")
    # Pre-attached files must have identical conversation scope, so a reply never broadens access.
    for fid in files:
        file=readable(s,a,fid,"files")
        parent=s.get(file["parent"])
        require(parent["kind"]=="messages" and parent["project"]==root["id"] and parent["direction"]==d,"Файл другой переписки",403)
    row=s.put("messages",dict(direction=d,text=text,files=files,author=a.name,as_team=outbound),
        owner=a.id,project=root["id"],directions=[d],title=a.name)
    typ="notice" if outbound else "topic"
    if (outbound and cfg().notifications.messages_to_organizer) or (not outbound and cfg().notifications.direction_topics):
        s.enqueue(typ,"message:"+row["id"],row["id"],{"person":root["owner"],"direction":d})
    return row


def lifecycle(s,a,op,p):
    ev=readable(s,a,p.get("id",""),"events")
    require(ev.get("event_type")=="event","Выберите основное мероприятие")
    root=s.get(ev["project"],"requests")
    if op=="event.archive":
        require(ev["status"]=="confirmed","Уже в архиве",409)
        result=s.update(ev,status="archived",archived_at=epoch())
        for rehearsal in s.all("events",root["id"]):
            if rehearsal["id"]!=ev["id"] and rehearsal["status"]=="confirmed": s.update(rehearsal,status="archived")
    elif op=="event.restore":
        require(ev["status"]=="archived","Событие не в архиве",409)
        calendar_conflicts(s,ev,ev["id"])
        result=s.update(ev,status="confirmed",archived_at=None)
        for rehearsal in s.all("events",root["id"]):
            if rehearsal["id"]!=ev["id"] and rehearsal["status"]=="archived":
                calendar_conflicts(s,rehearsal,rehearsal["id"])
                s.update(rehearsal,status="confirmed")
    else:
        require(ev["status"]=="archived","Перед удалением отправьте в архив",409)
        require(all(stock.outstanding(b)==0 for b in s.all("bookings",root["id"])),"Есть незакрытые выдачи",409)
        result=s.update(ev,status="deleted")
        for b in s.all("bookings",root["id"]):
            if b["status"] in stock.ACTIVE: s.update(b,status="cancelled")
        for k in ("messages","files","documents","tasks","events","requests"):
            for row in s.all(k,root["id"]):
                if row["id"]==ev["id"]: continue
                if k=="files":
                    parent=s.get(row["parent"],required=False)
                    if parent and parent["kind"] in {"purchases","compensations"}: continue
                    s.enqueue("file.delete","file.delete:"+row["id"],row["id"],{"key":row["storage_key"]})
                if k=="requests":
                    s.run("DELETE FROM history WHERE target=?",(row["id"],))
                s.run("DELETE FROM records WHERE id=?",(row["id"],))
        result=s.update(result,title="Удалённое мероприятие",description="",contacts="",equipment=[],note="")
        for msg in s.rows("SELECT * FROM bot_messages WHERE target=?",(root["id"],)):
            s.enqueue("message.delete","tgdel:"+msg["chat"]+":"+msg["message"],ev["id"],{"chat":msg["chat"],"message":msg["message"]})
        s.run("DELETE FROM bot_messages WHERE target=?",(root["id"],))
    for topic in s.rows("SELECT * FROM topic_map WHERE project=?",(root["id"],)):
        s.enqueue(op,op+":"+ev["id"]+":"+str(result["version"])+":"+topic["direction"],ev["id"],topic)
    return result


def calendar(s,a,start,end,layers=None):
    lo,hi=interval(start,end)
    rows=[]
    for e in s.all("events"):
        if not a.allows_kind("events") or not a.scope_dirs(e["directions"]): continue
        if e["status"]!="confirmed" or not stock.overlap(lo,hi,e.get("setup_start",e["start"]),e.get("teardown_end",e["end"])): continue
        if e.get("event_type")=="rehearsal":
            root=s.get(e["project"],"requests",False)
            main=s.get(root.get("event",""),"events",False) if root else None
            if not main or main["status"]!="confirmed": continue
        permitted=can_read(s,a,e)
        if not permitted and not a.organizer: continue
        room=s.get(e["room"],"rooms",False)
        if not permitted and room and not can_read(s,a,room): continue
        rows.append(dict(id=e["id"] if permitted else "",title=e["title"] if permitted else "Занято",kind=e.get("event_type","event"),
            start=e.get("setup_start",e["start"]),end=e.get("teardown_end",e["end"]),room=e["room"],source="",all_day=False,
            project=e["project"] if permitted else "",private=not permitted))
    for e in s.all("external"):
        if e.get("entity")!="calendar" or e["status"]!="active" or not a.allows_kind("external") or not a.scope_dirs(e["directions"]): continue
        src=s.get(e["source"],"sources")
        if layers is not None and src["id"] not in layers: continue
        if not source_access(a,src) or not stock.overlap(lo,hi,e["start"],e["end"]): continue
        details=can_read(s,a,e) and (not e.get("private") or src["owner"]==a.id or a.team and bool(a.directions() & set(src["directions"])))
        rows.append(dict(id=e["id"] if details else "",title=e["title"] if details else "Занято",kind="external",
            start=e["start"],end=e["end"],room=src.get("room",""),source=src["id"],all_day=e.get("all_day",False),private=not details))
    return sorted(rows,key=lambda x:x["start"])
