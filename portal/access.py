import json
from dataclasses import dataclass
from .permissions import (ACTION_KIND, ENDPOINT, READ, RESOURCE_KINDS, DECISIONS, FINANCE, INTEGRATE, LIFECYCLE, LIMIT, ORGANIZE,
                          KEY_MANAGER, PERSONAL, ROSTER_READER, SELF_SERVICE, STOCK, WORK)
from .config import cfg, source_limits, source_operations
from .db import require
from . import workspace

MEMBER_READ = {"rooms","equipment","requests","events","bookings","calendar","tasks","documents","messages","files","external","sources"}


@dataclass
class Actor:
    id: str
    name: str
    groups: set
    account_type: str = "internal"
    channel: str = "web"
    scope: dict | None = None
    telegram_id: str | None = None

    @property
    def chief(self):
        return cfg().auth.chief_group in self.groups

    @property
    def team(self):
        return self.chief or cfg().auth.team_group in self.groups

    @property
    def human(self):
        return self.account_type in {"internal","external"}

    @property
    def trusted(self):
        return self.human and self.team and cfg().auth.trusted_group in self.groups

    @property
    def organizer(self):
        return cfg().auth.organiser_group in self.groups or self.team

    @property
    def stock(self):
        return self.chief or cfg().auth.stock_group in self.groups

    @property
    def roster_reader(self):
        return (self.human and self.channel == "web" and self.scope is None
                and (self.chief or ROSTER_READER in self.groups))

    @property
    def key_manager(self):
        return self.channel == "web" and self.key_role

    @property
    def key_role(self):
        return (self.human and self.scope is None and self.allows_kind("rooms")
                and (self.chief or KEY_MANAGER in self.groups)
                and (LIMIT not in self.groups or LIMIT + "room.keys" in self.groups))

    @property
    def finance(self):
        return self.chief or cfg().auth.finance_group in self.groups

    @property
    def integrations(self):
        return cfg().auth.integrations_group in self.groups

    def directions(self, permission="read", action=None):
        if not self.team:
            return set()
        result = set()
        for key, d in cfg().directions.items():
            if not self.chief and not ({d.members, d.leads} & self.groups):
                continue
            if permission != "read" and not self.chief and getattr(d, permission) not in self.groups:
                continue
            if permission != "read" and LIMIT in self.groups:
                actions = {action} if action else ({"message.reply"} if permission == "replies" else DECISIONS)
                if not any(LIMIT + op + "/" + key in self.groups for op in actions):
                    continue
            result.add(key)
        return result

    def actions(self):
        ops = set(PERSONAL) if self.human else set()
        if self.chief or cfg().auth.organiser_group in self.groups:
            ops |= ORGANIZE
        if self.trusted:
            ops |= WORK
            if self.directions("replies"):
                ops |= {"message.reply"}
            if self.directions("decisions"):
                ops |= DECISIONS
            if self.directions("decisions", "calendar.export"):
                ops.add("calendar.export")
            if self.chief:
                ops |= LIFECYCLE
        if self.stock: ops |= STOCK
        if self.human and (self.trusted or self.stock) and self.allows_kind("equipment"):
            ops |= SELF_SERVICE
            if not self.allows_kind("rooms"):
                ops -= {"stock.deliver", "stock.collect"}
        if self.finance: ops |= FINANCE
        if self.integrations: ops |= INTEGRATE
        if LIMIT in self.groups:
            ops = {op for op in ops if LIMIT + op in self.groups}
        if self.human:
            ops.update({"token.revoke", "telegram.unlink"})
        else:
            ops -= {"source.code", "source.activate", "job.retry", "job.resolve", "series.create", "series.update"}
        if self.scope is not None:
            permitted = set(self.scope.get("operations", []))
            ops = {op for op in ops if ENDPOINT.get(op, op) in permitted}
            ops -= {"token.create","telegram.link","telegram.unlink","token.revoke"}
        return {op for op in ops if self.allows_kind(ACTION_KIND[op])}

    def operations(self):
        return {ENDPOINT.get(op, op) for op in self.actions()}

    def action(self, op):
        require(op in self.actions(), "Недостаточно прав для этого действия", 403)

    def operation(self, op):
        require(op in self.operations(),"Недостаточно прав для этой операции",403)

    def group_allows(self, kind):
        return kind not in RESOURCE_KINDS or READ not in self.groups or READ + kind in self.groups

    def allows_kind(self, kind):
        return self.group_allows(kind) and (self.scope is None or kind in self.scope.get("entities", []))

    def scope_dirs(self, dirs):
        if self.scope is None or not self.scope.get("directions"):
            return True
        return bool(dirs) and set(dirs) <= set(self.scope["directions"])


def from_row(row, channel="web", scope=None):
    return Actor(row["id"],row["name"],set(json.loads(row["groups_json"])),row["account_type"],channel,scope,row["telegram_id"])


def domain_access(s, a, row, seen=None):
    k, dirs = row["kind"], set(row["directions"])
    owner = row["owner"] == a.id
    if k == "series":
        return owner or a.chief
    if k == "sources":
        # The admin can see control-plane metadata, never the imported private fields by delegation.
        return a.integrations or source_access(a,row)
    if row.get("source"):
        src = s.get(row["source"],"sources",False)
        if not src or not source_access(a,src):
            return False
    if k == "files":
        parent = s.get(row.get("parent",""),required=False)
        return bool(parent and parent["kind"] != "files" and can_read(s,a,parent))
    if k in {"purchases","compensations"}:
        return a.finance or owner
    if k=="movements":
        return a.stock
    if k=="rooms":
        return a.stock or a.team or a.key_manager or (a.organizer and row.get("visible",False))
    if k=="equipment":
        return row.get("owner_id")==a.id or a.stock or a.team or (a.organizer and row.get("visible",False))
    if k=="external":
        from .sources import ENTITY_KIND
        entity=row.get("entity")
        if not a.group_allows(ENTITY_KIND.get(entity)): return False
        if entity not in src.get("entities",[]): return False
        if row.get("private") and not (a.team and bool(dirs & a.directions()) or owner):
            return False
        if entity=="purchase": return a.finance or owner
        if entity=="stock": return a.stock
        if entity in {"document","task","message","request","event"} and not owner:
            return a.team and bool(dirs & a.directions())
        if entity in {"calendar","room","equipment"} and row.get("source"):
            return a.organizer or a.stock
        return (a.organizer or a.team or a.stock) and (not dirs or (a.team and bool(dirs & a.directions())) or owner)
    if k=="messages":
        root=s.get(row["project"],"requests",False)
        return bool(root and domain_access(s,a,root) and (root["owner"]==a.id or row["direction"] in a.directions()))
    if k=="requests":
        root=s.get(row["project"],"requests",False) if row["project"] and row["project"]!=row["id"] else row
        if root and root.get("readers") and not (owner or a.chief or a.id in root["readers"]):
            return False
        dirs = set(row.get("current_directions",row["directions"]))
        return owner or (a.team and row["status"] not in {"draft","skipped"} and (a.chief or bool(dirs & a.directions())))
    if k=="events" and row["status"]=="deleted": return owner or a.chief
    if k in {"events","bookings","documents","tasks"}:
        root=s.get(row["project"],"requests",False) if row["project"] else None
        if root and root.get("readers") and not domain_access(s,a,root):
            return False
        if k=="bookings" and a.stock: return True
        if k == "tasks":
            return workspace.can_read_task(s, a, row)
        if k == "documents":
            return a.team and (a.chief or bool(dirs & a.directions()) or (not dirs and owner) or a.id in row.get("assignees",[]))
        if root: return root["owner"]==a.id or a.team and (a.chief or bool(dirs & a.directions()))
        return owner or a.chief or (a.team and bool(dirs & a.directions()))
    return False


def source_access(a, src):
    vis = src.get("visibility","team")
    if vis=="private": return a.id==src["owner"] or a.id in src.get("readers",[])
    if vis=="public": return a.organizer or a.stock or a.finance or a.team
    return a.team and (not src["directions"] or bool(a.directions() & set(src["directions"])))


def equipment_owner(s, a, booking):
    if booking.get("policy") != "owner" or not a.human:
        return False
    item = s.get(booking["item"], "equipment", False)
    return bool(item and item.get("owner_id") == a.id)


def can_read(s,a,row):
    shared = row["kind"] in {"rooms","equipment"} and not row["directions"]
    if not a.allows_kind(row["kind"]) or not (shared or a.scope_dirs(row.get("current_directions",row["directions"]))):
        return False
    return domain_access(s,a,row) or (row["kind"]=="bookings" and equipment_owner(s,a,row))


def readable(s,a,key,kind=None):
    row=s.get(key,kind)
    require(can_read(s,a,row),"Запись не найдена",404)
    return row


def present(s,a,row):
    result=dict(row)
    if row["kind"] == "tasks":
        result["can_move"] = workspace.can_edit_task(s, a, row)
        result["visibility"] = row.get("visibility", "directions")
        if result["visibility"] == "groups":
            result["audience_names"] = [workspace.directory(s).get(k, "Удалённая группа")
                                        for k in row["visibility_groups"]]
        elif a.scope is None:
            result["direction_audience"] = workspace.audiences(s, row["directions"])
        custom = workspace.internal(s)
        result["direction_names"] = {d: custom[d]["name"] for d in row["directions"] if d in custom}
    if row["kind"]=="rooms" and row.get("via") and not can_read(s, a, s.get(row["via"], "rooms")):
        result.pop("via", None)
    if row["kind"]=="series":
        from .annual import expose
        expose(s,a,row,result)
    if row["kind"] in {"requests","events"} and row["project"] and a.allows_kind("series"):
        link=s.one("SELECT series_id,edition_year FROM annual_editions WHERE project=?",(row["project"],))
        if link and can_read(s,a,s.get(link["series_id"])):
            result.update(link)
    if row["kind"]=="equipment":
        from .stock import auto_enabled
        policy = cfg().categories[row["category"]].approval
        result["issue_policy"] = policy
        result.setdefault("owner_type", "person" if policy == "owner" else
                          "texgroup" if row["category"] == "dean" and not row.get("owner_name") else "other")
        result["my_equipment"] = policy == "owner" and a.human and row.get("owner_id") == a.id
        result.pop("auto_approval", None)
        for name in ("unit_state", "initial_responsible", "stored_by"):
            result.pop(name, None)
        if result["my_equipment"] or a.stock or a.team:
            result["auto_approve"] = auto_enabled(row)
        if not (a.stock or a.team):
            result.pop("responsible_id", None)
            for name in ("inventory","instances","busy_instances","positions","room","shelf","responsible","owner_name","owner_id","private_note","locations","owner","current_room","next_booking"):
                result.pop(name,None)
    if row["kind"]=="bookings" and row.get("policy")=="owner":
        result["my_equipment"] = equipment_owner(s, a, row)
        result["needs_consent"] = row["status"] in {"reserved","awaiting"} and (
            not row.get("consent") or row["consent"]["status"] != "confirmed")
        if result["my_equipment"] and not domain_access(s, a, row):
            allowed = {"kind","title","id","version","start","end","status","approval","item","unit","qty",
                       "my_equipment","policy","consent","needs_consent","issued","returned","consumed"}
            return {k: v for k, v in result.items() if k in allowed}
    if row["kind"]=="bookings" and row.get("self_service"):
        from .stock import CARRIED, held
        from .fields import display
        result["carried"] = display(held(row).get(CARRIED, 0))
        result.pop("room_events", None)
        result.pop("carried_origins", None)
        if result["carried"] and row["owner"] == a.id and a.allows_kind("equipment") and a.allows_kind("rooms"):
            from .transfers import carried_origins, storage_rooms
            item = s.get(row["item"], "equipment", False)
            if item and item["category"] == "dean" and can_read(s, a, item):
                def readable_rooms(keys):
                    return [key for key in keys if (room := s.get(key, "rooms", False)) and can_read(s, a, room)]

                result["order_origins"] = readable_rooms(carried_origins(row))
                result["order_returns"] = readable_rooms(sorted(storage_rooms(item, row)))
        if a.allows_kind("events"):
            result["placed_events"] = [key for key in set(row.get("room_events", {}).values())
                if (ev := s.get(key, "events", False)) and ev["status"] != "deleted" and can_read(s, a, ev)]
    if row["kind"] == "movements" and "crossings" in row:
        from .transfers import visible
        if not a.allows_kind("equipment") or not visible(s, a, row["crossings"]):
            result.pop("crossings", None)
    if row["kind"]=="movements" and row.get("placed_event"):
        event = s.get(row["placed_event"], "events", False)
        if not event or not can_read(s, a, event):
            result.pop("placed_event", None)
    if row["kind"]=="bookings" and not a.stock:
        result.pop("responsible_by_place", None)
        for name in ("holder","holder_name","shelf","issue_room","held_locations","private_note"):
            result.pop(name,None)
        if not (row["owner"] == a.id and a.team and a.allows_kind("equipment")):
            result.pop("pickup_place", None)
    if row["kind"]=="sources":
        allowed = source_operations(row)
        result["can_export"] = "calendar.export" in allowed and row["adapter"]=="caldav"
        if a.integrations:
            result["operations"] = sorted(allowed)
            result["operation_limits"] = sorted(source_limits(row["id"]))
        else:
            result.pop("operations", None)
        for name in ("cursor","config","code_path","secret_ref","hook_secret_ref","slot","url","readers"):
            if not a.integrations or name in {"code_path","cursor","config","secret_ref","hook_secret_ref"}:
                result.pop(name,None)
    if row["kind"]=="files":
        result.pop("storage_key",None)
    if "files" in result and not a.allows_kind("files"):
        result["files"] = []
    if row["kind"]=="requests" and row["owner"] != a.id:
        result.pop("readers",None)
    if row["kind"]=="documents": result.pop("generated_text",None)
    if row.get("source"):
        result["external"]=True
    if row["kind"]=="external":
        result["allowed"] = sorted(a.operations() & source_operations(s.get(row["source"], "sources")))
        result["local_links"]=[i for i in row.get("local_links",[]) if (linked:=s.get(i,required=False)) and can_read(s,a,linked)]
        result["mapped_links"]={k:i for k,i in row.get("mapped_links",{}).items() if (linked:=s.get(i,required=False)) and can_read(s,a,linked)}
        result["files"]=[i for i in row.get("files",[]) if (linked:=s.get(i,"files",False)) and can_read(s,a,linked)]
    return result
