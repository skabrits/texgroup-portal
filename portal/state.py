"""Read model for a single event. Derived readiness never authorizes issue or approval."""
from . import stock
from .access import can_read, readable
from .db import require


def overview(s,a,ident):
    ev=readable(s,a,ident,"events")
    project=ev["project"]
    require(project and ev["status"]!="deleted","Карточка мероприятия недоступна",404)
    root=s.get(project,"requests")
    def rows(kind):
        if not a.allows_kind(kind): return []
        return [row for row in s.all(kind,project) if can_read(s,a,row)]
    bookings=[b for b in rows("bookings") if b.get("event_id")==ident]
    docs=[d for d in rows("documents") if d.get("current",True) and
          (d.get("event_id")==ident or (not d.get("event_id") and d.get("request_id")==ev.get("request_id",project)))]
    tasks=[t for t in rows("tasks") if (t.get("event_id")==ident or
          not t.get("event_id") and ev["event_type"]=="event")]
    purchases=rows("purchases")
    data=dict(id=ident,project=project,status=ev["status"],version=ev["version"])
    if a.allows_kind("requests") and can_read(s,a,root):
        data["pending_requests"]=[r["id"] for r in rows("requests") if r.get("event")==ident and r["status"] in {"submitted","revision"}]
        if root.get("external_origin") and ev["event_type"]=="event":
            original=s.get(root["external_origin"],"external",False)
            if original and can_read(s,a,original):
                data["external_origin"]={"id":original["id"],"status":"removed" if original["status"]!="active" else
                    "changed" if any(original[k]!=ev[k] for k in ("title","start","end")) else "current"}
    if a.allows_kind("bookings"):
        resources=[]
        for line in ev["equipment"]:
            related=[b for b in bookings if b["item"]==line["item"]]
            active=[b for b in related if b["status"] in stock.ACTIVE]
            reserved=sum(stock.milli(b,"qty")-stock.milli(b,"returned")-stock.milli(b,"consumed") for b in active)
            out=sum(stock.outstanding(b) for b in active)
            if ev["status"]=="archived": state="archived"
            elif not active and any(b["status"] in {"returned","spent"} and b["start"]==ev["setup_start"] and
                                    b["end"]==ev["teardown_end"] for b in related): state="closed"
            elif reserved<stock.milli(line,"qty"): state="shortage"
            elif any(b["approval"]!="confirmed" for b in active): state="awaiting"
            elif out: state="issued"
            else: state="reserved"
            resources.append(dict(item=line["item"],qty=line["qty"],reserved=stock.display(reserved),outstanding=stock.display(out),
                                  state=state,bookings=[b["id"] for b in active]))
        data["equipment"]=resources
        if (a.team or a.stock) and a.allows_kind("equipment") and a.allows_kind("rooms"):
            delivered = []
            collect = "stock.collect" in a.actions()
            for b in s.all("bookings"):
                if b["status"] != "issued" or ident not in b.get("room_events", {}).values():
                    continue
                item = s.get(b["item"], "equipment")
                if not can_read(s, a, item):
                    continue
                for position in stock.issued_positions(item, b, collect):
                    place = stock.location(position["room"], position["shelf"])
                    if b["room_events"].get(place) == ident:
                        delivered.append(dict(item=item["id"], title=item["title"], unit=b["unit"], **position))
            data["delivered"] = delivered
    if a.allows_kind("tasks"):
        data["open_tasks"]=[t["id"] for t in tasks if t["status"] not in {"done","archived"}]
    if a.allows_kind("documents"):
        data["pending_documents"]=[d["id"] for d in docs if d["status"]!="confirmed"]
    if a.allows_kind("purchases"):
        data["project_purchases"]=[dict(id=r["id"],status=r["status"],compensation_status=r.get("compensation_status")) for r in purchases]
    return data
