from datetime import datetime
from . import stock, links, transfers
from .access import can_read, readable, source_access, from_row
from .config import cfg
from .db import require, uid, now, epoch, pack
from .fields import directions, expect, interval, name, short, stamp


def proposal(s,a,p,old=None,*,draft=False):
    v={**(old or {}),**p}
    if old:
        def shifted(key,anchor):
            dt=lambda value: datetime.fromisoformat(stamp(value))
            return (dt(v[anchor])+(dt(old[key])-dt(old[anchor]))).isoformat()
        if p.get("start") and old.get("start") and old.get("end") and "end" not in p:
            v["end"]=shifted("end","start")
        if p.get("start") and old.get("start") and "setup_start" not in p and old.get("setup_start"):
            v["setup_start"]=shifted("setup_start","start")
        if v.get("end") and old.get("end") and "teardown_end" not in p and old.get("teardown_end"):
            v["teardown_end"]=shifted("teardown_end","end")
    title=name(v.get("title"))
    start=stamp(v["start"]) if v.get("start") else None
    end=stamp(v["end"]) if v.get("end") else None
    require(draft or start and end, "Перед отправкой укажите время начала и окончания")
    require(not start or not end or start < end, "Конец должен быть позже начала")
    setup=stamp(v["setup_start"]) if v.get("setup_start") else start
    teardown=stamp(v["teardown_end"]) if v.get("teardown_end") else end
    require((not start or setup<=start) and (not end or end<=teardown),"Монтаж и демонтаж должны охватывать событие")
    dirs=directions(v.get("directions",[]))
    require(draft or dirs,"Выберите направление")
    require(draft or v.get("room"), "Перед отправкой выберите помещение")
    room=readable(s,a,v["room"],"rooms")["id"] if v.get("room") else ""
    items={}
    for line in v.get("equipment",[]):
        k=line.get("item")
        item=readable(s,a,k,"equipment")
        qty=stock.number(line.get("qty",1))
        require(item["tracking"]!="serial" or qty%1000==0,"Укажите целое число экземпляров")
        note=short(line.get("note",""))
        if k in items:
            qty += stock.milli(items[k], "qty")
            note = short("\n".join(filter(None,[items[k]["note"],note])))
        items[k]={"item":k,"qty":stock.display(qty),"note":note}
    return dict(title=title,directions=dirs,start=start,end=end,setup_start=setup,teardown_end=teardown,
        room=room,description=short(v.get("description","")),contacts=short(v.get("contacts",""),1000),
        note=short(v.get("note","")),equipment=list(items.values()))


def data_fields(v):
    return {k:x for k,x in v.items() if k not in {"title","directions"}}


def announce(s,row):
    if cfg().notifications.queue:
        s.enqueue("queue",f"queue:{row['id']}:{row['version']}",row["id"],{"version":row["version"]})


def change_request(s,a,op,p):
    if op=="request.create":
        v=proposal(s,a,p,draft=True)
        key=uid()
        readers=p.get("readers",[])
        require(isinstance(readers,list) and all(isinstance(i,str) for i in readers),
                "Некорректный список допущенных сотрудников")
        for ident in readers:
            person=s.one("SELECT * FROM principals WHERE id=? AND active=1", (ident,))
            require(person and from_row(person).team and from_row(person).human, "Выберите участника техгруппы")
        row=s.put("requests",{**data_fields(v),"readers":readers,"change_type":"initial","event":"","base_version":0},
            title=v["title"],directions=v["directions"],owner=a.id,project=key,key=key,status="draft")
    else:
        old=readable(s,a,p.get("id",""),"requests")
        require(old["owner"]==a.id,"Только организатор может редактировать свою заявку",403)
        require(a.scope_dirs(p.get("directions",old["directions"])),"Направление вне области ключа",403)
        if op=="request.change":
            root=links.active(s,old["project"])
            require(old["status"]=="approved","Выберите утверждённую заявку",409)
            event=readable(s,a,old.get("event",""),"events")
            if p.get("event_version") is not None:
                require(event["version"]==p["event_version"],"Событие уже изменено",409)
            require(event["status"]=="confirmed","Событие закрыто",409)
            change=p.get("change_type","change")
            require(change in {"change","rehearsal"},"Неизвестный вид изменения")
            defaults={**event}
            if change=="rehearsal": defaults.update(equipment=[],setup_start=None,teardown_end=None)
            v=proposal(s,a,p,defaults)
            row=s.put("requests",{**data_fields(v),"change_type":change,"event":event["id"],"base_version":event["version"]},
                owner=a.id,project=root["id"],title=v["title"],directions=v["directions"],status="submitted")
            announce(s,row)
        else:
            expect(old,p)
            require(old["status"] in {"draft","revision","submitted"},"Заявка уже рассмотрена",409)
            if op=="request.submit":
                require(old["status"]!="submitted","Заявка уже отправлена",409)
                proposal(s,a,old)
                row=s.update(old,status="submitted")
            else:
                v=proposal(s,a,p,old,draft=old["status"]=="draft")
                row=s.update(old,**v)
            links.sync_files(s,row)
            if row["status"]=="submitted": announce(s,row)
    s.snapshot(row,a.id)
    return row


def calendar_conflicts(s,v,exclude="",origin=None):
    warnings=[]
    for e in s.all("events"):
        if e["id"]==exclude or e["status"]!="confirmed": continue
        if not stock.overlap(v["setup_start"],v["teardown_end"],e.get("setup_start",e["start"]),e.get("teardown_end",e["end"])): continue
        require(e["room"]!=v["room"] or not e["room"],"Помещение занято в этом интервале",409)
        if set(v["directions"]) & set(e["directions"]): warnings.append("Пересечение по загрузке команды")
    for e in s.all("external"):
        if e["id"]==origin or e.get("entity")!="calendar" or e["status"]!="active" or e.get("transparent") or e.get("start")==e.get("end"): continue
        src=s.get(e["source"],"sources")
        if not stock.overlap(v["setup_start"],v["teardown_end"],e["start"],e["end"]): continue
        if v["room"] and src.get("room")==v["room"]:
            require(src.get("impact")!="block","Помещение занято по внешнему календарю",409)
            if src.get("impact")=="warn": warnings.append("Пересечение с внешним календарём")
    return list(dict.fromkeys(warnings))


def linked(s, row, ev):
    if row.get("event_id"):
        return row["event_id"]==ev["id"]
    # Compatibility with projects created before event links were stored.
    if row.get("request_id"):
        req=s.get(row["request_id"],"requests",False)
        return bool(req and req.get("event")==ev["id"])
    if row.get("template"):
        t=next((t for t in cfg().task_templates if t.key==row["template"]),None)
        if t and t.trigger=="approval": return ev["event_type"]=="event"
        if t and t.trigger=="rehearsal":
            candidates=[e for e in s.all("events",ev["project"]) if e["event_type"]=="rehearsal" and e["setup_start"]==row.get("end")]
            return len(candidates)==1 and candidates[0]["id"]==ev["id"]
    return False


def templates(s,a,v,trigger,ev,old=None):
    items=[s.get(line["item"],"equipment") for line in v["equipment"]]
    project=ev["project"]
    tasks=s.all("tasks",project)
    for t in cfg().task_templates:
        previous=[x for x in tasks if x.get("template")==t.key and linked(s,x,ev)]
        title=t.title.format(title=v["title"])
        equipment=[item["id"] for item in items]
        if previous and old:
            for x in previous:
                if x["status"]=="done": continue
                patch={"event_id":ev["id"]}
                if x["title"]==t.title.format(title=old["title"]): patch["title"]=title
                if x["directions"]==old["directions"] and not t.directions: patch["directions"]=v["directions"]
                if x["equipment"]==[i["item"] for i in old["equipment"]]: patch["equipment"]=equipment
                if x["end"]==old["setup_start"] and (not x["start"] or x["start"]<=v["setup_start"]):
                    patch["end"]=v["setup_start"]
                if any(x.get(k)!=value for k,value in patch.items()):
                    changed=s.update(x,**patch)
                    links.sync_files(s,changed)
                    s.snapshot(changed,a.id)
            continue
        if t.trigger!=trigger: continue
        created=s.put("tasks",dict(description="",assignees=[],equipment=equipment,priority=t.priority,
            start=None,end=v["setup_start"],checklist=[],subtasks=[],comments=[],links=[],template=t.key,event_id=ev["id"]),
            title=title,project=project,owner=a.id,directions=t.directions or v["directions"],status="todo")
        s.snapshot(created,a.id)
    docs=[d for d in s.all("documents",project) if d.get("current",True) and linked(s,d,ev)]
    planned = {b["item"]: b for b in s.all("bookings", project)
               if b.get("event_id") == ev["id"] and b["status"] in stock.ACTIVE}

    def paperwork(item):
        if item["category"] != "dean":
            return True
        booking = planned.get(item["id"], {})
        if ev.get("room") in transfers.storage_rooms(item, booking):
            return False
        places = {item["unit_state"][key]["place"] for key in booking.get("instances", [])
                  if key in item.get("unit_state", {})}
        if not places:
            places = {k for k, qty in item.get("locations", {}).items() if qty}
        return any(transfers.between(s, place.partition("|")[0], ev.get("room")) for place in places)

    for t in cfg().document_templates:
        matches = [i for i in items if i["category"] in t.categories and paperwork(i)]
        if not matches: continue
        chosen=dict(v,equipment=", ".join(i["title"] for i in matches))
        text=t.text.format_map(chosen)
        ids=[i["id"] for i in matches]
        previous=next((d for d in docs if d.get("template")==t.key),None)
        if previous and previous.get("generated_text",previous["text"])==text and previous["equipment"]==ids and (
            previous.get("template_version")==t.version and previous["directions"]==v["directions"]
            and all(old[k]==v[k] for k in ("room","setup_start","teardown_end","start","end","contacts","equipment"))):
            docs.remove(previous)
            continue
        s.put("documents",dict(text=text,generated_text=text,hint=t.hint,template=t.key,template_version=t.version,
            request_id=v["id"],event_id=ev["id"],current=True,data_version=v["version"],equipment=ids),
            owner=a.id,title=t.title,directions=v["directions"],project=project,status="draft")
    for doc in docs:
        s.update(doc,current=False,prior_status=doc["status"],status="superseded",superseded_by_request=v["id"])


def commit_proposal(s,a,r):
    root=s.get(r["project"],"requests")
    change=r["change_type"]
    event=s.get(r["event"],"events") if change!="initial" else None
    changing=change=="change"
    if event:
        links.active(s,root["id"])
        require(event["status"]=="confirmed","Событие закрыто",409)
        if changing:
            require(event["version"]==r["base_version"],"Утверждённая версия уже изменилась. Создайте новую заявку",409)
            require(set(event["directions"])<=a.directions("decisions", "request.approve") and a.scope_dirs(event["directions"]),
                    "Нет права изменять исходные направления события",403)
    warnings=calendar_conflicts(s,r,event["id"] if changing else "",root.get("external_origin") if change!="rehearsal" else None)
    v={k:r[k] for k in ("start","end","setup_start","teardown_end","room","equipment","note","contacts","description")}
    v.update(warnings=warnings,request_version=r["version"],request_id=r["id"])
    if changing:
        ev=s.update(event,**v,title=r["title"],directions=r["directions"])
        for other in s.all("requests",root["id"]):
            if (other["id"]!=r["id"] and other.get("event")==ev["id"] and other["change_type"]=="change"
                    and other["status"] in {"submitted","revision","draft"}):
                stale=s.update(other,status="superseded",reason="Утверждена другая версия события")
                s.snapshot(stale,a.id)
        if ev["event_type"]=="event" and event["directions"]!=ev["directions"]:
            root=s.update(root,current_directions=ev["directions"])
            links.sync_files(s,root)
            s.snapshot(root,a.id)
    else:
        ev=s.put("events",{**v,"event_type":"rehearsal" if change=="rehearsal" else "event"},
            owner=root["owner"],project=root["id"],title=r["title"],directions=r["directions"],status="confirmed")
    needed={line["item"]:line for line in r["equipment"]}
    replaced = {}
    if changing:
        bookings=s.all("bookings",root["id"])
        active_items={x["item"] for x in bookings if x.get("event_id")==ev["id"] and x["status"] in stock.ACTIVE}
        shifted=[]
        for b in bookings:
            if b.get("anchor_event")==ev["id"] and b["status"] in stock.ACTIVE and b.get("follow_event"):
                if any(event[k]!=ev[k] for k in ("setup_start","teardown_end","room","directions")):
                    require(not stock.outstanding(b),"Сначала закройте выдачу по связанной задаче",409)
                    def move(key,field):
                        dt=datetime.fromisoformat
                        return (dt(ev[field])+(dt(b[key])-dt(event[field]))).isoformat()
                    start,end=interval(move("start","setup_start"),move("end","teardown_end"))
                    decision = stock.booking_approval(s, s.get(b["item"],"equipment"), b["policy"], b)
                    prior = decision.pop("status")
                    shifted.append(s.update(b,start=start,end=end,status="rescheduling",prior_status=prior,
                        directions=ev["directions"], **decision))
            if b.get("event_id")!=ev["id"]: continue
            line=needed.get(b["item"])
            if b["status"] not in stock.ACTIVE:
                # A description edit does not resurrect consumed, returned or explicitly denied resources.
                if line and all(event[k]==ev[k] for k in ("room","equipment","setup_start","teardown_end")) and (
                        b["start"]==ev["setup_start"] and b["end"]==ev["teardown_end"]) and b["item"] not in active_items:
                    del needed[b["item"]]
                continue
            same=bool(line and line["qty"]==b["qty"] and b["start"]==ev["setup_start"] and b["end"]==ev["teardown_end"])
            if not same:
                if line:
                    replaced[b["item"]] = b
                stock.release(s,a,b,"cancelled")
                continue
            patch=dict(request_id=r["id"],directions=r["directions"],note=line["note"])
            if b["policy"]!="none" and any(event[k]!=ev[k] for k in ("start","end","room","contacts","title","equipment","directions")):
                require(not stock.outstanding(b),"Сначала завершите выдачу по прежнему согласованию",409)
                patch.update(stock.booking_approval(s, s.get(b["item"],"equipment"), b["policy"], b))
            s.update(b,**patch)
            del needed[b["item"]]
        for b in shifted: stock.restore(s,a,b)
    for line in needed.values():
        b=stock.reserve(s,a,{**line,"start":r["setup_start"],"end":r["teardown_end"]},
                        root=root,request_id=r["id"],previous=replaced.get(line["item"]))
        s.update(b,event_id=ev["id"],directions=r["directions"])
    templates(s,a,r,{"initial":"approval","rehearsal":"rehearsal","change":"change"}[change],ev,event if changing else None)
    links.sync_docs(s,root["id"])
    if change != "rehearsal" and not root.get("readers") and cfg().notifications.direction_topics:
        for direction in ev["directions"]:
            if cfg().telegram.routes.get(direction):
                s.enqueue("topic.ensure", f"topic:{root['id']}:{direction}", ev["id"], {"direction": direction})
    return ev


def decide(s,a,p):
    r=readable(s,a,p.get("id",""),"requests")
    decision=p.get("decision")
    require(decision in {"approve","reject","revise","clarify"},"Неизвестное решение")
    require(a.trusted and set(r["directions"])<=a.directions("decisions", "request." + decision),"Нет права решения по всем направлениям заявки",403)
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
    links.active(s,root["id"])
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
    group=s.all("events",root["id"])
    bookings=s.all("bookings",root["id"])
    if op=="event.archive":
        require(ev["status"]=="confirmed","Уже в архиве",409)
        for b in bookings:
            if b["status"] in stock.ACTIVE:
                stock.release_unissued(s,a,b,"suspended")
        result=s.update(ev,status="archived",archived_at=epoch())
        for rehearsal in group:
            if rehearsal["id"]!=ev["id"] and rehearsal["status"]=="confirmed":
                s.update(rehearsal,status="archived")
        for req in s.all("requests",root["id"]):
            if req["status"] in {"draft","submitted","revision"}:
                s.snapshot(s.update(req,status="superseded",reason="Мероприятие перенесено в архив"),a.id)
        for task in s.all("tasks",root["id"]):
            if task["status"] not in {"archived","done"}:
                s.snapshot(s.update(task,status="archived",prior_status=task["status"]),a.id)
        for doc in s.all("documents",root["id"]):
            if doc.get("current",True): s.update(doc,archived=True)
    elif op=="event.restore":
        require(ev["status"]=="archived","Событие не в архиве",409)
        warnings=calendar_conflicts(s,ev,ev["id"],root.get("external_origin"))
        result=s.update(ev,status="confirmed",archived_at=None,warnings=warnings)
        for rehearsal in group:
            if rehearsal["id"]!=ev["id"] and rehearsal["status"]=="archived":
                warnings=calendar_conflicts(s,rehearsal,rehearsal["id"])
                s.update(rehearsal,status="confirmed",warnings=warnings)
        for b in bookings:
            if b["status"]=="suspended": stock.restore(s,a,b)
        for task in s.all("tasks",root["id"]):
            if task["status"]=="archived" and task.get("prior_status"):
                s.snapshot(s.update(task,status=task["prior_status"],prior_status=None),a.id)
        for doc in s.all("documents",root["id"]):
            if doc.get("archived"): s.update(doc,archived=False)
    else:
        require(ev["status"]=="archived","Перед удалением отправьте в архив",409)
        require(all(stock.outstanding(b)==0 for b in bookings),"Есть незакрытые выдачи",409)
        result=s.update(ev,status="deleted")
        for b in s.all("bookings",root["id"]):
            s.update(b,status="cancelled" if b["status"] in stock.ACTIVE|{"suspended"} else b["status"],
                     note="",private_note="",task="",request_id="",event_id="",anchor_event="",holder="",project_deleted=True)
        for purchase in s.all("purchases",root["id"]):
            s.update(purchase,task="",project_deleted=True)
        for k in ("messages","files","documents","tasks","events","requests"):
            for row in s.all(k,root["id"]):
                if row["id"]==ev["id"]: continue
                if k=="files":
                    parent=s.get(row["parent"],required=False)
                    if parent and parent["kind"] in {"purchases","compensations"}: continue
                    s.enqueue("file.delete","file.delete:"+row["id"],row["id"],{"key":row["storage_key"]})
                if k in {"requests","tasks","documents"}:
                    s.run("DELETE FROM history WHERE target=?",(row["id"],))
                s.run("DELETE FROM records WHERE id=?",(row["id"],))
        result=s.update(result,title="Удалённое мероприятие",description="",contacts="",equipment=[],note="",request_id="")
        for msg in s.rows("SELECT * FROM bot_messages WHERE target=?",(root["id"],)):
            s.enqueue("message.delete","tgdel:"+msg["chat"]+":"+msg["message"],ev["id"],{"chat":msg["chat"],"message":msg["message"]})
        s.run("DELETE FROM bot_messages WHERE target=?",(root["id"],))
        for topic in s.rows("SELECT chat,thread FROM telegram_private_topics WHERE project=?", (root["id"],)):
            s.enqueue("dm.topic.delete", f"dm-delete:{topic['chat']}:{topic['thread']}", ev["id"], topic)
        s.run("DELETE FROM telegram_private_topics WHERE project=?", (root["id"],))
    for topic in s.rows("SELECT * FROM topic_map WHERE project=?",(root["id"],)):
        s.enqueue(op,op+":"+ev["id"]+":"+str(result["version"])+":"+topic["direction"],ev["id"],topic)
    return result


def calendar(s,a,start,end,layers=None):
    lo,hi=interval(start,end)
    rows=[]
    converted=set()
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
        if e.get("event_type")=="event" and e["project"]:
            root=s.get(e["project"],"requests",False)
            if root and root.get("external_origin"):
                converted.add((root["external_origin"],e["start"],e["end"],e["room"]))
        rows.append(dict(id=e["id"] if permitted else "",title=e["title"] if permitted else "Занято",kind=e.get("event_type","event"),
            start=e.get("setup_start",e["start"]),end=e.get("teardown_end",e["end"]),room=e["room"],source="",all_day=False,
            project=e["project"] if permitted else "",private=not permitted))
    for e in s.all("external"):
        if e.get("entity")!="calendar" or e["status"]!="active" or not a.group_allows("events") or not a.allows_kind("external") or not a.scope_dirs(e["directions"]): continue
        src=s.get(e["source"],"sources")
        if (e["id"],e["start"],e["end"],src.get("room")) in converted: continue
        if layers is not None and src["id"] not in layers: continue
        if not source_access(a,src) or not stock.overlap(lo,hi,e["start"],e["end"]): continue
        details=can_read(s,a,e) and (not e.get("private") or src["owner"]==a.id or a.team and bool(a.directions() & set(src["directions"])))
        rows.append(dict(id=e["id"] if details else "",title=e["title"] if details else "Занято",kind="external",
            start=e["start"],end=e["end"],room=src.get("room",""),source=src["id"],all_day=e.get("all_day",False),private=not details))
    return sorted(rows,key=lambda x:x["start"])
