"""Normalize unambiguous v1.0 links in the migration transaction, without sending messages."""
from . import events, stock, links
from .access import Actor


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
