"""Portal-owned access policy. Remote credentials are only mounted in the reconciler."""
import copy
import json
import os
import re
import uuid

from . import permissions, registry, access_help
from .config import cfg, demo, enabled
from .db import digest, epoch, now, pack, require, uid

ADMIN = "portal:iam-admin"
MEMBER = "portal:member"
WAITING = "portal:waiting"
GROUP_ID = permissions.LIMIT + "member/"
DELEGATE = permissions.LIMIT + "pending/"
PENDING_ACTIONS = {"invite": "Приглашать", "membership": "Менять группы до входа", "access": "Отзывать приглашения"}
PROVIDERS = ("Google", "Mail.ru")
PROVIDER_DOMAINS = {
    "gmail.com": "Google", "googlemail.com": "Google",
    "vk.com": "Mail.ru", "mail.ru": "Mail.ru", "bk.ru": "Mail.ru",
    "list.ru": "Mail.ru", "inbox.ru": "Mail.ru",
}
EMAIL = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_~|-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def invitation_source(email, selected):
    known = PROVIDER_DOMAINS.get(email.rsplit("@", 1)[1])
    if known:
        require(selected in (None, "", known), f"Для этого домена вход разрешён только через {known}")
        return known
    require(selected in PROVIDERS, "Для этого домена выберите Google или Mail.ru")
    return selected


def roles(applications=None):
    auth = cfg().auth
    result = {
        auth.organiser_group: "Организатор",
        auth.team_group: "Участник команды",
        auth.trusted_group: "Доверенный участник",
        auth.stock_group: "Склад",
        permissions.KEY_MANAGER: "Ключи помещений",
        permissions.ROSTER_READER: "Просмотр состава",
        auth.finance_group: "Закупки",
        auth.integrations_group: "Интеграции",
        auth.chief_group: "Глава техгруппы",
        **registry.labels(registry.catalog(None) if applications is None else applications),
        permissions.GUIDE_EDITOR: "Инструкции · редактор",
        permissions.DEV_READER: "Разработчикам · чтение",
        permissions.DEV_EDITOR: "Разработчикам · редактор",
        ADMIN: "Администратор доступа",
    }
    for item in cfg().directions.values():
        for role, title in [(item.members, "участие"), (item.leads, "руководство"),
                            (item.replies, "ответы"), (item.decisions, "решения")]:
            result.setdefault(role, f"{item.name} · {title}")
    # A dedicated dashboard group can show several links. Keep existing business
    # roles and system-issued membership markers separate from these labels.
    links = {}
    for service in cfg().services:
        for group in service.groups:
            if group and not group.startswith(permissions.LIMIT) and group not in result and group not in (MEMBER, WAITING):
                links.setdefault(group, []).append(service.name)
    for group, names in links.items():
        result[group] = f"Ссылки · {', '.join(names)} ({group})"
    return result


def managed():
    return not demo() and enabled("PORTAL_IAM")


def member_ref(issuer, installation, key, uuid, pk):
    """Stable across the first login, distinct for a newly registered identity."""
    return "iam-" + digest(pack([issuer, installation, key, uuid, str(pk)]))


def participant_ref(issuer, installation, key, uuid, pk, binding):
    """Keep the original invitation reference only for the identity that accepted it."""
    if binding:
        require(binding["iam_uuid"] == uuid and binding["auth_pk"] == str(pk),
                "Изменилась привязка приглашения. Проверьте сверку IAM.", 409)
    if binding or not uuid:
        return member_ref(issuer, installation, key, "", "")
    return member_ref(issuer, installation, key, uuid, pk)


def pin_invitations(s, state, observed):
    """Record the first verified pairing in the same transaction as publication."""
    # iam-update can be installed independently, before the portal migration.
    if not s.one("SELECT 1 FROM schema_migrations WHERE name='023_invited_participants.sql'"):
        return
    for key, person in observed["people"].items():
        if not person.get("uuid") or state["observed"]["people"].get(key, {}).get("uuid"):
            continue
        s.run("""INSERT INTO iam_invite_bindings(installation,member,iam_uuid,auth_pk)
                 VALUES(?,?,?,?) ON CONFLICT(installation,member) DO NOTHING""",
              (state["installation"], key, person["uuid"], str(person["pk"])))


def bootstrap():
    return os.getenv("IAM_ADMIN_UUID", "").strip().lower()


def is_admin(actor):
    return (actor.channel == "web" and actor.human and actor.scope is None
            and ((demo() and actor.chief) or ((managed() or demo()) and ADMIN in actor.groups)))


def assignable(groups):
    return {key for key, group in groups.items()
            if not group.get("delegation") and not {ADMIN, cfg().auth.chief_group}.intersection(group["roles"])}


def group_collections(state, group):
    def grants(kind):
        data = state[kind]["groups"].get(group, {})
        return {c["id"] for c in data.get("collections", [])}
    return grants("desired") & grants("published")


def human_grants(state, ids):
    grants = permissions.grants(state, ids)
    desired, published = state["desired"]["groups"], state["published"]["groups"]
    grants.update(GROUP_ID + key for key in ids if key in desired and key in published)
    eligible = assignable(desired) & assignable(published)
    for key in ids:
        want = desired.get(key, {}).get("delegation", {})
        done = published.get(key, {}).get("delegation", {})
        for action, targets in want.items():
            for target in eligible.intersection(targets, done.get(action, ())):
                grants.add(DELEGATE + action + "/" + target)
    return grants


def delegation(actor):
    if not ((demo() or managed()) and actor.channel == "web" and actor.human and actor.scope is None):
        return {}
    scopes = {}
    for action in PENDING_ACTIONS:
        prefix = DELEGATE + action + "/"
        targets = {g[len(prefix):] for g in actor.groups if g.startswith(prefix)}
        if targets:
            scopes[action] = sorted(targets)
    return scopes


def pending_in_scope(state, key, targets):
    person = state["desired"]["people"].get(key)
    if not person or not person["enabled"] or not person["groups"]:
        return False
    account = state["observed"]["people"].get(key, {})
    if account.get("uuid") or account.get("status", 0) != 0 or account.get("direct") or account.get("all"):
        return False
    if account.get("role", 2) != 2:
        return False
    previous = state["published"]["people"].get(key, {})
    return set(targets).issuperset(person["groups"]) and set(targets).issuperset(previous.get("groups", ()))


def check_delegated(state, scopes, action, data):
    targets = scopes.get(action, [])
    require(targets, "Это действие доступно администратору", 403)
    if action != "invite":
        key = data.get("id")
        require(isinstance(key, str) and pending_in_scope(state, key, targets),
                "Приглашение вне вашей области доступа", 403)
    if action == "access":
        require(data.get("enabled") is False, "Можно только отозвать приглашение", 403)
    else:
        selected = selection(data.get("groups"), state["desired"]["groups"])
        require(selected and set(targets).issuperset(selected), "Выберите разрешённые группы", 403)


def load(s):
    state = s.one("SELECT * FROM iam_state WHERE id=1")
    if state:
        for key in ("desired", "published", "observed"):
            state[key] = json.loads(state[key])
    return state


def admin_state(s, actor):
    require(is_admin(actor), "Требуется администратор доступа", 403)
    if demo():
        demo_state(s)
    return load(s)


def initialize(s, installation, policy, observed):
    require(not load(s), "Центр доступа уже инициализирован", 409)
    s.run("""INSERT INTO iam_state
        (id,installation,revision,completed,desired,published,observed,checked,failure)
        VALUES(1,?,1,1,?,?,?,?,'')""", (installation, pack(policy), pack(policy), pack(observed), epoch()))
    event(s, "system", "import", "Импорт прав и приглашений", 1)


def event(s, actor, action, label, revision, detail=None, key=None, fingerprint=""):
    s.run("INSERT INTO iam_events VALUES(?,?,?,?,?,?,?,?)",
          (key or uid(), now(), actor, action, label, revision, fingerprint, pack(detail or {})))


def effective(s, user):
    """Require the live UUID and group binding, plus the last successful projection.

    Evaluate removals immediately, and only grant additions after remote read-back.
    """
    ident = str(user.get("uuid", "")).lower()
    require(re.fullmatch(r"[a-f0-9-]{36}", ident), "Authentik не вернул UUID", 503)
    if user["type"] not in {"internal", "external"}:
        return []
    grants = {ADMIN} if ident == bootstrap() else set()
    state = load(s)
    if not state:
        return sorted(grants)
    observed = state["observed"]
    live = set(user.get("groups") or [])
    address = str(user.get("email", "")).strip().lower()
    if not grants and any(p["enabled"] and p["email"] == address
                          and not observed["people"].get(key, {}).get("uuid")
                          for key, p in state["desired"]["people"].items()):
        return [WAITING]
    for key, account in observed["people"].items():
        if account.get("uuid") != ident or account.get("pk") != user["pk"]:
            continue
        want = state["desired"]["people"][key]
        done = state["published"]["people"][key]
        if not (want["enabled"] and done["enabled"] and account["active"]
                and want["email"] == address == done["email"]):
            continue
        grants.add(MEMBER)
        active_groups = {group for group in set(want["groups"]).intersection(done["groups"])
                         if observed["groups"][group]["ak"] in live}
        grants.update(human_grants(state, active_groups))
    return sorted(grants)


def demo_state(s):
    if load(s):
        return
    collections = {"demo-1": "Сцена", "demo-2": "Видеостудия", "demo-3": "Документация"}
    groups, people = {}, {}
    observed = {"people": {}, "groups": {}}
    for i, (name, rights) in enumerate([("Звуковая группа", ["tg-team", "tg-sound"]),
                                         ("Видеогруппа", ["tg-team", "tg-cameras"]),
                                         ("Организаторы", ["tg-organizers"])]):
        gid = f"group-{i}"
        groups[gid] = {"name": name, "roles": rights, "collections": [
            {"id": f"demo-{i+1}", "readOnly": i == 2, "hidePasswords": False, "manage": False}]}
        observed["groups"][gid] = {"ak": gid, "vw": gid}
    for key, name, rights in [
        ("trusted", "Ответы по звуку", ["tg-verified", "tg-sound-reply"]),
        ("store", "Сотрудники склада", ["tg-stock"]),
        ("finance", "Бухгалтерия", ["tg-finance"]),
        ("integrator", "Администраторы интеграций", ["tg-integrations"]),
    ]:
        groups[key] = {"name": name, "roles": rights, "collections": []}
        observed["groups"][key] = {"ak": key, "vw": key}
    memberships = {"sound": ["group-0", "trusted"], "rookie": ["group-0"], "organizer": ["group-2"],
                   "other": ["group-2"], "store": ["store"], "finance": ["finance"], "integrator": ["integrator"],
                   "pending1": ["group-0"], "pending2": ["group-1"]}
    for i, (subject, assigned) in enumerate(memberships.items()):
        row = s.one("SELECT id,name FROM principals WHERE issuer='local-demo' AND subject=?", (subject,))
        key = row["id"] if row else subject
        people[key] = {"email": subject+"@example.org", "enabled": True, "source": PROVIDERS[i % 2], "groups": assigned}
        observed["people"][key] = {"name": row["name"] if row else "", "uuid": key if row else "",
                                   "active": bool(row), "status": 2 if row else 0, "direct": 0}
    initialize(s, "demo", dict(people=people, groups=groups, collections=collections), observed)


def pending_view(state, scopes, applications):
    targets = set().union(*scopes.values())
    groups = {k: v for k, v in state["desired"]["groups"].items() if k in targets}
    people = {}
    for key, person in state["desired"]["people"].items():
        actions = [op for op, keys in scopes.items() if pending_in_scope(state, key, keys)]
        if actions:
            people[key] = {**person, "pending_actions": actions}
    observed = state["observed"]
    collection_ids = {entry["id"] for group in groups.values() for entry in group["collections"]}
    return {"people": people, "groups": groups, "delegation": scopes,
            "collections": {k: state["desired"]["collections"][k] for k in collection_ids},
            "observed": {"people": {k: {"vw_groups": observed["people"].get(k, {}).get("vw_groups", [])}
                                    for k in people},
                         "groups": {k: {"vw": observed["groups"].get(k, {}).get("vw")} for k in groups}},
            "events": [], "services": {}, "roles": roles(applications), "operation_sections": permissions.GROUP_SECTIONS,
            "provider_domains": PROVIDER_DOMAINS, "providers": PROVIDERS, "demo": demo(),
            "revision": state["revision"], "completed": state["completed"], "checked": state["checked"],
            "failure": "Обратитесь к администратору доступа" if state["failure"] else "", "now": epoch()}


def view(s, actor=None):
    if demo():
        demo_state(s)
    state = load(s)
    require(state, "Выполните план импорта и активацию на сервере", 503)
    applications = registry.catalog(s)
    if actor and not is_admin(actor):
        scopes = delegation(actor)
        require(scopes, "Требуется доступ к приглашениям", 403)
        return pending_view(state, scopes, applications)
    log = s.rows("""SELECT e.stamp, e.action, e.label, e.revision, e.detail, p.name AS actor
                    FROM iam_events e LEFT JOIN principals p ON p.id=e.actor
                    ORDER BY e.stamp DESC, e.revision DESC LIMIT 60""")
    policy = state["desired"]
    for entry in log:
        detail = json.loads(entry.pop("detail"))
        if entry["action"] in ("membership", "access", "invite"):
            person = policy["people"].get(detail.get("id"), {})
            entry["address"] = person.get("email") or detail.get("email")
        if "groups" in detail:
            entry["groups"] = [policy["groups"][key]["name"] for key in detail["groups"]]
        if entry["action"] == "group":
            entry["rights"] = {"roles": len(detail["roles"]), "collections": len(detail["collections"]),
                               "operations": detail.get("operations"), "resources": detail.get("resources"),
                               "delegation": {act: [policy["groups"][k]["name"] for k in keys]
                                              for act, keys in (detail.get("delegation") or {}).items()}}
    titles = roles(applications)
    return {**state["desired"], "observed": state["observed"], "roles": titles, "events": log,
            "applications": applications, "explanations": access_help.catalog(titles, applications),
            "assignable": sorted(assignable(policy["groups"])), "pending_actions": PENDING_ACTIONS,
            "operation_sections": permissions.GROUP_SECTIONS,
            "role_resources": {k: sorted(v) for k, v in permissions.resource_bundles().items()},
            "personal_resources": sorted(permissions.resources([])),
            "action_kind": permissions.ACTION_KIND,
            "role_operations": {k: sorted(v) for k, v in permissions.bundles().items()},
            "personal_operations": sorted(permissions.PERSONAL.union(permissions.AGENT_OPERATIONS)),
            "provider_domains": PROVIDER_DOMAINS, "providers": PROVIDERS,
            "revision": state["revision"], "completed": state["completed"], "demo": demo(),
            "checked": state["checked"], "failure": state["failure"], "now": epoch()}


def selection(items, allowed, *, invalid="Проверьте выбранные назначения"):
    require(isinstance(items, list) and all(isinstance(k, str) and k in allowed for k in items),
            invalid)
    require(len(items) == len(set(items)), "Повтор назначения")
    return sorted(items)


def acl(entries, known):
    require(isinstance(entries, list), "Ожидается список коллекций")
    result = {}
    flags = {"readOnly", "hidePasswords", "manage"}
    for row in entries:
        require(isinstance(row, dict) and set(row) == flags | {"id"}
                and all(type(row[k]) is bool for k in flags), "Не все права указаны")
        key = row["id"]
        require(isinstance(key, str) and key in known and key not in result, "Проверьте коллекции")
        result[key] = row
    return [result[k] for k in sorted(result)]


def name_field(data):
    value = data.get("name", "")
    require(isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= 100,
            "Укажите название до 100 символов")
    return value.strip()


def invitation_name(data):
    label = name_field(data)
    require("@" not in label and not any(mark in label for mark in "⟦⟧"),
            "В имени для списков укажите имя человека без адреса почты")
    return label


def group_plan(state, entries, applications):
    """Validate explicit names and role assignments against the live IAM catalog."""
    require(state, "Сначала завершите настройку IAM.", 503)
    require(isinstance(entries, list) and 1 <= len(entries) <= 15, "Укажите от 1 до 15 групп.")
    existing = {g["name"].casefold(): g for g in state["desired"]["groups"].values()}
    titles = roles(applications)
    bundles = permissions.bundles()
    items, lines, skipped, seen = [], [], [], set()
    for entry in entries:
        require(isinstance(entry, dict) and entry.keys() == {"name", "roles"},
                "Для каждой новой группы нужны только название и список ролей.")
        name = name_field(entry)
        folded = name.casefold()
        require(folded not in seen and not folded.startswith("setup-"),
                "Повтор или зарезервированное название «" + name + "».")
        seen.add(folded)
        selected = selection(entry["roles"], titles, invalid=f"Неизвестная роль для «{name}». Сверьте коды через schema.")
        registry.validate_assignment(selected, applications)
        operations = sorted(set().union(*(bundles.get(role, ()) for role in selected)))
        current = existing.get(folded)
        if current:
            same = (sorted(current["roles"]) == selected and not current["collections"]
                    and not current.get("delegation") and current.get("resources") is None
                    and current.get("operations") is not None and sorted(current["operations"]) == operations
                    and (current.get("roles_only") or current.get("direction_only")))
            skipped.append(("Уже есть · " if same else "Имя занято, проверьте права · ") + current["name"])
            continue
        items.append({"name": name, "roles": selected, "operations": operations, "collections": []})
        names = ", ".join(titles[role] for role in selected) or "без ролей"
        lines.append(f"{name} — {names}")
    if items:
        lines.append("Новые группы без участников и коллекций. Назначаются только перечисленные роли.")
    return {"op": "iam.group.create", "revision": state["revision"], "items": items,
            "label": f"Создать группы IAM · {len(items)}" if items else "Новых групп нет",
            "lines": lines + skipped, "data": {"entries": entries}}


COMMAND_FIELDS = {
    "group": {"id", "name", "roles", "people", "collections", "operations", "resources", "delegation"},
    "group.rename": {"id", "name"},
    "alias": {"id", "name"}, "invite": {"email", "source", "groups", "name"},
    "membership": {"id", "groups", "name"}, "access": {"id", "enabled"},
}


def group_name(groups, key, data):
    name = name_field(data)
    if key and name == groups[key]["name"]:
        return name
    folded = name.casefold()
    require(not folded.startswith("setup-"), "Префикс setup- зарезервирован для синхронизации")
    require(all(other == key or group["name"].casefold() != folded for other, group in groups.items()),
            "Группа с таким названием уже есть")
    return name


def rename_plan(groups, data):
    key = data.get("id")
    require(data.keys() == COMMAND_FIELDS["group.rename"] and isinstance(key, str) and key in groups,
            "Укажите ID группы и новое название")
    old = groups[key]["name"]
    name = group_name(groups, key, data)
    require(name != old, "Укажите новое название группы")
    return name, f"Переименование группы · «{old}» → «{name}»"


def change(policy, observed, action, data, *, applications=None, roles_only=False):
    groups, people, collections = policy["groups"], policy["people"], policy["collections"]
    require(action in COMMAND_FIELDS and data.keys() <= COMMAND_FIELDS[action], "Неизвестные параметры команды")
    key = data.get("id", "")
    require(isinstance(key, str), "Неверный идентификатор")
    if action == "group.rename":
        name, label = rename_plan(groups, data)
        groups[key]["name"] = name
        return label
    if action == "group":
        require(not key or key in groups, "Группа не найдена")
        name = group_name(groups, key, data)
        if not key:
            key = str(uuid.uuid4())
        selected = selection(data.get("roles"), roles(applications))
        registry.validate_assignment(selected, applications or {})
        previous = groups.get(key, {})
        resources = data.get("resources", previous.get("resources"))
        operations = data.get("operations", previous.get("operations"))
        delegated = data.get("delegation", previous.get("delegation", {}))
        require(isinstance(delegated, dict) and delegated.keys() <= PENDING_ACTIONS.keys(),
                "Неизвестное право на приглашения")
        groups[key] = {"name": name, "roles": selected,
                       "collections": acl(data.get("collections"), collections)}
        rights = {op: selection(keys, groups) for op, keys in delegated.items()}
        if any(rights.values()):
            groups[key]["delegation"] = {op: keys for op, keys in rights.items() if keys}
        targets = assignable(groups)
        for group in groups.values():
            for keys in group.get("delegation", {}).values():
                require(targets.issuperset(keys),
                        "Снимите делегирование для групп главы, администраторов и координаторов")
        allowed = permissions.available(selected)
        if resources is not None:
            groups[key]["resources"] = selection(resources, permissions.resources(selected))
            allowed = permissions.actions_for_resources(selected, resources)
        if operations is not None:
            groups[key]["operations"] = selection(operations, allowed)
        # Preserve the scope when only membership changes, including groups from 1.24.3.
        scoped = previous.get("roles_only") or previous.get("direction_only")
        if roles_only or (scoped and selected == previous["roles"] and resources is None
                          and groups[key].get("operations") == previous.get("operations")):
            groups[key]["roles_only"] = True
        if "people" in data:
            assigned = set(selection(data["people"], people))
            for person_id, person in people.items():
                membership = set(person["groups"])
                if person_id in assigned:
                    membership.add(key)
                else:
                    membership.discard(key)
                person["groups"] = sorted(membership)
        if previous and previous["name"] != name:
            return f"Права и название группы · «{previous['name']}» → «{name}»"
        return "Права группы · " + name
    if action == "alias":
        require(key in collections, "Коллекция не найдена")
        name = name_field(data)
        require(all(k == key or v.casefold() != name.casefold() for k, v in collections.items()),
                "Название уже используется")
        collections[key] = name
        return "Подпись коллекции · " + name
    if action == "invite":
        email = data.get("email")
        require(not key and isinstance(email, str), "Укажите полный адрес OAuth")
        email = email.strip()
        require(len(email) <= 254 and EMAIL.fullmatch(email),
                "Укажите полный адрес OAuth")
        email = email.lower()
        source = invitation_source(email, data.get("source"))
        require(all(person["email"] != email for person in people.values()),
                "Адрес уже есть в списке. Откройте карточку участника.")
        key = str(uuid.uuid4())
        people[key] = {"email": email, "source": source, "enabled": True,
                       "groups": selection(data.get("groups"), groups)}
        if data.get("name", "") != "":
            people[key]["name"] = invitation_name(data)
        return "Приглашение · " + source
    require(key in people, "Участник не найден")
    if action == "membership":
        if "name" in data:
            require(not observed["people"].get(key, {}).get("uuid"), "Участник уже зарегистрирован", 409)
            if data["name"] == "":
                people[key].pop("name", None)
            else:
                people[key]["name"] = invitation_name(data)
        people[key]["groups"] = selection(data.get("groups"), groups)
        label = "Приглашение" if "name" in data else "Состав групп"
        return label + " · " + key[:8]
    require(action == "access" and type(data.get("enabled")) is bool, "Неизвестная команда")
    account = observed["people"].get(key, {})
    require(not bootstrap() or account.get("uuid") != bootstrap(), "Выбран администратор установки", 403)
    people[key]["enabled"] = data["enabled"]
    return ("Возобновление доступа · " if data["enabled"] else "Отзыв доступа · ") + key[:8]


def submit(s, actor, action, data, revision, key):
    admin = is_admin(actor)
    scopes = delegation(actor)
    require(admin or action in scopes, "Требуется администратор доступа", 403)
    require(re.fullmatch(r"[a-fA-F0-9-]{16,64}", key), "Некорректный ключ операции")
    fingerprint = digest(pack([actor.id, action, data, revision]))
    previous = s.one("SELECT * FROM iam_events WHERE id=?", (key,))
    if previous:
        require(previous["fingerprint"] == fingerprint, "Ключ уже использован", 409)
        return {"revision": previous["revision"]}
    if demo():
        demo_state(s)
    state = load(s)
    require(state and revision == state["revision"], "Список изменился. Обновите страницу.", 409)
    if not admin:
        check_delegated(state, scopes, action, data)
        require(action != "membership" or "name" not in data, "Редактировать имя может администратор доступа", 403)
    policy = copy.deepcopy(state["desired"])
    applications = registry.catalog(s)
    if action == "groups.create":
        require(data.keys() == {"entries"}, "Проверьте параметры создания групп.")
        plan = group_plan(state, data["entries"], applications)
        for item in plan["items"]:
            change(policy, state["observed"], "group", item, applications=applications, roles_only=True)
        label = f"Группы IAM · создано {len(plan['items'])}"
        data = {**data, "groups": [k for k in policy["groups"] if k not in state["desired"]["groups"]]}
    else:
        label = change(policy, state["observed"], action, data, applications=applications)
    if action in {"group", "group.rename", "groups.create"}:
        # Directory names are unique until the worker has released the previous one.
        published = {g["name"].casefold(): k for k, g in state["published"]["groups"].items()}
        for group_id, group in policy["groups"].items():
            if group["name"] != state["desired"]["groups"].get(group_id, {}).get("name"):
                require(published.get(group["name"].casefold(), group_id) == group_id,
                        "Это название освободится после синхронизации. Обновите список групп.", 409)
    for job in s.rows("SELECT person FROM iam_removals WHERE phase IN ('waiting','detaching')"):
        person = job["person"]
        require(policy["people"].get(person) == state["desired"]["people"].get(person),
                "Идёт удаление участника. Обновите список после завершения.", 409)
    require(policy != state["desired"], "Изменений нет")
    revision += 1
    s.run("UPDATE iam_state SET revision=?,desired=? WHERE id=1", (revision, pack(policy)))
    if demo() and state["installation"] == "demo":
        s.run("UPDATE iam_state SET completed=?,published=?,checked=? WHERE id=1",
              (revision, pack(policy), epoch()))
        if action != "group.rename":
            for ident, person in policy["people"].items():
                grants = human_grants({"desired":policy, "published":policy}, person["groups"])
                s.run("UPDATE principals SET groups_json=?, active=? WHERE id=? AND issuer='local-demo'",
                      (pack(sorted(grants | {MEMBER})), int(person["enabled"]), ident))
    if action in ("invite", "membership") and "name" in data:
        data = {k:v for k,v in data.items() if k != "name"}
    event(s, actor.id, action, label, revision, data, key, fingerprint)
    s.audit(actor.id, "iam." + action, key, {"revision": revision})
    # Cached portal permissions must be rechecked on the next request.
    s.run("UPDATE principals SET checked=0 WHERE iam_uuid<>''")
    return {"revision": revision}
