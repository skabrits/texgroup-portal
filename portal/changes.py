"""One final revision per record and transaction, including worker and bot mutations."""
from .access import can_read
from .config import cfg
from .db import require


def track(s, row, created):
    # The DB write lock orders transactions. Savepoint rollback also rolls back the feed.
    s.dirty = True
    action = row["kind"] + (".created" if created else ".updated")
    if row["status"] == "deleted":
        action = row["kind"] + ".deleted"
    s.run("""INSERT INTO record_changes(seq,batch,target,kind,action,version,changed)
        VALUES((SELECT COALESCE(MAX(seq),0)+1 FROM record_changes),?,?,?,?,?,?)
        ON CONFLICT(batch,target) DO UPDATE SET version=excluded.version,changed=excluded.changed,
        action=CASE WHEN excluded.action IN ('events.deleted','external.deleted') THEN excluded.action ELSE record_changes.action END""",
        (s.batch, row["id"], row["kind"], action, row["version"], row["updated"]))


def notify(s):
    subscriptions = cfg().webhooks
    if not subscriptions:
        return
    for event in s.rows("SELECT * FROM record_changes WHERE batch=? ORDER BY seq", (s.batch,)):
        for key, sub in subscriptions.items():
            if event["action"] in sub.events and event["kind"] in sub.entities:
                s.enqueue("webhook", f"change:{key}:{event['seq']}", event["target"],
                          dict(key=key, action=event["action"], version=event["version"]))


def feed(s, a, after, limit, kind, project):
    if kind:
        require(a.allows_kind(kind), "Раздел вне области ключа", 403)
    args = [after]
    sql = "SELECT * FROM record_changes WHERE seq>?"
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    # Bound cost even for a key that can only see a small part of the registry.
    events = s.rows(sql + " ORDER BY seq LIMIT 501", args)
    result = []
    cursor = after
    for change in events[:500]:
        cursor = change["seq"]
        row = s.get(change["target"], required=False)
        if row is None or (project and row["project"] != project) or not can_read(s,a,row):
            continue
        project_id = row["project"]
        if row["kind"] == "bookings":
            from .access import present
            project_id = present(s,a,row).get("project", "")
            if project and not project_id: continue
        result.append(dict(seq=cursor, id=row["id"], kind=row["kind"], project=project_id,
                           action=change["action"], version=change["version"], at=change["changed"]))
        if len(result) == limit:
            break
    return dict(items=result,next_cursor=cursor,has_more=bool(events and events[-1]["seq"]>cursor))
