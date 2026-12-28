import re
import unicodedata
from datetime import datetime, timedelta

from .access import can_read, from_row, readable
from . import identity, links, transfers
from .config import cfg
from .db import Problem, require, now, uid, unpack
from .fields import display, expect, interval, name, number, short, urls

ACTIVE = {"reserved","awaiting","issued"}
# A carried balance belongs to the authenticated holder of this booking.
# No room has an empty ID, including rooms configured in YAML.
CARRIED = "|"


def milli(row,key):
    return number(row.get(key,0),positive=False)


def location(room,shelf):
    return room+"|"+shelf


def log(s,a,item,action,qty,before,after,**links):
    data=dict(item=item["id"],action=action,qty=display(qty),before=before,after=after,
              at=now(),actor=a.id,actor_name=a.name,**links)
    movement = s.put("movements",data,owner=a.id,project=links.get("event",""),title=item["title"],status=action)
    s.audit(a.id,"stock."+action,item["id"],{"qty":display(qty),**links})
    return movement


def withdraw_automatic(s, actor, item):
    """Withdraw outstanding automatic grants, including those on archived projects."""
    for booking in s.all("bookings"):
        if booking["item"] != item["id"] or booking["status"] not in {"reserved", "suspended"}:
            continue
        if milli(booking, "issued") or not (booking.get("consent") or {}).get("automatic"):
            continue
        field = "prior_status" if booking["status"] == "suspended" else "status"
        s.update(booking, approval="pending", consent=None, **{field: "awaiting"})
        s.audit(actor.id, "stock.auto_revoked", booking["id"], {"item": item["id"]})


def auto_enabled(item):
    """A missing choice inherits the default. A stored null is an explicit stop."""
    owner = item.get("owner_id")
    if not owner or item.get("source") or cfg().categories[item["category"]].approval != "owner":
        return False
    return "auto_approval" not in item or (item["auto_approval"] or {}).get("owner") == owner


def set_auto_approval(s, actor, data):
    item = readable(s, actor, data.get("id", ""), "equipment")
    require(actor.human and actor.id == item.get("owner_id") and not item.get("source")
            and cfg().categories[item["category"]].approval == "owner",
            "Настройка доступна только владельцу личной вещи", 403)
    expect(item, data)
    enabled = data.get("enabled")
    require(type(enabled) is bool, "Выберите режим согласования")
    if enabled:
        actor.action("stock.consent")
    require(enabled != auto_enabled(item), "Режим уже установлен", 409)
    if not enabled:
        withdraw_automatic(s, actor, item)
    grant = {"owner": actor.id, "at": now()} if enabled else None
    return s.update(item, auto_approval=grant)


def auto_authorized(s, item):
    if not auto_enabled(item):
        return False
    try:
        owner = from_row(identity.fresh_person(s, item["owner_id"], True))
        identity.require_access(owner)
        return owner.human and {"equipment.autoapprove", "stock.consent"} <= owner.actions()
    except Problem as exc:
        s.audit(item["owner_id"], "stock.auto_unavailable", item["id"], {"status": exc.status})
        return False


def booking_approval(s, item, policy, previous=None):
    """Only renew an automatic decision on an edit. Manual holds remain manual."""
    if policy in {"none", "dean"}:
        return {"approval": "confirmed", "status": "reserved", "consent": None}
    automatic = previous is None or (previous.get("consent") or {}).get("automatic")
    if policy == "owner" and automatic and auto_authorized(s, item):
        consent = {"owner": item["owner_id"], "at": now(), "automatic": True, "status": "confirmed"}
        if "auto_approval" in item:
            consent["authorized_at"] = item["auto_approval"]["at"]
        else:
            consent["by_default"] = True
        return {"approval": "confirmed", "status": "reserved", "consent": consent}
    return {"approval": "pending", "status": "awaiting", "consent": None}


def nonpersonal_owner(row, data, category):
    if "owner_type" in data:
        require(data["owner_type"] in {"texgroup", "other"}, "Проверьте тип владельца")
        return data["owner_type"]
    if data.get("owner_name"):
        return "texgroup" if data["owner_name"] == "TeXgroup" else "other"
    if row:
        # An old card without an owner remains unassigned until explicitly edited.
        return "texgroup" if row.get("owner_type") == "texgroup" else "other"
    return "texgroup" if category in {"free", "dean"} else "other"


def item_save(s,a,p):
    row=readable(s,a,p["id"],"equipment") if p.get("id") else {}
    require(not row.get("source"),"Карточка ведётся внешним источником",409)
    require(not {"auto_approval", "auto_approve"}.intersection(p),
            "Автосогласование настраивает владелец в карточке вещи", 403)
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
    if row.get("responsible_id"):
        values["responsible"] = row["responsible"]
    else:
        values["initial_responsible"] = values["responsible"]
    if cfg().categories[category].approval == "owner":
        require(p.get("owner_type", "person") == "person", "Для личной вещи выберите владельца из списка участников")
        values["owner_type"] = "person"
        owner_id = v.get("owner_id", "")
        require(isinstance(owner_id, str), "Выберите владельца оборудования")
        if owner_id:
            owner = s.one("""SELECT name FROM principals WHERE id=? AND active=1
                             AND account_type IN ('internal','external')""", (owner_id,))
            require(owner, "Выберите действующую учётную запись владельца")
            values["owner_name"] = owner["name"]
        values["owner_id"] = owner_id
    else:
        values["owner_type"] = nonpersonal_owner(row, p, category)
        if values["owner_type"] == "texgroup":
            values["owner_name"] = "TeXgroup"
        elif row.get("owner_type") in {"texgroup", "person"} and "owner_name" not in p:
            values["owner_name"] = ""
        values["owner_id"] = ""
    if row:
        if values["owner_id"] != row.get("owner_id", ""):
            for b in s.all("bookings"):
                if b["item"] != row["id"] or b["status"] not in ACTIVE | {"suspended"}:
                    continue
                require(not row.get("owner_id") and not milli(b, "issued"),
                        "Сначала закройте брони прежнего владельца", 409)
                # Old cards may have only an owner's name. A name cannot prove consent.
                awaiting = {"prior_status": "awaiting"} if b["status"] == "suspended" else {"status": "awaiting"}
                s.update(b, approval="pending", consent=None, **awaiting)
        require(n==milli(row,"qty") and tracking==row["tracking"],"Количество меняется складской операцией",409)
        if category!=row["category"] or values["unit"]!=row["unit"]:
            require(not any(b["item"]==row["id"] and b["status"] in ACTIVE|{"suspended"} for b in s.all("bookings")),
                    "Сначала закройте брони этой позиции",409)
        if auto_enabled(row) and any(
                values[k] != row.get(k) for k in ("owner_id", "category", "unit", "inventory")):
            withdraw_automatic(s, a, row)
            values["auto_approval"] = None
            s.audit(a.id, "equipment.auto_reset", row["id"])
        return s.update(row,title=title,**values)
    instances=[uid() for _ in range(n//1000)] if tracking=="serial" else []
    place = location(room, shelf)
    units = {code: {"place": place} for code in instances}
    result=s.put("equipment",{**values,"qty":display(n),"locations":{place:display(n)},"instances":instances,
        "unit_state":units},
        title=title,owner=a.id)
    if n: log(s,a,result,"opening",n,0,display(n),room=room,shelf=shelf)
    return result


def outstanding(b):
    return milli(b,"issued")-milli(b,"returned")-milli(b,"consumed")


def record_action(s, actor, item, codes, place, *, stored=False, **changes):
    """Account for a physical operation once, including the actor after a return."""
    person = {"responsible":actor.name, "responsible_id":actor.id}
    if item["tracking"] == "serial":
        units = dict(item.get("unit_state", {}))
        for code in codes:
            if place is None:
                units.pop(code, None)
            else:
                units[code] = {"place":place, **person}
        changes["unit_state"] = units
    elif stored:
        changes["stored_by"] = {**item.get("stored_by", {}), place:person}
    return s.update(item, **person, **changes)


def overlap(a,b,c,d):
    return a<d and c<b


def availability(s,item,start,end,exclude=(),*,bookings=None):
    # A pickup checks physical availability now. Dated reservations compete with
    # other reservations. Possession is checked again at actual issue, even early.
    edges=[]
    occupied=set()
    stamp=now()
    if end is None:
        end=(datetime.fromisoformat(start)+timedelta(seconds=1)).isoformat()
    for b in bookings if bookings is not None else s.all("bookings"):
        if b["id"] in exclude or b["item"]!=item["id"] or b["status"] not in ACTIVE:
            continue
        lo,hi=b["start"],b["end"]
        if hi is None:
            # Owner consent alone is not an indefinite lock on the equipment.
            if start > stamp or not outstanding(b):
                continue
            hi = end
        if outstanding(b)>0 and b.get("issued_at"):
            lo=min(lo,b["issued_at"])
        if outstanding(b)>0 and hi<=stamp:
            hi="9999"
        if not overlap(start,end,lo,hi): continue
        remaining=milli(b,"qty")-milli(b,"returned")-milli(b,"consumed")
        if hi=="9999" and outstanding(b): remaining=outstanding(b)
        if item["tracking"] == "serial":
            # A planned serial can still be in someone's hands when the event
            # starts. Count this exact unit only once; other units stay free.
            occupied.update(b["instances"][:remaining // 1000])
        else:
            edges.extend([(max(start,lo),remaining),(min(end,hi),-remaining)])
    if item["tracking"] == "serial":
        return max(0, milli(item, "qty") - 1000 * len(occupied)), occupied
    peak=current=0
    for _,delta in sorted(edges):
        current+=delta
        peak=max(peak,current)
    return max(0,milli(item,"qty")-peak),occupied


def positions_at(item, key, qty, codes, person, booking=None, collect=False):
    room, _, shelf = key.partition("|")
    carried = key == CARRIED
    position = dict(room=room, shelf=shelf, holder="", holder_name="", status="stored")
    if booking:
        position["status"] = "carried" if carried else "issued"
        if carried or not booking.get("self_service"):
            position["holder"] = booking.get("holder", "")
        if carried:
            position["holder_name"] = booking.get("holder_name", "")
        elif collect and booking.get("self_service"):
            position["pickup"] = {"id":booking["id"], "version":booking["version"], "place":key}
    if item["tracking"] != "serial":
        yield {**position, **person, "qty":display(qty)}
        return
    by_person = {}
    initial = item.get("initial_responsible") if item.get("responsible_id") else item.get("responsible")
    for code in codes:
        state = item["unit_state"][code]
        who = (state.get("responsible_id", ""), state.get("responsible", initial))
        by_person.setdefault(who, []).append(code)
    for (ident, name), instances in by_person.items():
        yield {**position, "responsible_id":ident, "responsible":name,
               "qty":len(instances), "instances":instances}


def held_codes(item, booking):
    result = {}
    for code in booking["instances"][:outstanding(booking) // 1000]:
        result.setdefault(item["unit_state"][code]["place"], []).append(code)
    return result


def issued_positions(item, booking, collect):
    codes = held_codes(item, booking)
    for key, qty in held(booking).items():
        if qty:
            person = booking.get("responsible_by_place", {}).get(key, {"responsible":booking.get("holder_name")})
            yield from positions_at(item, key, qty, codes.get(key, []), person, booking, collect)


def summary(s,item,bookings=None,*,actor=None):
    t=now()
    if bookings is None:
        bookings=[b for b in s.all("bookings") if b["item"]==item["id"] and b["status"] in ACTIVE]
    available,busy=availability(s,item,t,None,bookings=bookings)
    on_hand=sum(number(q,positive=False) for q in item.get("locations",{}).values())
    positions = []
    collect = actor and "stock.collect" in actor.actions()
    issued = {code for b in bookings for code in b["instances"][:outstanding(b) // 1000]}
    stored = {}
    for code, state in item.get("unit_state", {}).items():
        if code not in issued:
            stored.setdefault(state["place"], []).append(code)
    for key,qty in item.get("locations",{}).items():
        if qty:
            person = item.get("stored_by", {}).get(key, {"responsible":item.get("initial_responsible")})
            positions.extend(positions_at(item, key, number(qty), stored.get(key, []), person))
    for b in bookings:
        if outstanding(b)>0:
            positions.extend(issued_positions(item, b, collect))
    next_booking = min((b["start"] for b in bookings
                        if b["start"] > t and actor and can_read(s, actor, b)), default=None)
    return {**item,"available":display(available),"on_hand":display(on_hand),
        "next_booking":next_booking,
        "issue_policy":cfg().categories[item["category"]].approval,
        "busy_instances":sorted(busy),"positions":positions,"current_room":next((p["room"] for p in positions),"")}


def normalize(value):
    folded = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[^\W_]+", folded))


def search(s, actor, rows, query):
    """Search only fields already projected for this caller, including visible locations."""
    words = normalize(short(query, 500)).split()
    if not words:
        return rows
    rooms = {r["id"]: r["title"] + " " + r.get("building", "") for r in s.all("rooms") if can_read(s, actor, r)}
    results = []
    for item in rows:
        terms = [item.get(k) for k in ("title", "description", "inventory", "owner_name", "shelf",
                                       "responsible", "condition", "id", "location")]
        terms.extend(item.get("instances", []))
        terms.append(rooms.get(item.get("room")))
        for position in item.get("positions", []):
            terms.extend([rooms.get(position["room"]), position["shelf"], position.get("holder_name"),
                          position.get("responsible")])
        text = normalize(" ".join(str(term) for term in terms if term))
        if all(word in text for word in words):
            results.append(item)
    return results


def held(booking):
    previous=booking.get("held_locations")
    if previous is None: return {location(booking["room"],booking["shelf"]):outstanding(booking)}
    return {k:number(q,positive=False) for k,q in previous.items()}


def draw(balances,qty,first,strict):
    keys=[first] if strict else [first,*[k for k in balances if k!=first]]
    taken = {}
    for k in keys:
        amount=min(balances.get(k,0),qty)
        if amount:
            taken[k] = amount
            balances[k]-=amount
            qty-=amount
    require(qty==0,"В указанном месте недостаточно выданного остатка",409)
    return taken


def reserve(s,a,p,*,root=None,request_id="",previous=None,instance=None,origin=None):
    item=readable(s,a,p.get("item",""),"equipment") if root is None else s.get(p["item"],"equipment")
    require(not item.get("source"),"Сначала сопоставьте внешнюю позицию с локальным складом",409)
    start,end=(now(),None) if origin is not None else interval(p.get("start"),p.get("end"))
    qty=number(p.get("qty",1))
    if item["tracking"]=="serial": require(qty%1000==0,"Экземпляры бронируются поштучно")
    bookings = [b for b in s.all("bookings") if b["item"] == item["id"] and b["status"] in ACTIVE]
    available,occupied=availability(s,item,start,end,bookings=bookings)
    free=[i for i in item.get("instances",[]) if i not in occupied]
    if origin is not None:
        free = [i for i in free if item["unit_state"][i]["place"] == origin]
    if free:
        # Prefer a unit that will not need to be handed over for another event.
        planned = {code for b in bookings if b["start"] > start or b["end"] is None for code in b["instances"]}
        free.sort(key=planned.__contains__)
    if instance is not None:
        require(item["tracking"] == "serial" and qty == 1000 and instance in item["instances"],
                "Проверьте QR-код экземпляра и количество")
        require(instance in free, "Этот экземпляр уже выдан или забронирован", 409)
        free = [instance]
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
    decision = booking_approval(s, item, policy, previous)
    status = decision.pop("status")
    pickup = {}
    room, shelf = item["room"], item["shelf"]
    if origin is not None:
        pickup = {"self_service": True, "pickup_place": origin}
        room, _, shelf = origin.partition("|")
    booking=s.put("bookings",dict(item=item["id"],qty=display(qty),unit=item["unit"],start=start,end=end,**pickup,
        anchor_event=anchor,follow_event=follow,
        **decision,policy=policy,note=short(p.get("note","")),
        issued=0,returned=0,consumed=0,room=room,shelf=shelf,
        instances=free[:qty//1000] if item["tracking"]=="serial" else [],request_id=request_id,task=p.get("task","")),
        owner=a.id,project=project,directions=dirs,
        title=item["title"],status=status)
    if booking.get("consent"):
        s.audit(item["owner_id"], "stock.auto_approved", booking["id"],
                {"item": item["id"], "by_default": bool(booking["consent"].get("by_default"))})
    log(s,a,item,"reserve",qty,None,booking["status"],booking=booking["id"],event=project,instances=booking["instances"])
    return booking


def shift(item,room,shelf,delta):
    balances=dict(item.get("locations",{}))
    k=location(room,shelf)
    n=number(balances.get(k,0),positive=False)+delta
    require(n>=0,"В выбранном помещении недостаточный физический остаток",409)
    balances[k]=display(n)
    return balances


def own_loan(booking, actor):
    return (booking.get("self_service") and booking["owner"] == actor.id
            and booking.get("holder") == actor.id and booking["status"] == "issued"
            and outstanding(booking) > 0)


def collect_position(s, actor, data):
    """Take the selected balance from a room, leaving other units where they are."""
    require(set(data) <= {"id", "version", "place", "instance", "qty"} and
            isinstance(data.get("id"), str) and isinstance(data["place"], str),
            "Укажите позицию в помещении")
    place = data["place"]
    require(place != CARRIED, "Вещь уже на руках", 409)
    readable(s, actor, place.partition("|")[0], "rooms")
    # The collector can see the room and equipment, but not the previous
    # borrower's private booking. Only an actual placed balance can be moved.
    b = s.get(data["id"], "bookings")
    require(b.get("self_service") and not b["project"] and b["status"] == "issued"
            and held(b).get(place, 0) > 0, "Вещь уже забрали из помещения", 409)
    item = readable(s, actor, b["item"], "equipment")
    expect(b, data)
    balances = held(b)
    codes = []
    if item["tracking"] == "serial":
        code = data.get("instance")
        require(code in held_codes(item, b).get(place, []) and number(data.get("qty", 1)) == 1000,
                "Проверьте экземпляр в этом помещении", 409)
        codes = [code]
        qty = 1000
    else:
        require("instance" not in data, "Эта позиция учитывается по количеству")
        qty = number(data["qty"]) if "qty" in data else balances[place]
    draw(balances, qty, place, True)
    person = {"responsible":actor.name, "responsible_id":actor.id}
    taken = dict(holder=actor.id, holder_name=actor.name, room="", shelf="", room_events={},
                 held_locations={CARRIED:display(qty)}, responsible_by_place={CARRIED:person})
    if item["category"] == "dean":
        taken["carried_origins"] = {place.partition("|")[0]:display(qty)}
    # Consent applies to this ongoing issue. Do not forward a private note.
    consent = b.get("consent")
    if consent and b["owner"] != actor.id:
        consent = {k:v for k,v in consent.items() if k != "note"}
    if qty == outstanding(b) and milli(b, "issued") == milli(b, "qty"):
        loan = s.update(b, owner=actor.id, consent=consent, **taken)
    else:
        remaining = {k:display(v) for k,v in balances.items() if v}
        current = location(b["room"], b["shelf"])
        fallback = next(iter(remaining), b["pickup_place"])
        room, _, shelf = (current if current in remaining else fallback).partition("|")
        s.update(b, qty=display(milli(b,"qty")-qty), issued=display(milli(b,"issued")-qty),
                 instances=[code for code in b["instances"] if code not in codes],
                 room=room, shelf=shelf, held_locations=remaining, status="issued" if remaining else "reserved",
                 room_events={k:v for k,v in b.get("room_events", {}).items() if k in remaining},
                 responsible_by_place={k:v for k,v in b.get("responsible_by_place", {}).items() if k in remaining})
        loan = s.put("bookings", dict(item=item["id"], self_service=True, pickup_place=b["pickup_place"],
                     qty=display(qty), unit=b["unit"], start=b["start"], end=None, issued_at=b["issued_at"],
                     issued=display(qty), returned=0, consumed=0, instances=codes, approval=b["approval"],
                     consent=consent, policy=b["policy"], anchor_event="", follow_event=False,
                     note="", task="", request_id="", **taken),
                     title=b["title"], owner=actor.id, status="issued")
    record_action(s, actor, item, codes, CARRIED)
    log(s, actor, item, "move", qty,
        {"room":place.partition("|")[0], "holder":b["holder"], "status":"issued"},
        {"room":"", "carried_by":actor.name, "status":"issued"},
        booking=loan["id"], previous_booking=b["id"], previous_holder=b["holder"],
        from_locations={place:display(qty)}, to_locations=taken["held_locations"], instances=codes)
    return loan


def deliver(s, actor, data, *, returning=False):
    """Move the caller's complete carried balance in the command transaction."""
    require(set(data) <= {"room", "event", "loans"}, "Проверьте поля переноса")
    room = readable(s, actor, data.get("room", ""), "rooms")
    require(not room["source"], "Выберите помещение портала")
    event_id = data.get("event")
    if returning:
        require(room.get("warehouse"), "Выберите склад для возврата", 409)
    if room.get("warehouse"):
        actor.action("stock.give_back")
        require(not event_id, "Для мероприятия выберите зал", 409)
        event_id = ""
    require(event_id is None or isinstance(event_id,str), "Проверьте идентификатор мероприятия")
    if event_id is None:
        stamp = now()
        current = [ev["id"] for ev in s.all("events")
                   if ev["status"] == "confirmed" and ev.get("room") == room["id"]
                   and ev.get("event_type") in {"event", "rehearsal"} and not ev["source"]
                   and ev["setup_start"] <= stamp < ev["teardown_end"] and can_read(s, actor, ev)]
        require(len(current) <= 1, "Выберите мероприятие в этом помещении", 409)
        event_id = current[0] if current else ""
    if event_id:
        event = readable(s, actor, event_id, "events")
        require(event.get("room") == room["id"] and event["status"] == "confirmed" and not event["source"]
                and event.get("event_type") in {"event", "rehearsal"}, "Выберите мероприятие в этом помещении", 409)

    issued = s.rows("SELECT * FROM records WHERE kind='bookings' AND owner=? AND status='issued'", (actor.id,))
    carried = [b for b in map(unpack, issued) if own_loan(b, actor) and held(b).get(CARRIED)]
    require(carried, "У вас нет оборудования для переноса", 409)
    loans = data.get("loans")
    require(isinstance(loans, list) and all(isinstance(p, dict) and set(p) == {"id","version"}
            and isinstance(p["id"], str) and type(p["version"]) is int for p in loans),
            "Укажите состав оборудования и версии выдач")
    require(len(loans) == len(carried) and {p["id"]:p["version"] for p in loans}
            == {b["id"]:b["version"] for b in carried},
            "Состав оборудования изменился. Обновите список и повторите перенос", 409)
    order_moves = []
    for b in carried:
        item = readable(s, actor, b["item"], "equipment")
        move = {"id":b["id"], "qty":display(held(b)[CARRIED]),
                "from_room":"", "from_shelf":"", "room":room["id"]}
        if room.get("warehouse"):
            original, _, shelf = b["pickup_place"].partition("|")
            if original != room["id"]:
                shelf = item["shelf"] if item["room"] == room["id"] else ""
            result = change(s, actor, "stock.return", {**move, "shelf":shelf})
        else:
            result = change(s, actor, "stock.move", move, placed_event=event_id)
        order_moves.extend(result.get("order_moves", []))
    response = {"id":room["id"], "count":len(carried)}
    if order_moves:
        response["order_moves"] = order_moves
    return response


def self_service(s, actor, op, data):
    """All custody transitions use the signed-in participant as the actor."""
    require(actor.human, "Нужна личная учётная запись", 403)
    if op == "stock.deliver":
        return deliver(s, actor, data)
    if op == "stock.give_back" and "loans" in data:
        return deliver(s, actor, data, returning=True)
    if op == "stock.collect":
        if "place" in data:
            return collect_position(s, actor, data)
        require(set(data) == {"id", "version"}, "Укажите выдачу и её версию")
        booking = readable(s, actor, data["id"], "bookings")
        require(own_loan(booking, actor), "Это не ваша выдача", 403)
        expect(booking, data)
        readable(s, actor, booking["item"], "equipment")
        require(held(booking).get(CARRIED, 0) < outstanding(booking), "Всё уже у вас", 409)
        for place in held(booking):
            if place != CARRIED:
                readable(s, actor, place.partition("|")[0], "rooms")
        return change(s, actor, "stock.move", {"id":booking["id"], "qty":display(outstanding(booking))},
                      to_person=True)
    if op in {"stock.give_back", "stock.withdraw"} or (op == "stock.take" and "booking" in data):
        id_field = "booking" if op == "stock.take" else "id"
        require(set(data) == {id_field, "version"}, "Укажите бронь и её версию")
        booking = readable(s, actor, data[id_field], "bookings")
        require(booking.get("self_service") and booking["owner"] == actor.id, "Это не ваша выдача", 403)
        expect(booking, data)
        item = readable(s, actor, booking["item"], "equipment")
        room, _, shelf = booking["pickup_place"].partition("|")
        if op == "stock.give_back":
            require(booking.get("holder") == actor.id and outstanding(booking) > 0, "Вещь не числится за вами", 409)
            return change(s, actor, "stock.return", {"id": booking["id"], "qty": display(outstanding(booking)),
                                                     "room": room, "shelf": shelf})
        require(not milli(booking, "issued"), "Выдача уже началась", 409)
        if op == "stock.withdraw":
            return change(s, actor, "stock.cancel", {"id": booking["id"]})
        require(booking["status"] == "reserved" and booking["approval"] == "confirmed",
                "Дождитесь согласия владельца", 409)
    else:
        require(set(data) <= {"item", "version", "qty", "end", "instance", "place"}, "Проверьте поля выдачи")
        item = readable(s, actor, data.get("item", ""), "equipment")
        expect(item, data)
        policy = cfg().categories[item["category"]].approval
        require(policy in {"none", "owner"} and not item.get("source"),
                "Выдача этой вещи требует внешнего согласования", 409)
        if policy == "owner":
            require(item.get("owner_id"), "Сначала свяжите вещь с учётной записью владельца", 409)
        if op == "stock.ask":
            require(policy == "owner", "Вещь можно взять сразу", 409)
        qty = number(data.get("qty", 1))
        places = [k for k, value in item["locations"].items() if number(value, positive=False) >= qty]
        home = location(item["room"], item["shelf"])
        origin = data.get("place", home if home in places else next(iter(places), None))
        if "place" not in data and data.get("instance") in item.get("unit_state", {}):
            origin = item["unit_state"][data["instance"]]["place"]
        require(origin in places, "В выбранном месте недостаточно оборудования", 409)
        room, _, shelf = origin.partition("|")
        booking = reserve(s, actor, {"item": item["id"], "qty": display(qty)},
                          instance=data.get("instance"), origin=origin)
        if op == "stock.ask":
            return booking
        require(booking["status"] == "reserved", "Автосогласование недоступно. Запросите согласие владельца.", 409)
    policy = cfg().categories[item["category"]].approval
    require(policy == booking["policy"] and policy in {"owner", "none"},
            "Изменились правила выдачи", 409)
    return change(s, actor, "stock.issue", {"id": booking["id"], "room": room, "shelf": shelf})


def change(s,a,op,p,*,to_person=False,placed_event=""):
    if op=="equipment.save": return item_save(s,a,p)
    if op=="room.save":
        title=name(p.get("title"))
        old = readable(s,a,p["id"],"rooms") if p.get("id") else {}
        fields = {key: p.get(key, old.get(key, False)) for key in ("visible", "warehouse", "passage")}
        require(all(type(value) is bool for value in fields.values()), "Проверьте тип и видимость помещения")
        via = p.get("via", old.get("via", ""))
        require(isinstance(via, str), "Выберите проходное помещение")
        if fields["passage"]:
            require(not (fields["warehouse"] or fields["visible"] or via),
                    "Проходное помещение должно быть внутренним, без склада и входа через другое помещение")
        if old.get("passage") and not fields["passage"]:
            require(not any(room.get("via") == old["id"] for room in s.all("rooms")),
                    "Сначала уберите этот проход из связанных помещений", 409)
        if via:
            entrance = readable(s,a,via,"rooms")
            require(via != old.get("id") and entrance.get("passage"), "Выберите отдельное проходное помещение")
        fields["via"] = via
        if "building" in p:
            value = short(p["building"], 100).strip()
            fields["building"] = transfers.register(s, a, value) if value else ""
        if old:
            return s.update(old,title=title,**fields)
        return s.put("rooms",fields,title=title,owner=a.id)
    if op=="stock.reserve": return reserve(s,a,p,instance=p.get("instance"))
    b=readable(s,a,p.get("id",""),"bookings")
    item=s.get(b["item"],"equipment")
    require(b["status"] in ACTIVE,"Бронь уже завершена",409)
    if op not in {"stock.return","stock.consume","stock.cancel"}: links.active(s,b["project"])
    fields={}
    movement = {}
    qty=0
    if op=="stock.consent":
        require(b["policy"] == "owner" and item.get("owner_id") == a.id and a.human,
                "Решение принимает владелец вещи", 403)
        expect(b, p)
        status = p.get("status")
        require(status in {"pending","confirmed","unavailable"} and not milli(b,"issued"),
                "Согласие можно изменить до выдачи", 409)
        require(status!="confirmed" or b.get("document_state")!="declined","Есть отклонённые документы",409)
        fields = dict(approval=status, status={"confirmed":"reserved","pending":"awaiting","unavailable":"cancelled"}[status],
                      consent={"owner":a.id, "at":now(), "status":status, "note":short(p.get("note",""), 500)})
    elif op=="stock.approval":
        require(b["policy"] != "owner", "Нужно согласие владельца из личного кабинета", 403)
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
        item_changes = {}
        require(item["tracking"]!="serial" or qty%1000==0,"Учитывается целое число экземпляров")
        if op != "stock.issue":
            source = location(p.get("from_room",b["room"]), p.get("from_shelf",b["shelf"]))
            taken = draw(locations, qty, source, "from_room" in p)
            if item["tracking"] == "serial":
                codes = held_codes(item, b)
                movement["instances"] = [code for key, n in taken.items() for code in codes.get(key, [])[:n//1000]]
                require(len(movement["instances"]) == qty//1000, "Проверьте размещение экземпляров", 409)
        if op=="stock.issue":
            if b["policy"] == "owner":
                consent = b.get("consent") or {}
                require(item.get("owner_id") and consent.get("status") == "confirmed" and consent.get("owner") == item["owner_id"],
                        "Требуется подтверждение владельца", 409)
                if consent.get("automatic") and not milli(b,"issued"):
                    require(auto_authorized(s,item), "Автосогласование недоступно. Запросите решение владельца", 409)
            require(b["approval"] == "confirmed" and
                    (item["category"] == "dean" or b.get("document_state") != "declined"),
                    "Нет обязательного согласования", 409)
            require(milli(b,"issued")+qty<=milli(b,"qty"),"Превышен резерв",409)
            t=now()
            require(b["end"] is None or t<b["end"],"Срок брони истёк",409)
            free,busy=availability(s,item,max(t,b["start"]),b["end"],[b["id"]])
            require(qty+outstanding(b)<=free and not set(b.get("instances",[]))&busy,
                    "Оборудование занято. Проверьте выдачи и брони",409)
            if t<b["start"]:
                free,busy=availability(s,item,t,b["start"],[b["id"]])
                require(qty+outstanding(b)<=free and not set(b.get("instances",[]))&busy,"Ранняя выдача пересекается с другой бронью",409)
            room, shelf = item["room"], item["shelf"]
            if item["tracking"] == "serial":
                first = outstanding(b) // 1000
                movement["instances"] = b["instances"][first:first + qty // 1000]
                places = {item["unit_state"][code]["place"] for code in movement["instances"]}
                if len(places) == 1:
                    room, _, shelf = next(iter(places)).partition("|")
                require(places == {location(p.get("room") or room, p.get("shelf",shelf))},
                        "Проверьте место хранения выбранных экземпляров", 409)
            room = p.get("room") or room
            shelf = p.get("shelf", shelf)
            s.get(room,"rooms")
            item_changes["locations"] = shift(item,room,shelf,-qty)
            taken = {location(room, shelf):qty}
            if b.get("self_service"):
                where = CARRIED
                fields.update(room="", shelf="")
            else:
                if item["category"] == "dean":
                    # A reservation may be issued in parts from different stores.
                    # Only a common origin can exempt the entire outstanding balance.
                    fields["issue_room"] = room if not outstanding(b) or b.get("issue_room") == room else ""
                to_room=p.get("to_room") or b["room"]
                s.get(to_room,"rooms")
                to_shelf=p.get("to_shelf",b["shelf"])
                where=location(to_room,to_shelf)
                fields.update(room=to_room,shelf=to_shelf)
            locations[where]=locations.get(where,0)+qty
            fields.update(issued=display(milli(b,"issued")+qty),issued_at=b.get("issued_at") or t,status="issued",holder=p.get("holder",a.id))
            if b.get("self_service"):
                borrower = s.one("SELECT name FROM principals WHERE id=?", (b["owner"],))
                require(borrower, "Получатель недоступен", 409)
                fields.update(holder=b["owner"], holder_name=borrower["name"])
        elif op=="stock.move":
            if to_person:
                fields.update(room="",shelf="")
            else:
                fields.update(room=s.get(p.get("room",""),"rooms")["id"],shelf=short(p.get("shelf",""),100))
            where=location(fields["room"],fields["shelf"])
            locations[where]=locations.get(where,0)+qty
            if placed_event:
                movement["placed_event"] = placed_event
        else:
            if op=="stock.consume":
                require(item["tracking"]=="consumable","Списываются только расходники",409)
                free,_=availability(s,item,"0000","9999",[b["id"]])
                require(qty<=free,"Списание затрагивает другие резервы",409)
                fields["consumed"]=display(milli(b,"consumed")+qty)
                item_changes["qty"] = display(milli(item,"qty")-qty)
                where = None
            else:
                room=p.get("room") or item["room"]
                s.get(room,"rooms")
                shelf=p.get("shelf",item["shelf"])
                item_changes["locations"] = shift(item,room,shelf,qty)
                where = location(room, shelf)
                movement.update(room=room, shelf=shelf)
                fields["returned"]=display(milli(b,"returned")+qty)
                if item["tracking"]=="serial":
                    returned = set(movement["instances"])
                    fields["instances"] = [code for code in b["instances"] if code not in returned]
            if outstanding({**b,**fields})==0 and milli(b,"issued")<milli(b,"qty"):
                fields["status"]="reserved"
            if outstanding({**b,**fields})==0 and milli(b,"issued")==milli(b,"qty"):
                fields["status"]="spent" if milli({**b,**fields},"consumed")==milli(b,"qty") else "returned"
                if op == "stock.return":
                    fields.update(room=room, shelf=shelf)
        if item["category"] == "dean":
            legs = transfers.route(s, item, b, fields, taken, where)
            if legs:
                movement["crossings"] = legs
        fields["held_locations"]={k:display(v) for k,v in locations.items() if v}
        record_action(s, a, item, movement.get("instances", []), where, stored=op=="stock.return", **item_changes)
        if item["tracking"] != "serial":
            people = {k:v for k,v in b.get("responsible_by_place", {}).items() if locations.get(k)}
            if op in {"stock.issue", "stock.move"}:
                people[where] = {"responsible":a.name, "responsible_id":a.id}
            fields["responsible_by_place"] = people
        if b.get("self_service"):
            assigned = {k:v for k,v in b.get("room_events",{}).items() if locations.get(k)}
            if op == "stock.move":
                if placed_event:
                    assigned[where] = placed_event
                else:
                    assigned.pop(where, None)
            fields["room_events"] = assigned
            if fields["held_locations"] and not locations.get(location(fields.get("room",b["room"]),fields.get("shelf",b["shelf"]))):
                key = next(iter(fields["held_locations"]))
                fields["room"], _, fields["shelf"] = key.partition("|")
            movement.update(from_locations=b.get("held_locations",{}), to_locations=fields["held_locations"])
    changed=s.update(b,**fields)
    def movement_state(loan):
        state = {"status":loan["status"], "room":loan["room"], "out":display(outstanding(loan))}
        if loan.get("self_service") and held(loan).get(CARRIED):
            state["carried_by"] = loan["holder_name"]
        return state
    entry = log(s,a,item,op.split(".")[-1],qty,movement_state(b),movement_state(changed),
        booking=b["id"],event=b["project"],**movement)
    if movement.get("crossings") and can_read(s, a, item) and transfers.visible(s, a, movement["crossings"]):
        return {**changed, "order_moves":[entry["id"]]}
    return changed


def release_unissued(s, actor, booking, status):
    """Finishing work releases only unused units. The loan stays returnable."""
    if not outstanding(booking):
        return release(s, actor, booking, status)
    unused = milli(booking, "qty") - milli(booking, "issued")
    if unused:
        count = outstanding(booking) // 1000
        s.update(booking, qty=booking["issued"], instances=booking["instances"][:count])
        log(s, actor, s.get(booking["item"]), "cancel", unused, booking["qty"], booking["issued"],
            booking=booking["id"], event=booking["project"], instances=booking["instances"][count:])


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
