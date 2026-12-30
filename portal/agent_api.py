"""OpenAPI discovery and local dispatch. The model never gets a credential or a URL to call."""
import asyncio
import json
import re

from httpx import ASGITransport, AsyncClient
from starlette.routing import Match

from . import commands, form_docs, iam, qr_print, registry, room_keys, workspace
from .access import readable
from .config import base_url, enabled
from .db import Problem, digest, join_request, pack, require

PREFIX = "/api/v1"
# Personal consent, files, application credentials, background workers and nested agent calls
# have separate UI protocols. Operation aliases and path arguments go through the same policy.
PRIVATE = ("/agent", "/help", "/drive/upload", "/forms/vault", "/forms/inbox", "/forms/issue",
           "/forms/templates", "/tokens", "/hooks", "/webhooks",
           "/stock/order-draft", "/files", "/telegram/chats")
PROTECTED = {"telegram.link", "telegram.unlink", "token.create", "token.revoke",
             "source.code", "source.save", "source.activate", "source.test", "source.preview"}
SENSITIVE = re.compile(r"password|passphrase|secret|cookie|bearer|token|authorization|signature|"
                       r"private_?key|api_?key|credential|sealed|ciphertext|invitation_url|"
                       r"(^|_)(otp|totp|session|csrf|vault|digest|private_note|password_hash)($|_)", re.I)
IAM_DATA = {
    "group": "id при изменении, name, roles[], people[], collections[], operations[], resources[], delegation",
    "group.rename": "Переименовать группу. id из GET /iam → groups, name — новое название.",
    "groups.create": "entries: массив {name, roles: массив кодов}. До 15 групп. Коды и имена в GET /iam.",
    "membership": "id участника, groups: полный список id групп. До регистрации администратор может изменить name.",
    "access": "id участника, enabled: boolean",
    "invite": "email, groups: массив id, source при необходимости, name: необязательное имя в списках",
    "alias": "id, name",
    "service.save": "name, groups[], enabled, при изменении id и version",
}
HINTS = {
    "/people": "Исполнители, включая приглашённых. Бери id непосредственно из списка.",
    "/people/{purpose}": "Допущенные к заявке (readers) или владельцы оборудования (owners), включая приглашённых.",
    "/task-directions": "name, groups: массив id групп. Для правки добавь id и version.",
    "/drive/change": "action: folder(name,parent), rename(id,version,name), move(id,version,parent), "
                     "trash или restore(id,version), revert(id,version,revision), share(id,version,readers[],editors[]).",
    "/iam": "Коды ролей и группы. Через select выбери groups,roles,people,collections,applications или revision.",
    "/iam/commands": "Группы, переименование, роли, доступ участников и приглашения IAM. Передай body как JSON с action и data. key и revision подставит сервер.",
}


def business_allowed(actor, op):
    return (op in commands.ACTIONS and op not in PROTECTED and op in actor.operations()
            and actor.allows_kind(commands.ACTIONS[op]))


def allowed(actor, method, path):
    if path.endswith("/pages") and path.startswith(("/forms/", "/room-keys/")):
        return False
    if any(path == p or path.startswith(p + "/") for p in PRIVATE):
        return False
    if path.endswith(("/download", "/export", "/code")) or "/download/" in path:
        return False
    if path.startswith("/commands/"):
        return business_allowed(actor, path[10:])
    if path.startswith("/qr-print/"):
        return method == "GET" and (path == "/qr-print/resolve/{code}" or
                                    path == "/qr-print/jobs" and qr_print.permitted(actor))
    if path == "/iam/effective":
        return iam.is_admin(actor)
    if path in ("/iam", "/iam/commands"):
        return iam.is_admin(actor) or bool(iam.delegation(actor))
    if path == "/task-directions" or (path == "/forms/fields" and method != "GET"):
        return iam.is_admin(actor)
    if path == "/forms/roster":
        return method == "GET" and actor.roster_reader
    if path.startswith("/forms/bio/team"):
        return actor.chief and form_docs.personal_session(actor)
    if path.startswith("/forms") or path.startswith("/onboarding/"):
        if not form_docs.personal_session(actor):
            return False
        if path.startswith("/forms") and path not in ("/forms/bio", "/forms/fields"):
            return form_docs.member(actor)
    if path.startswith("/room-keys"):
        return room_keys.available(actor) and (method == "GET" or actor.key_manager)
    if path == "/buildings":
        return actor.allows_kind("rooms") and (method == "GET" or "room.save" in actor.actions())
    if path == "/drive":
        return "drive.read" in workspace.drive_permissions(actor)
    if path == "/drive/change":
        return bool({"drive.write", "drive.share"} & set(workspace.drive_permissions(actor)))
    kind = path[1:]
    if kind in commands.KINDS:
        return actor.allows_kind(kind) and (kind != "jobs" or actor.integrations)
    return True  # Individual routes always enforce their own object and field policies.


def is_read(method, operation):
    return method == "GET" or operation.get("x-agent-read") is True


def catalog(app, actor, write):
    if not enabled("PORTAL_AGENT_COMMANDS") or not actor.human or actor.scope is not None:
        return {}
    actions = {}
    for route, methods in app.openapi()["paths"].items():
        if not route.startswith(PREFIX + "/"):
            continue
        path = route[len(PREFIX):]
        for verb, op in methods.items():
            method = verb.upper()
            if method not in {"GET","POST","PATCH","PUT","DELETE"} or (not write and not is_read(method,op)):
                continue
            if op.get("x-agent") is False or not allowed(actor, method, path):
                continue
            if not any("Session" in rule for rule in op.get("security", [])):
                continue
            if any(p.get("required") and p["in"] not in ("path","query") for p in op.get("parameters", [])):
                continue
            if "requestBody" in op and "application/json" not in op["requestBody"].get("content", {}):
                continue
            if not any(status.startswith("2") and ("application/json" in info.get("content", {}) or status == "204")
                       for status, info in op.get("responses", {}).items()):
                continue
            actions[method + " " + path] = op
    return actions


def canonical(actions, name):
    name = name.strip()
    if " " in name:
        verb, suffix = name.split(" ", 1)
        path = suffix.strip().removeprefix(PREFIX + "/")
        name = verb.upper() + " /" + path.lstrip("/")
    if name in actions:
        return name
    if "POST /commands/"+name in actions:
        return "POST /commands/"+name
    return next((k for k, op in actions.items() if op.get("operationId") == name), None)


def shape(app, schema):
    if "$ref" in schema:
        return app.openapi()["components"]["schemas"].get(schema["$ref"].rsplit("/",1)[1], {})
    return schema


def payload_schema(app, op):
    content = op.get("requestBody", {}).get("content", {})
    return shape(app, content.get("application/json", {}).get("schema", {}))


def compact_contract(result):
    """Keep large definitions and long enums from taking over the planner's context."""
    if len(pack(result)) <= 4500:
        return result
    short = {k: result[k] for k in ("действие", "назначение", "чтение", "подсказка") if k in result}
    schema = result.get("body JSON", {})
    omitted = 0
    for section, fields, required in (
        ("параметры", result["параметры"], result["обязательны"]),
        ("body JSON", schema.get("properties", {}), schema.get("required", [])),
    ):
        if not fields:
            continue
        output = short[section] = {}
        required = set(required)
        for key in sorted(fields, key=lambda k: k not in required):
            prop = fields[key]
            typ = prop.get("type") or prop.get("$ref", "").rsplit("/", 1)[-1] or "JSON"
            if "enum" in prop and len(pack(prop["enum"])) <= 120:
                typ = prop["enum"]
            value = {"тип":typ, "обязательно":key in required}
            if len(pack(short)) + len(pack({key:value})) > 4300:
                omitted = len(fields) - len(output) + omitted
                break
            output[key] = value
    short["сокращено"] = "Уточни недостающие данные. Опущено полей · " + str(omitted)
    return short


def describe(app, actor, actions, key):
    """Exactly one authorized route. Fuzzy matches are only for the isolated selector."""
    require(key in actions, "Укажите доступную операцию.")
    method, path = key.split(" ")
    op = actions[key]
    params = {p["in"]+"."+p["name"]:p["schema"] for p in op.get("parameters",[]) if p["in"] in {"query","path"}}
    result = {"действие": key, "назначение":op.get("description",op.get("summary",""))[:800],
              "параметры":params, "обязательны":[p["in"]+"."+p["name"] for p in op.get("parameters",[]) if p.get("required")]}
    schema = payload_schema(app,op)
    if schema:
        result["body JSON"] = schema
        definitions = app.openapi().get("components",{}).get("schemas",{})
        for name in sorted(set(re.findall(r"#/components/schemas/(\w+)",pack(schema)))):
            if len(pack(result)) >= 4500:
                break
            if name in definitions:
                result[name] = definitions[name]
    if path in HINTS:
        result["подсказка"] = HINTS[path]
    result["чтение"] = is_read(method,op)
    if "x-agent-actions" in op:
        result["body JSON"] = {k:IAM_DATA.get(k,v) for k,v in op["x-agent-actions"].items()
                               if iam.is_admin(actor) or k in iam.delegation(actor)}
        if "groups.create" in result["body JSON"]:
            result["группы"] = "Для списка кодов ролей и пакетного создания доступна короткая схема action=iam.group.create."
    if path == "/{kind}/{ident}":
        result["kind"] = sorted(k for k in commands.KINDS if "GET /"+k in actions)
    return compact_contract(result)


def decode(value):
    try:
        data = json.loads(value)
        pack(data)
        return data
    except (ValueError, RecursionError):
        raise Problem(422, "Проверьте JSON в параметрах операции.") from None


def protect(data, depth=0):
    require(depth <= 12, "Слишком много уровней вложенности.")
    if isinstance(data, dict):
        for k, v in data.items():
            require(not SENSITIVE.search(k), "Это поле заполняется лично в портале.", 403)
            protect(k, depth+1)
            protect(v, depth+1)
    elif isinstance(data, list):
        for v in data:
            protect(v, depth+1)
    elif isinstance(data, str):
        require(not re.search(r"[\x00-\x08\x0b-\x1f\x7f\u202a-\u202e\u2066-\u2069\ud800-\udfff]",data),
                "Уберите управляющие символы из параметров.")


def prepare(app, actor, actions, key, args):
    require(key in actions,"Операция недоступна в текущей сессии.",403)
    op = actions[key]
    method, template = key.split(" ")
    path, query, params = template, {}, dict(args)
    require(len(params) <= 30 and len(pack(params)) <= 14000, "Сократите параметры.")
    protect(params)
    for p in op.get("parameters", []):
        area, name = p["in"], p["name"]
        if area not in ("query","path"):
            continue
        field = area + "." + name
        if field not in params and name in params:
            field = name
        if field not in params:
            require(not p.get("required"), "Укажите "+field)
            continue
        value = params.pop(field)
        if area == "path":
            require(re.fullmatch(r"[\w:-][\w.:-]{0,149}",value) and ".." not in value,"Проверьте "+field)
            if template == "/{kind}/{ident}" and name == "kind":
                require(value in commands.KINDS and "GET /"+value in actions,"Реестр недоступен",403)
            path = path.replace("{"+name+"}",value)
        else:
            query[name] = value
    require(path.startswith("/") and not path.startswith("//") and "{" not in path, "Уточните путь.")
    call = {"method":method, "template":template, "path":path, "query":query}
    if method == "GET":
        selection = params.pop("select","")
        offset = params.pop("page_offset","0")
        require(re.fullmatch(r"[0-9]{1,7}",offset),"Проверьте page_offset.")
        call["offset"] = int(offset)
        require(not params and re.fullmatch(r"[\w.,-]{0,240}",selection),"Сверьте параметры GET через schema.")
        call["select"] = selection
        return call
    if "requestBody" not in op:
        require(not params, "Сверьте параметры через schema.")
        return call
    schema = payload_schema(app,op)
    if "body" in params:
        require(len(params)==1,"Передайте один body в JSON.")
        data = decode(params["body"])
    else:
        data = {}
        for field, value in params.items():
            prop = schema.get("properties",{}).get(field,{})
            data[field] = decode(value) if prop.get("type") in {"integer","object","boolean","array","number"} else value
    protect(data)
    if template == "/iam/commands":
        require(isinstance(data,dict) and data.keys() <= {"action","data","revision"}
                and isinstance(data.get("action"),str) and isinstance(data.get("data"),dict),
                "В body нужны action и data.")
        action = data["action"]
        require(action in op.get("x-agent-actions",{}) and (iam.is_admin(actor) or action in iam.delegation(actor)),
                "Эта команда IAM недоступна помощнику.",403)
    else:
        if schema.get("type") == "object":
            require(isinstance(data,dict),"Нужен объект JSON.")
        if isinstance(data,dict):
            missing = set(schema.get("required",())) - data.keys()
            require(not missing, "Заполните поля "+", ".join(sorted(missing)))
            if schema.get("properties") and not schema.get("additionalProperties"):
                require(data.keys() <= schema["properties"].keys(),"Сверьте поля body через schema.")
    call["body"] = data
    return call


def matched_path(routes, scope):
    for route in routes:
        if route.matches(scope)[0] != Match.FULL:
            continue
        child = getattr(route, "original_router", None)
        if child is not None:
            return matched_path(child.routes, scope)
        return getattr(route, "path", None)
    return None


async def dispatch(s, request, actor, call, ticket=""):
    # The route matched after substitution must be the one we reviewed, even for catch-all paths.
    async def local(scope, receive, send):
        require(matched_path(request.app.routes,scope.copy()) == PREFIX + call["template"],
                "Несовпадение маршрута API.",403)
        await request.app(scope, receive, send)

    headers = {"origin":base_url(), "x-portal-actor":actor.id}
    cookies = {}
    if request.headers.get("x-mini-session"):
        headers["x-mini-session"] = request.headers["x-mini-session"]
    else:
        cookies["portal_session"] = request.cookies["portal_session"]
    payload = {}
    if "body" in call:
        payload["json"] = call["body"]
    if ticket:
        headers["idempotency-key"] = "agent-" + ticket
        if call["template"] == "/iam/commands":
            payload["json"] = {**call["body"],"key":ticket}
    with join_request(s):
        async with AsyncClient(transport=ASGITransport(app=local), base_url="http://portal.local",
                               trust_env=False, cookies=cookies, follow_redirects=False) as client:
            response = await client.request(call["method"], PREFIX + call["path"], params=call["query"],
                                            headers=headers, **payload)
    if not response.is_success:
        detail = "Сверьте параметры с описанием операции."
        if response.headers.get("content-type","").startswith("application/json"):
            item = response.json().get("detail")
            if isinstance(item,str):
                detail = item[:300]
        if response.status_code in {401,403,409}:
            raise Problem(response.status_code, call["method"]+" "+call["template"]+" · "+detail)
        raise Problem(422,call["method"]+" "+call["template"]+" · "+detail)
    if response.status_code == 204:
        return 204, {}
    require(response.headers.get("content-type","").startswith("application/json"),
            "Этот результат открывается в интерфейсе портала.")
    return response.status_code, response.json()


def clean(value, depth=0):
    if depth > 12:
        return None
    if isinstance(value,dict):
        return {k:clean(v,depth+1) for k,v in value.items() if not SENSITIVE.search(k)
                and k not in {"now","server_time","csrf","observed","services","binding","publicKey","source_code"}}
    if isinstance(value,list):
        return [clean(x,depth+1) for x in value]
    if isinstance(value,str):
        return value[:3000]
    return value


def read(s, request, actor, key, args):
    actions = catalog(request.app, actor, False)
    call = prepare(request.app, actor, actions, key, args)
    require(is_read(call["method"],actions[key]),"Требуется подтверждение",403)
    _, data = asyncio.run(dispatch(s,request,actor,call))
    selection = call["select"].split(",") if call.get("select") else []
    if call["template"] == "/iam":
        fields = {"groups","roles","people","collections","applications","revision","assignable"}
        require(set(selection) <= fields, "Сверьте доступные поля IAM через schema.")
        selection = selection or ["revision","roles","groups"]
    if call["template"] == "/me":
        fields = {"id","name","iam_admin","iam_access","groups","permissions","directions","actions",
                  "wiki","resources","config","task_directions","buildings","registries","reply_directions",
                  "decision_directions","decisions","portal_roles"}
        data = {k:v for k,v in data.items() if k in fields}
    if selection:
        def selected(row):
            return {k:row[k] for k in selection if k in row}
        if isinstance(data,dict):
            data = selected(data)
        elif isinstance(data,list):
            data = [selected(row) for row in data if isinstance(row,dict)]
    content = pack(clean(data))
    start = call.get("offset",0)
    end = start + 8500
    view = {"операция":key, "данные API":content[start:end]}
    if end < len(content):
        view["продолжение"] = "Для следующей части повтори вызов с page_offset="+str(end)
    query = {"action":key,"args":args}
    ref = {"kind":"api","id":digest(pack(query)),"version":digest(pack(view)),"call":query}
    return view, ref


def verify(s, request, actor, ref):
    query = ref["call"]
    _, current = read(s,request,actor,query["action"],query["args"])
    require(current["version"] == ref["version"],"Результат API изменился. Обновите выборку.",409)


def plan(s, request, actor, body):
    require(not body.bindings, "Для OpenAPI используйте идентификаторы из ответа GET.")
    actions = catalog(request.app,actor,True)
    call = prepare(request.app,actor,actions,body.action,body.data)
    require(not is_read(call["method"],actions[body.action]),"Чтение не требует подтверждения.")
    data = call.get("body")
    label = actions[body.action].get("summary",body.action)
    if call["template"].startswith("/commands/") and isinstance(data,dict):
        command = call["template"][10:]
        commands.check_payload(actor,command,data)
        versioned = payload_schema(request.app, actions[body.action]).get("properties",{})
        if data.get("id") and "version" in versioned:
            require(isinstance(data["id"],str), "Уточните идентификатор записи.")
            row = readable(s,actor,data["id"])
            require(data.get("version",row["version"]) == row["version"],
                    "Карточка изменилась. Повторите поиск.",409)
            data["version"] = row["version"]
    group_lines = []
    items = [call]
    if call["template"] == "/iam/commands":
        state = iam.load(s)
        require(state,"IAM не настроен",503)
        require(data.get("revision",state["revision"])==state["revision"],"Состав IAM изменился.",409)
        data["revision"] = state["revision"]
        if not iam.is_admin(actor):
            iam.check_delegated(state, iam.delegation(actor), data["action"], data["data"])
        label = "IAM · "+data["action"]
        if data["action"] == "group.rename":
            _, label = iam.rename_plan(state["desired"]["groups"], data["data"])
            group_lines = [label, "ID группы · " + data["data"]["id"]]
        if data["action"] == "groups.create":
            require(data["data"].keys() == {"entries"}, "Передайте список entries.")
            groups = iam.group_plan(state, data["data"]["entries"], registry.catalog(s))
            group_lines = groups["lines"]
            items = groups["items"]
            label = groups["label"]
    lines = [call["method"]+" "+PREFIX+call["path"]]
    if call["query"]:
        lines.append("Параметры · "+pack(call["query"]))
    if group_lines:
        lines.extend(group_lines)
        lines.append("Ревизия · "+str(data["revision"]))
    elif isinstance(data,dict):
        lines.extend(k+" · "+pack(v) for k,v in data.items())
    elif "body" in call:
        lines.append(pack(data))
    return {"op":body.action, "label":label, "lines":lines, "items":items, "api_call":call,
            "schema":digest(pack(actions[body.action]))}


def execute(s, request, actor, proposed, ticket):
    status, data = asyncio.run(dispatch(s, request, actor, proposed["api_call"], ticket))
    receipt = {"state":"queued" if status == 202 else "done", "operation":proposed["op"], "results":[]}
    if proposed["api_call"]["template"] == "/iam/commands" and proposed["api_call"]["body"]["action"] == "groups.create":
        receipt["group_count"] = len(proposed["items"])
    if isinstance(data,dict):
        if isinstance(data.get("revision"),int):
            receipt["revision"] = data["revision"]
        if isinstance(data.get("kind"),str) and data["kind"] in commands.KINDS and isinstance(data.get("id"),str):
            receipt["results"].append({"kind":data["kind"],"id":data["id"],"title":str(data.get("title",""))[:200]})
    return receipt
