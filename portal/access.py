import json
from dataclasses import dataclass, field
from .config import cfg
from .db import require

MEMBER_READ = {"rooms","equipment","requests","events","bookings","calendar","tasks","documents","messages","files","external","sources"}
STOCK = {"equipment.save","room.save","stock.reserve","stock.cancel","stock.issue","stock.return","stock.consume","stock.move","stock.approval","calendar.block","calendar.unblock"}
FINANCE = {"purchase.save","purchase.receive","purchase.correct","compensation.create","compensation.send"}
INTEGRATE = {"source.save","source.sync","source.preview","source.test","source.code","source.activate","external.note","job.retry","job.resolve"}
SENSITIVE = {"request.decide","message.reply"}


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
    def finance(self):
        return self.chief or cfg().auth.finance_group in self.groups

    @property
    def integrations(self):
        return cfg().auth.integrations_group in self.groups

    def directions(self, permission="read"):
        if self.chief:
            return set(cfg().directions)
        if not self.team:
            return set()
        result = set()
        for key,d in cfg().directions.items():
            if {d.members,d.leads} & self.groups:
                if permission=="read" or getattr(d,permission) in self.groups:
                    result.add(key)
        return result

    def operations(self):
        ops = {"token.create","token.revoke","telegram.link","telegram.unlink"}
        if self.chief or cfg().auth.organiser_group in self.groups:
            ops |= {"request.create","request.edit","request.submit","request.change","message.send","external.convert","series.create","series.generate","series.update","series.skip"}
        if self.trusted:
            ops |= {"task.save","task.comment","document.save","external.note"}
            if self.directions("replies"):
                ops |= {"message.reply"}
            if self.directions("decisions"):
                ops |= {"request.decide","calendar.export"}
            if self.chief:
                ops |= {"event.archive","event.restore","event.delete"}
        if self.stock: ops |= STOCK
        if self.finance: ops |= FINANCE
        if self.integrations: ops |= INTEGRATE
        if self.scope is not None:
            ops &= set(self.scope.get("operations", []))
            ops -= {"token.create","telegram.link","telegram.unlink","token.revoke"}
        return ops

    def operation(self, op):
        require(op in self.operations(),"Недостаточно прав для этой операции",403)

    def allows_kind(self, kind):
        return self.scope is None or kind in self.scope.get("entities",[])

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
        return a.stock or a.team or (a.organizer and row.get("visible",False))
    if k=="equipment":
        return a.stock or a.team or (a.organizer and row.get("visible",False))
    if k=="external":
        entity=row.get("entity")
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
        if k in {"documents","tasks"}:
            return a.team and (a.chief or bool(dirs & a.directions()) or (not dirs and owner) or a.id in row.get("assignees",[]))
        if root: return root["owner"]==a.id or a.team and (a.chief or bool(dirs & a.directions()))
        return owner or a.chief or (a.team and bool(dirs & a.directions()))
    return False


def source_access(a, src):
    vis = src.get("visibility","team")
    if vis=="private": return a.id==src["owner"] or a.id in src.get("readers",[])
    if vis=="public": return a.organizer or a.stock or a.finance or a.team
    return a.team and (not src["directions"] or bool(a.directions() & set(src["directions"])))


def can_read(s,a,row):
    shared = row["kind"] in {"rooms","equipment"} and not row["directions"]
    if not a.allows_kind(row["kind"]) or not (shared or a.scope_dirs(row.get("current_directions",row["directions"]))):
        return False
    return domain_access(s,a,row)


def readable(s,a,key,kind=None):
    row=s.get(key,kind)
    require(can_read(s,a,row),"Запись не найдена",404)
    return row


def present(s,a,row):
    result=dict(row)
    if row["kind"]=="series":
        from .annual import expose
        expose(s,a,row,result)
    if row["kind"] in {"requests","events"} and row["project"] and a.allows_kind("series"):
        link=s.one("SELECT series_id,edition_year FROM annual_editions WHERE project=?",(row["project"],))
        if link and can_read(s,a,s.get(link["series_id"])):
            result.update(link)
    if row["kind"]=="equipment" and not(a.stock or a.team):
        for name in ("inventory","instances","positions","room","shelf","responsible","owner_name","private_note","locations","owner","current_room"):
            result.pop(name,None)
    if row["kind"]=="bookings" and not a.stock:
        for name in ("holder","shelf","issue_room","held_locations","private_note"):
            result.pop(name,None)
    if row["kind"]=="sources":
        endpoint=cfg().sources.get(row["id"])
        result["can_export"]=bool(endpoint and endpoint.writeback_calendar and row["adapter"]=="caldav")
        for name in ("cursor","config","code_path","secret_ref","hook_secret_ref","slot","url","readers"):
            if not a.integrations or name in {"code_path","cursor","config","secret_ref","hook_secret_ref"}:
                result.pop(name,None)
    if row["kind"]=="files":
        result.pop("storage_key",None)
    if row["kind"]=="requests":
        result.pop("readers",None)
    if row["kind"]=="documents": result.pop("generated_text",None)
    if row.get("source"):
        result["external"]=True
    if row["kind"]=="external":
        result["local_links"]=[i for i in row.get("local_links",[]) if (linked:=s.get(i,required=False)) and can_read(s,a,linked)]
        result["mapped_links"]={k:i for k,i in row.get("mapped_links",{}).items() if (linked:=s.get(i,required=False)) and can_read(s,a,linked)}
        result["files"]=[i for i in row.get("files",[]) if (linked:=s.get(i,"files",False)) and can_read(s,a,linked)]
    return result
