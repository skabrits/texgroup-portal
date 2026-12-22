"""Local automation identities. No SSO, Vaultwarden account or interactive session."""
import json
import re
from . import commands, iam, permissions
from .access import Actor
from .config import cfg, demo
from .db import digest, pack, require, uid

ISSUER = "portal-service"


def principal(row, state, groups):
    roles = permissions.grants(state, groups)
    roles -= {iam.ADMIN, cfg().auth.chief_group, cfg().auth.trusted_group}
    return Actor(row["id"], row["name"], roles, "service_account", "api")


def active(s, row):
    require((demo() or iam.managed()) and row["active"] and row["account_type"] == "service_account",
            "Сервисная учётная запись отключена", 403)
    entry = s.one("SELECT assignments FROM service_accounts WHERE principal=?", (row["id"],))
    state = iam.load(s)
    require(entry and state, "Назначения сервиса недоступны", 403)
    who = principal(row, state, json.loads(entry["assignments"]))
    require(who.organizer or who.stock or who.finance or who.integrations, "Нет доступа к порталу", 403)
    return {**row, "groups_json": pack(sorted(who.groups))}


def directory(s):
    state = iam.load(s)
    entries = {}
    for row in s.rows("""SELECT p.id,p.name,p.active,a.assignments,a.version
                         FROM service_accounts a JOIN principals p ON p.id=a.principal"""):
        groups = json.loads(row["assignments"])
        who = principal(row, state, groups)
        keys = s.rows("SELECT id,name,created,scopes FROM tokens WHERE owner=? ORDER BY created", (who.id,))
        for key in keys:
            key.update(json.loads(key.pop("scopes")))
        entries[who.id] = dict(name=who.name, version=row["version"], enabled=bool(row["active"]),
                                groups=groups, keys=keys, directions=sorted(who.directions()),
                                resources=sorted(k for k in permissions.RESOURCE_KINDS if who.group_allows(k)),
                                operations=sorted(who.operations() & commands.ACTIONS.keys()))
    return entries


def submit(s, actor, action, data, revision, key):
    require(iam.is_admin(actor), "Требуется администратор доступа", 403)
    if demo():
        iam.demo_state(s)
    state = iam.load(s)
    require(state and state["revision"] == revision, "Группы изменились. Обновите страницу.", 409)
    require(re.fullmatch(r"[a-fA-F0-9-]{16,64}", key), "Некорректный ключ операции")
    require(not s.one("SELECT id FROM iam_events WHERE id=?", (key,)),
            "Запрос уже выполнен. Обновите список ключей.", 409)
    fields = {"service.save": {"name", "groups", "enabled"}, "service.key": {"name", "entities", "operations", "directions"},
              "service.revoke": {"token_id"}}
    require(action in fields and data.keys() <= fields[action] | {"id", "version"}, "Неизвестная команда сервиса")
    ident = data.get("id", "")
    require(isinstance(ident, str), "Некорректный идентификатор")
    current = directory(s).get(ident)
    if ident or action != "service.save":
        require(current and current["version"] == data.get("version"), "Учётка изменилась. Обновите страницу.", 409)
    result = {}
    if action == "service.save":
        groups = iam.selection(data.get("groups"), state["desired"]["groups"])
        enabled = data.get("enabled")
        require(type(enabled) is bool and (groups or not enabled), "Проверьте статус и группы")
        title = iam.name_field(data)
        require(not s.one("SELECT id FROM principals WHERE issuer=? AND name=? AND id<>?", (ISSUER, title, ident)),
                "Имя сервиса занято", 409)
        if ident:
            s.run("UPDATE principals SET name=?,active=? WHERE id=?", (title, int(enabled), ident))
            s.run("UPDATE service_accounts SET assignments=?, version=version+1 WHERE principal=?", (pack(groups), ident))
            if not enabled:
                s.run("DELETE FROM tokens WHERE owner=?", (ident,))
        else:
            ident = uid()
            s.run("""INSERT INTO principals(id,issuer,subject,auth_pk,name,groups_json,account_type,active)
                     VALUES(?,?,?,'',?,'[]','service_account',?)""", (ident, ISSUER, ident, title, int(enabled)))
            s.run("INSERT INTO service_accounts VALUES(?,?,1)", (ident, pack(groups)))
        label = ("Сервис · " if enabled else "Отключение сервиса · ") + title
    else:
        who = principal({"id": ident, **current}, state, current["groups"])
        if action == "service.key":
            row = s.one("SELECT * FROM principals WHERE id=?", (ident,))
            active(s, row)
            payload = {k: data[k] for k in fields[action] if k in data}
            for field in ("entities", "operations", "directions"):
                require(isinstance(payload.get(field, []), list) and
                        all(isinstance(v, str) for v in payload.get(field, [])), "Проверьте область ключа")
            result = commands.token(s, who, payload)
            label = "Ключ сервиса · " + who.name
        else:
            require(isinstance(data.get("token_id"), str) and data["token_id"], "Выберите ключ")
            result = commands.token(s, who, {"id": data["token_id"]})
            label = "Отзыв ключа · " + who.name
        s.run("UPDATE service_accounts SET version=version+1 WHERE principal=?", (ident,))
    iam.event(s, actor.id, action, label, revision, {**data, "id": ident}, key, digest(pack(data)))
    s.audit(actor.id, "iam." + action, ident, {"key_id": result.get("id")})
    return {"service_id": ident, **result}
