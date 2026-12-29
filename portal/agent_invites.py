"""Bind invitation drafts to table cells and to the signed-in person's IAM choices."""
import re

from . import agent_tables as tables, agent_tools as tools, iam
from .db import require, transaction


HELP = (
    "Приглашения IAM из таблицы. column.email — буква столбца почты. "
    "При необходимости укажи sheet. " + tables.FILTER +
    "Если номера строк не заданы, rows=all. При отсутствии условия filter и equals пустые. "
    "Не переписывай адреса. Портал сам сверит адреса с участниками и приглашениями, покажет реальные "
    "группы и запросит согласие. Не ищи участников в задачах и не запрашивай группу через ask."
)


def direct_request(text):
    """Narrow the planner only for a positive invitation command in the user's own text."""
    return bool(re.match(r"^(?:поручение[\s.:—-]+)?(?:пожалуйста[,\s]+)?"
                         r"(?:пригласи(?:те)?|(?:разошли|отправь)(?:те)?\s+приглашения|invite)\b",
                         text.strip(), re.I)) and not iam.EMAIL.search(text)


def address(value):
    value = value.strip().lower()
    return value if len(value) <= 254 and iam.EMAIL.fullmatch(value) else ""


def recipients(rows, pos, state):
    known = {account["email"].strip().lower() for key in ("desired", "published")
             for account in state[key]["people"].values()}
    seen = set()
    selected = []
    counts = dict(total=len(rows), empty=0, invalid=0, duplicate=0, known=0)
    for _, row in rows:
        cell = row[pos].strip()
        email = address(cell)
        if not email:
            counts["invalid" if cell else "empty"] += 1
        elif email in seen:
            counts["duplicate"] += 1
        elif email in known:
            counts["known"] += 1
        else:
            selected.append(email)
        if email:
            seen.add(email)
    return selected, counts


def prepare(request, user, caps, sheets, work, goal, args, group=""):
    """A draft has no authority. The preview and decision both recheck grants and revision."""
    base = tables.choose_source(sheets, work, args)
    require(base, "Выберите таблицу для приглашений.")
    args = dict(args)
    if args.get("source") == "result":
        args["source"] = work.artifact["ref"]
    require(args.keys() <= tables.RANGE | {"column.email", "source", "filter", "equals"},
            "Для отбора нужны отдельные поля filter (буква столбца) и equals (значение). Адреса задайте через column.email.")

    def choose(field, choices, prompt):
        work.pending = {"tool": "invite", "goal": goal, "field": field, "args": args,
                        "choices": choices, "question": prompt, "options": list(choices.values())}
        return {"state": "clarify", "answer": prompt, "options": list(choices.values())}

    if len(base) > 1 and not args.get("sheet"):
        return choose("sheet", {str(i): f"{i} · {s['name']}" for i, s in enumerate(base, 1)},
                      "На каком листе находятся получатели?")
    sheet = base[tables.index(args.get("sheet", "1"), len(base), "Лист")]
    if "first" not in args and any(address(cell) for cell in sheet["rows"][0]):
        args["first"] = "1"
    if "equals" in args and (address(args["equals"]) or args["equals"] == "[email]"):
        require(args["equals"].casefold() in goal.casefold(), "Какое условие отбора использовать для адресов?")
    header, rows = tables.filtered_area(base, args)
    if not rows and ("first" in args or "last" in args):
        require(False, "В указанном диапазоне нет совпадений. Сверьте номера строк с поручением. "
                "Для отбора по всему листу используйте rows=all.")
    require(rows, "По выбранному условию нет строк. Уточните отбор.")
    candidates = [i for i in range(len(header)) if any(address(row[i]) for _, row in rows)]
    if not candidates:
        # A predicted range can accidentally contain only the column headings.
        # Ask the planner to recheck its selection, never widen it silently.
        if ("first" in args or "last" in args) and any(address(v) for row in sheet["rows"] for v in row):
            require(False, "В выбранных строках нет адресов, в других строках они есть. "
                    "Проверьте диапазон. Для всего листа используйте rows=all.")
        return {"state": "recipients", "answer": "В выбранных строках нет целых адресов электронной почты. "
                "Проверьте лист и формат ячеек."}
    if not args.get("column.email") and len(candidates) > 1:
        choices = {tables.LETTERS[i]: f"{tables.LETTERS[i]} · {header[i][:90]}" for i in candidates}
        return choose("column.email", choices, "В нескольких столбцах есть адреса. Какой взять для приглашений?")
    pos = tables.column(args["column.email"], header) if args.get("column.email") else candidates[0]
    require(pos in candidates, "В выбранном столбце нет адресов. Укажите столбец с электронной почтой.")
    args["column.email"] = tables.LETTERS[pos]
    with transaction() as session:
        actor = tools.principal(session, request, "invite", force=True)
        require(actor.id == user and tools.turn_grants(actor) == caps, "Доступ изменился", 409)
        state, choices = tools.invite_choices(session, actor)
        emails, counts = recipients(rows, pos, state)
    summary = (f"Проверено строк · {counts['total']}. Новых адресов · {len(emails)}. "
               f"Уже в IAM · {counts['known']}, повторов · {counts['duplicate']}, "
               f"без почты · {counts['empty']}, с ошибкой · {counts['invalid']}.")
    if not emails:
        return {"state": "recipients", "counts": counts, "answer": summary}
    if len(emails) > 100:
        return {"state": "clarify", "counts": counts, "answer": summary +
                " За один раз можно пригласить 100 человек. Какие строки взять?"}
    if not choices:
        return {"state": "recipients", "answer": "В IAM нет доступных вам групп для приглашения."}
    # Only an explicit user selection can preselect a group. Do not guess a group from the table.
    picked = [k for k, name in choices.items() if name.casefold() == group.casefold()]
    if len(picked) != 1:
        picked = []
    if picked:
        summary += " Группа выбрана в карточке."
    else:
        if group:
            summary += " Среди доступных групп нет такого точного названия."
        summary += " Отметьте группы ниже или напишите точное название одной группы."
    work.pending = {"tool": "invite", "field": "group", "args": args, "goal": goal,
                    "choices": choices, "revision": state["revision"], "picked":picked}
    return {"state": "invite", "emails": emails, "counts": counts, "groups": picked,
            "revision": state["revision"], "column": args["column.email"], "answer": summary}


def resume(request, user, caps, sheets, work, pending, reply):
    """Resolve an actual choice against the original source, never a generated list of addresses."""
    text = reply.strip(" \n«»\"")
    field = pending["field"]
    args = pending["args"].copy()
    group = ""
    if text.casefold() in {"отмена", "отмени", "отменить", "стоп"}:
        return {"state": "recipients", "answer": "Подготовка приглашений отменена."}
    if field == "group":
        names = {n.casefold() for n in pending["choices"].values()}
        group = text if text.casefold() in names else re.sub(
            r"^(?:в\s+)?групп[ау]\s+", "", text, flags=re.I).strip(" «»\"")
        if group.casefold() not in names and group == text:
            if len(text.split()) > 1 or any(c in text for c in "?!.") or direct_request(text):
                return None
    else:
        matches = [key for key, label in pending["choices"].items()
                   if text.casefold() in (label.casefold(), key.casefold())]
        if len(matches) != 1:
            return None
        args[field] = matches[0]
    result = prepare(request, user, caps, sheets, work, pending["goal"], args, group)
    if field == "group" and result.get("state") == "invite" and result["revision"] != pending["revision"]:
        result["groups"] = []
        result["answer"] = "Список IAM изменился. Проверьте получателей и выберите группы заново."
    return result
