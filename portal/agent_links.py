"""Bind table columns to additive person-to-resource relations. IDs never come from the model."""
import re
from collections import defaultdict
from difflib import get_close_matches
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from . import agent_api, agent_commands, agent_tables as tables, iam, inventory_csv, participants, room_keys
from .db import Problem, digest, pack, require

LABELS = {"groups": "Группы IAM", "rooms": "Ключи помещений"}
Id = Annotated[str, Field(min_length=1, max_length=100)]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person: Id
    target: Id
    row: int = Field(ge=1, le=100000)
    starts: str = Field(default="", max_length=10)
    ends: str = Field(default="", max_length=10)


class Batch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: Literal["links"]
    relation: Literal["groups", "rooms"]
    entries: list[Entry] = Field(min_length=1, max_length=500)


def available(actor, actions):
    options = {}
    if iam.is_admin(actor) and "membership" in actions.get("POST /iam/commands", {}).get("x-agent-actions", {}):
        options["groups"] = LABELS["groups"]
    if actor.key_manager and "POST /room-keys/grant" in actions:
        options["rooms"] = LABELS["rooms"]
    return options


def norm(text):
    return " ".join(text.casefold().split())


def directories(s, actor, relations):
    """Use the current personal pickers. Only IAM admins may match participants by private email."""
    state = iam.admin_state(s, actor) if iam.is_admin(actor) else None
    people = participants.directory(s)
    names = participants.labels(people)
    identities = {}
    labels = {}
    for pid, person in people.items():
        member = person.member_id or pid
        account = state["desired"]["people"].get(member) if state else None
        email = account["email"] if account and account["enabled"] else ""
        labels[pid] = f"{names[pid]} · {email}" if email else names[pid]
        identities[pid] = (person.name, names[pid], email, labels[pid])
    resources = {}
    rooms = {}
    if "groups" in relations:
        require(state, "Справочник IAM ещё не настроен.", 409)
        resources["groups"] = {k:g["name"] for k,g in state["desired"]["groups"].items()}
    if "rooms" in relations:
        rooms = room_keys.rooms_for(s, actor)
        resources["rooms"] = {k:" · ".join(filter(None, [r["title"], r.get("building")]))
                              for k,r in rooms.items()}
    return state, people, identities, labels, resources, rooms


def index(entries):
    by_text = defaultdict(set)
    for key, variants in entries.items():
        for value in variants:
            if value:
                by_text[norm(value)].add(key)
    return by_text


class ClarifyValue(Exception):
    """One unresolved directory binding, scoped to one type and the user's current permissions."""
    def __init__(self, issue, sources, labels, lookup, reply, allow_skip=True):
        super().__init__("Уточните соответствие.")
        self.issue = issue
        self.sources = dict(sources[:40])
        self.choices = {}
        self.labels = labels
        self.allow_skip = allow_skip
        text = norm(reply)
        for term, keys in lookup.items():
            if (len(keys) == 1 and term and re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text)):
                key = next(iter(keys))
                self.choices[key] = labels[key]
                if len(self.choices) >= 12:
                    break
        if allow_skip and re.search(r"\b(?:пропуст\w+|пропуска\w+|игнорир\w+|исключ\w+)\b", text):
            self.choices[""] = "Пропустить"

    def context(self, pending):
        return {"поручение":pending["goal"][:1200], "вопрос":pending["question"],
                "значения":{f"s{i}":raw[:180] for i,raw in enumerate(self.sources.values(),1)},
                "варианты":{f"v{i}":raw[:200] for i,raw in enumerate(self.choices.values(),1)}}

    def resolve(self, decision):
        args = decision.args()
        sources = {f"s{i}":k for i,k in enumerate(self.sources,1)}
        labels = {f"v{i}":k for i,k in enumerate(self.choices,1)}
        if (not args or "s1" not in args or not args.keys() <= sources.keys()
                or not set(args.values()) <= labels.keys()):
            return {}
        return {sources[k]:labels[v] for k,v in args.items()}


def recipient(reply, lookup):
    """A copied contact can include a display name, provider and one explicit address."""
    addresses = re.findall(r"[\w.+%-]+@[\w.-]+\.[\w-]+", reply.casefold())
    if len(addresses) == 1 and not re.search(r"\?|(?:^|\s)(?:не|или|вместо|кроме|исключи|пропусти)\b", norm(reply)):
        return lookup.get(addresses[0],set())
    return set()


def date_field(value, row, number):
    if value in tables.LETTERS:
        value = row[tables.column(value, row)]
    if not value:
        return ""
    for pattern in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            pass
    raise Problem(422, f"Строка {number}. Уточните дату «{value[:40]}».")


def values(header, value, known):
    value = value.strip()
    marker = norm(value)
    if not value or marker in {"нет", "no", "false", "0", "-", "—", "✗"}:
        return []
    if header and (marker in {"да", "yes", "true", "+", "✓", "✔", "x", "х"}
                   or marker == "1" and (norm(header) in known or header.isdecimal())):
        return [header]
    if marker in known:
        return [value]
    return [v.strip() for v in re.split(r"[,;\n|]", value) if v.strip()]


def lookup_tables(s, actor, relations):
    _, _, identities, names, resources, rooms = directories(s, actor, relations)
    lookups = {"person": index(identities)}
    for rel, labels in resources.items():
        lookups[rel] = index({k:(v, rooms[k]["title"] if rel == "rooms" else v) for k,v in labels.items()})
    return lookups, {"person": names, **resources}, rooms


def candidates(kind, text, lookups, rooms):
    matches = lookups[kind].get(norm(text), set())
    if kind == "rooms" and not matches and len(text) <= 100 and re.fullmatch(inventory_csv.CLEAN, text):
        matches = {r["id"] for r in inventory_csv.room_candidates(rooms, inventory_csv.Place(title=text))}
    return matches


def column_evidence(s, actor, relations, sheet):
    """Give the mapper column letters, never a copy of a directory or a resolved identity."""
    lookups, _, rooms = lookup_tables(s, actor, relations)
    evidence = {k: [] for k in lookups}
    # Only probe examples. Actual binding still checks every requested row and asks on ambiguity.
    for letter, cells in zip(tables.LETTERS, zip(*sheet["rows"][:33])):
        header, *rows = cells
        sample = list(dict.fromkeys(v.strip() for v in rows if v.strip()))[:4]
        for kind, known in lookups.items():
            targets = sample if kind == "person" else [
                item for cell in sample for item in values(header, cell, known)[:8]]
            if any(candidates(kind, text, lookups, rooms) for text in targets):
                evidence[kind].append(letter)
    return evidence


def prepare(s, actor, allowed, sheets, work, goal, args, pending=None, reply=""):
    require(set(args) <= {"sheet", "person", "starts", "ends", "first", "last", "source",
                          "filter", "equals", *allowed}, "Выберите доступные виды назначений.")
    header, rows = tables.area(tables.choose_source(sheets, work, args), args)
    def sources(ref):
        if ref.startswith("="):
            require(ref[1:].strip(), "Укажите значение для всех строк.")
            return [ref[1:].strip()]
        return tables.columns(ref, header)

    def cell(ref, row):
        return row[ref] if isinstance(ref, int) else ref

    ref = args.get("person", "")
    person_col = sources(ref)[0] if ref.startswith("=") else tables.column(ref, header)
    relations = {k:sources(args[k]) for k in allowed if args.get(k)}
    used = [ref for cols in [[person_col], *relations.values()] for ref in cols if isinstance(ref,int)]
    require(used and relations and all(relations.values()) and len(used) == len(set(used)),
            "Какие столбцы содержат участников и назначения?")
    if args.get("filter") or args.get("equals"):
        require(args.get("filter") and args.get("equals"), "Какое условие отбора применить?")
        col = tables.column(args["filter"], header)
        rows = [(n,r) for n,r in rows if norm(r[col]) == norm(args["equals"])]
        require(rows, "По условию отбора в таблице нет строк. Уточните значение.")
    lookups, labels, rooms = lookup_tables(s, actor, relations)
    corrections = pending.setdefault("corrections", {}) if pending is not None else {}
    issues = {}
    skipped = set()

    def resolve(kind, value, number):
        key = pack([kind, norm(value)])
        if key in corrections:
            selected = corrections[key]
            if not selected:
                skipped.add(number)
                return None
            require(selected in labels[kind], "Выбранный получатель или ресурс изменился.", 409)
            return selected
        matches = candidates(kind, value, lookups, rooms)
        if len(matches) == 1:
            return next(iter(matches))
        issues.setdefault(key, (kind, value, number, matches))
        return None

    entries = defaultdict(list)
    for number, row in rows:
        targets = [(kind, v) for kind, cols in relations.items() for col in cols
                   for v in values(cell(col,header), cell(col,row), lookups[kind])]
        if not targets:
            continue
        dates = {}
        if "rooms" in relations:
            dates = {k:date_field(args.get(k, ""), row, number) for k in ("starts","ends")}
        name = cell(person_col, row)
        if not name:
            skipped.add(number)
            continue
        person = resolve("person", name, number)
        # Even rows awaiting an identity can contain aliases named in this reply.
        # Explicitly skipped rows, on the other hand, no longer need any bindings.
        if not person and number in skipped:
            continue
        for kind, name in targets:
            target = resolve(kind, name, number)
            if person and target:
                entries[kind].append(Entry(person=person, target=target, row=number, **(dates if kind == "rooms" else {})))
                require(len(entries[kind]) <= 500, "Разделите назначения на части до 500 связей.")

    if issues:
        key, (kind, value, number, matches) = next(iter(issues.items()))
        options = [labels[kind][i] for i in sorted(matches)][:5]
        same = [(k, raw) for k,(typ,raw,_,_) in issues.items() if typ == kind]
        if reply and pending and key == pending.get("issue"):
            answer = norm(reply)
            selected = lookups[kind].get(answer, set())
            if not selected and kind == "person":
                selected = recipient(reply, lookups[kind])
            if answer in {"пропустить", "пропусти"} or len(selected) == 1:
                target = "" if answer in {"пропустить", "пропусти"} else next(iter(selected))
                requested = pending.get("apply_to", [key])
                require(key in requested and set(requested) <= dict(same).keys(),
                        "Список уточнений изменился. Проверьте выбор.",409)
                corrections.update(dict.fromkeys(requested, target))
                result = prepare(s, actor, allowed, sheets, work, goal, args, {"corrections":corrections})
                label = labels[kind][target] if target else "пропуск"
                result["resolved"] = [raw[:120] + " → " + label for k,raw in same if k in requested]
                return result
            raise ClarifyValue(key, same, labels[kind], lookups[kind], reply)
        label = {"person":"участника", "groups":"группу", "rooms":"помещение"}[kind]
        question = (f"Строка {number}. Укажите {label} для «{value[:120]}». "
                    "Выберите вариант или напишите название из портала.")
        if not matches:
            options = [name for name in labels[kind].values() if norm(value) in norm(name)][:4]
            if not options:
                query = norm(value)
                if kind == "person" and iam.EMAIL.fullmatch(query):
                    # Sharing a mail provider is weak evidence. Suggest typos in the actual login.
                    login, domain = query.split("@")
                    locals_by_domain = {email.split("@")[0]:email for email in lookups[kind]
                                        if iam.EMAIL.fullmatch(email) and email.endswith("@"+domain)}
                    similar = [locals_by_domain[key] for key in get_close_matches(
                        login, locals_by_domain, n=4, cutoff=0.7)]
                else:
                    similar = get_close_matches(query, lookups[kind], n=4, cutoff=0.7)
                options = list(dict.fromkeys(labels[kind][k] for v in similar for k in sorted(lookups[kind][v])))[:4]
        if kind != "person" and not options:
            options = sorted(labels[kind].values(), key=norm)[:8]
        options.append("Пропустить")
        work.pending = {"tool":"links", "goal":goal, "question":question, "options":options,
                        "args":args, "issue":key, "corrections":corrections, "unresolved":same[:100]}
        return {"state":"clarify", "answer":question, "options":options}

    cards = []
    details = [f"Проверено строк · {len(rows)}", f"Участник · {cell(person_col,header)}"]
    if skipped:
        details.append("Пропущены строки с пустым полем или по вашему выбору · " +
                       ", ".join(map(str, sorted(skipped)))[:250])
    for kind, cols in relations.items():
        count = 0
        pairs = {(e.person, e.target) for e in entries[kind]}
        if entries[kind]:
            batch = Batch(tool="links", relation=kind, entries=entries[kind])
            proposal = plan(s, actor, allowed, batch)
            count = proposal["count"]
            if count:
                cards.append({"title":proposal["label"], "controls":[], "spec":batch.model_dump()})
        details.append(f"{LABELS[kind]} · {', '.join(cell(c,header) for c in cols)} · новых связей {count}"
                       f" · уже есть {len(pairs)-count} · повторов {len(entries[kind])-len(pairs)}")
    if not cards:
        return {"state":"review", "answer":"\n".join(details)}
    return {"state":"proposal", **cards[0], "additional":cards[1:], "answer":"\n".join(details)}


def plan(s, actor, allowed, batch):
    """Recompute every addition on preview and approval under the same transaction lock."""
    kind = batch.relation
    require(kind in allowed, "Недостаточно прав на эти назначения.", 403)
    state, people, _, names, resources, rooms = directories(s, actor, [kind])
    current = {}
    if kind == "rooms":
        current = {(g["person"], g["room"]):g for g in room_keys.grants(s,rooms,people)}
    pairs = {}
    items = []
    grouped = defaultdict(list)
    lines = []
    for entry in batch.entries:
        pid, target = s.participant_id(entry.person), entry.target
        require(pid in people and target in resources[kind], "Участник или ресурс изменился.", 409)
        key = (pid, target)
        term = (entry.starts, entry.ends)
        if key in pairs:
            require(pairs[key] == term, f"Строка {entry.row}. Для одной пары указаны разные сроки.")
            continue
        pairs[key] = term
        suffix = ""
        if kind == "groups":
            member = people[pid].member_id or pid
            account = state["desired"]["people"].get(member)
            require(account and account["enabled"], "Участник недоступен в IAM.", 409)
            if target in account["groups"]:
                continue
            grouped[member].append(target)
        else:
            grant = room_keys.Grant(people=[pid], rooms=[target], starts=entry.starts or room_keys.today(), ends=entry.ends)
            room_keys.check_term(grant)
            if key in current:
                old = current[key]
                require(room_keys.status(old, room_keys.today()) != "expired" and
                        (not entry.starts or entry.starts == old["starts"]) and
                        (not entry.ends or entry.ends == old["ends"]),
                        f"Строка {entry.row}. У {names[pid]} уже есть допуск с другим сроком. Измените его отдельно.")
                continue
            suffix = " · с " + grant.starts + (" по " + grant.ends if grant.ends else " бессрочно")
            items.append(grant.model_dump())
        lines.append(f"Стр. {entry.row} · {names[pid]} → {resources[kind][target]}{suffix}")
    for member, additions in grouped.items():
        before = state["desired"]["people"][member]["groups"]
        items.append({"id":member, "groups":sorted(set(before).union(additions))})
    return {"op":"links."+kind, "label":LABELS[kind] + f" · добавить {len(lines)}",
            "lines":lines, "items":items, "count":len(lines),
            "revision":state["revision"] if kind == "groups" else None}


def execute(s, request, actor, proposed, ticket):
    revision = proposed["revision"]
    groups = proposed["op"] == "links.groups"
    action = "POST /iam/commands" if groups else "POST /room-keys/grant"
    response = {"operation":proposed["label"], "results":[], "link_count":proposed["count"], "state":"done"}
    for i, item in enumerate(proposed["items"]):
        payload = {"action":"membership","data":item,"revision":revision} if groups else item
        command = agent_commands.Command(tool="command", action=action, data={"body":pack(payload)}, bindings={})
        plan = agent_api.plan(s, request, actor, command)
        receipt = agent_api.execute(s, request, actor, plan, digest(f"{ticket}:link:{i}")[:32])
        if groups:
            revision = receipt["revision"]
            response.update(state=receipt["state"], revision=revision)
    return response
