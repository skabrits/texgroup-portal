#!/usr/bin/env python3
"""Migrate existing Vaultwarden groups and apply Authentik group policy over HTTP."""

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

AUTH = "http://authentik-server:9000"
VAULT = "http://vaultwarden:80"
ATTRIBUTE = "vaultwarden_access"
STATE = Path(os.environ.get("IAM_STATE", "/state"))
FLAGS = ("readOnly", "hidePasswords", "manage")
RUN = uuid.uuid4().hex[:12]
AUDIT = None


class Stop(Exception):
    pass


class StateBusy(Stop):
    """A different IAM operation owns the state lock."""


def check(condition, message):
    if not condition:
        raise Stop(message)


def log(message):
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    line = f"{now} run={RUN} {message}"
    print(line, flush=True)
    if AUDIT:
        AUDIT.write(line + "\n")
        AUDIT.flush()
        os.fsync(AUDIT.fileno())


def ident(value):
    check(isinstance(value, str), "Ожидался UUID в ответе API.")
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise Stop(f"Неверный UUID: {value!r}") from None


def boolean(value, label):
    check(type(value) is bool, f"Отсутствует или неверно задан флаг {label}.")
    return value


def email(record):
    value = record.get("email")
    return value.strip().casefold() if isinstance(value, str) else ""


def index(rows, key):
    output = {}
    for row in rows:
        item = key(row)
        check(item not in output, f"Неоднозначный идентификатор или email: {item!r}.")
        output[item] = row
    return output


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def read_file(name):
    path = STATE / name
    if not path.exists():
        raise Stop(f"Нет /state/{name}. Проверь предыдущий шаг.")
    with path.open(encoding="utf-8") as source:
        return json.load(source)


def write_file(name, value):
    fd, temp = tempfile.mkstemp(prefix=".tmp-", dir=STATE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as target:
            target.write(dump(value))
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp, STATE / name)
        directory = os.open(STATE, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


@contextlib.contextmanager
def lock_state():
    global AUDIT
    check(STATE.is_dir(), f"Нет каталога состояния {STATE}. Выполни setup.")
    check(stat.S_IMODE(STATE.stat().st_mode) == 0o700, "Каталог состояния должен иметь режим 700.")
    check(STATE.stat().st_uid == os.geteuid(), "Владелец каталога состояния и UID процесса не совпадают. См. README.")
    with (STATE / "operation.lock").open("a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise StateBusy("Другой экземпляр уже работает. Дождись его завершения.") from None
        with (STATE / "audit.log").open("a", encoding="utf-8") as audit:
            AUDIT = audit
            try:
                yield
            finally:
                AUDIT = None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Api:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def __init__(self, base, token=""):
        self.base = base
        self.token = token

    def call(self, method, path, value=None, *, form=False, allow_empty=False):
        headers = {"Accept": "application/json"}
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        data = None
        if form:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            data = urllib.parse.urlencode(value).encode()
        elif value is not None:
            headers["Content-Type"] = "application/json"
            data = dump(value).encode()
        request = urllib.request.Request(self.base + path, data, headers, method=method)
        label = f"{urllib.parse.urlsplit(self.base).hostname} {method} {path.split('?')[0]}"
        try:
            with self.opener.open(request, timeout=15) as response:
                count = 32 * 1024 * 1024
                body = response.read(count + 1)
                check(len(body) <= count, f"{label}: ответ больше 32 МиБ.")
                if method != "GET":
                    log(f"HTTP {label} -> {response.status}")
                if allow_empty:
                    return None
                return json.loads(body)
        except urllib.error.HTTPError as err:
            err.close()
            tips = {
                400: "Проверь параметры и роль учётки API.",
                401: "Проверь срок действия и тип токена. См. configure в README.",
                403: "Нет прав API у учётки. Проверь роль и членство в организации.",
                404: "Проверь UUID организации, версию сервиса и право видеть ресурс.",
                429: "Сервис ограничил частоту запросов. Повтори позже.",
            }
            if 300 <= err.code < 400:
                tips[err.code] = "Сервис вернул редирект. Проверь доступность внутренних API из сети proxy."
            if path.startswith(("/api/v3/stages/", "/api/v3/flows/")):
                tips[403] = "Проверьте права чтения потоков, источников и привязок политик."
            raise Stop(f"HTTP {label} -> {err.code}. {tips.get(err.code, 'Проверь журналы сервиса.')}") from None
        except (OSError, urllib.error.URLError) as err:
            reason = getattr(err, "reason", err)
            raise Stop(f"Сеть: {label}: {reason}. Проверь, что сервис запущен и подключён к сети proxy.") from None
        except (ValueError, UnicodeError):
            raise Stop(f"{label}: сервер вернул ответ в неожиданном формате.") from None

    def get(self, path):
        return self.call("GET", path)

    def pages(self, path):
        separator = "&" if "?" in path else "?"
        page = 1
        seen = set()
        rows = []
        expected = None
        while page:
            check(type(page) is int and page > 0 and page not in seen, "Неверная пагинация Authentik.")
            seen.add(page)
            data = self.get(f"{path}{separator}page_size=100&page={page}")
            info = data["pagination"]
            if expected is None:
                expected = info["count"]
            check(info["count"] == expected and info["current"] == page, "Список Authentik менялся при чтении. Повтори.")
            rows.extend(data["results"])
            page = info["next"]
        check(len(rows) == expected, "Authentik вернул неполный список. Запись остановлена.")
        return rows


def fetch_clients(creds=None, *, vault_only=False):
    if creds is None:
        path = STATE / "credentials.json"
        check(path.exists(), "Сначала запусти ./vw-iam/run configure.")
        check(stat.S_IMODE(path.stat().st_mode) == 0o600 and path.stat().st_uid == os.geteuid(),
              "Для credentials.json нужен режим 600 и тот же владелец, что у каталога состояния.")
        creds = read_file("credentials.json")
    authentik = Api(AUTH, creds["authentik_token"])
    vault = Api(VAULT, creds.get("vw_bearer", ""))
    if not vault.token:
        reply = vault.call("POST", "/identity/connect/token", {
            "grant_type": "client_credentials", "scope": "api",
            "client_id": creds["vw_client_id"], "client_secret": creds["vw_client_secret"],
            "deviceIdentifier": "1d9133a6-1896-4b71-9126-d28c1aece162",
            "deviceName": "Vaultwarden IAM migration", "deviceType": "10",
        }, form=True)
        vault.token = reply.get("access_token")
        check(isinstance(vault.token, str) and vault.token, "Vaultwarden не выдал access_token.")
    if not vault_only:
        authentik.get("/api/v3/core/users/me/")
    vault.get("/api/accounts/profile")
    return authentik, vault


def acl_list(rows):
    check(isinstance(rows, list), "collections должен быть списком.")
    entries = {}
    for row in rows:
        collection = ident(row.get("id"))
        check(collection not in entries, f"Коллекция {collection} продублирована.")
        entries[collection] = {"id": collection, **{flag: boolean(row.get(flag), flag) for flag in FLAGS}}
    return [entries[key] for key in sorted(entries)]


def vault_rows(vault, path):
    obj = vault.get(path)
    check(not obj.get("continuationToken") and isinstance(obj.get("data"), list),
          f"Не удалось подтвердить полный список Vaultwarden: {path}.")
    return obj["data"]


def group_access_all(group_id, summary, detail):
    # Vaultwarden 1.37.4+ omits this legacy flag. Absence is distinct from false.
    values = []
    for source, row in (("groups", summary), ("details", detail)):
        if "accessAll" in row:
            values.append(boolean(row["accessAll"], f"accessAll (группа {group_id}, {source})"))
    check(len(set(values)) <= 1, f"Группа {group_id}: accessAll расходится в groups и details. Повтори чтение.")
    return values[0] if values else None


def vault_members(vault, org):
    path = f"/api/organizations/{org}/users?includeGroups=true&includeCollections=true"
    return index(vault_rows(vault, path), lambda row: ident(row.get("id")))


def member_groups(member):
    check(isinstance(member.get("groups"), list), "Vaultwarden не вернул состав групп через includeGroups=true.")
    groups = sorted(ident(group) for group in member["groups"])
    check(len(groups) == len(set(groups)), "Vaultwarden вернул повторяющиеся группы участника.")
    return groups


def vw_state(vault, org):
    root = f"/api/organizations/{org}"
    groups = vault_rows(vault, f"{root}/groups")
    users = vault_members(vault, org)
    collections = index(vault_rows(vault, f"{root}/collections"), lambda row: ident(row.get("id")))
    memberships = {}
    for user_id, user in users.items():
        for group_id in member_groups(user):
            memberships.setdefault(group_id, []).append(user_id)
    output = {}
    for group in groups:
        group_id = ident(group.get("id"))
        check(group_id not in output, f"Дублируется группа {group_id}.")
        if "organizationId" in group:
            check(ident(group["organizationId"]) == org, f"Чужая группа {group_id} в списке Vaultwarden.")
        detail = vault.get(f"{root}/groups/{group_id}/details")
        check(ident(detail.get("id")) == group_id and ident(detail.get("organizationId")) == org,
              f"Группа {group_id} не принадлежит ожидаемой организации.")
        name = detail.get("name")
        check(isinstance(name, str) and name, f"Нет имени группы {group_id}.")
        permissions = acl_list(detail.get("collections"))
        check(all(row["id"] in collections for row in permissions),
              f"Группа {group_id}: одна из коллекций не видна через API.")
        output[group_id] = {
            "name": name, "accessAll": group_access_all(group_id, group, detail),
            "collections": permissions, "users": sorted(memberships.get(group_id, [])),
            "externalId": detail.get("externalId"),
        }
    check(not set(memberships).difference(output), "Vaultwarden вернул ссылки на группы, отсутствующие в списке.")
    hidden = sum(group["accessAll"] is None for group in output.values())
    log(f"READ Vaultwarden org={org} групп={len(output)}, участников={len(users)}, "
        f"коллекций={len(collections)}, групп без accessAll в API={hidden}")
    return output, users, collections


def authentik_users(auth):
    return index(auth.pages("/api/v3/core/users/?include_groups=true&include_roles=false"),
                 lambda row: ident(row.get("uuid")))


def ak_state(auth):
    users = authentik_users(auth)
    groups = index(auth.pages("/api/v3/core/groups/?include_users=true&include_parents=true&include_children=true"),
                   lambda row: ident(row.get("pk")))
    members = {}
    for key, user in users.items():
        check(isinstance(user.get("groups"), list) and type(user.get("pk")) is int,
              "Authentik не вернул UUID групп или PK участника через include_groups=true.")
        for group_id in user["groups"]:
            members.setdefault(ident(group_id), set()).add(key)
    return users, groups, members


def assert_plain_group(group, group_id, groups, users, members):
    listed = group.get("users")
    check(isinstance(listed, list) and all(type(item) is int for item in listed),
          f"Authentik {group_id}: не виден полный список участников группы.")
    check(sorted(listed) == sorted(users[item]["pk"] for item in members.get(group_id, set())),
          f"Authentik {group_id}: списки участников расходятся. Проверь права чтения users/groups и повтори.")
    check(group.get("is_superuser") is False and not group.get("roles"),
          f"Authentik {group_id}: обнаружены административные роли.")
    for other_id, row in groups.items():
        parents = row.get("parents") or ([row["parent"]] if row.get("parent") else [])
        if other_id == group_id:
            check(not parents and not row.get("children"),
                  f"Authentik {group_id}: управляемая группа должна быть без родителей и дочерних групп.")
        else:
            check(group_id not in parents,
                  f"Authentik {group_id}: обнаружена дочерняя группа. Поддерживаются прямые участники.")


def group_attr(group):
    return (group.get("attributes") or {}).get(ATTRIBUTE)


def check_pending(member_id, entry, member):
    check(member is not None and email(member) == entry["email"],
          f"Участник {member_id} удалён или сменил email. Проверь приглашение в обеих системах.")
    if entry["user_id"]:
        check(ident(member.get("userId")) == entry["user_id"],
              f"Изменился userId Vaultwarden для {member_id}. Проверь личность.")
    status = member.get("status")
    check(type(status) is int and status in (0, 1, 2),
          f"Статус участника {member_id} требует проверки. Проверь отзыв приглашения в Authentik.")
    return status


def sync_plan(auth, vault, mapping, *, portal_names=None):
    org = ident(mapping["org"])
    groups, vw_users, collections = vw_state(vault, org)
    ak_users, ak_groups, members = ak_state(auth)
    pending = mapping.get("pending", {})
    bridge = mapping.get("bridge", {})
    portal = "portal" in mapping
    invited = {}
    for member_id, entry in pending.items():
        member = vw_users.get(member_id)
        if bridge and not entry.get("enabled", True):
            check(not entry["groups"], "У отозванного приглашения остались группы.")
            continue
        if member is None:
            check(not portal, f"Участник приглашения {member_id} исчез из Vaultwarden.")
            log(f"ПРОВЕРЬ member={member_id}: удалён из Vaultwarden. Проверь отзыв приглашения в Authentik.")
            continue
        status = check_pending(member_id, entry, member)
        if portal:
            for gid in entry["groups"]:
                check(gid in mapping["groups"] and gid in groups, f"Неизвестная группа приглашения {member_id}.")
                check(status in (0, 1) or member_id in groups[gid]["users"],
                      f"Для новых прав подтверждённого участника {member_id} нужна привязка OAuth.")
                invited.setdefault(gid, set()).add(member_id)
        if status == 2 and not bridge:
            matches = [key for key, row in ak_users.items() if email(row) == entry["email"]]
            if len(matches) == 1:
                log(f"Кандидат после сверки личности: ./vw-iam/run plan-activate {matches[0]} {member_id}")
    if pending:
        count = sum(row.get("enabled", True) for row in pending.values())
        log(f"PENDING={count}. " + ("Ожидаем привязку через OAuth." if bridge
                                    else "Текущие членства ожидающих сохраняются до явной привязки."))
    actions = []
    for group_id, target in sorted(mapping["groups"].items()):
        check(group_id in groups, f"Локальная группа {group_id} отсутствует в Vaultwarden.")
        check(target in ak_groups, f"Связанная группа Authentik {target} отсутствует. Восстанови её или явно опустоши права до удаления.")
        before = groups[group_id]
        check(not before["externalId"], f"Группа {group_id} имеет externalId и может обновляться параллельным синхронизатором.")
        assert_plain_group(ak_groups[target], target, ak_groups, ak_users, members)
        attrs = group_attr(ak_groups[target])
        name = before["name"]
        if group_id in bridge.get("created", []):
            import provision
            name, permissions = provision.new_group_spec(ak_groups[target], collections)
            attrs = {"organization_id": org, "group_id": group_id, "collections": permissions}
            if before["accessAll"] is not None:
                attrs["access_all"] = False
        rename = mapping["portal"]["renaming"].get(target) if portal_names is not None else None
        if rename:
            check(rename["gid"] == group_id and ak_groups[target]["name"] == rename["auth_after"]
                  and before["name"] in (rename["vault_before"], rename["vault_after"]),
                  f"Группа {group_id} изменилась при переименовании.")
            name = rename["vault_after"]
        if portal_names is not None:
            check((ak_groups[target]["name"], name) == portal_names.get(target),
                  f"Названия группы {group_id} расходятся с порталом.")
        if rename or group_id in bridge.get("created", []):
            check(not any(gid != group_id and row["name"].casefold() == name.casefold()
                          for gid, row in groups.items()), f"Имя группы уже занято: {name!r}.")
        check(isinstance(attrs, dict) and attrs.get("organization_id") == org and attrs.get("group_id") == group_id,
              f"Authentik {target}: потерян или изменён атрибут {ATTRIBUTE}.")
        permissions = acl_list(attrs.get("collections"))
        check(all(row["id"] in collections for row in permissions), f"Группа {group_id}: неизвестная коллекция в Authentik.")
        wanted = []
        for ak_id in sorted(members.get(target, set())):
            user = ak_users[ak_id]
            if not boolean(user.get("is_active"), "Authentik user.is_active"):
                continue
            check(user.get("type") in {"internal", "external"}, f"Authentik {ak_id}: ожидается обычная учётная запись.")
            pair = mapping["pairs"].get(ak_id)
            check(pair is not None, f"Не связана учётка Authentik {ak_id} ({email(user)}). "
                  "Для ожидающего используй plan-activate, для нового пользователя — pair-user.")
            member_id = pair["id"]
            check(member_id in vw_users, f"Учётка Vaultwarden {member_id} вышла из организации.")
            vw_user = vw_users[member_id]
            check(email(user) and email(user) == email(vw_user) == pair["email"],
                  f"Изменился email связанной пары {ak_id} / {member_id}. Проверь личности и повтори pair-user.")
            if pair.get("source"):
                check_pending(member_id, pair, vw_user)
                if not portal and vw_user["status"] in (0, 1) and member_id not in before["users"]:
                    log(f"WAIT_CONFIRM member={member_id} group={group_id}")
                    continue
            else:
                check(vw_user.get("status") == 2 or member_id in before["users"],
                      f"Пользователь {member_id} ещё не подтверждён в организации Vaultwarden.")
            wanted.append(member_id)
        # Group PUT replaces every membership. Only the portal owns pending
        # assignments. The legacy import check can only retain existing ones.
        if portal:
            held = invited.get(group_id, set())
        else:
            held = {mid for mid in set(before["users"]).intersection(pending)
                    if not bridge or group_id in pending[mid]["groups"]}
        after = dict(before, name=name, collections=permissions, users=sorted(held.union(wanted)))
        if before["accessAll"] is None:
            check("access_all" not in attrs,
                  f"Группа {group_id}: API скрывает accessAll. Нельзя проверить access_all из Authentik. См. README.")
        else:
            after["accessAll"] = boolean(attrs.get("access_all"), f"access_all (Authentik {target})")
        if before != after:
            actions.append({"group": group_id, "before": before, "after": after})
    return {"type": "sync", "org": org, "actions": actions}


def plan_id(plan):
    return hashlib.sha256(dump(plan).encode()).hexdigest()[:16]


def journal_path(run_id):
    check(re.fullmatch(r"[0-9a-f]{12}", run_id), "Неверный run ID журнала.")
    return f"journal-{run_id}.json"


def no_unresolved(vault=None, installation=None):
    for path in sorted(STATE.glob("journal-*.json")):
        journal = read_file(path.name)
        if journal["state"] not in {"running", "failed"}:
            continue
        run_id = journal.get("source") or journal["run"]
        if vault and installation and journal.get("installation") == installation:
            current, _, _ = vw_state(vault, journal["org"])
            for group, entry in journal["entries"].items():
                check(current.get(group) in (entry["before"], entry["after"]),
                      f"Незавершённый PUT {run_id}. Сверьте состав и права {group} с журналом.")
            journal["state"] = "reconciled"
            write_file(path.name, journal)
            log(f"Результат прерванной записи {run_id} сверен. Повторное планирование.")
            continue
        if read_file(journal_path(run_id))["state"] != "rolled_back":
            raise Stop(f"Есть незавершённая запись Vaultwarden, run={run_id}. Выполни plan-restore {run_id}.")


def apply_vault(vault, plan, installation):
    org = plan["org"]
    name = journal_path(RUN)
    journal = {"run": RUN, "type": plan["type"], "org": org, "state": "running",
               "entries": {}, "installation": installation}
    write_file(name, journal)
    try:
        for entry in plan["actions"]:
            group, before, after = entry["group"], entry["before"], entry["after"]
            observed, _, _ = vw_state(vault, org)
            check(observed.get(group) == before, f"Группа {group} изменилась после чтения плана.")
            body = dict(after)
            if before["accessAll"] is None or after["accessAll"] is None:
                check(before["accessAll"] is after["accessAll"],
                      f"Группа {group}: видимость accessAll изменилась. Запись остановлена.")
                del body["accessAll"]
            journal["entries"][group] = {"before": before, "after": after, "state": "started"}
            write_file(name, journal)
            log(f"Запись Vaultwarden group={group}; исходное состояние сохранено в {name}.")
            vault.call("PUT", f"/api/organizations/{org}/groups/{group}", body, allow_empty=True)
            observed, _, _ = vw_state(vault, org)
            check(observed.get(group) == after, f"Проверка после PUT не совпала с планом для {group}.")
            journal["entries"][group]["state"] = "verified"
            write_file(name, journal)
            log(f"Проверено Vaultwarden group={group}: состав и ACL совпали.")
        journal["state"] = "complete"
        write_file(name, journal)
        log(f"Операция {plan['type']} завершена, журнал {name}.")
    except BaseException:
        journal["state"] = "failed"
        try:
            write_file(name, journal)
        finally:
            log(f"Запись прервана. Проверка при следующей сверке. Журнал {name}.")
        raise
