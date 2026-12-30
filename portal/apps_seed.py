"""One initial edit to group roles. Executed locally by the Compose operator."""
import json
import sys

from . import iam
from .db import digest, pack, require, transaction, Problem

PIONEERS = "9dbfa60e-4326-47c5-8f9d-bb8dabccd5e6"
PRINTING = "5ce6127c-daa3-4288-845b-1a4b735eaf88"
ROLES = {"fusion": "portal:app:fusion", "bambuddy": "portal:app:bambuddy"}


def plan(state):
    groups = state["desired"]["groups"]
    known = state["observed"]["groups"]
    wanted = {}
    names = {}
    for key, group in sorted(groups.items()):
        vw = known.get(key, {}).get("vw")
        require(vw, "Группа ещё не связана с Vaultwarden", 409)
        # The original Vaultwarden UUIDs identify the groups even if a label is reused.
        require(state["published"]["groups"].get(key, {}).get("name") == group["name"],
                "Дождитесь синхронизации названий групп", 409)
        names[key] = group["name"]
        wanted[key] = [service for service, include in
                       [("fusion", vw != PIONEERS), ("bambuddy", vw == PRINTING)] if include]
    ids = [known[key]["vw"] for key in groups]
    require(len(set(ids)) == len(ids) and {PIONEERS, PRINTING} <= set(ids),
            "Проверьте исходные группы TeXgroup", 409)
    before = {key: sorted(app for app, role in ROLES.items() if role in group["roles"])
              for key, group in groups.items()}
    return {"installation": state["installation"], "revision": state["revision"],
            "names": names, "before": before, "after": wanted}


def edit(s, command, data):
    state = iam.load(s)
    require(state and iam.managed(), "Активируйте IAM", 409)
    if command == "status":
        return {"revision": state["revision"], "completed": state["completed"],
                "failure": bool(state["failure"])}
    if command == "undo":
        record = s.one("SELECT * FROM iam_events WHERE id=? AND action='apps.seed'", (data["id"],))
        if not record or s.one("SELECT id FROM iam_events WHERE id=?", (digest("undo" + data["id"]),)):
            return {"changed": False}
        saved = json.loads(record["detail"])
        require(state["revision"] == record["revision"] and state["installation"] == saved["installation"],
                "IAM уже менялся. Сверьте роли сервисов вручную.", 409)
        new = saved["before"]
        event_id = digest("undo" + data["id"])
        label = "Отмена начальных прав Fusion и Bambuddy"
        action = "apps.undo"
    else:
        require(state["revision"] == state["completed"] and not state["failure"],
                "Дождитесь успешной синхронизации IAM", 409)
        saved = plan(state)
        event_id = digest(pack(saved))
        if command == "plan":
            return {**saved, "id": event_id}
        require(command == "apply" and data["id"] == event_id, "План IAM изменился", 409)
        new = saved["after"]
        label = "Начальные права Fusion и Bambuddy"
        action = "apps.seed"
        if saved["before"] == new:
            return {"revision": state["revision"], "changed": False}
    policy = state["desired"]
    for key, apps in new.items():
        group = policy["groups"][key]
        other = set(group["roles"]).difference(ROLES.values())
        group["roles"] = sorted(other | {ROLES[app] for app in apps})
    revision = state["revision"] + 1
    s.run("UPDATE iam_state SET revision=?, desired=? WHERE id=1", (revision, pack(policy)))
    s.run("UPDATE principals SET checked=0 WHERE iam_uuid<>''")
    iam.event(s, "system", action, label, revision, saved, event_id)
    s.audit("system", "iam." + action, event_id, {"revision": revision})
    return {"revision": revision, "changed": True}


if __name__ == "__main__":
    try:
        with transaction() as store:
            result = edit(store, sys.argv[1], json.load(sys.stdin))
    except Problem as error:
        result = {"error": error.message}
    print(json.dumps(result))
