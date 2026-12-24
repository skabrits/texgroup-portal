"""Public application metadata and IAM administration. Gateway credentials never enter the directory."""
import json
import os
import re
import secrets
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from .config import base_url, cfg
from .db import Problem, digest, pack, require


BUILTINS = {
    "fusion": ("Autodesk Fusion", "Общий рабочий стол. Пока один человек работает, остальные ждут в очереди."),
    "bambuddy": ("Bambuddy", "Параллельные сеансы. Управление принтерами определяет профиль пользователя в Bambuddy."),
}
CODE = r"^[a-z][a-z0-9-]{0,47}$"


def role(slug):
    return "portal:app:" + slug


def origin(value):
    value = value.removesuffix("/").lower()
    require(re.fullmatch(r"https://[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?", value),
            "Нужен адрес вида https://app.example.org без пути и параметров")
    parts = urlsplit(value)
    try:
        port = parts.port
    except ValueError:
        raise Problem(422, "Проверьте номер порта") from None
    name = parts.hostname
    require(port != 0 and len(name) <= 253 and all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in name.split(".")),
        "Проверьте адрес приложения")
    canonical = "https://" + name + (f":{port}" if port and port != 443 else "")
    require(canonical != base_url().lower().rstrip("/").removesuffix(":443"), "Выберите отдельный адрес приложения")
    return canonical


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    id: str = Field(pattern=CODE)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=320)

    @field_validator("name", "description")
    @classmethod
    def printable(cls, text):
        if not text.isprintable():
            raise ValueError
        return text


class Application(Action):
    origin: str = Field(min_length=1, max_length=270)
    actions: list[Action] = Field(max_length=100)
    enabled: bool
    version: int = Field(ge=0)


def builtin(slug):
    name, description = BUILTINS[slug]
    url = os.getenv(slug.upper() + "_URL", "").rstrip("/")
    actions = []
    if slug == "bambuddy":
        actions.append({"id": "qr-print", "name": "Печатать QR-бирки",
                        "description": "Передать бирки видимого оборудования на A1. После подтверждения станок начнёт печать по очереди Bambuddy."})
    return dict(name=name, description=description, origin=url, enabled=bool(url),
                builtin=True, actions=actions, version=0)


def unpack(row):
    return {"name": row["name"], "description": row["description"], "origin": row["origin"],
            "enabled": bool(row["enabled"]), "builtin": False,
            "actions": json.loads(row["actions"]), "version": row["version"]}


def catalog(s):
    result = {key: builtin(key) for key in BUILTINS}
    if s is not None:
        for row in s.rows("SELECT slug,name,origin,description,actions,enabled,version FROM iam_applications ORDER BY name"):
            result[row["slug"]] = unpack(row)
    return result


def enabled_app(s, slug):
    if slug in BUILTINS:
        app = builtin(slug)
    else:
        row = s.one("SELECT * FROM iam_applications WHERE slug=?", (slug,))
        require(row, "Неизвестное приложение", 404)
        app = unpack(row)
    require(app["enabled"], "Приложение отключено", 404)
    app["origin"] = origin(app["origin"])
    return app


def labels(apps):
    entries = {}
    for slug, app in apps.items():
        key = role(slug)
        entries[key] = "Сервисы · " + app["name"]
        for action in app["actions"]:
            entries[key + ":" + action["id"]] = app["name"] + " · " + action["name"]
    return entries


def validate_assignment(roles, apps):
    for slug, app in apps.items():
        prefix = role(slug)
        if any(r.startswith(prefix + ":") for r in roles):
            require(prefix in roles, "Сначала включите вход в " + app["name"] + " для этой группы")


def store_app(s, data, apps, state):
    try:
        item = Application.model_validate(data)
    except ValidationError:
        raise Problem(422, "Проверьте название и пояснение. Для кода используйте латинские строчные буквы, цифры и дефис.") from None
    address = origin(item.origin)
    require(len(set(a.id for a in item.actions)) == len(item.actions)
            and len(set(a.name.casefold() for a in item.actions)) == len(item.actions),
            "Укажите разные коды и названия действий")
    require(item.id not in BUILTINS, "Встроенное приложение настраивается при установке", 409)
    current = apps.get(item.id)
    require(item.version == (current["version"] if current else 0), "Список изменился. Обновите страницу.", 409)
    require(all(k == item.id or (v["name"].casefold() != item.name.casefold()
                and v["origin"].lower().removesuffix(":443") != address) for k, v in apps.items()),
            "Название или адрес уже заняты", 409)
    require(all(link.url.rstrip("/").lower() != address and link.name.strip().casefold() != item.name.casefold()
                for link in cfg().services), "Сначала удалите одноимённую статическую ссылку из настроек", 409)
    if not current:
        prefix = role(item.id)
        from .iam import roles
        used = set(roles())
        used.update(group for link in cfg().services for group in link.groups)
        for policy in ("desired", "published"):
            for group in state[policy]["groups"].values():
                used.update(group["roles"])
        require(not any(k == prefix or k.startswith(prefix + ":") for k in used),
                "Код занят ранее назначенной ролью", 409)
    else:
        require(current["origin"] == address, "Для нового адреса зарегистрируйте отдельное приложение", 409)
        removed = {a["id"] for a in current["actions"]} - {a.id for a in item.actions}
        if removed:
            keys = {role(item.id) + ":" + key for key in removed}
            for policy in ("desired", "published"):
                require(not any(keys.intersection(g["roles"]) for g in state[policy]["groups"].values()),
                        "Снимите удаляемое право с групп и дождитесь синхронизации", 409)
    actions = pack([a.model_dump() for a in item.actions])
    if current:
        s.run("""UPDATE iam_applications SET name=?,description=?,actions=?,enabled=?,version=version+1
                 WHERE slug=?""", (item.name, item.description, actions, int(item.enabled), item.id))
    else:
        s.run("INSERT INTO iam_applications VALUES(?,?,?,?,?,?,1,'')",
              (item.id, item.name, address, item.description, actions, int(item.enabled)))
    return item.name, current is None


def submit(s, actor, action, data, revision, key):
    from . import iam, identity
    require(iam.is_admin(actor), "Требуется администратор доступа", 403)
    require(re.fullmatch(r"[a-fA-F0-9-]{16,64}", key), "Некорректный ключ операции")
    require(not s.one("SELECT id FROM iam_events WHERE id=?", (key,)),
            "Операция уже выполнена. Обновите список приложений.", 409)
    state = iam.load(s)
    require(state and state["revision"] == revision, "Обновите список групп", 409)
    apps = catalog(s)
    slug = data.get("id")
    require(isinstance(slug, str) and re.fullmatch(CODE, slug), "Код приложения должен начинаться с латинской буквы")
    result = {"id": slug}
    if action == "application.save":
        title, issue_key = store_app(s, data, apps, state)
        label = ("Регистрация приложения · " if issue_key else "Изменение приложения · ") + title
    else:
        require(action == "application.rotate" and data.keys() == {"id", "version"},
                "Неизвестная операция приложения")
        current = apps.get(slug)
        require(current and not current["builtin"] and type(data["version"]) is int
                and data["version"] == current["version"], "Обновите страницу приложения", 409)
        issue_key = True
        label = "Замена ключа приложения · " + current["name"]
        s.run("UPDATE iam_applications SET version=version+1 WHERE slug=?", (slug,))
    if issue_key:
        token = secrets.token_urlsafe(48)
        signature = identity.credential_digest("gateway:" + slug, token)
        s.run("UPDATE iam_applications SET key_digest=? WHERE slug=?", (signature, slug))
        result["gateway_key"] = token
    if issue_key or not data.get("enabled"):
        s.run("DELETE FROM challenges WHERE kind IN (?,?)", ("launch:" + slug, "grant:" + slug))
    # Application codes and grants are distinct from machine accounts and Vaultwarden group membership.
    iam.event(s, actor.id, action, label, revision, {"id": slug}, key, digest(pack(data)))
    s.audit(actor.id, "iam." + action, slug, {"version": data["version"] + 1})
    return result
