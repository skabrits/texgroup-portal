from datetime import date
from decimal import Decimal, InvalidOperation
from . import stock, links
from .access import readable, from_row, task_directions_allowed
from .config import cfg
from .db import require, uid, now, epoch, pack, Problem
from .fields import directions, display, expect, name, number, short, stamp, urls


def task(s,a,op,p):
    row=readable(s,a,p["id"],"tasks") if p.get("id") else {}
    require(not row.get("source"),"Внешние поля доступны для чтения",409)
    if row: links.active(s,row["project"])
    if op=="task.comment":
        require(row,"Выберите задачу")
        entry={"author":a.name,"at":now(),"text":name(p.get("text"),"Комментарий",10000)}
        return s.update(row,comments=[*row.get("comments",[]),entry])
    v={**row,**p}
    dirs=directions(v.get("directions",[]))
    require(task_directions_allowed(a, row.get("owner", a.id), dirs), "Нет доступа к направлению", 403)
    project,_=links.resolve(s,a,{"project":v.get("project")})
    if row and project!=row["project"]:
        require(not row.get("event_id") and not row.get("template") and not any(
            x.get("task")==row["id"] for kind in ("bookings","purchases") for x in s.all(kind)),
            "Нельзя сменить проект задачи со связанными записями",409)
    for ident in v.get("equipment",[]): readable(s,a,ident,"equipment")
    for ident in v.get("assignees",[]):
        require(s.one("SELECT id FROM principals WHERE id=?",(ident,)),"Исполнитель не найден")
    status=v.get("status","todo")
    require(status in {"todo","doing","done","blocked"},"Неизвестный статус задачи")
    priority=v.get("priority","normal")
    require(priority in {"low","normal","high","urgent"},"Неизвестный приоритет")
    start=stamp(v["start"]) if v.get("start") else None
    end=stamp(v["end"]) if v.get("end") else None
    require(not start or not end or start<=end,"Некорректные сроки")
    lists={}
    for key in ("subtasks","checklist"):
        items=v.get(key,[])
        require(isinstance(items,list),"Ожидается список")
        clean=[]
        for item in items:
            if isinstance(item,str): item={"text":item,"done":False}
            require(isinstance(item,dict),"Недопустимый пункт списка")
            clean.append({"text":name(item.get("text",item.get("title")),"Пункт",500),"done":bool(item.get("done"))})
        lists[key]=clean
    values=dict(description=short(v.get("description","")),equipment=v.get("equipment",[]),assignees=v.get("assignees",[]),
        priority=priority,start=start,end=end,links=urls(v.get("links",[])),comments=row.get("comments",[]),**lists)
    meta=dict(title=name(v.get("title")),project=project,directions=dirs,status=status)
    if row:
        if status=="done" and row["status"]!="done":
            for b in s.all("bookings",project):
                if b.get("task")==row["id"] and b["status"] in stock.ACTIVE:
                    stock.release_unissued(s,a,b,"cancelled")
        changed=s.update(row,**meta,**values)
        links.sync_files(s,changed)
        return changed
    return s.put("tasks",values,owner=a.id,**meta)


def document(s,a,p):
    row=readable(s,a,p.get("id",""),"documents")
    links.active(s,row["project"])
    require(row.get("current",True),"Документ заменён новой версией",409)
    status=p.get("status",row["status"])
    require(status in {"draft","sent","confirmed","declined"},"Неверный статус документа")
    require(not row.get("source"),"Документ ведётся внешним источником",409)
    text=short(p.get("text",row["text"]),100000)
    if text != row["text"]:
        a.action("document.save")
        if "status" not in p and row["status"] in ("sent","declined"):
            status = "draft"
    if row["status"]=="confirmed" and text!=row["text"]:
        status="draft"
    changed=s.update(row,text=text,status=status)
    links.sync_docs(s,row["project"])
    return changed


def purchase(s,a,p):
    row=readable(s,a,p["id"],"purchases") if p.get("id") else {}
    require(not row.get("source"),"Расход ведётся внешним источником",409)
    v={**row,**p}
    require(not any(stock.milli(l,"received") for l in row.get("lines",[])) and not row.get("compensation"),"Проведённая закупка изменяется корректировкой",409)
    try:
        amount=Decimal(str(v.get("amount",0)))
        require(amount.is_finite() and 0<=amount<=10**10 and amount==amount.quantize(Decimal("0.01")),"Некорректная сумма")
        day=date.fromisoformat(v.get("date") or date.today().isoformat()).isoformat()
    except (ValueError,TypeError,InvalidOperation): raise Problem(422,"Неверная дата или сумма") from None
    currency=v.get("currency","RUB")
    require(isinstance(currency,str) and len(currency)==3 and currency.isalpha(),"Нужен трёхбуквенный код валюты")
    lines=[]
    for val in v.get("lines",[]):
        service=bool(val.get("service",False))
        item=val.get("item") or ""
        if item: s.get(item,"equipment")
        tracking=val.get("tracking","bulk")
        qty=number(val.get("qty",1))
        category=val.get("category","free")
        require(category in cfg().categories and tracking in {"serial","bulk","consumable"},"Некорректная складская строка")
        require(service or tracking!="serial" or qty%1000==0,"Укажите целое число экземпляров")
        lines.append(dict(title=name(val.get("title")),unit=name(val.get("unit","шт."),limit=30),qty=display(qty),item=item,
            tracking=tracking,category=category,service=service,received=0,room=val.get("room",""),shelf=short(val.get("shelf",""),100)))
    require(lines,"Добавьте позиции закупки")
    project,dirs=links.resolve(s,a,v)
    data=dict(amount=str(amount.quantize(Decimal("0.01"))),currency=currency.upper(),date=day,lines=lines,
        buyer=short(v.get("buyer") or a.name,160),category=short(v.get("category",""),100),
        task=v.get("task",""),need_comp=bool(v.get("need_comp",True)),compensation="",compensation_status="open")
    title=name(v.get("title"))
    if row:
        changed=s.update(row,**data,title=title,project=project,directions=dirs)
        links.sync_files(s,changed)
        return changed
    return s.put("purchases",data,owner=a.id,project=project,directions=dirs,title=title,status="draft")


def receive(s,a,p,correction=False):
    row=readable(s,a,p.get("id",""),"purchases")
    require(not row.get("source"),"Импорт не проводит приход",409)
    ref=name(p.get("reference"),"Ключ приёмки",100)
    index=p.get("line")
    require(type(index) is int and 0<=index<len(row["lines"]),"Некорректная строка закупки")
    qty=number(p.get("qty"),positive=not correction)
    require(not correction or qty<0,"Корректировка уменьшает ранее проведённый приход")
    key=row["id"]+":"+ref
    fingerprint=pack([index,qty,p.get("room",""),p.get("shelf",""),p.get("item",""),bool(p.get("new"))])
    old=s.one("SELECT result FROM receipts WHERE domain='receive' AND reference=?",(key,))
    if old:
        require(old["result"]==fingerprint,"Ключ использован для другой приёмки",409)
        return row
    lines=list(row["lines"])
    line=dict(lines[index])
    require(not line["service"],"Услуги не приходуются")
    received=stock.milli(line,"received")+qty
    require(0<=received<=stock.milli(line,"qty"),"Количество вне строки закупки",409)
    rid=p.get("room") or line["room"]
    room=s.get(rid,"rooms")
    shelf=p.get("shelf",line["shelf"])
    ident=line["item"] or p.get("item")
    if line["item"] and p.get("item"):
        require(ident==p["item"],"Строка уже связана с другой карточкой",409)
    if ident:
        item=s.get(ident,"equipment")
    else:
        matches=[i for i in s.all("equipment") if i["title"].casefold()==line["title"].casefold() and not i.get("source")]
        require(len(matches)<=1 or p.get("new"),"Несколько совпадений. Укажите item или подтвердите новую карточку",409)
        item=matches[0] if matches and not p.get("new") else stock.item_save(s,a,{**line,"room":rid,"shelf":shelf,"qty":0})
    require(not item.get("source") and item["unit"]==line["unit"] and item["tracking"]==line["tracking"],"Единицы или вид учёта не совпадают",409)
    n=stock.milli(item,"qty")
    instances=list(item["instances"])
    serial_origin=list(line.get("received_instances",[]))
    moved_ids=[]
    if qty<0:
        available,occupied=stock.availability(s,item,"0000","9999")
        require(-qty<=available,"Корректировка затрагивает резервы",409)
        if item["tracking"]=="serial":
            free=[v for v in serial_origin if v in instances and v not in occupied
                  and item["unit_state"][v]["place"] == stock.location(rid, shelf)]
            require(len(free)>=-qty//1000,"Экземпляры заняты",409)
            moved_ids=free[:(-qty)//1000]
            remove=set(moved_ids)
            instances=[i for i in instances if i not in remove]
            serial_origin=[i for i in serial_origin if i not in remove]
    elif item["tracking"]=="serial":
        require(qty%1000==0 and qty<=1000000,"Принимайте до 1000 целых экземпляров за раз")
        moved_ids=[uid() for _ in range(qty//1000)]
        instances.extend(moved_ids)
        serial_origin.extend(moved_ids)
    if item["tracking"]=="serial": require(qty%1000==0,"Количество должно быть целым")
    balances=stock.shift(item,rid,shelf,qty)
    stock.record_action(s, a, item, moved_ids, stock.location(rid,shelf) if qty>0 else None,
                        stored=qty>0,qty=display(n+qty),locations=balances,instances=instances)
    stock.log(s,a,item,"correction" if correction else "receive",qty,display(n),display(n+qty),
        purchase=row["id"],line=index,reference=ref,room=room["id"],shelf=shelf,instances=moved_ids)
    lines[index]={**line,"received":display(received),"item":item["id"],"received_instances":serial_origin}
    physical=[l for l in lines if not l["service"]]
    status="received" if all(l["received"]==l["qty"] for l in physical) else "partial" if any(l["received"] for l in physical) else "draft"
    result=s.update(row,lines=lines,status=status)
    s.run("INSERT INTO receipts VALUES('receive',?,?)",(key,fingerprint))
    return result


def finance_recipient(s, person):
    from .identity import fresh_person
    try:
        actor = from_row(fresh_person(s, person, True))
    except Problem as exc:
        if exc.status >= 500:
            raise
        return None
    if actor.telegram_id and actor.human and actor.finance and all(
        actor.group_allows(k) for k in ("purchases", "compensations", "files")
    ):
        return actor
    return None


def compensation(s,a,op,p):
    require(a.group_allows("files"),"Пакет требует доступа к чекам",403)
    if op=="compensation.create":
        ids=list(dict.fromkeys(p.get("purchases",[])))
        require(ids,"Выберите расходы")
        rows=[readable(s,a,k,"purchases") for k in ids]
        require(all(r["need_comp"] and not r["compensation"] for r in rows),"Расход уже включён или не требует компенсации",409)
        totals={}
        for r in rows: totals[r["currency"]]=totals.get(r["currency"],Decimal(0))+Decimal(r["amount"])
        text=cfg().compensation_template.format(expenses=", ".join(r["title"] for r in rows),
            total=", ".join(f"{v:.2f} {c}" for c,v in sorted(totals.items())))
        files=[f["id"] for f in s.all("files") if f["parent"] in ids]
        dest = cfg().telegram
        recipient = f"{dest.finance_chat}/{dest.finance_thread}" if dest.finance_chat else "Выберите получателя при отправке"
        result=s.put("compensations",dict(purchases=ids,text=text,files=files,recipient=recipient,
                                          private_delivery=not dest.finance_chat),
            owner=a.id,title=p.get("title") or "Компенсация расходов",status="draft")
        for row in rows: s.update(row,compensation=result["id"],compensation_status="draft")
        return result
    row=readable(s,a,p.get("id",""),"compensations")
    require(row["status"]=="draft","Пакет уже поставлен в очередь",409)
    if "version" in p:
        expect(row, p)
    require(row["files"],"Перед отправкой добавьте чек к закупке")
    dest = cfg().telegram
    recipient = row["recipient"]
    delivery = {"actor": a.id, "token_id": (a.scope or {}).get("token_id")}
    if row.get("private_delivery", recipient == "0/0"):
        person = p.get("recipient_id")
        require(isinstance(person, str) and person, "Выберите получателя с правом на закупки")
        actor = finance_recipient(s, person)
        require(actor, "Проверьте права и привязку Telegram получателя", 403)
        delivery.update(recipient_id=person, chat=actor.telegram_id)
        recipient = actor.name
    else:
        require(dest.finance_chat and recipient == f"{dest.finance_chat}/{dest.finance_thread}",
                "Адресат изменился. Проверьте настройки финансового чата", 409)
        delivery.update(chat=dest.finance_chat, thread=dest.finance_thread)
    for part in ["text",*row["files"]]:
        s.enqueue("compensation",f"comp:{row['id']}:{part}",row["id"],{**delivery,"part":part})
    for k in row["purchases"]: s.update(s.get(k),compensation_status="queued")
    return s.update(row,status="queued", recipient=recipient)
