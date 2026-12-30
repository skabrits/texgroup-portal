"""Bind a sheet to live session OpenAPI operations. Model output never contains calls or tickets."""
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import agent_api, agent_commands, agent_links, agent_tables as tables, api_selection, approval, commands, iam
from .db import Problem, digest, pack, require, transaction

RANGE = tables.RANGE | {"source", "filter", "equals"}
MAX_ROWS = 200
MAX_READS = 20
MAX_OPERATIONS = 6


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid")
    number: int = Field(ge=1, le=100000)
    args: dict[str, str] = Field(max_length=30)


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: Literal["batch"]
    action: str = Field(min_length=1, max_length=180)
    rows: list[Row] = Field(min_length=1, max_length=MAX_ROWS)


def resolved(app, schema):
    schema = agent_api.shape(app, schema)
    variants = [v for v in schema.get("anyOf", []) if v.get("type") != "null"]
    if len(variants) == 1:
        schema = agent_api.shape(app, variants[0])
    if isinstance(schema.get("type"), list):
        kinds = [kind for kind in schema["type"] if kind != "null"]
        schema = {**schema, "type":kinds[0] if len(kinds) == 1 else "json"}
    return schema


def contract(app, op):
    """Return the paths a model can bind, retaining types and required flags for validation."""
    fields, required = {}, []

    def visit(name, prop, mandatory, depth=0):
        schema = resolved(app, prop)
        children = schema.get("properties")
        if children and depth < 3 and len(children) <= 40 and not name.startswith(("path.", "query.")):
            for key, child in children.items():
                visit(name + "." + key, child, mandatory and key in schema.get("required", ()), depth+1)
        else:
            fields[name] = schema
            if mandatory:
                required.append(name)

    for param in op.get("parameters", []):
        if param["in"] in {"query", "path"}:
            visit(param["in"]+"."+param["name"], param.get("schema", {}), param.get("required"))
    if "requestBody" in op:
        body = resolved(app, agent_api.payload_schema(app, op))
        props = body.get("properties", {})
        if props and "body" not in props:
            for name, prop in props.items():
                visit(name, prop, name in body.get("required", ()))
        elif body.get("type") == "object" and body.get("additionalProperties") and not props:
            fields["*"] = {"type":"json", "description":"Имена полей из описания операции"}
        else:
            fields["body"] = body
            required.append("body")
    return fields, required


def operations(app, actor, write):
    """A single HTTP route can expose multiple actions with different data keys."""
    actions = agent_api.catalog(app, actor, write)
    result = {}
    for key, op in actions.items():
        variants = op.get("x-agent-actions")
        if not variants:
            result[key] = op
            continue
        projection = op.get("x-agent-table", {})
        for action, fields in variants.items():
            if not iam.is_admin(actor) and action not in iam.delegation(actor):
                continue
            if action == projection.get("action") and iam.is_admin(actor):
                result[key] = op
                continue
            # Use the same field set as the API. The portal supplies the revision and event key.
            name = key + "#" + action
            schema = {"type":"object", "properties":{field:{"type":"json"} for field in fields}}
            result[name] = {"summary":action + " · " + agent_api.IAM_DATA.get(action, ", ".join(fields)),
                            "requestBody":{"content":{"application/json":{"schema":schema}}}}
    return result


def suggestions(app, actor, write, question):
    """Show the coordinator a few relevant capabilities, keeping routes and schemas with the worker."""
    question = question.strip()[:600]
    topics = api_selection.keywords(question) - {
        "созд", "доба", "изме", "выда", "пров", "пока", "табл", "файл", "стро", "данн",
    }
    if not topics:
        return []
    actions = operations(app, actor, write)
    matches = api_selection.shortlist(actor, actions, question, for_rows=True)
    titles = []
    for key, _ in matches.options:
        op = actions[key]
        label = op.get("x-agent-table", {}).get("summary") or api_selection.label_for(key, op)
        hits = topics & api_selection.keywords(label)
        if hits:
            titles.append(label[:120])
            topics -= hits
        if not topics or len(titles) == 4:
            break
    return titles


def options(app, actor, write, goals, selected="", sheets=()):
    actions = operations(app, actor, write)
    candidates = {}
    for raw in (selected, *goals):
        key = agent_api.canonical(actions, raw)
        if key:
            candidates[key] = actions[key].get("summary", key)
    # Interleave top matches so one common noun cannot crowd out the other goals.
    shortlists = [api_selection.shortlist(actor, actions, goal[:600], for_rows=True).options for goal in goals]
    for rank in range(api_selection.MAX_CANDIDATES):
        for matches in shortlists:
            if rank < len(matches):
                key, label = matches[rank]
                candidates[key] = label
    relations = agent_links.available(actor, actions)
    references = {}
    result = {}
    for key, label in candidates.items():
        op = actions[key]
        fields, required = contract(app, op)
        if not fields:
            continue
        names = {}
        for name, schema in fields.items():
            kind = schema.get("type", "json")
            hint = schema.get("enum") or schema.get("description", "")
            if not agent_api.SENSITIVE.search(name):
                names[name] = kind + (" " + str(hint)[:110] if hint else "")
        if not names or not set(required) <= names.keys():
            continue
        projection = op.get("x-agent-table", {})
        if projection.get("relation") in relations:
            # Optional additive view on top of a replacement API, selected from its metadata.
            names = projection["fields"]
            required = [projection["person"], projection["relation"]]
            references[key] = tuple(required)
            label = projection["summary"]
        result[key] = {"описание":label[:200], "поля":names, "обязательны":required}
        if len(result) >= api_selection.MAX_CANDIDATES:
            break
    if references and len(sheets) == 1:
        with transaction(threaded=True) as s:
            kinds = {kind for _, kind in references.values()}
            hits = agent_links.column_evidence(s, actor, kinds, sheets[0])
        for key, (person, kind) in references.items():
            result[key]["совпадения по примерам"] = {person:hits["person"], kind:hits[kind]}
    registries = sorted(kind for kind in commands.KINDS if "GET /"+kind in actions)
    return result, registries


def check_columns(contracts, recipes):
    """Give binding feedback once, before asking the user to resolve individual cells."""
    for recipe in recipes:
        if recipe.get("source", "file") != "file" or not isinstance(recipe.get("columns"), dict):
            continue
        hints = contracts[recipe["action"]].get("совпадения по примерам", {})
        for field, letters in hints.items():
            raw = recipe["columns"].get(field, "")
            if not isinstance(raw, str) or raw.startswith("=") or not letters:
                continue
            chosen = set(re.split(r"[,;\s]+", raw.strip().upper()))
            if len(chosen) > 1 and chosen - set(letters):
                raise Problem(422, f"Для {field} найдены совпадения в {', '.join(letters)}. "
                              "Проверь остальные столбцы. Перечисляй несколько букв только для связанных данных.")


def typed(app, value, schema, field):
    kind = schema.get("type")
    if kind == "boolean":
        boolean = {"да":True, "нет":False, "true":True, "false":False, "1":True, "0":False}
        require(value.casefold() in boolean, f"{field} · укажите да или нет.")
        result = boolean[value.casefold()]
    elif kind == "array":
        items = resolved(app, schema.get("items", {}))
        if value.startswith("["):
            result = agent_api.decode(value)
            require(isinstance(result, list), f"{field} · нужен список.")
        else:
            result = [typed(app, v.strip(), items, field) for v in re.split("[,;]", value) if v.strip()]
    elif kind == "integer" and re.fullmatch(r"[-+]?[0-9]{1,100}",value):
        result = int(value)
    elif kind in {"integer", "number", "object"}:
        result = agent_api.decode(value)
        valid = {"integer": (int,), "number": (int, float), "object": (dict,)}
        require(type(result) in valid[kind], f"{field} · ожидается {kind}.")
    elif kind == "json" and (value.startswith(("[","{")) or value in {"true","false","null"}):
        result = agent_api.decode(value)
    elif kind is None and field == "body":
        result = agent_api.decode(value)
    else:
        result = value
    if "enum" in schema:
        require(result in schema["enum"], f"{field} · укажите значение из списка.")
    return result


class NeedRecord(Exception):
    def __init__(self, key, question, options):
        super().__init__(question)
        self.key = key
        self.options = options


class Records:
    """Index only registers the actor can read. Resolve corrections against fresh data each turn."""
    def __init__(self, s, actor, actions, corrections, issue, reply):
        self.s, self.actor, self.actions = s, actor, actions
        self.corrections, self.issue, self.reply = corrections, issue, reply
        self.cache = {}

    def resolve(self, kind, raw, number):
        from .main import retrieve_list
        require(kind in commands.KINDS and "GET /"+kind in self.actions, "Выберите доступный реестр для поиска.")
        if kind not in self.cache:
            rows = retrieve_list(self.s, self.actor, kind, None)
            labels = {str(r["id"]):str(r.get("title") or "")[:90] for r in rows if r.get("id")}
            index = agent_links.index({k:(k,v,f"{v} · {k}") for k,v in labels.items()})
            self.cache[kind] = labels, index
        labels, index = self.cache[kind]
        text = agent_links.norm(raw)
        key = pack(["registry", kind, text])
        if key in self.corrections:
            chosen = self.corrections[key]
            require(chosen in labels, "Выбранная запись стала недоступна.",409)
            return chosen
        matches = index.get(text, set())
        if len(matches) == 1:
            return next(iter(matches))
        if key == self.issue and self.reply:
            selected = index.get(agent_links.norm(self.reply), set())
            if len(selected) == 1:
                self.corrections[key] = next(iter(selected))
                return self.corrections[key]
            raise agent_links.ClarifyValue(key, [(key,raw)], labels, index, self.reply, allow_skip=False)
        candidates = sorted(matches) if matches else [k for k,v in labels.items() if text in agent_links.norm(v)]
        question = (f"Строка {number}. Какую запись выбрать для «{raw[:80]}»? "
                    "Укажите точное название или идентификатор для всех таких значений в этом реестре.")
        raise NeedRecord(key, question, [f"{labels[k]} · {k}" for k in candidates[:5]])


def bind(app, op, mapping, header, rows, records, variant=""):
    fields, required = contract(app, op)
    if "*" in fields:
        for field in mapping.keys() - fields.keys():
            require(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]{0,79}",field) and field != "body",
                    "Используйте имена полей JSON из описания операции.")
            fields[field] = fields["*"]
        fields.pop("*")
    require(mapping.keys() <= fields.keys(), "Сверьте названия полей операции.")
    require(set(required) <= mapping.keys(), "Заполните поля " + ", ".join(sorted(set(required)-mapping.keys())))
    sources = {}
    directories = {}
    for field, ref in mapping.items():
        if not ref.startswith("="):
            letter, sep, kind = ref.partition("@")
            sources[field] = tables.column(letter, header)
            if sep:
                directories[field] = kind
    require(sources, "Какие значения брать из строк таблицы?")
    for number, row in rows:
        args, body = {}, {}
        try:
            for field, ref in mapping.items():
                raw = row[sources[field]].strip() if field in sources else ref[1:]
                if not raw:
                    require(field not in required and field in sources, f"Пустое поле {field}.")
                    continue
                if field in directories:
                    raw = records.resolve(directories[field], raw, number)
                value = typed(app, raw, fields[field], field)
                if field.startswith(("query.", "path.")):
                    require(not isinstance(value, (dict, list)), f"{field} · нужен один параметр.")
                    args[field] = value if isinstance(value, str) else pack(value)
                elif field == "body":
                    body = value
                else:
                    target = body
                    *path, leaf = field.split(".")
                    for part in path:
                        target = target.setdefault(part, {})
                    target[leaf] = value
            if "requestBody" in op:
                if variant:
                    body = {"action":variant, "data":body}
                args["body"] = pack(body)
            require(len(args) <= 30, "В строке слишком много параметров.")
            yield Row(number=number, args=args)
        except Problem as exc:
            raise Problem(exc.status, f"Строка {number}. {exc.message}") from exc


def plan(s, request, actor, batch):
    """Rebuild through single-call checks on draft, preview and approval."""
    calls, items, lines, scopes = [], [], [], set()
    for row in batch.rows:
        command = agent_commands.Command(tool="command", action=batch.action, data=row.args, bindings={})
        try:
            one = agent_api.plan(s, request, actor, command)
            require(one["items"], "Нет изменений.")
            scopes.add(approval.scope(s, actor, "command", one))
        except Problem as exc:
            raise Problem(exc.status, f"Строка {row.number}. {exc.message}") from exc
        calls.append({"number":row.number, "api_call":one["api_call"]})
        items.extend(one["items"])
        lines.append(f"Стр. {row.number} · " + " · ".join(one["lines"]))
    require(len(items) <= MAX_ROWS, f"Разделите операцию на части до {MAX_ROWS} изменений.")
    return {"op":batch.action, "label":batch.action + f" · строк {len(calls)}", "items":items,
            "schema":one["schema"], "calls":calls, "lines":lines,
            "auto_scope":next(iter(scopes)) if len(scopes) == 1 else None}


def execute(s, request, actor, proposed, ticket):
    """All rows join the approval transaction. A failed row rolls back its predecessors."""
    receipt = {"operation":proposed["op"], "state":"done", "results":[], "row_count":len(proposed["calls"])}
    for index, info in enumerate(proposed["calls"]):
        call = info["api_call"]
        if call["template"] == "/iam/commands" and index:
            require("revision" in receipt, "Центр доступа не вернул новую ревизию.", 409)
            call["body"]["revision"] = receipt["revision"]
        try:
            part = agent_api.execute(s, request, actor, {**proposed, "api_call":call},
                                     digest(f"{ticket}:row:{index}")[:32])
        except Problem as exc:
            raise Problem(exc.status, f"Строка {info['number']}. {exc.message}") from exc
        if part["state"] == "queued":
            receipt["state"] = "queued"
        if "revision" in part:
            receipt["revision"] = part["revision"]
        receipt["results"].extend(part["results"])
    return receipt


def prepare(s, request, actor, write, sheets, work, goal, recipes, pending=None, reply=""):
    actions = operations(request.app, actor, write)
    allowed = agent_links.available(actor, actions)
    require(0 < len(recipes) <= MAX_OPERATIONS, "Уточните набор операций для таблицы.")
    require(len({pack(r) for r in recipes}) == len(recipes), "Одна и та же операция указана дважды.")
    corrections = dict(work.resolutions) if work.row_recipes == recipes else {}
    if pending:
        corrections.update(pending.get("corrections", {}))
    cards, details, reads = [], [], []
    accepted = []
    records = Records(s, actor, actions, corrections, pending.get("issue") if pending else None, reply)
    for i, recipe in enumerate(recipes):
        require(isinstance(recipe, dict) and recipe.keys() <= RANGE | {"action", "columns"},
                "Уточните диапазон строк и столбцы.")
        action, mapping = recipe.get("action"), recipe.get("columns")
        require(isinstance(action, str) and action in actions, "Операция недоступна.", 403)
        require(isinstance(mapping, dict) and mapping and all(isinstance(v,str) and v for v in mapping.values()),
                "Какие столбцы использовать?")
        area = {k:v for k,v in recipe.items() if k in RANGE and v}
        require(all(isinstance(v,str) for v in area.values()), "Проверьте диапазон.")
        op = actions[action]
        projection = op.get("x-agent-table", {})
        relation = projection.get("relation")
        if relation in allowed:
            require(mapping.keys() <= projection["fields"].keys() and relation in mapping and
                    projection["person"] in mapping, "Сопоставьте человека и ресурс из таблицы.")
            args = {**area, "person":mapping[projection["person"]], relation:mapping[relation]}
            for field in ("starts","ends"):
                if field in mapping:
                    args[field] = mapping[field].removeprefix("=")
            saved = {"corrections":corrections}
            if pending and i == pending.get("index"):
                saved["issue"] = pending["issue"]
                if pending.get("apply_to"):
                    saved["apply_to"] = pending["apply_to"]
            result = agent_links.prepare(s, actor, {relation:allowed[relation]}, sheets, work, goal, args,
                                         saved, reply if "issue" in saved else "")
            work.resolutions = corrections
            accepted.extend(result.get("resolved", []))
            if result["state"] == "clarify":
                work.pending.update(tool="batch", recipes=recipes, index=i)
                if accepted:
                    result["resolved"] = accepted
                return result
            if result["state"] == "proposal":
                cards.append(result)
            details.append(result["answer"])
            continue
        header, data = tables.filtered_area(tables.choose_source(sheets, work, area), area)
        require(data, "Какие строки выбрать? По условию отбора совпадений нет.")
        require(len(data) <= MAX_ROWS, f"Выберите до {MAX_ROWS} строк за один раз.")
        route, _, variant = action.partition("#")
        try:
            rows = list(bind(request.app, op, mapping, header, data, records, variant))
        except NeedRecord as issue:
            work.resolutions = corrections
            work.pending = {"tool":"batch", "goal":goal, "recipes":recipes, "index":i,
                            "issue":issue.key, "corrections":corrections,
                            "question":str(issue), "options":issue.options}
            return {"state":"clarify", "answer":str(issue), "options":issue.options, "resolved":accepted}
        if agent_api.is_read(route.split()[0], op):
            require(len(reads)+len(rows) <= MAX_READS, f"Выберите до {MAX_READS} запросов чтения.")
            reads.extend((route, row) for row in rows)
        else:
            spec = Batch(tool="batch", action=route, rows=rows)
            proposed = plan(s, request, actor, spec)
            cards.append({"spec":spec.model_dump(), "title":proposed["label"], "controls":[]})
        details.append(f"{action} · строк {len(rows)} · " + ", ".join(f"{k} ← {v}" for k,v in mapping.items()))
    if reads:
        require(not cards, "Сначала запросите данные и проверьте результат, затем подготовьте изменения.")
        output, refs = [["Строка", "Операция", "Ответ JSON"]], []
        for action, row in reads:
            view, ref = agent_api.read(s, request, actor, action, row.args)
            require("продолжение" not in view, f"Строка {row.number}. Уточните выборку, ответ слишком велик.")
            output.append([str(row.number), action, view["данные API"]])
            refs.append(ref)
        work.publish({"name":"openapi.csv","rows":output})
        work.references.extend(refs)
    work.resolutions = corrections
    work.row_recipes = recipes
    result = {"state":"proposal", **cards[0], "additional":cards[1:]} if cards else {"state":"review"}
    result["answer"] = "\n".join(details)
    if accepted:
        result["resolved"] = accepted
    return result
