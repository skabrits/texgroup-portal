"""Classify a validated server plan, never a model's description of its risk."""
from . import drive, stock
from .access import readable


def command_scope(s, actor, op, data):
    ident = data.get("id")
    if ident and not isinstance(ident, str):
        return None
    variant = "edit" if ident else "new"
    if op == "task.comment":
        return "comment"
    if op == "task.save":
        if not ident:
            return "create"
        row = readable(s, actor, ident, "tasks")
        if any(k in data and data[k] != row.get(k) for k in
               ("visibility", "visibility_groups", "directions", "assignees", "project")):
            return None
        if data.get("status") == "done" and row["status"] != "done":
            if any(b.get("task") == ident and b["status"] in stock.ACTIVE
                   for b in s.all("bookings", row["project"])):
                return None  # Completing this task would also cancel active bookings.
        if data.keys() <= {"id", "version", "status"}:
            return "status"
        return "task.save:edit"
    if op == "document.save":
        if data.get("status", "draft") == "draft" and ident:
            if readable(s, actor, ident, "documents")["status"] == "draft":
                return "document.save:draft"
    if op == "request.create" and not data.get("readers"):
        return op
    if op == "request.edit" and ident and "readers" not in data:
        if readable(s, actor, ident, "requests")["status"] == "draft":
            return "request.edit:draft"
    if op == "stock.reserve":
        return op
    if op in ("room.save", "equipment.save"):
        if ident:
            kind = "rooms" if op == "room.save" else "equipment"
            row = readable(s, actor, ident, kind)
            protected = ("visible", "owner_type", "owner_id", "owner_name", "category",
                         "tracking", "qty", "room", "shelf")
            if op == "equipment.save" and stock.auto_enabled(row):
                protected += ("unit", "inventory")  # An edit would revoke the owner's automatic consent.
            if any(k in data and data[k] != row.get(k) for k in protected):
                return None
        return f"{op}:{variant}"
    return None


def scope(s, actor, tool, plan):
    """A missing scope forbids both starting and spending a grant, including 'all'."""
    if tool == "batch":
        return plan["auto_scope"]
    if tool in ("create", "comment", "status", "invite"):
        return tool
    if tool == "room":
        return "room.save:new"
    if tool != "command" or not plan["items"]:
        return None
    call = plan.get("api_call")
    if not call:
        if plan["op"] == "iam.group.create":
            return None
        return command_scope(s, actor, plan["op"], plan["items"][0])
    data = call.get("body")
    if call["method"] != "POST" or call["query"] or not isinstance(data, dict):
        return None
    path = call["template"]
    variant = "edit" if data.get("id") else "new"
    if path.startswith("/commands/"):
        return command_scope(s, actor, path[10:], data)
    if path == "/iam/commands" and data.get("action") == "invite":
        return "invite"
    if path == "/forms/drafts" and data.get("send", False) is False:
        return "forms.drafts:" + variant
    if path == "/wiki/{space}":
        return call["path"] + ":" + variant
    if path == "/buildings":
        return "buildings:new"
    if path == "/drive/change":
        action = data.get("action")
        if action == "folder":
            return "drive.folder:new"
        if action in ("rename", "move"):
            item = drive.find(drive.entries(s, actor), data.get("id"), write=True, version=data.get("version"))
            if item["kind"] == "folder":
                return "drive.folder:" + action
    return None
