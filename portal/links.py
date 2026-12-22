"""Project integrity rules shared by the registries."""
from .access import readable
from .db import require


def active(s, project):
    if not project:
        return None
    root = s.get(project,"requests")
    require(root["project"]==project,"Нужен основной проект",409)
    if root.get("event"):
        require(s.get(root["event"],"events")["status"]=="confirmed","Проект закрыт",409)
    require(root["status"] not in {"rejected","skipped","archived","superseded"},"Проект закрыт",409)
    return root


def resolve(s, a, data, *, booking=False):
    ident = data.get("project") or ""
    task = readable(s,a,data["task"],"tasks") if data.get("task") else None
    if task:
        require(not booking or task["status"] not in {"done","archived"},"Задача закрыта",409)
        ident = ident or task["project"]
    ref = readable(s,a,ident,"requests") if ident else None
    project = ref["project"] if ref else ""
    if task:
        require(task["project"]==project,"Задача относится к другому проекту",409)
    root = active(s,project)
    if booking and root:
        require(root.get("event"),"Для брони требуется утверждённое мероприятие",409)
    selected=task or root or {}
    return project, selected.get("current_directions",selected.get("directions",[]))


def sync_files(s, row):
    dirs=row.get("current_directions",row["directions"])
    for file in s.all("files"):
        if file["parent"]==row["id"] and (file["project"],file["directions"])!=(row["project"],dirs):
            s.update(file,project=row["project"],directions=dirs)


def docs_state(s, booking):
    docs = [d for d in s.all("documents",booking["project"]) if d.get("current",True)
            and booking["item"] in d.get("equipment",[]) and
            (d.get("event_id")==booking.get("event_id") if d.get("event_id") else d.get("request_id")==booking.get("request_id"))]
    if not docs:
        return "none"
    if any(d["status"]=="declined" for d in docs):
        return "declined"
    return "confirmed" if all(d["status"]=="confirmed" for d in docs) else "pending"


def sync_docs(s, project):
    from .stock import ACTIVE, outstanding
    for b in s.all("bookings",project):
        if not b.get("event_id") or b["status"] not in ACTIVE:
            continue
        state = docs_state(s,b)
        if state==b.get("document_state","none"):
            continue
        fields = {"document_state":state}
        if b["policy"]!="none" and (state=="declined" or b.get("document_state")=="confirmed" and state=="pending"):
            require(not outstanding(b),"Сначала закройте выдачу по согласованным документам",409)
            fields.update(approval="pending",status="awaiting",consent=None)
        s.update(b,**fields)
