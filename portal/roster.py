"""Read-only team directory. Project only the fields visible to roster readers."""
import json
from collections import Counter, defaultdict

from . import form_docs, iam, participants, registry, room_keys
from .config import demo


def active_rooms(s, people):
    rooms = {room["id"]: room for room in s.all("rooms") if not room.get("source")}
    names = Counter(room["title"].casefold() for room in rooms.values())
    today = room_keys.today()
    assigned = defaultdict(set)
    for grant in room_keys.grants(s, rooms, people):
        if grant["person"] not in people or room_keys.status(grant, today) != "active":
            continue
        room = rooms[grant["room"]]
        title = room["title"]
        if names[title.casefold()] > 1 and room.get("building"):
            title += " · " + room["building"]
        assigned[grant["person"]].add(title)
    return assigned


def collections(state, account, groups):
    if account.get("status") != 2:
        return []
    labels = state["desired"]["collections"]
    known = labels.keys() & state["published"]["collections"].keys()
    if account.get("all"):
        ids = known
    else:
        ids = set(account.get("direct_collections", []))
        memberships = account.get("vw_groups")
        for group in groups:
            vault_id = state["observed"]["groups"].get(group, {}).get("vw")
            if memberships is None or vault_id in memberships:
                ids.update(iam.group_collections(state, group))
        ids.intersection_update(known)
    return sorted({labels[key] or "Коллекция " + key[:8] for key in ids}, key=str.casefold)


def membership(state, key, apps, invited=False):
    empty = {"email": "", "groups": [], "collections": [], "applications": []}
    if not state:
        return empty
    desired, published = state["desired"], state["published"]
    want, done = desired["people"].get(key), published["people"].get(key)
    if invited and want and want["enabled"]:
        groups = sorted((desired["groups"][gid]["name"] for gid in want["groups"]), key=str.casefold)
        return {**empty, "email":want["email"], "groups":groups, "invited":True}
    if not (want and done and want["enabled"] and done["enabled"] and want["email"] == done["email"]):
        return empty
    # Exclude uncommitted additions and pending revocations, per group.
    groups = set(want["groups"]).intersection(done["groups"], desired["groups"], published["groups"])
    roles = set()
    for group in groups:
        roles.update(set(desired["groups"][group]["roles"]) & set(published["groups"][group]["roles"]))
    account = state["observed"]["people"].get(key, {})
    return {
        "email": want["email"],
        "groups": sorted((desired["groups"][gid]["name"] for gid in groups), key=str.casefold),
        "collections": collections(state, account, groups),
        "applications": sorted({apps[role] for role in roles if role in apps}, key=str.casefold),
    }


def listing(s, *, edit=False):
    if demo():
        iam.demo_state(s)
    state = iam.load(s) if iam.managed() or demo() else None
    people = participants.directory(s, state=state)
    rooms = active_rooms(s, people)
    apps = {registry.role(slug): app["name"] for slug, app in registry.catalog(s).items() if app["enabled"]}
    workplace = form_docs.workplace_code(form_docs.categories(s))
    bios = {row["account"]: json.loads(row["fields_json"])
            for row in s.rows("SELECT account,fields_json FROM participant_bios") if row["account"] in people}
    result = []
    for key, person in people.items():
        bio = form_docs.roster_fields(bios.get(key, {}), workplace)
        result.append({
            **({"id": key, "filled": bool(bios.get(key))} if edit else {}),
            "fio": bio.get("fio") or person.name,
            "phone": bio.get("phone") or bio.get("workphone", ""),
            "workplace": bio.get(workplace, ""),
            "course": bio.get("course", ""),
            "direction": bio.get("direction", ""),
            "rooms": sorted(rooms[key], key=str.casefold),
            **membership(state, person.member_id or key, apps, person.invited),
        })
    return sorted(result, key=lambda row: (row["fio"].casefold(), row["email"]))
