"""Provision the TeXgroup organization. Caller holds migrate.lock_state throughout."""
import copy
import re
import uuid

import managed_oauth as oauth
import migrate as m
from portal.iam import PROVIDER_DOMAINS, PROVIDERS

REGISTRY = "VW Invitations"
GROUPS = "/api/v3/core/groups/"
CONNECTIONS = "/api/v3/sources/user_connections/oauth/"
ROOT = "/api/organizations/" + oauth.ORG
STAGE = "vw-setup-"


def save(mapping):
    m.write_file("portal-mapping.json", mapping)


def address(value):
    m.check(isinstance(value, str) and value.isascii() and len(value) <= 254
            and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_{}|~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", value),
            "Некорректный адрес в VW Invitations.")
    return value.lower()


def registry_rows(group):
    values = (group.get("attributes") or {}).get("invites")
    m.check(isinstance(values, dict), "VW Invitations: ожидается словарь invites. Для пустого списка укажи invites: {}.")
    entries = {}
    for raw, rule in values.items():
        mail = address(raw)
        m.check(mail not in entries, "Два приглашения для одного адреса.")
        if isinstance(rule, dict):
            m.check(set(rule) == {"source", "groups"}, "Укажи только source и groups.")
            source, names = rule["source"], rule["groups"]
        else:
            source, names = PROVIDER_DOMAINS.get(mail.split("@")[1]), rule
        m.check(source in PROVIDERS, "Для другого домена укажи source: Google или source: Mail.ru.")
        m.check(isinstance(names, list) and all(isinstance(n, str) and n.strip() for n in names),
                "Для каждого адреса укажи список названий групп, например [members].")
        entries[mail] = (source, sorted({n.strip().casefold() for n in names}))
    return entries


def new_group_spec(group, collections):
    raw = group["name"]
    m.check(raw.startswith("vw-") and raw[3:].strip() == raw[3:] and 0 < len(raw[3:]) <= 100
            and raw.isprintable() and not raw.startswith(STAGE),
            "Новой управляемой группе нужно имя vw-<название>.")
    attributes = group.get("attributes") or {}
    acl = attributes.get(m.ATTRIBUTE, {"collections": []})
    m.check(isinstance(acl, dict) and set(acl) == {"collections"},
            f"{raw!r}: в vaultwarden_access новой группы укажи только collections.")
    rows = m.acl_list(acl["collections"])
    m.check(all(row["id"] in collections for row in rows), f"{raw!r}: неизвестный UUID коллекции.")
    return raw[3:], rows


def gate(auth, apply):
    state = m.read_file(oauth.JOURNAL)
    m.check(state["phase"] == "active", "Нужна действующая установка OAuth.")
    plan = oauth.read_plan(state["plan"])
    # A PATCH may have committed before the connection failed. Only accept the two journalled versions.
    if "next_plan" in state:
        nxt = oauth.read_plan(state["next_plan"])
        current = oauth.get_policy(auth)
        m.check(current and m.ident(current["pk"]) == state["policy"], "Проверь UUID политики.")
        if current["expression"].strip() == nxt["expression"].strip():
            state["plan"], plan = state["next_plan"], nxt
        del state["next_plan"]
        oauth.verify(auth, plan, state)
        if apply:
            m.write_file(oauth.JOURNAL, state)
    else:
        oauth.verify(auth, plan, state)
    return state, plan


def policy_data(mapping, sources):
    invites = {row["email"]: sources[row["source"]]["slug"] for row in mapping["pending"].values()
               if row.get("enabled", True)}
    accounts = {uid: row["email"] for uid, row in mapping["pairs"].items() if row.get("enabled", True)}
    m.check(len(set(accounts.values())) == len(accounts) and not set(invites).intersection(accounts.values()),
            "Адрес повторяется среди привязок и приглашений.")
    recovery = {accounts[uid]: target for uid, target in mapping.get("mail_restore", {}).items()
                if uid in accounts}
    return oauth.expression(sources, invites, accounts, recovery)


def update_gate(auth, mapping, state, saved, apply):
    expression = policy_data(mapping, saved["sources"])
    if expression.strip() == saved["expression"].strip():
        return state, saved
    m.log("PLAN UPDATE OAuth: обновление адресов приглашённых и UUID зарегистрированных.")
    if not apply:
        return state, saved
    current = oauth.get_policy(auth)
    m.check(current and m.ident(current["pk"]) == state["policy"]
            and current["expression"].strip() == saved["expression"].strip(),
            "Политика OAuth изменилась во время синхронизации.")
    # Never interpolate an email, a group name or an attribute as Python source.
    updated = dict(saved, expression=expression)
    key = m.plan_id(updated)
    m.write_file(f"oauth-plan-{key}.json", updated)
    state["next_plan"] = key
    m.write_file(oauth.JOURNAL, state)
    auth.call("PATCH", oauth.EXPR + state["policy"] + "/", {"expression": expression})
    state, verified = gate(auth, True)
    m.check(state["plan"] == key, "Authentik не подтвердил обновлённый список OAuth.")
    m.log(f"OK OAuth PLAN={key}")
    return state, verified


def lookup(users, mail):
    matches = [key for key, user in users.items() if m.email(user) == mail]
    m.check(len(matches) <= 1, "Дубликат email. Сверь обе учётные записи вручную.")
    return matches[0] if matches else None


def connection(auth, user, source):
    m.check(user["type"] in ("internal", "external") and user.get("is_active") is True
            and user.get("is_superuser") is False and type(user["pk"]) is int,
            "Для автоматической привязки нужна активная обычная учётка.")
    rows = auth.pages(CONNECTIONS + "?user=" + str(user["pk"]))
    matches = [row for row in rows if row["user"] == user["pk"]
               and m.ident(row["source"]) == source["id"]]
    m.check(len(matches) == 1 and not oauth.missing_identifier(matches[0].get("identifier")),
            f"У user={user['uuid']} нет однозначной связи с {source['slug']}.")
    return m.plan_id([source["id"], matches[0]["identifier"]])


def registry(auth, mapping):
    key = m.ident(mapping["bridge"]["registry"])
    group = auth.get(GROUPS + key + "/")
    m.check(m.ident(group["pk"]) == key and group["name"] == REGISTRY
            and group["is_superuser"] is False and not group.get("roles") and not group.get("users")
            and not group.get("parents") and not group.get("children"),
            "Проверь VW Invitations. Это группа настроек без участников, ролей и наследования.")
    m.check((group.get("attributes") or {}).get("installation") == "texgroup-" + mapping["bridge"]["install"],
            "Проверь поле installation у VW Invitations. Восстанови его и исходные строки invites.")
    return registry_rows(group)


def group_index(mapping, vault_groups, collections, users, groups, members):
    linked = {value: key for key, value in mapping["groups"].items()}
    m.check(len(linked) == len(mapping["groups"]), "Одна группа Authentik связана дважды.")
    aliases, new = {}, {}
    created = mapping.get("bridge", {}).get("created", [])
    for key, gid in linked.items():
        m.check(gid in vault_groups and key in groups, f"Проверь связь групп {gid} / {key}.")
        m.assert_plain_group(groups[key], key, groups, users, members)
        if gid in created:
            name, _ = new_group_spec(groups[key], collections)
        else:
            attr = m.group_attr(groups[key])
            m.check(isinstance(attr, dict) and attr.get("organization_id") == oauth.ORG
                    and attr.get("group_id") == gid and not vault_groups[gid]["externalId"],
                    f"Изменена связь группы {gid}.")
            name = vault_groups[gid]["name"]
        m.check(name.casefold() not in aliases, f"Повтор имени группы {name!r}.")
        aliases[name.casefold()] = key
    for key, group in sorted(groups.items()):
        if key in linked or not group["name"].startswith("vw-"):
            continue
        m.assert_plain_group(group, key, groups, users, members)
        name, acl = new_group_spec(group, collections)
        m.check(name.casefold() not in aliases and not any(
            row["name"].casefold() == name.casefold() for row in vault_groups.values()),
            f"Имя {name!r} уже есть в Vaultwarden. Автопривязка одноимённых групп запрещена.")
        aliases[name.casefold()] = key
        new[key] = {"name": name, "collections": acl, "users": sorted(members.get(key, set()))}
        m.log(f"PLAN CREATE Vaultwarden {name!r} group={key} users={len(new[key]['users'])} ACL={len(acl)}")
    for key in set(linked).union(new):
        name = groups[key]["name"].casefold()
        m.check(aliases.setdefault(name, key) == key, f"Неоднозначное имя группы {name!r}.")
    return aliases, new


def bootstrap(auth, vault, mapping):
    state, plan = gate(auth, False)
    m.check("next_plan" not in m.read_file(oauth.JOURNAL), "Есть незавершённое изменение политики.")
    m.check(not mapping.get("bridge"), "Уже включено. Проверь status.")
    m.check(mapping["org"] == oauth.ORG and mapping["groups"], "Проверь организацию в mapping.json.")
    m.check(m.read_file("credentials.json").get("vw_client_id"), "Нужен Personal API Key.")
    gw, vw, collections = m.vw_state(vault, oauth.ORG)
    users, groups, members = m.ak_state(auth)
    auth.pages(CONNECTIONS)
    invites = {}
    approved = copy.deepcopy(mapping)
    pending = approved.setdefault("pending", {})
    for mid, row in sorted(pending.items()):
        m.check_pending(mid, row, vw.get(mid))
        mail = address(row["email"])
        source = PROVIDER_DOMAINS.get(mail.split("@")[1])
        m.check(source and lookup(vw, mail) == mid, f"Проверь поставщика OAuth для {mid}.")
        row["source"] = source
        row["groups"] = sorted(set(row["groups"]).intersection(vw[mid]["groups"]))
        m.check(set(row["groups"]) == set(vw[mid]["groups"]), f"Дополнительные назначения {mid}.")
        row["original"] = row["groups"]
        invites[mail] = sorted(gw[g]["name"] for g in row["groups"])
        uid = lookup(users, mail)
        row["existing"] = sorted(set(users).difference([uid]))
        row["labels"] = sorted(name.casefold() for name in invites[mail])
        if uid:
            m.check(uid not in mapping["pairs"], "Приглашённый уже связан.")
            connection(auth, users[uid], plan["sources"][source])
        m.log(f"ONBOARD member={mid} source={source} groups={len(row['groups'])} registered={bool(uid)}")
    for uid, row in approved["pairs"].items():
        m.check(lookup(vw, row["email"]) == row["id"] and lookup(users, row["email"]) == uid,
                f"Изменена привязка {uid}.")
    m.check(policy_data(approved, plan["sources"]).strip() == plan["expression"].strip(),
            "Исходная политика OAuth и mapping.json расходятся. Проверь status установщика OAuth.")
    m.check(not m.sync_plan(auth, vault, mapping)["actions"], "Сначала дождись завершения обычной синхронизации.")
    _, new = group_index(mapping, gw, collections, users, groups, members)
    return {"mapping": approved, "registry": invites, "new": new, "policy": state["policy"],
            "oauth": state["plan"], "users": sorted(users), "pending_accounts": {
                key: lookup(users, row["email"]) for key, row in pending.items()}}


def create_group(vault, mapping, target, expected):
    bridge = mapping["bridge"]
    # An unguessable staging name lets a lost POST response be recovered without
    # ever adopting a real group by display name. No grants until the verified PUT.
    op = bridge.get("creating")
    if not op:
        op = {"target": target, "stage": STAGE + uuid.uuid4().hex}
        bridge["creating"] = op
        save(mapping)
    m.check(target == op["target"], "Незавершённое создание другой группы.")
    groups = m.vw_state(vault, oauth.ORG)[0]
    m.check(not any(g["name"].casefold() == expected["name"].casefold() for g in groups.values()),
            "В Vaultwarden уже есть одноимённая группа.")
    found = [gid for gid, group in groups.items() if group["name"] == op["stage"]]
    if not found:
        reply = vault.call("POST", ROOT + "/groups", {
            "name": op["stage"], "collections": [], "users": [], "accessAll": False})
        gid = m.ident(reply["id"])
        groups = m.vw_state(vault, oauth.ORG)[0]
        found = [key for key, group in groups.items() if group["name"] == op["stage"]]
        m.check(found == [gid], "Ответ создания группы расходится с повторным чтением.")
    m.check(len(found) == 1, "Неоднозначный результат создания группы.")
    gid = found[0]
    group = groups[gid]
    m.check(not (group["collections"] or group["users"] or group["accessAll"] or group["externalId"])
            and gid not in mapping["groups"], "Новая группа имеет неожиданные права.")
    mapping["groups"][gid] = target
    bridge["created"].append(gid)
    del bridge["creating"]
    save(mapping)
    m.log(f"LINK Vaultwarden={gid} Authentik={target}")


def invite(vault, mapping, mail, source, gids, users, enabled):
    bridge = mapping["bridge"]
    known = m.vault_members(vault, oauth.ORG)
    mid = lookup(known, mail)
    op = bridge.get("inviting")
    if not op:
        m.check(mid is None, "Существующий участник Vaultwarden без привязки. Проверь организацию.")
        op = {"email": mail, "source": source, "existing": sorted(users)}
    m.check(op["email"] == mail and op["source"] == source, "Изменено незавершённое приглашение.")
    if mid is None:
        if not enabled:
            bridge.pop("inviting", None)
            save(mapping)
            m.log("CANCEL Приглашение отозвано до создания в Vaultwarden.")
            return None
        # Persist the exact POST. The portal selection may change before a lost reply is recovered.
        op["groups"] = gids
        bridge["inviting"] = op
        save(mapping)
        vault.call("POST", ROOT + "/users/invite", {
            "emails": [mail], "type": 2, "permissions": {}, "collections": [], "groups": gids,
            "accessAll": False, "accessSecretsManager": False}, allow_empty=True)
        known = m.vault_members(vault, oauth.ORG)
        mid = lookup(known, mail)
    m.check(mid is not None, "Приглашение Vaultwarden не подтверждено повторным чтением.")
    member = known[mid]
    m.check(member["type"] == 2 and type(member["status"]) is int and member["status"] in (0, 1)
            and not member.get("collections") and not member.get("accessAll")
            and mid not in mapping["pending"] and not any(p["id"] == mid for p in mapping["pairs"].values()),
            f"Неожиданный статус или права нового участника {mid}.")
    # 1.2.0 journal entries sent an empty group list. A partial write can only be
    # completed from the current portal selection, never from an old request.
    actual = m.member_groups(member)
    requested = op.get("groups", [])
    m.check(set(actual) <= set(requested), f"У нового участника {mid} есть незапрошенные группы.")
    mapping["pending"][mid] = {
        "email": mail, "groups": gids, "user_id": m.ident(member["userId"]) if member.get("userId") else None,
        "source": source, "existing": op["existing"], "original": [],
    }
    del bridge["inviting"]
    save(mapping)
    m.log(f"INVITED member={mid} source={source} groups={len(actual)}/{len(requested)}")
    return mid
