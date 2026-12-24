"""Task-only directions and IAM group identities shared with the file library."""
import json

from . import iam, permissions
from .config import cfg, demo
from .db import pack, require, uid
from .fields import name


def directory(s):
    if not hasattr(s, "workspace_groups"):
        if demo():
            iam.demo_state(s)
        state = iam.load(s)
        groups = state["desired"]["groups"] if state else {}
        s.workspace_groups = {key: group["name"] for key, group in groups.items()}
        s.demo_members = (state["desired"]["people"] if demo() and state and state["installation"] == "demo" else {})
    return s.workspace_groups


def member_ids(s, actor):
    if not actor.human:
        return set()
    if demo():
        directory(s)
        return set(s.demo_members.get(actor.id, {}).get("groups", []))
    if not iam.managed():
        return set()
    return {value[len(iam.GROUP_ID):] for value in actor.groups if value.startswith(iam.GROUP_ID)}


def drive_permissions(actor):
    if not actor.team or not actor.human or actor.scope is not None or actor.channel not in {"web", "mini"}:
        return []
    allowed = [op for op in permissions.DRIVE_OPERATIONS
               if permissions.LIMIT not in actor.groups or permissions.LIMIT + op in actor.groups]
    return allowed if "drive.read" in allowed else []


def internal(s):
    if not hasattr(s, "internal_directions"):
        s.internal_directions = {}
        for row in s.rows("SELECT * FROM task_directions ORDER BY name,id"):
            row["groups"] = json.loads(row.pop("groups_json"))
            s.internal_directions[row["id"]] = row
    return s.internal_directions


def task_choices(s, actor):
    if not actor.team or not actor.allows_kind("tasks"):
        return {}
    allowed = actor.directions()
    choices = {key: d.name for key, d in cfg().directions.items() if key in allowed}
    if actor.human:
        groups = member_ids(s, actor)
        for key, row in internal(s).items():
            if actor.chief or groups.intersection(row["groups"]):
                choices[key] = row["name"]
    return choices


def can_read_task(s, actor, row):
    if not actor.team:
        return False
    if actor.chief:
        return True
    assigned = actor.id in row.get("assignees", [])
    if row.get("visibility") == "groups":
        return assigned or actor.id == row["owner"] or bool(member_ids(s, actor).intersection(row["visibility_groups"]))
    dirs = set(row["directions"])
    restricted = dirs.intersection(internal(s))
    if restricted:
        # Combining an internal queue with a public event tag must not widen its audience.
        return bool(restricted.intersection(task_choices(s, actor)))
    return assigned or (not dirs and actor.id == row["owner"]) or bool(dirs.intersection(actor.directions()))


def can_edit_task(s, actor, row):
    if row.get("source") or row["status"] == "archived" or "task.save" not in actor.actions():
        return False
    if row.get("visibility") == "groups":
        return actor.chief or actor.id == row["owner"] or bool(member_ids(s, actor).intersection(row["visibility_groups"]))
    if row["directions"]:
        return set(row["directions"]).issubset(task_choices(s, actor))
    return actor.chief or actor.id == row["owner"]


def task_access(s, actor, previous, data):
    if previous:
        require(can_edit_task(s, actor, previous), "Нет права менять эту задачу", 403)
    visibility = data.get("visibility", "directions")
    require(visibility in ("directions", "groups"), "Проверьте видимость задачи")
    groups = data.get("visibility_groups", [])
    if visibility == "groups":
        groups = iam.selection(groups, directory(s))
        require(groups, "Выберите хотя бы одну группу")
    else:
        require(not groups, "Для групповой задачи выберите видимость по группам")
    dirs = data.get("directions", [])
    require(isinstance(dirs, list) and all(isinstance(d, str) for d in dirs), "Проверьте направления")
    dirs = list(dict.fromkeys(dirs))
    unchanged = (previous and previous.get("visibility") == visibility == "groups"
                 and set(previous["visibility_groups"]) == set(groups))
    if unchanged and dirs == previous["directions"]:
        return dirs, visibility, groups
    require(set(dirs).issubset(task_choices(s, actor)), "Нет доступа к направлению", 403)
    if not unchanged and previous and previous.get("visibility") == "groups":
        require(actor.chief or previous["owner"] == actor.id, "Видимость меняет автор или глава", 403)
    if visibility == "directions" and not dirs and previous:
        require(actor.chief or previous["owner"] == actor.id, "Только автор или глава может снять все направления", 403)
    if visibility == "groups" and previous:
        require(actor.chief or actor.id == previous["owner"] or member_ids(s, actor).intersection(groups),
                "Выберите также свою группу, чтобы сохранить доступ", 403)
    return dirs, visibility, groups


def audiences(s, choices):
    return {key: [directory(s).get(group, "Удалённая группа") for group in row["groups"]]
            for key, row in internal(s).items() if key in choices}


def options(s, actor):
    admin = iam.is_admin(actor)
    drive = drive_permissions(actor)
    choices = task_choices(s, actor)
    can_select = actor.scope is None and "task.save" in actor.actions()
    groups = directory(s) if admin or can_select or "drive.share" in drive else {}
    return {"task_directions": choices, "direction_audience": audiences(s, choices), "iam_groups": groups, "drive": drive,
            "internal_directions": list(internal(s).values()) if admin else [],
            "task_chief": actor.chief}


def save_direction(s, actor, data):
    require(iam.is_admin(actor), "Требуется администратор доступа", 403)
    key = data.get("id", "")
    require(isinstance(key, str), "Проверьте направление")
    title = name(data.get("name"), "Название направления", 90)
    groups = iam.selection(data.get("groups", []), directory(s))
    records = internal(s)
    require(not any(r["name"].casefold() == title.casefold() and k != key for k,r in records.items())
            and all(d.name.casefold() != title.casefold() for d in cfg().directions.values()),
            "Направление с таким названием уже есть", 409)
    if key:
        require(key in records and records[key]["version"] == data.get("version"),
                "Направление изменено. Обновите список", 409)
        s.run("UPDATE task_directions SET name=?,groups_json=?,version=version+1 WHERE id=?",
              (title, pack(groups), key))
    else:
        key = "internal-" + uid()
        s.run("INSERT INTO task_directions VALUES(?,?,?,1)", (key, title, pack(groups)))
    s.audit(actor.id, "task.direction", key, {"name": title, "groups": groups})
    del s.internal_directions
    return internal(s)[key]
