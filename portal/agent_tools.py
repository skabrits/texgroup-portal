"""Portal-side authority. Neither the inference service nor a model receives a session or an approval."""
import copy
import json
import re
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Request
from pydantic import BaseModel, ConfigDict, Field

from . import agent_api, agent_batch, agent_commands, agent_links, approval, commands, dialog_memory, iam, identity, inventory_csv, permissions, registry, stock, wiki
from .access import can_read, present, readable
from .config import base_url, cfg, demo, enabled
from .db import digest, epoch, join_request, pack, require, transaction, uid
from .fields import display, expect, number

router = APIRouter(prefix="/api/v1/agent", tags=["Помощник"])
SECTIONS = ("tasks", "equipment", "rooms", "requests", "events", "bookings", "documents")
TTL = 600
STATES = {"todo": "К выполнению", "doing": "В работе", "blocked": "Заблокирована", "done": "Готово"}


def capabilities(actor):
    if not enabled("PORTAL_AGENT") or not wiki.spaces(actor):
        return {}
    granted = {op.split(".")[1]: permissions.LIMIT not in actor.groups or permissions.LIMIT + op in actor.groups
               for op in permissions.AGENT_OPERATIONS}
    granted["web"] = granted["web"] and enabled("PORTAL_WEB_SEARCH")
    granted["code"] = granted["code"] and enabled("PORTAL_AGENT_LAB")
    granted["apps"] = (granted["apps"] and granted["lookup"] and enabled("PORTAL_AGENT_APPS")
                       and actor.channel == "web" and actor.human and actor.scope is None)
    granted["invite"] = granted["propose"] and (iam.is_admin(actor) or bool(iam.delegation(actor).get("invite")))
    granted["auto"] = granted["propose"] and granted["auto"]
    granted["auto_invite"] = granted["auto"] and granted["invite"] and granted["auto_invite"]
    granted["sections"] = [kind for kind in SECTIONS if actor.allows_kind(kind)] if granted["lookup"] else []
    return granted


def principal(s, request, right=None, *, force=False):
    require(request.headers.get("origin") == base_url() or request.method == "GET",
            "Неизвестный источник запроса", 403)
    require(not request.headers.get("authorization"), "Нужна личная сессия", 403)
    actor = identity.actor(s, request, force)
    caps = capabilities(actor)
    require(caps and (not right or caps.get(right)), "Группы не разрешают это действие помощника", 403)
    return actor


def dialog_owner(request, user, grants):
    return (session_key(request), user, digest(pack(grants)))


def session_key(request):
    raw = request.headers.get("x-mini-session") or request.cookies.get("portal_session", "")
    return identity.credential_digest("session", raw)


def descriptors(actor, row):
    if not capabilities(actor)["propose"] or row.get("source"):
        return []
    actions = actor.actions()
    if row["kind"] == "tasks":
        tools = ["status"] if "task.save" in actions and row.get("can_move") else []
        if "task.comment" in actions and row["status"] != "archived":
            tools.append("comment")
        return tools
    if row["kind"] == "equipment" and "stock.take" in actions:
        if row["issue_policy"] in {"none", "owner"} and row["available"] >= 1:
            return ["take"]
    if row["kind"] == "bookings" and "stock.give_back" in actions and row.get("self_service"):
        if row["owner"] == actor.id == row.get("holder") and stock.outstanding(row) > 0:
            return ["return"]
    return []


def lookup(s, actor, section, query="", mine=False, record_id=""):
    require(section in capabilities(actor)["sections"], "Нет доступа к разделу", 403)
    query = query.strip()[:120]
    if record_id:
        rows = [readable(s, actor, record_id, section)]
    else:
        rows = [r for r in s.all(section) if can_read(s, actor, r)]
    if mine:
        if section == "tasks":
            rows = [r for r in rows if actor.id in r.get("assignees", ())]
        elif section == "bookings":
            rows = [r for r in rows if r.get("holder") == actor.id and stock.outstanding(r) > 0]
        elif section == "equipment":
            rows = [r for r in rows if r.get("owner_id") == actor.id]
        else:
            rows = [r for r in rows if r["owner"] == actor.id]
    if section == "equipment":
        by_item = {}
        for loan in s.all("bookings"):
            if loan["status"] in stock.ACTIVE:
                by_item.setdefault(loan["item"], []).append(loan)
        rows = [present(s, actor, stock.summary(s, r, by_item.get(r["id"], []), actor=actor)) for r in rows]
        rows = stock.search(s, actor, rows, query)
    else:
        words = stock.normalize(query).split()
        rows = [r for r in rows if all(w in stock.normalize(r["title"]) for w in words)]
    result = []
    for raw in rows[:10]:
        row = raw if section == "equipment" else present(s, actor, raw)
        item = {k: row[k] for k in ("id", "kind", "version", "title", "status", "start", "end",
                                     "priority", "available", "unit") if k in row}
        item["tools"] = descriptors(actor, row if section == "tasks" else raw)
        result.append(item)
    return {"rows": result, "count": len(rows), "section": section}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Create(Strict):
    tool: Literal["create"]
    titles: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(min_length=1, max_length=8)
    project: str = Field(default="", max_length=80)
    project_version: int | None = None


class Room(Strict):
    tool: Literal["room"]
    title: inventory_csv.Title
    building: inventory_csv.Text = ""
    warehouse: bool = False
    passage: bool = False


class Target(Strict):
    id: str = Field(min_length=1, max_length=80)
    version: int = Field(ge=1)


class Move(Target):
    tool: Literal["status"]
    status: Literal["todo", "doing", "blocked", "done"]


class Comment(Target):
    tool: Literal["comment"]
    text: str = Field(min_length=1, max_length=2000)


class Custody(Target):
    tool: Literal["take", "return"]


class Invite(Strict):
    tool: Literal["invite"]
    email: str = Field(default="", max_length=254)
    emails: list[Annotated[str, Field(min_length=3, max_length=254)]] = Field(default_factory=list, max_length=100)
    providers: dict[str, Literal["Google", "Mail.ru"]] = Field(default_factory=dict, max_length=100)
    groups: list[str] = Field(min_length=1, max_length=100)
    source: Literal["Google", "Mail.ru", ""] = ""
    revision: int = Field(ge=1)


class AutoScope(Strict):
    scope: Literal["repeat", "dialog"]
    count: int | None = Field(default=None, ge=1, le=2147483647)
    invitations: bool = False


class AutoToken(Strict):
    permit: str = Field(pattern=r"^[A-Za-z0-9_-]{40}$")


class Decision(Strict):
    dialog_revision: int | None = Field(default=None, ge=1)
    dialog: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{32}$")
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{40}$")
    decision: Literal["approve", "reject"]
    allow: AutoScope | None = None
    permit: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{40}$")


def safe_text(value):
    require(not re.search(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069]", value),
            "Уберите скрытые управляющие символы")
    return value


def invite_choices(s, actor):
    require(capabilities(actor)["invite"], "Нет прав приглашать", 403)
    if demo():
        iam.demo_state(s)
    state = iam.load(s)
    require(state, "Сначала активируйте Центр доступа", 409)
    groups = state["desired"]["groups"]
    allowed = groups if iam.is_admin(actor) else iam.delegation(actor)["invite"]
    return state, {k: g["name"] for k, g in groups.items() if k in allowed}


def invite_rights(policy, roles, key):
    group = policy["groups"][key]
    lines = []
    if group["roles"]:
        lines.append("Роли · " + ", ".join(roles.get(k, k) for k in group["roles"]))
    if group.get("operations") is not None:
        lines.append("Операций группы · " + str(len(group["operations"])))
    if group.get("delegation"):
        lines.append("Делегировано управление приглашениями")
    for entry in group["collections"]:
        mode = "управление" if entry["manage"] else "чтение" if entry["readOnly"] else "редактирование"
        if entry["hidePasswords"]:
            mode += ", пароли скрыты"
        lines.append("Vaultwarden · " + policy["collections"][entry["id"]] + " · " + mode)
    return lines


@router.get("/invitation")
def invitation(request: Request):
    with transaction() as s:
        actor = principal(s, request, "invite", force=True)
        state, groups = invite_choices(s, actor)
        roles = iam.roles(registry.catalog(s))
        rights = {key: invite_rights(state["desired"], roles, key) for key in groups}
        return {"groups": groups, "rights": rights, "revision": state["revision"], "domains": iam.PROVIDER_DOMAINS}


def invitation_plan(s, actor, body):
    state, choices = invite_choices(s, actor)
    require(body.revision == state["revision"], "Группы изменились. Выберите их заново.", 409)
    groups = iam.selection(body.groups, choices)
    require(bool(body.email) != bool(body.emails), "Укажите один адрес или список получателей.")
    emails = [address.strip().lower() for address in (body.emails or [body.email])]
    require(len(set(emails)) == len(emails), "Повтор адреса в списке.")
    require(set(body.providers) <= set(emails) and not (body.emails and body.source),
            "Проверьте способы входа для выбранных адресов.")
    policy = state["desired"]
    draft = copy.deepcopy(policy)
    items, lines = [], []
    for email in emails:
        require(iam.EMAIL.fullmatch(email), "Проверьте адрес")
        provider = iam.invitation_source(email, body.providers.get(email, body.source))
        data = {"email": email, "source": provider, "groups": groups}
        if not iam.is_admin(actor):
            iam.check_delegated(state, iam.delegation(actor), "invite", data)
        iam.change(draft, state["observed"], "invite", data)
        items.append(data)
        lines.append(f"{email} · Вход через {provider}")
    lines.extend(["Бессрочный доступ. Группы назначаются сразу.",
                  "Каждый адрес получит приглашение в организацию Vaultwarden."])
    roles = iam.roles(registry.catalog(s))
    for key in groups:
        lines.append("Группа «" + safe_text(choices[key]) + "»")
        lines.extend(invite_rights(policy, roles, key))
    return {"op": "iam.invite", "items": items, "revision": body.revision,
            "label": f"Пригласить в TeXgroup · {len(items)}", "lines": lines}


def task_plan(s, actor, body):
    actor.action("task.save")
    titles = [safe_text(t) for t in body.titles]
    require(all(len(t.splitlines()) == 1 for t in titles), "Каждое название должно занимать одну строку")
    require(len(set(t.casefold() for t in titles)) == len(titles), "В списке есть одинаковые задачи")
    lines = ["Исполнитель · " + actor.name, "Статус · К выполнению"]
    if body.project:
        require(capabilities(actor)["lookup"], "Нет доступа к поиску", 403)
        request = readable(s, actor, body.project, "requests")
        expect(request, {"version": body.project_version})
        require(request["project"] == request["id"], "Выберите основную заявку")
        lines.append("Проект · " + request["title"])
    items = [{"title": t, "assignees": [actor.id], "project": body.project} for t in titles]
    return {"op": "task.save", "items": items, "label": f"Создать задачи · {len(items)}",
            "lines": lines + [f"{i}. {title}" for i, title in enumerate(titles, 1)]}


def target_plan(s, actor, body):
    require(capabilities(actor)["lookup"], "Нет доступа к поиску", 403)
    kind = {"take": "equipment", "return": "bookings", "comment": "tasks", "status": "tasks"}[body.tool]
    row = readable(s, actor, body.id, kind)
    expect(row, {"version": body.version})
    projected = present(s, actor, stock.summary(s, row, actor=actor)) if kind == "equipment" else row
    if kind == "tasks":
        projected = present(s, actor, row)
    require(body.tool in descriptors(actor, projected), "Операция недоступна для этой записи", 403)
    lines = [row["title"], f"Запись {row['id']} · версия {row['version']}"]
    data = {"id": body.id, "version": body.version}
    if body.tool == "comment":
        op, label = "task.comment", "Добавить комментарий"
        data = {"id": body.id, "text": safe_text(body.text)}
        lines.extend(["Увидят читатели задачи", data["text"]])
    elif body.tool == "status":
        op, label = "task.save", "Изменить статус задачи"
        require(row["status"] != body.status, "Этот статус уже установлен")
        if body.status == "done":
            require(not any(b.get("task") == body.id and b["status"] in stock.ACTIVE
                            for b in s.all("bookings", row["project"])),
                    "У задачи есть активные брони. Завершите её в карточке после сверки броней.", 409)
        data["status"] = body.status
        lines.append(STATES.get(row["status"], row["status"]) + " → " + STATES[body.status])
    elif body.tool == "take":
        op, label = "stock.take", "Взять на себя бессрочно"
        data = {"item": body.id, "version": body.version, "qty": 1}
        places = [p for p, qty in row["locations"].items() if number(qty, positive=False) >= 1000]
        if row["tracking"] == "serial":
            codes = [code for code in row["instances"] if code not in projected["busy_instances"]
                     and row["unit_state"][code]["place"] in places]
            require(codes, "Нет свободных экземпляров", 409)
            data["instance"] = codes[0]
            places = [row["unit_state"][codes[0]]["place"]]
            lines.append("Экземпляр · " + codes[0])
        require(places, "Нет свободной единицы", 409)
        data["place"] = places[0]
        lines.append("Количество · 1 " + row["unit"])
        lines.append("Откуда · " + place_name(s, actor, data["place"]))
    else:
        op, label = "stock.give_back", "Вернуть всю выдачу"
        item = readable(s, actor, row["item"], "equipment")
        lines.append(f"Количество · {display(stock.outstanding(row))} {item['unit']}")
        lines.append("Куда · " + place_name(s, actor, row["pickup_place"]))
    return {"op": op, "items": [data], "label": label, "lines": lines}


def place_name(s, actor, place):
    room, _, shelf = place.partition("|")
    return " · ".join(filter(None, [readable(s, actor, room, "rooms")["title"], shelf]))


def plan(s, actor, body, request=None):
    if isinstance(body, (agent_links.Batch, agent_batch.Batch)):
        require(capabilities(actor)["lookup"] and capabilities(actor)["attach"], "Доступ к таблицам изменился.", 403)
        if isinstance(body, agent_batch.Batch):
            return agent_batch.plan(s, request, actor, body)
        allowed = agent_links.available(actor, agent_api.catalog(request.app, actor, True))
        return agent_links.plan(s, actor, allowed, body)
    if isinstance(body,agent_commands.Command):
        require(capabilities(actor)["lookup"], "Нет доступа к поручениям", 403)
        if " " in body.action:
            return agent_api.plan(s, request, actor, body)
        return agent_commands.plan(s,actor,body,agent_api.catalog(request.app,actor,True))
    if isinstance(body, Room):
        actor.action("room.save")
        require(capabilities(actor)["lookup"], "Нет доступа к поиску", 403)
        require(not (body.passage and body.warehouse), "Проходное помещение не может быть складом.")
        place = inventory_csv.Place(title=body.title, building=body.building, warehouse=body.warehouse)
        require(not inventory_csv.room_candidates(inventory_csv.local_rooms(s,actor),place),
                "Похожее помещение уже есть. Укажите точное название и здание", 409)
        item = {**body.model_dump(exclude={"tool"}), "visible":False}
        kind = "Склад" if body.warehouse else "Обычное помещение"
        if body.passage:
            kind = "Проходное помещение"
        return {"op":"room.save","label":"Создать помещение", "items":[item],
                "lines":[body.title, body.building or "Без здания", kind, "Только для команды"]}
    if isinstance(body, inventory_csv.Import):
        inventory_csv.access(actor, capabilities(actor))
        return inventory_csv.plan(s, actor, body)
    if isinstance(body, Create):
        return task_plan(s, actor, body)
    if isinstance(body, Invite):
        return invitation_plan(s, actor, body)
    return target_plan(s, actor, body)


@router.post("/preview")
def preview(request: Request, body: Annotated[Create | Room | Move | Comment | Custody | Invite | inventory_csv.Import | agent_commands.Command | agent_links.Batch | agent_batch.Batch, Body(discriminator="tool")]):
    with transaction() as s:
        actor = principal(s, request, "propose", force=True)
        proposed = plan(s, actor, body, request)
        if body.tool in ("command", "links", "batch") and not proposed["items"]:
            return {"label": proposed["label"], "lines": proposed["lines"], "units": 0, "tool": body.tool}
        key = uid()
        info = {"actor": actor.id, "session": session_key(request), "key": key,
                "spec": body.model_dump(), "fingerprint": digest(pack(proposed)), "rights": rights(actor)}
        info["auto_scope"] = approval.scope(s, actor, body.tool, proposed)
        token = identity.challenge(s, "agent-review", info, TTL)
        s.audit(actor.id, "agent.preview", key, {"operation": proposed["op"], "count": len(proposed["items"])})
        return {"token": token, "label": proposed["label"], "lines": proposed["lines"],
                "actor": actor.name, "ttl": TTL, "tool": body.tool, "units": len(proposed["items"]),
                "auto_scope": info["auto_scope"]}


AUTO = "agent-permit"


def rights(actor):
    return digest(pack([actor.account_type, sorted(actor.groups), sorted(actor.actions())]))


def turn_grants(actor):
    # Internal to the current request. The same tool flags can mask a change of groups.
    return {**capabilities(actor), "rights": rights(actor)}


def issue_permit(s, actor, ticket, choice, dialog, label):
    caps = capabilities(actor)
    require(caps["auto"], "Группы не разрешают автоподтверждение", 403)
    repeated = choice.scope == "repeat"
    require(repeated == (choice.count is not None), "Укажите число повторов только для однотипных действий")
    tool = ticket["auto_scope"] if repeated else "all"
    if choice.invitations:
        require(caps["auto_invite"] and tool in {"invite", "all"},
                "Нет разрешения на автоподтверждение приглашений", 403)
    require(tool != "invite" or choice.invitations, "Явно разрешите приглашения для повторов")
    session = ticket["session"]
    expires = s.one("SELECT expires FROM sessions WHERE digest=?", (session,))["expires"]
    settings = {"tool": tool, "remaining": choice.count, "invitations": choice.invitations, "expires": expires}
    if repeated:
        settings["label"] = label
    grant = {**settings, "dialog": dialog, "actor": actor.id, "session": session,
             "rights": rights(actor), "key": ticket["key"]}
    token = identity.challenge(s, AUTO, grant, expires - epoch())
    s.audit(actor.id, "agent.auto.start", ticket["key"], settings)
    return {**settings, "permit": token}


def read_permit(s, actor, session, token):
    signature = identity.credential_digest(AUTO, token)
    row = s.one("SELECT payload FROM challenges WHERE digest=? AND kind=? AND expires>?",
                (signature, AUTO, epoch()))
    require(row, "Автоподтверждение завершено", 409)
    grant = json.loads(row["payload"])
    require(grant["session"] == session and grant["actor"] == actor.id,
            "Разрешение принадлежит другой сессии", 403)
    return signature, grant


def consume_permit(s, actor, ticket, token, units, dialog):
    # The same transaction locks the quota, validates the current plan and commits every operation.
    signature, grant = read_permit(s, actor, ticket["session"], token)
    caps = capabilities(actor)
    require(caps["auto"] and grant["rights"] == rights(actor), "Изменились права. Подтвердите вручную.", 403)
    require(grant.get("dialog") == dialog, "Разрешение выдано для другого диалога", 403)
    tool = ticket["auto_scope"]
    require(grant["tool"] in {"all", tool}, "Разрешён другой вид действия", 403)
    if tool == "invite":
        require(grant["invitations"] and caps["auto_invite"], "Подтвердите приглашение вручную", 403)
    if grant["remaining"] is not None:
        require(grant["remaining"] >= units, "Пакет больше остатка автоподтверждений", 409)
        grant["remaining"] -= units
        if grant["remaining"]:
            s.run("UPDATE challenges SET payload=? WHERE digest=?", (pack(grant), signature))
        else:
            s.run("DELETE FROM challenges WHERE digest=?", (signature,))
    s.audit(actor.id, "agent.auto.use", ticket["key"], {"grant": grant["key"], "tool": tool, "units": units})
    return grant["remaining"]


@router.post("/stop")
def stop(request: Request, body: AutoToken):
    with transaction() as s:
        actor = principal(s, request)
        signature, grant = read_permit(s, actor, session_key(request), body.permit)
        s.run("DELETE FROM challenges WHERE digest=?", (signature,))
        s.audit(actor.id, "agent.auto.stop", grant["key"])
        return {"state": "stopped"}


@router.post("/decision")
def decide(request: Request, body: Decision):
    with transaction(threaded=True) as s, join_request(s):
        owner, tool, outcome, spec = decide_and_commit(request, body)
        if body.dialog:
            dialog_memory.receipt(body.dialog, owner, tool, outcome, spec)
            if body.dialog_revision is None:
                outcome.pop("dialog_revision",None)
        return outcome


def decide_and_commit(request, body):
    with transaction(threaded=True) as s:
        actor = principal(s, request, "propose", force=True)
        ticket = identity.take(s, "agent-review", body.token)
        require(ticket["session"] == session_key(request) and ticket["actor"] == actor.id,
                "Откройте предварительный просмотр в текущей сессии", 403)
        key = ticket["key"]
        owner = dialog_owner(request, actor.id, turn_grants(actor))
        if body.dialog and body.dialog_revision is not None:
            work = dialog_memory.read(body.dialog, owner)
            require(work.revision == body.dialog_revision, "Диалог изменился. Сверьте предложение заново.", 409)
        tool = ticket["spec"]["tool"]
        require(not (body.allow and body.permit), "Для нового разрешения подтвердите операцию вручную")
        if body.decision == "reject":
            require(not (body.allow or body.permit), "Отмена не меняет разрешения")
            s.audit(actor.id, "agent.reject", key)
            return owner, tool, {"state": "rejected"}, ticket["spec"]
        require(ticket.get("rights") == rights(actor),
                "Права изменились. Откройте предварительный просмотр заново.", 403)
        spec = ticket["spec"]
        schema = {"room": Room, "create": Create, "invite": Invite, "links":agent_links.Batch, "batch":agent_batch.Batch, "status": Move, "comment": Comment,
                  "take": Custody, "return": Custody, "inventory": inventory_csv.Import, "command":agent_commands.Command}[spec["tool"]]
        proposed = plan(s, actor, schema.model_validate(spec), request)
        require(ticket["fingerprint"] == digest(pack(proposed)), "Данные изменились. Проверьте заново.", 409)
        if body.permit or body.allow:
            scope = approval.scope(s, actor, tool, proposed)
            require(scope and scope == ticket.get("auto_scope"), "Подтвердите это действие вручную", 403)
            if body.dialog:
                dialog_memory.require_live(body.dialog, owner)
        op = proposed["op"]
        results = []
        extra = {}
        if body.permit:
            extra["remaining"] = consume_permit(s, actor, ticket, body.permit, len(proposed["items"]), body.dialog)
        if body.allow:
            extra["allowance"] = issue_permit(s, actor, ticket, body.allow, body.dialog, proposed["label"])
        if schema is inventory_csv.Import:
            results = inventory_csv.apply(s, actor, proposed)
            response = {"state":"done", "results":results, "imported":proposed["total"],
                        "skipped":proposed["skipped"]}
        elif schema is agent_links.Batch:
            response = agent_links.execute(s, request, actor, proposed, key)
        elif schema is agent_batch.Batch:
            response = agent_batch.execute(s, request, actor, proposed, key)
            results = response["results"]
        elif "api_call" in proposed:
            response = agent_api.execute(s, request, actor, proposed, key)
            results = response["results"]
        elif op == "iam.invite":
            # A single transaction covers the ticket, permit and all per-person IAM events.
            revision = proposed["revision"]
            for index, item in enumerate(proposed["items"]):
                event_id = key if not index else digest(f"{key}:invite:{index}")[:32]
                result = iam.submit(s, actor, "invite", item, revision, event_id)
                revision = result["revision"]
            response = {"state": "queued", "revision": revision, "invite_count": len(proposed["items"])}
        elif op == "iam.group.create":
            result = iam.submit(s, actor, "groups.create", proposed["data"], proposed["revision"], key)
            response = {"state": "queued", "revision": result["revision"], "group_count": len(proposed["items"])}
        else:
            for item in proposed["items"]:
                row = commands.execute(s, actor, op, item)
                if row.get("order_moves"):
                    extra.setdefault("order_moves", []).extend(row["order_moves"])
                results.append({"kind": row["kind"], "id": row["id"], "title": row["title"]})
            response = {"state": "done", "results": results}
        s.audit(actor.id, "agent.approve", key, {"operation": op, "auto": bool(body.permit),
                                                "results": [r["id"] for r in results]})
        return owner, op if op == "iam.group.create" else tool, {**response, **extra}, spec
