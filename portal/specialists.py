"""Bounded read-only assignments. The coordinator owns all portal references and proposals."""
import re
import time

from . import agent_tables as tables, planning
from .db import Problem, require

ROLES = {"clarifier":"Разбор ответа на уточнение", "api":"Подбор операции OpenAPI", "reader":"Читатель страницы", "research": "Поиск по порталу", "analyst": "Аналитик таблиц", "review": "Рецензент", "mapping": "Проверка столбцов", "bindings":"Сопоставление столбцов с OpenAPI",
         "programmer": "Программист Python"}
# Shared by the whole tree, including retries and API discovery. One inference slot.
MAX_JOBS = 12
MAX_CALLS = 32
MAX_DEPTH = 3
WORKER_STEPS = 6
REPORT = "Заверши подзадачу. В message краткий вывод с цифрами и ограничениями, fields пустой."
PROFILE = ("Проверить пустые ячейки и повторы во всех строках. sheet, first, last, columns (буквы через запятую), "
           "source=file, result или код таблицы.")

FORMAT_ERRORS = {
    "json": "Ожидается один JSON по схеме.",
    "inventory": "Проверь обязательные поля, буквы из таблицы и формат параметров импорта.",
    "key": "Ключи полей из API задаются строчными латинскими буквами, цифрами, точкой и подчёркиванием.",
    "duplicate": "У каждого поля должен быть уникальный ключ.",
    "truncated": "Ответ оборвался. Сократи значения полей.",
    "empty": "Нужен итоговый JSON.",
    "fields": "Проверь поля. fields — список пар key и value, значения только строковые.",
}


def roles(material):
    allowed = {"research": "сверить правила в вики и доступные записи"}
    if "python" in material["API"]:
        allowed["programmer"] = "написать и выполнить Python для точного расчёта или преобразования данных"
    if "вложение" in material or "рабочий CSV" in material:
        allowed["analyst"] = "формулы по столбцам, сверка данных по всем строкам"
    evidence = ("текущий черновик", "результат поиска", "рабочий CSV", "итоги специалистов", "вложение")
    if any(name in material for name in evidence):
        allowed["review"] = "независимо перепроверить данные или предложение"
    return allowed


def delegation_api(material):
    options = roles(material)
    if "schema" in material["API"]:
        options["api"] = "подобрать операцию OpenAPI по цели и вернуть её параметры"
    return ("Поручить часть задачи. Укажи role и task (точный вопрос). Для нескольких поручений "
            "можно передать пары role.1, task.1, role.2, task.2 и далее. "
            "Варианты role: " + ", ".join(k + " — " + v for k, v in options.items()) +
            ". Специалисты могут читать данные, считать и готовить CSV. Изменения в портале оформляй сам.")


def assignments(args):
    if set(args) == {"role", "task"}:
        return [(args["role"], args["task"])]
    count = len(args) // 2
    require(1 <= count <= MAX_JOBS and set(args) == {
        f"{key}.{i}" for i in range(1, count+1) for key in ("role", "task")
    }, "Для каждой подзадачи нужны роль и конкретный вопрос.")
    return [(args[f"role.{i}"], args[f"task.{i}"]) for i in range(1, count+1)]


def signature(role, task):
    return role, tuple(re.findall(r"\w+", task.casefold().replace("ё", "е")))


def begin(progress, role, task, *, parent=None):
    require(len(progress.get("team", [])) < MAX_JOBS, "Используй уже собранные результаты.")
    entry = {"title": ROLES[role], "task": task, "status": "В работе", "calls": 0}
    if parent is not None:
        entry["parent"] = parent
    progress.setdefault("team", []).append(entry)
    progress["stage"] = entry["title"]
    return entry


def end(entry, start, status, text):
    entry.update(status=status, seconds=round(time.monotonic() - start, 1), summary=text)


def subset(material, keys):
    return {k:material[k] for k in keys if k in material}


async def outline_batch(contract, question, progress, generate):
    """Plan the requested objects separately from encoding their permissions."""
    batch = contract["пакет"]
    if len(progress.get("team", [])) >= MAX_JOBS or progress["generations"] + 2 > MAX_CALLS:
        return
    start = time.monotonic()
    entry = begin(progress, "review", "Сверить состав пакета и требования к каждому объекту")
    # Describe the values in user language. API codes and the write tool stay with the coordinator.
    catalog = {section: list(items.values()) for section, items in contract.get("коды ролей", {}).items()}
    data = {"API": {"report": "Перечень запрошенных объектов и условия для каждого."},
            "история": [], "справочник": catalog, "план пакета": batch["limit"]}
    entry["calls"] = 1
    result = await generate("action", "work", role="review", context=data, question=question)
    if not isinstance(result, planning.Choice) or result.tool != "report" or not result.fields:
        end(entry, start, "Нет перечня", "Не удалось независимо перечислить объекты.")
        return
    items = {}
    for field in result.fields:
        name, sep, goal = field.value.partition("|")
        name = name.strip()
        if not (sep and name and len(name) <= 160 and goal.strip() and name not in items):
            end(entry, start, "Нет перечня", "Нужна проверка названий и условий.")
            return
        items[name] = goal.strip()[:150]
    if len(items) > batch["limit"]:
        end(entry, start, "Нет перечня", "Запрошено больше объектов, чем допускает одна операция.")
        return
    contract["перечень рецензента"] = items
    end(entry, start, "Готово", f"Объектов · {len(items)}. " + ", ".join(items)[:320])


def review_context(material, work):
    data = subset(material, ("текущий черновик", "предыдущее сопоставление", "сверка по выбранным столбцам"))
    if "сверка по выбранным столбцам" not in data:
        data.update(subset(material, ("результат поиска", "итоги специалистов", "инструкции")))
    if work.spec and work.spec.get("tool") == "inventory":
        spec = work.spec
        data["сверка партии"] = {
            "строк выбрано": work.count, "карточек": len(spec["rows"]),
            "штук": sum(row["qty"] for row in spec["rows"]),
            "инвентарных номеров": sum(bool(row["inventory"]) for row in spec["rows"]),
            "без сопоставления": [p["title"] for p in spec["places"] if not p["room"]][:20],
        }
        source = work.mapping.get("source")
        if source in work.tables:
            data["источник партии"] = tables.summary(work.tables[source], 6000)
        if work.draft_ref in work.tables:
            data["партия для проверки"] = tables.summary(work.tables[work.draft_ref], 9000)
        original = next((turn for turn in reversed(work.turns) if "предложено" in turn), {})
        data["запрос при создании предложения"] = original.get("пользователь", "")
    return data


async def repair_mapping(material, progress, generate):
    # Only this constrained correction may suggest fields. It cannot prepare a portal ticket.
    start = time.monotonic()
    item = begin(progress, "mapping", "Сверить поля с примерами ячеек и исправить ошибку")
    data = subset(material, ("вложение", "фрагменты", "проверка", "рабочий CSV", "сохранённые таблицы",
                             "предыдущее сопоставление", "правки пользователя"))
    data["API"] = {k:material["API"][k] for k in ("inventory", "ask")}
    data["история"] = material["история"][-2:]
    item["calls"] += 1
    decision = await generate("mapping", data, "repair")
    if not isinstance(decision, planning.Choice) or decision.tool not in data["API"]:
        end(item, start, "Не удалось", "Сопоставление не получено.")
        return decision if isinstance(decision, dict) else {"state":"unavailable"}
    status = "Уточнение" if decision.tool == "ask" else "Передано на проверку"
    end(item, start, status, "Столбцы и количество проверяет портал.")
    return decision


async def map_rows(material, goals, contracts, registries, progress, generate):
    """The worker sees a small set of contracts and sheet samples. No session or approvals."""
    data = subset(material, ("вложение", "уточнение", "проверка", "предыдущее сопоставление",
                             "сохранённые таблицы", "правки пользователя", "рабочий CSV"))
    data["история"] = []
    if material.get("принятые уточнения"):
        data["принятые уточнения"] = material["принятые уточнения"]
    data["цели"] = goals
    if "вложение" in data:
        data["вложение"] = {k:v for k,v in data["вложение"].items() if k != "проверка со второй строки"}
    data["реестры"] = registries
    data["операции таблицы"] = contracts
    data["API"] = {"batch":material["API"]["batch"], "ask":"Уточни неоднозначные столбцы.",
                   "report":"Сообщи координатору, какой операции нет в списке."}
    start = time.monotonic()
    item = begin(progress, "bindings", "Подобрать операции OpenAPI и сопоставить столбцы")
    item["calls"] = 1
    choice = await generate("bindings", data, "repair" if "проверка" in data else "work")
    if isinstance(choice, planning.Choice) and choice.tool == "batch":
        end(item, start, "Готово", "Операций на проверку · " + str(len(choice.fields)))
    else:
        end(item, start, "Передано координатору", "Нужны уточнения или другой инструмент.")
    return choice


def requested_assignment(text, material):
    """Honour an explicit addressee before giving the coordinator a choice of tools."""
    match = re.match(r"^(?:пожалуйста[, ]+)?(?:поручи|делегируй|передай)\s+"
                     r"(?:(?:отдельному|другому|независимому|субагенту|агенту)[\s-]+)*"
                     r"(аналитику|рецензенту|исследователю|программисту)\b", text.strip(), re.I)
    if match:
        role = {"аналитику":"analyst", "рецензенту":"review", "исследователю":"research",
                "программисту":"programmer"}[match[1].casefold()]
        task = text.strip()[match.end():].lstrip(" ,:—-")
        if task and role in roles(material):
            return role, task


async def run(role, task, material, work, sheets, progress, generate, lookup, guide, allowance, *,
              materials=None, child=None, python=None, depth=1, parent=None):
    """Use a fresh context. Lookup numbers and tool outputs live only inside this assignment."""
    require(role in roles(material) and 0 < len(task) <= 600, "Укажите доступную роль и конкретную подзадачу.")
    require(allowance > 0, "Лимит шагов исчерпан.")
    start = time.monotonic()
    require(depth <= MAX_DEPTH, "Заверши свою часть по полученным фактам.")
    item = begin(progress, role, task, parent=parent)
    number = len(progress["team"])
    api = {"report": REPORT}
    data = {"API": api, "история": [], "результаты": []}
    if depth == 1:
        data["назначение"] = "Координатор уже передал это поручение тебе. Выполни его самостоятельно."
    if role == "research":
        if materials and "materials" in material["API"]:
            api["materials"] = material["API"]["materials"]
        api["guide"] = "Поиск по инструкциям. Передай query."
        if "lookup" in material["API"]:
            api["lookup"] = material["API"]["lookup"]
    else:
        if python and "python" in material["API"] and depth < MAX_DEPTH:
            api["python"] = material["API"]["python"]
            data["программист"] = True
        if sheets or work.artifact:
            api.update(table=tables.SELECT, profile=PROFILE,
                       calculate="Добавить столбец. expression — формула по строкам, например B*C или (D-E)/D*100. "
                                 "Только + - * / и скобки. digits=0..8, обычно 2. sheet и source как в table, "
                                 "first, last — номера первой и последней строк данных для неполного диапазона.")
            data.update(subset(material, ("вложение", "фрагменты", "рабочий CSV", "сохранённые таблицы")))
        if role == "review":
            data.update(review_context(material, work))

    records = {}
    findings = {"роль": role, "задача": task, "факты": []}
    seen = set()
    for turn in range(min(allowance, WORKER_STEPS)):
        # Reserve a report for every ancestor and a final coordinator turn.
        remaining = MAX_CALLS - progress.get("generations", 0) - 2 - (depth - 1)
        if remaining <= 0:
            break
        if turn == min(allowance, WORKER_STEPS) - 1 or remaining == 1:
            data["API"] = {"report": REPORT}
        elif not data["результаты"] and role != "review":
            data["API"] = {key:value for key,value in api.items() if key != "report"}
        else:
            data["API"] = api.copy()
        if (child and depth < MAX_DEPTH and remaining >= 4 and len(progress["team"]) < MAX_JOBS
                and len(data["API"]) > 1 and (role == "review" or data["результаты"])):
            options = ", ".join(roles(material))
            data["API"]["delegate"] = ("Если нужна отдельная проверка, передай role и task. "
                                       "Выбери одну роль из " + options + ".")
        if "python" in data["API"] and (remaining < 3 or len(progress["team"]) >= MAX_JOBS
                or "python" not in material["API"]):
            data["API"].pop("python")
        if not data["API"]:
            break
        item["calls"] += 1
        choice = await generate(role, data, "select")
        if not isinstance(choice, planning.Choice):
            if choice.get("state") == "invalid_action" and "проверка" not in data:
                data["проверка"] = FORMAT_ERRORS.get(choice.get("reason"), FORMAT_ERRORS["fields"])
                continue
            break
        op = choice.tool
        require(op in data["API"], "Субагент запросил недоступную операцию.", 403)
        try:
            args = choice.args()
            if op == "report":
                require(choice.message, "Нужен краткий вывод в message.")
                require(role == "review" or data["результаты"], "Сначала соберите факты.")
                findings["вывод"] = choice.message
                end(item, start, "Готово", choice.message)
                return findings
            signature = (op, tuple(sorted(args.items())))
            require(signature not in seen or (op == "table" and role == "analyst"),
                    "Используй результат предыдущего шага.")
            seen.add(signature)
            if op == "delegate":
                jobs = assignments(args)
                require(len(jobs) == 1, "Запроси одну проверку за шаг.")
                report = await child(*jobs[0], depth=depth+1, parent=number)
                result = {k:v for k,v in report.items() if k != "факты"}
                findings["факты"].append({"проверка":result})
                detail = "Получен ответ специалиста"
            elif op == "python":
                result = await python(task, args, parent=number, depth=depth+1, publish=role != "review")
                detail = "Выполнен расчёт Python"
                findings["факты"].append({"операция":op,"результат":result})
                if result.get("таблица"):
                    tables.include_outputs(data, work)
                if args.get("next") == "finish":
                    findings["расчёт"] = result
                    findings["вывод"] = result["текст"][:600] or "Таблица " + result["таблица"]
                    end(item, start, "Готово", findings["вывод"])
                    return findings
                # A new CSV can feed the next table operation. For a scalar the
                # worker's next step is interpretation, not recomputing the same input.
                if args.get("next") == "explain" or not result.get("таблица"):
                    api = {"report": REPORT}
            elif op in ("table", "profile", "calculate"):
                finish_table = op == "table" and args.pop("next", "") == "finish"
                base = tables.choose_source(sheets, work, args)
                if op == "profile":
                    result = tables.profile(base, args)
                    detail = f"Проверено строк · {result['строк']}"
                else:
                    if op == "calculate":
                        file = await tables.calculate(base, args)
                    else:
                        file = tables.transform(base, args, rechecked="проверка" in data)
                    if role == "analyst":
                        # Equivalent calls can differ in optional sheet, range and column arguments.
                        if (op == "table" and data["результаты"] and work.artifact
                                and data["результаты"][-1].get("table", {}).get("код") == work.artifact["ref"]
                                and file["rows"] == work.artifact["rows"]):
                            api = {"report": REPORT}
                            data["проверка"] = "Результат совпал с готовой таблицей. Верни вывод."
                            continue
                        saved = work.publish(file)
                        result = tables.summary(saved, 4000)
                        tables.include_outputs(data, work)
                        if finish_table:
                            api = {"report":REPORT}
                            data.pop("фрагменты", None)
                        detail = f"Таблица {saved['ref']} · {len(file['rows'])-1} стр."
                    else:
                        result = {"строк": len(file["rows"]) - 1, "вычисления": tables.excerpt(file["rows"], 4000)}
                        detail = "Контрольный расчёт"
                findings["факты"].append({"операция":op,"поля":args,"результат":result})
            elif op == "materials":
                result = await materials(args)
                detail = result["охват"]
                findings["факты"].append({"источники":[m["название"] for m in result["материалы"]]})
            elif op == "guide":
                require(0 < len(args.get("query","")) <= 300, "Нужна поисковая фраза.")
                hits = await guide(args["query"])
                result = {f"[{hit['citation']}] {hit['title']}":hit["text"] for hit in hits} or "Совпадений нет"
                detail = f"Инструкций · {len(hits)}"
                findings["факты"].append({"инструкции":[hit["citation"] for hit in hits]})
            elif op in ("lookup", "inspect"):
                if op == "lookup":
                    params = {"section":args.get("section"), "query":args.get("query",""), "mine":args.get("mine")=="true"}
                else:
                    row = records.get(args.get("record"))
                    require(row, "Нужен номер записи в результатах.")
                    params = {"section":row["kind"], "record_id":row["id"]}
                found, details = await lookup(params)
                records = {str(i):row for i,row in enumerate(found["rows"], 1)}
                result = {"раздел":found["section"], "найдено":found["count"],
                          "записи":{i:{k:v for k,v in row.items() if k not in ("id","version","tools")}
                                    for i,row in records.items()}}
                findings["факты"].append({"поиск":args, **result})
                if op == "inspect":
                    result["подробности"] = details
                    api.pop("inspect",None)
                elif records:
                    api["inspect"] = "Открыть найденную запись. record — её порядковый номер."
                detail = f"Найдено записей · {found['count']}"
            data["результаты"].append({op: result})
            data.pop("проверка", None)
            item["status"] = detail
            progress["steps"].append(item["title"] + " · " + detail)
        except Problem as exc:
            if exc.status != 422:
                raise
            if data.get("проверка") == exc.message:
                break
            data["проверка"] = exc.message
    end(item, start, "Не завершено", "Специалист не вернул вывод. Доступны только результаты проверенных шагов.")
    findings["ограничение"] = item["summary"]
    return findings

