"""Single writer for TeXgroup. Reads a versioned portal snapshot under the existing state lock."""
import copy
import os
import re
import signal
import sys
import threading
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import managed_oauth as oauth
import mail_repair
import migrate as m
import provision as p
import removal
from portal import iam
from portal.config import demo
from portal.db import epoch, pack, transaction

STOP = threading.Event()
STATE_FILE = "portal-mapping.json"


def account(ak, mid, users, vw):
    member = vw[mid]
    user = users[ak] if ak else {}
    direct = member.get("collections") or []
    collection_ids = {m.ident(item["id"] if isinstance(item, dict) else item) for item in direct}
    return {"uuid": ak, "mid": mid, "pk": user.get("pk"), "active": user.get("is_active", False),
            "name": user.get("name") or user.get("username", ""), "status": member["status"],
            "joined": user.get("date_joined") or "",
            "protected": bool(user.get("is_superuser") or user.get("roles")),
            "vw_groups": m.member_groups(member),
            "direct": len(direct), "direct_collections": sorted(collection_ids), "role": member.get("type"),
            "all": member.get("accessAll") is True}


def observe(mapping, users, vw, auth_groups):
    portal = mapping["portal"]
    by_member = {pair["id"]: key for key, pair in mapping["pairs"].items()}
    groups = {target: gid for gid, target in mapping["groups"].items()}
    return {"people": {key: account(by_member.get(mid, ""), mid, users, vw)
                       for key, mid in portal["people"].items()},
            "groups": {key: {"ak": ak, "vw": groups[ak], "ak_name": auth_groups[ak]["name"]}
                       for key, ak in portal["groups"].items()}}


def verify_pairs(mapping, users, vw):
    for ak, pair in mapping["pairs"].items():
        mid = pair["id"]
        m.check(p.lookup(vw, pair["email"]) == mid and p.lookup(users, pair["email"]) == ak,
                f"Изменилась привязка учётки {ak}.")
        m.check(users[ak]["type"] in ("internal", "external"), f"Служебная учётка {ak}.")
        if pair.get("user_id"):
            m.check(m.ident(vw[mid].get("userId")) == pair["user_id"], f"Изменился userId {mid}.")
        elif vw[mid].get("userId"):
            pair["user_id"] = m.ident(vw[mid]["userId"])


def import_plan(auth, vault):
    mapping = m.read_file("mapping.json")
    m.check(mapping["org"] == oauth.ORG, "Другая организация в mapping.json.")
    m.check(m.read_file("credentials.json").get("vw_client_id"), "Нужен Personal API Key.")
    if "bridge" in mapping:
        state, plan = p.gate(auth, False)
        bridge = mapping["bridge"]
        m.check(not bridge.get("creating") and not bridge.get("inviting")
                and state["policy"] == bridge["policy"], "Сначала завершите прежнюю синхронизацию.")
        requests = p.registry(auth, mapping)
        expected = {row["email"]: (row["source"], row["labels"]) for row in mapping["pending"].values()
                    if row.get("enabled", True)}
        paired = {row["email"] for row in mapping["pairs"].values()}
        m.check({k: v for k, v in requests.items() if k not in paired} == expected,
                "Изменения реестра ещё не применены.")
        m.check(p.policy_data(mapping, plan["sources"]).strip() == plan["expression"].strip(),
                "Политика расходится с реестром.")
        m.check(not m.sync_plan(auth, vault, mapping)["actions"], "Есть неприменённые изменения.")
        auth.pages(p.CONNECTIONS)
        oauth_key = state["plan"]
    else:
        ready = p.bootstrap(auth, vault, mapping)
        m.check(not ready["new"], "Сначала разберите несвязанные группы vw- в Authentik.")
        mapping = ready["mapping"]
        mapping["bridge"] = {"created": [], "policy": ready["policy"]}
        oauth_key = ready["oauth"]

    gw, vw, collections = m.vw_state(vault, oauth.ORG)
    users, groups, members = m.ak_state(auth)
    verify_pairs(mapping, users, vw)
    m.check(set(gw) == set(mapping["groups"]), "Проверьте несвязанные группы Vaultwarden.")
    m.check(set(vw) == set(mapping["pending"]) | {v["id"] for v in mapping["pairs"].values()},
            "Есть несвязанные участники в Vaultwarden.")
    wanted = {"groups": {}, "people": {}, "collections": dict.fromkeys(sorted(collections), "")}
    for gid, ak in sorted(mapping["groups"].items()):
        m.assert_plain_group(groups[ak], ak, groups, users, members)
        m.check(gw[gid]["accessAll"] is not True, f"Обнаружен полный доступ {gid}.")
        m.check(gw[gid]["collections"] == m.acl_list(m.group_attr(groups[ak])["collections"]),
                "Расхождение прав между каталогами.")
        wanted["groups"][ak] = {"name": gw[gid]["name"], "roles": [], "collections": gw[gid]["collections"]}
    for ak, pair in mapping["pairs"].items():
        wanted["people"][pair["id"]] = {"email": pair["email"], "source": pair.get("source", ""),
            "groups": sorted(k for k in wanted["groups"] if ak in members.get(k, set())), "enabled": True}
    for mid, row in mapping["pending"].items():
        m.check(not row.get("claim"), f"Завершите активацию {mid}.")
        m.check_pending(mid, row, vw.get(mid))
        wanted["people"][mid] = {"email": row["email"], "source": row["source"],
            "groups": sorted(mapping["groups"][g] for g in row["groups"]), "enabled": row.get("enabled", True)}
    mapping["portal"] = {"groups": {k: k for k in wanted["groups"]},
                         "people": {k: k for k in wanted["people"]}, "revision": 1}
    return {"desired": wanted, "observed": observe(mapping, users, vw, groups), "mapping": mapping,
            "oauth": oauth_key, "vault": gw, "directory": sorted(users)}


def prepare(auth, vault, key=None):
    with transaction(False) as s:
        previous = iam.load(s)
    if previous:
        m.check(key and previous["installation"] == key and
                m.read_file(STATE_FILE)["portal"]["installation"] == key, "Импорт уже выполнен.")
        m.log("OK повторная активация")
        return
    plan = import_plan(auth, vault)
    token = m.plan_id(plan)
    file = f"portal-plan-{token}.json"
    if not key:
        m.write_file(file, plan)
        mapping = plan["mapping"]
        for gid, info in sorted(plan["vault"].items()):
            m.log(f"GROUP id={gid} name={info['name']!r} members={len(info['users'])} "
                  f"collections={len(info['collections'])} accessAll={info['accessAll']}")
        for mid, pending in sorted(mapping["pending"].items()):
            m.log(f"PENDING member={mid} source={pending['source']} groups={len(pending['groups'])}")
        for uid, pair in sorted(mapping["pairs"].items()):
            row = plan["observed"]["people"][pair["id"]]
            if row["active"]:
                print(f"  {uid}  {row['name']!r}  {pair['email'][:2]}…")
        m.log(f"PREVIEW groups={len(mapping['groups'])} collections={len(plan['desired']['collections'])} "
              f"paired={len(mapping['pairs'])} pending={len(mapping['pending'])} PLAN={token}")
        return
    m.check(key == token and plan == m.read_file(file), "Данные изменились. Повторите plan.")
    admin = iam.bootstrap()
    m.check(any(r["uuid"] == admin and r["active"] and admin for r in plan["observed"]["people"].values()),
            "Выберите UUID активного человека из списка плана.")
    mapping = plan["mapping"]
    mapping["portal"]["installation"] = token
    if (m.STATE / STATE_FILE).exists():
        m.check(m.read_file(STATE_FILE) == mapping, "Уже существует другое состояние портала.")
    p.save(mapping)
    with transaction() as s:
        iam.initialize(s, token, plan["desired"], plan["observed"])
    m.log(f"IMPORTED PLAN={token} ADMIN={admin}")


def check_group_name(name, auth_name, ak, gid, groups, gw):
    auth_folded, vault_folded = auth_name.casefold(), name.casefold()
    m.check(all(key == ak or row["name"].casefold() != auth_folded
                for key, row in groups.items()), "Название группы занято в Authentik. Выберите другое имя в портале.")
    m.check(all(key == gid or row["name"].casefold() != vault_folded
                for key, row in gw.items()), "Название группы занято в Vaultwarden. Выберите другое имя в портале.")


def plan_group_names(mapping, snapshot, groups, gw):
    """Only resume names recorded for this pair before a PATCH or PUT could have run."""
    portal = mapping["portal"]
    pending = portal.get("renaming", {}) if portal["revision"] > snapshot["completed"] else {}
    changes, names = {}, {}
    for key, link in snapshot["observed"]["groups"].items():
        ak, gid = link["ak"], link["vw"]
        old = snapshot["published"]["groups"][key]["name"]
        name = snapshot["desired"]["groups"][key]["name"]
        auth_name, vault_name = groups[ak]["name"], gw[gid]["name"]
        retry = pending.get(ak, {})
        # Legacy imports can have a technical name different from the Vaultwarden title.
        original = link.get("ak_name") or retry.get("original") or (
            "vw-" + old if gid in mapping["bridge"]["created"] else auth_name)
        m.check(retry.get("gid", gid) == gid
                and auth_name in (retry.get("auth_before", original), retry.get("auth_after", original))
                and vault_name in (retry.get("vault_before", old), retry.get("vault_after", old)),
                f"Имя группы {gid} изменено вне портала. Проверьте Authentik и Vaultwarden.")
        auth_after = original if name == old else "vw-" + name
        names[ak] = (auth_after, name)
        if name == old and not retry:
            continue
        check_group_name(name, auth_after, ak, gid, groups, gw)
        changes[ak] = {"gid": gid, "original": original, "auth_before": auth_name, "auth_after": auth_after,
                       "vault_before": vault_name, "vault_after": name}
    portal["renaming"] = changes
    return names


def create_groups(auth, vault, mapping, wanted, users, groups, members, gw):
    """Recover lost creation replies using a unique marker, never by display name."""
    links = mapping["portal"]["groups"]
    for key, spec in wanted["groups"].items():
        if key not in links:
            marker = mapping["portal"]["installation"] + "/" + key
            name = "vw-" + spec["name"]
            attrs = {"portal_id": marker, m.ATTRIBUTE: {"collections": spec["collections"]}}
            found = [ak for ak, g in groups.items() if (g.get("attributes") or {}).get("portal_id") == marker]
            if not found:
                check_group_name(spec["name"], name, None, None, groups, gw)
                reply = auth.call("POST", p.GROUPS, {"name": name, "attributes": attrs, "is_superuser": False})
                found = [m.ident(reply["pk"])]
                users, groups, members = m.ak_state(auth)
            ak = found[0]
            m.check(len(found) == 1 and ak in groups and groups[ak]["attributes"] == attrs
                    and not members.get(ak)
                    and ak not in links.values(), f"Создание группы {key} не подтверждено.")
            m.assert_plain_group(groups[ak], ak, groups, users, members)
            links[key] = ak
            p.save(mapping)
        if links[key] not in mapping["groups"].values():
            p.create_group(vault, mapping, links[key], spec)
    return users, groups, members


def provision_people(auth, vault, mapping, wanted, users, vw, sources):
    portal = mapping["portal"]
    reverse = {ak: gid for gid, ak in mapping["groups"].items()}
    pairs = {v["id"]: ak for ak, v in mapping["pairs"].items()}
    pending = mapping["pending"]
    # Resolve any outstanding POST before another invitation can use the journal.
    unfinished = mapping["bridge"].get("inviting", {}).get("email")
    people = wanted["people"].items()
    if unfinished:
        people = sorted(people, key=lambda item: item[1]["email"] != unfinished)
    for key, person in people:
        mail = p.address(person["email"])
        mid = portal["people"].get(key)
        gids = sorted(reverse[portal["groups"][k]] for k in person["groups"]) if person["enabled"] else []
        if not mid:
            # A crash between save(invite) and recording the portal ID is recoverable.
            mid = p.lookup(pending, mail)
            if not mid:
                if not person["enabled"] and mail != unfinished:
                    continue
                m.check(not p.lookup(users, mail), "Адрес уже зарегистрирован вне центра доступа.")
                mid = p.invite(vault, mapping, mail, person["source"], gids, users, person["enabled"])
                if not mid:
                    continue
            m.check(mid and mid not in portal["people"].values(), "Конфликт приглашений.")
            portal["people"][key] = mid
            p.save(mapping)
            vw = m.vault_members(vault, oauth.ORG)
        if mid in pairs:
            pair = mapping["pairs"][pairs[mid]]
            m.check(mail == pair["email"], "Адрес существующей привязки изменён.")
            pair["enabled"] = person["enabled"]
            continue
        row = pending[mid]
        m.check(row["email"] == mail and row["source"] == person["source"], "Изменена привязка приглашения.")
        row.update(enabled=person["enabled"], groups=gids)
        if not row["enabled"]:
            continue
        m.check_pending(mid, row, vw.get(mid))
        m.check(p.lookup(vw, mail) == mid, "Пользователь приглашения изменился.")
        if not row["user_id"] and vw[mid].get("userId"):
            row["user_id"] = m.ident(vw[mid]["userId"])
        ak = p.lookup(users, mail)
        if not ak:
            continue
        m.check(ak not in row["existing"] and ak not in mapping["pairs"], f"Нельзя привязать {ak}.")
        source = sources[row["source"]]
        connection = p.connection(auth, users[ak], source)
        m.log(f"LINK OAuth member={mid} user={ak} groups={len(gids)}")
        mapping["pairs"][ak] = {"id": mid, "email": mail, "user_id": row["user_id"],
                                "source": row["source"], "connection": connection, "enabled": True}
        del pending[mid]
        p.save(mapping)
    p.save(mapping)


def assignments(mapping, policy):
    portal = mapping["portal"]
    people = {mid: key for key, mid in portal["people"].items()}
    result = {k: set() for k in policy["groups"]}
    for ak, pair in mapping["pairs"].items():
        person = policy["people"].get(people[pair["id"]])
        if person and person["enabled"]:
            for key in person["groups"]:
                result[key].add(ak)
    return result


def project(auth, mapping, wanted, previous, users, groups, members, before, names):
    links = mapping["portal"]["groups"]
    policy = assignments(mapping, wanted)
    for key, spec in wanted["groups"].items():
        ak = links[key]
        group = groups[ak]
        m.assert_plain_group(group, ak, groups, users, members)
        prior = previous["groups"].get(key, spec)
        attrs = copy.deepcopy(group.get("attributes") or {})
        current = m.acl_list(attrs[m.ATTRIBUTE]["collections"])
        m.check(current in (prior["collections"], spec["collections"]), f"Ручное изменение ACL {ak}.")
        old = before.get(key, set())
        found = members.get(ak, set())
        expected = policy[key]
        m.check(old & expected <= found <= old | expected, f"Внешнее изменение состава Authentik {ak}.")
        # Revoke obsolete memberships before granting any new collection access.
        for user in sorted(found - expected):
            auth.call("POST", p.GROUPS + ak + "/remove_user/", {"pk": users[user]["pk"]}, allow_empty=True)
        patch = {}
        auth_name, vault_name = names[ak]
        if group["name"] != auth_name:
            if key in previous["groups"]:
                rename = mapping["portal"]["renaming"].get(ak)
                m.check(rename and group["name"] == rename["auth_before"], f"Изменено имя группы {ak}.")
            else:
                # Recover a new group renamed in the portal after a lost creation reply.
                marker = mapping["portal"]["installation"] + "/" + key
                m.check(attrs.get("portal_id") == marker, f"Не подтверждён ID новой группы {key}.")
                check_group_name(vault_name, auth_name, ak, None, groups, {})
            patch["name"] = auth_name
        if current != spec["collections"]:
            attrs[m.ATTRIBUTE]["collections"] = spec["collections"]
            patch["attributes"] = attrs
        if patch:
            auth.call("PATCH", p.GROUPS + ak + "/", patch)
        for user in sorted(expected - found):
            m.check(users[user]["is_active"], f"Учётная запись отключена {user}.")
            auth.call("POST", p.GROUPS + ak + "/add_user/", {"pk": users[user]["pk"]}, allow_empty=True)
    users, groups, members = m.ak_state(auth)
    for key, spec in wanted["groups"].items():
        ak = links[key]
        m.assert_plain_group(groups[ak], ak, groups, users, members)
        m.check(policy[key] == members.get(ak, set())
                and m.acl_list(m.group_attr(groups[ak])["collections"]) == spec["collections"],
                f"Authentik не подтвердил изменения {ak}.")
        m.check(groups[ak]["name"] == names[ak][0], f"Authentik не подтвердил название группы {ak}.")
    return users, groups


def sync_vault(auth, vault, mapping, wanted, users, names):
    plan = m.sync_plan(auth, vault, mapping, portal_names=names)
    index = {ak: key for key, ak in mapping["portal"]["groups"].items()}
    targets = assignments(mapping, wanted)
    for item in plan["actions"]:
        gid = item["group"]
        key = index[mapping["groups"][gid]]
        spec = wanted["groups"][key]
        after = item["after"]
        allowed = {mapping["pairs"][uid]["id"] for uid in targets[key] if users[uid]["is_active"]}
        allowed.update(mid for person, mid in mapping["portal"]["people"].items()
                       if mid in mapping["pending"] and wanted["people"][person]["enabled"]
                       and key in wanted["people"][person]["groups"])
        m.check(after["collections"] == spec["collections"] and after["name"] == spec["name"]
                and not after["accessAll"] and set(after["users"]) == allowed,
                f"План Vaultwarden расходится с порталом {gid}.")
    if plan["actions"]:
        m.apply_vault(vault, plan, mapping["portal"]["installation"])
        m.check(not m.sync_plan(auth, vault, mapping, portal_names=names)["actions"],
                "Состояние изменилось при проверке.")
    return len(plan["actions"])


def reconcile(auth, vault, snapshot):
    mapping = m.read_file(STATE_FILE)
    portal = mapping["portal"]
    revision = snapshot["revision"]
    m.check(snapshot["installation"] == portal["installation"] and revision >= portal["revision"]
            and mapping["org"] == oauth.ORG, "Проверьте версию и организацию после восстановления.")
    wanted = snapshot["desired"]
    fingerprint = m.plan_id([wanted["groups"], wanted["people"]])
    if revision == portal["revision"] and "digest" in portal:
        m.check(portal["digest"] == fingerprint, "Версия политики была подменена или восстановлена.")
    m.no_unresolved(vault, portal["installation"])
    state, saved = p.gate(auth, True)
    m.check(state["policy"] == mapping["bridge"]["policy"], "Политика была заменена.")
    # Revoke before any external write can fail. Defer additions until VW read-back.
    previous = {r["email"] for r in snapshot["published"]["people"].values() if r["enabled"]}
    enabled = {r["email"] for r in wanted["people"].values() if r["enabled"]}
    if previous - enabled:
        keep = previous & enabled
        retained_accounts = {
            kind: {key: row for key, row in mapping[kind].items() if row["email"] in keep}
            for kind in ("pairs", "pending")
        }
        state, saved = p.update_gate(auth, retained_accounts, state, saved, True)
    gw, vw, collections = m.vw_state(vault, oauth.ORG)
    users, groups, members = m.ak_state(auth)
    verify_pairs(mapping, users, vw)
    m.check(set(wanted["collections"]) <= set(collections), "Исчезла коллекция Vaultwarden.")
    for key in sorted(collections):
        wanted["collections"].setdefault(key, "")
    before = {key: set() for key in snapshot["published"]["groups"]}
    for key, row in snapshot["observed"]["people"].items():
        person = wanted["people"][key]
        if row["status"] in (0, 1) and "vw_groups" in row and person["enabled"]:
            # Never silently restore a verified pending membership removed outside IAM.
            links = snapshot["observed"]["groups"]
            retained = {links[gid]["vw"] for gid in person["groups"] if gid in links}
            mid = row["mid"]
            m.check(mid in vw and retained.intersection(row["vw_groups"]) <= set(m.member_groups(vw[mid])),
                    f"В Vaultwarden вручную сняты группы приглашения {mid}. Сверьте назначения в портале.")
        if not row.get("uuid"):
            continue
        prior = snapshot["published"]["people"][key]
        if prior["enabled"]:
            for group in prior["groups"]:
                before[group].add(row["uuid"])
        m.check(row["uuid"] in mapping["pairs"] and row["pk"] == users[row["uuid"]]["pk"],
                "Сменилась учётная запись Authentik.")
    for key, link in snapshot["observed"]["groups"].items():
        gid, ak = link["vw"], link["ak"]
        m.check(gid in gw and ak in groups and mapping["groups"].get(gid) == ak
                and portal["groups"].get(key) == ak
                and not gw[gid]["accessAll"] and not gw[gid]["externalId"],
                f"Нарушена привязка {gid}.")
        m.assert_plain_group(groups[ak], ak, groups, users, members)
        attr = m.group_attr(groups[ak])
        if gid in mapping["bridge"]["created"]:
            p.new_group_spec(groups[ak], collections)
        else:
            m.check(attr["group_id"] == gid and attr["organization_id"] == oauth.ORG, "Нарушена привязка ACL.")
    names = plan_group_names(mapping, snapshot, groups, gw)
    portal["revision"] = revision
    portal["digest"] = fingerprint
    p.save(mapping)
    users, groups, members = create_groups(auth, vault, mapping, wanted, users, groups, members, gw)
    for key, ak in portal["groups"].items():
        if ak not in names:
            name = wanted["groups"][key]["name"]
            names[ak] = ("vw-" + name, name)
    provision_people(auth, vault, mapping, wanted, users, vw, saved["sources"])
    users, groups = project(auth, mapping, wanted, snapshot["published"], users, groups, members, before, names)
    changed = sync_vault(auth, vault, mapping, wanted, users, names)
    vw = m.vault_members(vault, oauth.ORG)
    verify_pairs(mapping, users, vw)
    for mid, row in mapping["pending"].items():
        member = vw.get(mid)
        if row.get("enabled", True):
            m.check_pending(mid, row, member)
            m.check(p.lookup(vw, row["email"]) == mid, f"Изменилась привязка приглашения {mid}.")
        m.check(member is not None and m.member_groups(member) == row["groups"],
                f"Vaultwarden не подтвердил группы приглашения {mid}.")
    observed = observe(mapping, users, vw, groups)
    # If an admin edited or cancelled an invite while VW was writing, let the
    # next cycle handle admission from the latest revision.
    with transaction(False) as s:
        latest = s.one("SELECT installation,revision FROM iam_state WHERE id=1")
    m.check(latest and latest["installation"] == portal["installation"], "Сменилась база портала.")
    if latest["revision"] == revision:
        mail_repair.reconcile(auth, mapping, wanted, users, saved["sources"]["Mail.ru"]["id"])
        p.update_gate(auth, mapping, state, saved, True)
    else:
        m.log("Новая версия в портале. Открытие входа OAuth отложено до следующей сверки.")
    with transaction() as s:
        live = iam.load(s)
        m.check(live and live["installation"] == portal["installation"], "Сменилась база портала.")
        for key in collections:
            live["desired"]["collections"].setdefault(key, "")
        iam.pin_invitations(s, live, observed)
        s.run("""UPDATE iam_state SET observed=?, desired=?, published=?, completed=?, checked=?, failure=''
                 WHERE id=1""", (pack(observed), pack(live["desired"]), pack(wanted), revision, epoch()))
        if snapshot["completed"] != revision or snapshot["observed"] != observed or snapshot["failure"]:
            iam.event(s, "system", "sync", f"Сверка завершена · групп обновлено {changed}", revision)
            s.run("UPDATE principals SET checked=0 WHERE iam_uuid<>''")
    removal.process_next(auth, vault)
    m.log(f"OK sync revision={revision} groups_changed={changed} paired={len(mapping['pairs'])} "
          f"pending={sum(v.get('enabled', True) for v in mapping['pending'].values())}")


def run(command, key=None):
    m.RUN = uuid.uuid4().hex[:12]
    with m.lock_state():
        m.log("START portal-iam " + command)
        auth, vault = m.fetch_clients()
        if command in ("plan", "enable"):
            m.no_unresolved()
            prepare(auth, vault, key)
            return
        with transaction(False) as s:
            snapshot = iam.load(s)
        m.check(snapshot, "Сначала выполните импорт.")
        reconcile(auth, vault, snapshot)


def execute(command, key=None):
    try:
        run(command, key)
        return True
    except m.StateBusy as exc:
        # Another sync or an operator may hold the same lock.
        # No sync has started, so preserve the last directory health result.
        m.log(str(exc))
        return False
    except Exception as exc:
        message = str(exc) if isinstance(exc, m.Stop) else type(exc).__name__
        if isinstance(exc, PermissionError):
            message += " Проверьте UID, режим 700 для /state и режим 600 для credentials.json."
        message = re.sub(r"[\w.+%-]+@[\w.-]+", "[email]", message)[:480]
        try:
            with m.lock_state():
                m.log("ERROR " + message)
        except (OSError, m.Stop):
            m.log("ERROR " + message)
        if command == "sync":
            with transaction() as s:
                row = s.one("SELECT revision, failure FROM iam_state WHERE id=1")
                if row and row["failure"] != message:
                    s.run("UPDATE iam_state SET failure=? WHERE id=1", (message,))
                    iam.event(s, "system", "error", message, row["revision"])
        return False


def main():
    os.umask(0o077)
    args = sys.argv[1:]
    usage = "agent.py plan | enable PLAN | sync | serve | health"
    if args in (["-h"], ["--help"]):
        print(usage)
        return 0
    if demo() or not os.getenv("POSTGRES_HOST"):
        raise SystemExit("СТОП. Нужна рабочая база портала.")
    if args == ["health"]:
        with transaction(False) as s:
            row = s.one("SELECT checked,failure FROM iam_state WHERE id=1")
        return 0 if row and not row["failure"] and epoch() - row["checked"] < 240 else 1
    if args in (["plan"], ["sync"]):
        return int(not execute(args[0]))
    if len(args) == 2 and args[0] == "enable" and re.fullmatch("[a-f0-9]{16}", args[1]):
        return int(not execute("enable", args[1]))
    if args != ["serve"]:
        raise SystemExit(usage)
    signal.signal(signal.SIGTERM, lambda *_: STOP.set())
    while not STOP.is_set():
        execute("sync")
        for _ in range(12):
            if STOP.wait(5):
                return 0
            with transaction(False) as s:
                row = s.one("SELECT revision,completed,failure FROM iam_state WHERE id=1")
            if row and row["revision"] > row["completed"] and not row["failure"]:
                break


if __name__ == "__main__":
    sys.exit(main())
