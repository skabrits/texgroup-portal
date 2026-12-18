from .access import readable
from . import links
from .config import cfg
from .db import require, now, uid
from .fields import display, interval, name, number, short, urls

ACTIVE = {"reserved","awaiting","issued"}


def milli(row,key):
    return number(row.get(key,0),positive=False)


def location(room,shelf):
    return room+"|"+shelf


def log(s,a,item,action,qty,before,after,**links):
    data=dict(item=item["id"],action=action,qty=display(qty),before=before,after=after,at=now(),actor=a.id,**links)
    s.put("movements",data,owner=a.id,project=links.get("event",""),title=item["title"],status=action)
    s.audit(a.id,"stock."+action,item["id"],{"qty":display(qty),**links})


def item_save(s,a,p):
    row=readable(s,a,p["id"],"equipment") if p.get("id") else {}
    require(not row.get("source"),"Карточка ведётся внешним источником",409)
    v={**row,**p}
    title=name(v.get("title"))
    category=v.get("category","free")
    tracking=v.get("tracking","serial")
    require(category in cfg().categories and tracking in {"serial","bulk","consumable"},"Некорректная категория или учёт")
    n=number(v.get("qty",1),positive=False)
    require(n>=0 and (tracking!="serial" or n%1000==0 and n<=1000000),"Некорректное число экземпляров")
    room=s.get(v.get("room",""),"rooms")["id"]
    shelf=short(v.get("shelf",""),100)
    values=dict(category=category,tracking=tracking,unit=name(v.get("unit","шт."),limit=30),
        inventory=short(v.get("inventory",""),100),owner_name=short(v.get("owner_name",""),160),
        responsible=short(v.get("responsible",""),160),condition=short(v.get("condition","Исправно"),120),
        visible=bool(v.get("visible",False)),links=urls(v.get("links",[])),private_note=short(v.get("private_note","")),
        room=room,shelf=shelf)
    if row:
        require(n==milli(row,"qty") and tracking==row["tracking"],"Количество меняется складской операцией",409)
        if category!=row["category"] or values["unit"]!=row["unit"]:
            require(not any(b["item"]==row["id"] and b["status"] in ACTIVE|{"suspended"} for b in s.all("bookings")),
                    "Сначала закройте брони этой позиции",409)
        return s.update(row,title=title,**values)
    instances=[uid() for _ in range(n//1000)] if tracking=="serial" else []
    result=s.put("equipment",{**values,"qty":display(n),"locations":{location(room,shelf):display(n)},"instances":instances},
        title=title,owner=a.id)
    if n: log(s,a,result,"opening",n,0,display(n),room=room,shelf=shelf)
    return result


def outstanding(b):
    return milli(b,"issued")-milli(b,"returned")-milli(b,"consumed")


def overlap(a,b,c,d):
    return a<d and c<b


def availability(s,item,start,end,exclude=()):
    # Peak simultaneous use, including open overdue loans. Half-open time intervals.
    edges=[]
    occupied=set()
    stamp=now()
    for b in s.all("bookings"):
        if b["id"] in exclude or b["item"]!=item["id"] or b["status"] not in ACTIVE:
            continue
        lo,hi=b["start"],b["end"]
        if outstanding(b)>0 and b.get("issued_at"):
            lo=min(lo,b["issued_at"])
        if outstanding(b)>0 and hi<=stamp:
            hi="9999"
        if not overlap(start,end,lo,hi): continue
        remaining=milli(b,"qty")-milli(b,"returned")-milli(b,"consumed")
        if hi=="9999": remaining=outstanding(b)
        edges.extend([(max(start,lo),remaining),(min(end,hi),-remaining)])
        occupied.update(b.get("instances",[]))
    peak=current=0
    for _,delta in sorted(edges):
        current+=delta
        peak=max(peak,current)
    return max(0,milli(item,"qty")-peak),occupied


def summary(s,item):
    t=now()
    from datetime import datetime,timedelta
    next_second=(datetime.fromisoformat(t)+timedelta(seconds=1)).isoformat()
    available,_=availability(s,item,t,next_second)
    on_hand=sum(number(q,positive=False) for q in item.get("locations",{}).values())
    positions=[]
    for key,qty in item.get("locations",{}).items():
        if qty:
            room,_,shelf=key.partition("|")
            positions.append({"room":room,"shelf":shelf,"qty":qty,"holder":"","status":"stored"})
    bookings=[b for b in s.all("bookings") if b["item"]==item["id"] and b["status"] in ACTIVE]
    for b in bookings:
        if outstanding(b)>0:
            for key,qty in held(b).items():
                room,_,shelf=key.partition("|")
                if qty: positions.append({"room":room,"shelf":shelf,"qty":display(qty),"holder":b.get("holder",""),"status":"issued"})
    return {**item,"available":display(available),"on_hand":display(on_hand),
        "issue_policy":cfg().categories[item["category"]].approval,
        "positions":positions,"current_room":next((p["room"] for p in positions),"")}


def held(booking):
    previous=booking.get("held_locations")
    if previous is None: return {location(booking["room"],booking["shelf"]):outstanding(booking)}
    return {k:number(q,positive=False) for k,q in previous.items()}


def draw(balances,qty,first,strict):
    keys=[first] if strict else [first,*[k for k in balances if k!=first]]
    for k in keys:
        amount=min(balances.get(k,0),qty)
        if amount:
            balances[k]-=amount
            qty-=amount
    require(qty==0,"В указанном месте недостаточно выданного остатка",409)


def reserve(s,a,p,*,root=None,request_id=""):
    item=readable(s,a,p.get("item",""),"equipment") if root is None else s.get(p["item"],"equipment")
    require(not item.get("source"),"Сначала сопоставьте внешнюю позицию с локальным складом",409)
    start,end=interval(p.get("start"),p.get("end"))
    qty=number(p.get("qty",1))
    if item["tracking"]=="serial": require(qty%1000==0,"Экземпляры бронируются поштучно")
    available,occupied=availability(s,item,start,end)
    free=[i for i in item.get("instances",[]) if i not in occupied]
    require(qty<=available and (item["tracking"]!="serial" or len(free)>=qty//1000),
        "Недостаточно доступного оборудования на выбранный интервал",409)
    policy=cfg().categories[item["category"]].approval
    project,dirs=(root["id"],root["directions"]) if root else links.resolve(s,a,p,booking=True)
    anchor=""
    follow=False
    if project and not root:
        ref=s.get(p["task"],"tasks") if p.get("task") else {}
        anchor=ref.get("event_id") or s.get(project,"requests")["event"]
        ev=s.get(anchor,"events")
        require(ev["project"]==project and ev["status"]=="confirmed","Проверьте связь брони с мероприятием",409)
        follow=p.get("follow_event",False)
        require(type(follow) is bool,"Параметр follow_event должен быть логическим")
    elif p.get("follow_event"):
        require(False,"Для переноса вместе с мероприятием нужен проект")
    booking=s.put("bookings",dict(item=item["id"],qty=display(qty),unit=item["unit"],start=start,end=end,
        anchor_event=anchor,follow_event=follow,
        approval="confirmed" if policy=="none" else "pending",policy=policy,note=short(p.get("note","")),
        issued=0,returned=0,consumed=0,room=item["room"],shelf=item["shelf"],
        instances=free[:qty//1000] if item["tracking"]=="serial" else [],request_id=request_id,task=p.get("task","")),
        owner=a.id,project=project,directions=dirs,
        title=item["title"],status="reserved" if policy=="none" else "awaiting")
    log(s,a,item,"reserve",qty,None,booking["status"],booking=booking["id"],event=project)
    return booking


def shift(item,room,shelf,delta):
    balances=dict(item.get("locations",{}))
    k=location(room,shelf)
    n=number(balances.get(k,0),positive=False)+delta
    require(n>=0,"В выбранном помещении недостаточный физический остаток",409)
    balances[k]=display(n)
    return balances


def change(s,a,op,p):
    if op=="equipment.save": return item_save(s,a,p)
    if op=="room.save":
        title=name(p.get("title"))
        if p.get("id"):
            return s.update(readable(s,a,p["id"],"rooms"),title=title,visible=bool(p.get("visible")))
        return s.put("rooms",{"visible":bool(p.get("visible"))},title=title,owner=a.id)
    if op=="stock.reserve": return reserve(s,a,p)
    b=readable(s,a,p.get("id",""),"bookings")
    item=s.get(b["item"],"equipment")
    require(b["status"] in ACTIVE,"Бронь уже завершена",409)
    if op not in {"stock.return","stock.consume","stock.cancel"}: links.active(s,b["project"])
    fields={}
    qty=0
    if op=="stock.approval":
        approval=p.get("status")
        require(approval in {"pending","confirmed","unavailable"} and not milli(b,"issued"),"Недопустимый статус",409)
        require(approval!="confirmed" or b.get("document_state")!="declined","Есть отклонённые документы",409)
        fields=dict(approval=approval,status={"confirmed":"reserved","pending":"awaiting","unavailable":"cancelled"}[approval],
            assessment=short(p.get("assessment",""),100),private_note=short(p.get("note","")))
    elif op=="stock.cancel":
        require(not outstanding(b),"Сначала завершите выдачу",409)
        fields["status"]="cancelled"
    else:
        qty=number(p.get("qty",b["qty"]))
        locations=held(b)
        require(item["tracking"]!="serial" or qty%1000==0,"Учитывается целое число экземпляров")
        if op=="stock.issue":
            require(b["approval"]=="confirmed" and b.get("document_state")!="declined","Нет обязательного согласования",409)
            require(milli(b,"issued")+qty<=milli(b,"qty"),"Превышен резерв",409)
            t=now()
            require(t<b["end"],"Срок брони истёк",409)
            free,busy=availability(s,item,max(t,b["start"]),b["end"],[b["id"]])
            require(qty+outstanding(b)<=free and not set(b.get("instances",[]))&busy,
                    "Интервал занят, проверьте просроченные выдачи",409)
            if t<b["start"]:
                free,busy=availability(s,item,t,b["start"],[b["id"]])
                require(qty+outstanding(b)<=free and not set(b.get("instances",[]))&busy,"Ранняя выдача пересекается с другой бронью",409)
            room=p.get("room") or item["room"]
            s.get(room,"rooms")
            shelf=p.get("shelf",item["shelf"])
            balances=shift(item,room,shelf,-qty)
            s.update(item,locations=balances)
            to_room=p.get("to_room") or b["room"]
            s.get(to_room,"rooms")
            to_shelf=p.get("to_shelf",b["shelf"])
            where=location(to_room,to_shelf)
            locations[where]=locations.get(where,0)+qty
            fields.update(issued=display(milli(b,"issued")+qty),issued_at=b.get("issued_at") or t,status="issued",holder=p.get("holder",a.id))
        elif op=="stock.move":
            draw(locations,qty,location(p.get("from_room",b["room"]),p.get("from_shelf",b["shelf"])),"from_room" in p)
            fields.update(room=s.get(p.get("room",""),"rooms")["id"],shelf=short(p.get("shelf",""),100))
            where=location(fields["room"],fields["shelf"])
            locations[where]=locations.get(where,0)+qty
        else:
            require(qty<=outstanding(b),"Превышено количество на руках",409)
            draw(locations,qty,location(p.get("from_room",b["room"]),p.get("from_shelf",b["shelf"])),"from_room" in p)
            if op=="stock.consume":
                require(item["tracking"]=="consumable","Списываются только расходники",409)
                free,_=availability(s,item,"0000","9999",[b["id"]])
                require(qty<=free,"Списание затрагивает другие резервы",409)
                fields["consumed"]=display(milli(b,"consumed")+qty)
                s.update(item,qty=display(milli(item,"qty")-qty))
            else:
                room=p.get("room") or item["room"]
                s.get(room,"rooms")
                shelf=p.get("shelf",item["shelf"])
                s.update(item,locations=shift(item,room,shelf,qty))
                fields["returned"]=display(milli(b,"returned")+qty)
                if item["tracking"]=="serial": fields["instances"]=b["instances"][qty//1000:]
            if outstanding({**b,**fields})==0 and milli(b,"issued")<milli(b,"qty"):
                fields["status"]="reserved"
            if outstanding({**b,**fields})==0 and milli(b,"issued")==milli(b,"qty"):
                fields["status"]="spent" if milli({**b,**fields},"consumed")==milli(b,"qty") else "returned"
        fields["held_locations"]={k:display(v) for k,v in locations.items() if v}
    changed=s.update(b,**fields)
    log(s,a,item,op.split(".")[-1],qty,{"status":b["status"],"room":b["room"],"out":display(outstanding(b))},
        {"status":changed["status"],"room":changed["room"],"out":display(outstanding(changed))},booking=b["id"],event=b["project"])
    return changed


def release(s,a,b,status):
    require(not outstanding(b),"Есть незакрытая выдача. Верните или спишите остаток",409)
    s.update(b,status=status,prior_status=b["status"])
    log(s,a,s.get(b["item"]),"suspend" if status=="suspended" else "cancel",milli(b,"qty")-milli(b,"issued"),
        b["status"],status,booking=b["id"],event=b["project"])


def restore(s,a,b):
    item=s.get(b["item"],"equipment")
    qty=milli(b,"qty")-milli(b,"returned")-milli(b,"consumed")
    free,occupied=availability(s,item,b["start"],b["end"])
    require(qty<=free and not set(b["instances"])&occupied and set(b["instances"])<=set(item["instances"]),
            "Бронь нельзя восстановить. Проверьте доступный остаток и экземпляры",409)
    policy=cfg().categories[item["category"]].approval
    require(policy==b["policy"],"Изменились правила согласования",409)
    s.update(b,status=b["prior_status"],prior_status=None)
    log(s,a,item,"restore",qty,b["status"],b["prior_status"],booking=b["id"],event=b["project"])
