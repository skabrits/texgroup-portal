"""Data upgrades inside the migration transaction, without sending messages."""
from . import events, stock, links
from .access import Actor
from .config import cfg
from .db import now, unpack


def responsibility(s):
    """Rebuild the last physical actions in commit order, including closed loans."""
    flags = {room.id: room.warehouse for room in cfg().rooms if room.warehouse is not None}
    for room in s.all("rooms"):
        if "warehouse" not in room:
            s.update(room, warehouse=flags.get(room["id"], room["id"] == "store"))
    last, by_loan, by_unit, stored = {}, {}, {}, {}
    rows = s.rows("""SELECT r.* FROM records r LEFT JOIN record_changes c
                     ON c.target=r.id AND c.action='movements.created'
                     WHERE r.kind='movements' ORDER BY r.updated, COALESCE(c.seq,0), r.id""")
    for row in rows:
        m = unpack(row)
        if m["action"] not in {"issue", "move", "return", "consume", "receive", "correction"}:
            continue
        who = {"responsible":m["actor_name"], "responsible_id":m["actor"]}
        last[m["item"]] = who
        if m.get("booking"):
            by_loan[m["booking"]] = who
        for code in m.get("instances", []):
            by_unit[code] = who
        if m.get("room"):
            key = stock.location(m["room"], m.get("shelf", ""))
            stored.setdefault(m["item"], {})[key] = who

    issued = {}
    for b in s.all("bookings"):
        if not stock.outstanding(b):
            continue
        balances = stock.held(b)
        who = by_loan.get(b["id"], {})
        if not b["instances"]:
            s.update(b, responsible_by_place={key:who for key in balances})
            continue
        codes = iter(b["instances"])
        units = issued.setdefault(b["item"], {})
        for key, qty in balances.items():
            for _ in range(qty // 1000):
                code = next(codes)
                units[code] = {"place":key, **(who if len(balances) == 1 else by_unit.get(code, {}))}

    for item in s.all("equipment"):
        ident = item["id"]
        units = issued.get(ident, {})
        # Older split balances only recorded counts by shelf. Use the original
        # serial order within those balances, preserving the issued/stored sets.
        available = iter([code for code in item["instances"] if code not in units])
        if item["tracking"] == "serial":
            for key, qty in item["locations"].items():
                for _ in range(stock.number(qty, positive=False) // 1000):
                    code = next(available)
                    units[code] = {"place":key, **by_unit.get(code, {})}
        s.update(item, initial_responsible=item.get("responsible", ""), unit_state=units,
                 stored_by=stored.get(ident, {}), **last.get(ident, {}))
    s.dirty = False


def open_loans(s):
    """Keep real room movements and the original return address of v1.5 loans."""
    stamp = now()
    moved = {m.get("booking") for m in s.all("movements") if m["action"] == "move"}
    for b in s.all("bookings"):
        if not b.get("self_service") or b["status"] not in stock.ACTIVE or not b["end"]:
            continue
        out = stock.outstanding(b)
        if not out and b["end"] <= stamp:
            continue  # Do not restore expired requests.
        patch = {"end": None}
        if out and b["id"] not in moved and b.get("holder") == b["owner"]:
            patch.update(room="", shelf="", held_locations={stock.CARRIED: stock.display(out)})
        s.update(b, **patch)
        s.audit("migration-006", "stock.open_loan", b["id"], {"previous_end":b["end"]})
    s.dirty = False


def project_links(s):
    actor=Actor("migration-003","Обновление портала",set())
    for root in s.all("requests"):
        if root["id"]!=root["project"] or not root.get("event"):
            continue
        project=root["id"]
        main=s.get(root["event"],"events",False)
        if not main or main["status"]=="deleted": continue
        archived=main["status"]=="archived"
        if main["directions"]!=root["directions"]:
            root=s.update(root,current_directions=main["directions"])
            links.sync_files(s,root)
            s.snapshot(root,actor.id)
        group=s.all("events",project)
        for kind in ("tasks","documents"):
            for row in s.all(kind,project):
                patch={}
                matches=[ev for ev in group if events.linked(s,row,ev)]
                if len(matches)==1 and not row.get("event_id"):
                    patch["event_id"]=matches[0]["id"]
                if archived and kind=="tasks" and row["status"] not in {"done","archived"}:
                    patch.update(status="archived",prior_status=row["status"])
                if archived and kind=="documents":
                    patch["archived"]=True
                if patch:
                    changed=s.update(row,**patch)
                    if kind=="tasks": s.snapshot(changed,actor.id)
        if archived:
            for b in s.all("bookings",project):
                if b["status"] in stock.ACTIVE and not stock.outstanding(b):
                    stock.release(s,actor,b,"suspended")
            for req in s.all("requests",project):
                if req["status"] in {"submitted","revision","draft"}:
                    s.snapshot(s.update(req,status="superseded",reason="Мероприятие в архиве"),actor.id)
    # A schema upgrade must not trigger configured external deliveries.
    s.dirty=False


def internal_loans(s):
    """The old dean policy created mandatory holds even for ordinary use."""
    for b in s.all("bookings"):
        if b.get("policy") != "dean" or b["status"] not in stock.ACTIVE | {"suspended"}:
            continue
        item = s.get(b["item"], "equipment", False)
        if not item or item.get("category") != "dean" or item.get("source"):
            continue
        changes = {"policy":"none"}
        state = "prior_status" if b["status"] == "suspended" else "status"
        if b.get(state) == "awaiting" and b.get("approval") == "pending" and "assessment" not in b:
            changes.update(approval="confirmed", **{state:"reserved"})
        s.update(b, **changes)
        s.audit("migration", "stock.internal_use", b["id"], changes)
