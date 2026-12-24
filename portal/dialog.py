"""One conversation with a bounded model/tool loop. All writes use the portal's existing review API."""
import asyncio
import httpx
from starlette.concurrency import run_in_threadpool

from . import agent, agent_tables as tables, agent_tools as tools, assistant, iam
from . import inventory_csv as stock, planning, specialists, workspace
from .db import Problem, pack, require, transaction

STEPS = 6
TABLE_EXTENSIONS = (".csv", ".tsv", ".xlsx")
REVISE = (
    "Правка ранее предложенного импорта без повторного разбора. title.N — название карточки N, "
    "room.N — точное название из справочника для помещения N, category=dean или free, numbered=true. "
    "Передай только изменения. Для другой схемы выбери inventory."
)


def catalog(request, user, caps, work, sheets):
    with transaction() as s:
        actor = tools.principal(s, request)
        require(actor.id == user and tools.turn_grants(actor) == caps, "Доступ изменился", 409)
        profile = agent.profile(actor)
        modes = profile["modes"]
        api, forms = {}, {}
        if caps["lookup"] and caps["propose"]:
            api, forms = planning.operation_info(s, actor)
            api.pop("show")
            if not caps["sections"]:
                api.pop("lookup")
        elif caps["sections"]:
            api["lookup"] = "Поиск: section из " + ", ".join(caps["sections"]) + ", query, mine=true для своих."
        api.update(ask="Конкретный вопрос в message. Варианты ответа — ключи option.1, option.2, option.3.",
                   answer="Дать ответ, описать или сравнить материалы по текущему запросу.",
                   guide="Найти ответ в инструкциях портала по query, затем ответить с источниками.")
        if "tasks" in modes:
            api["tasks"] = "Подготовить список задач из документа или поручения."
        if caps["invite"]:
            api["invite"] = "Предложить приглашение, поле email. Группы выбирает пользователь."
        pages = [p for p in agent.PAGES if agent.navigation(actor, p)]
        if "support" in pages and "internal-support" not in workspace.task_choices(s,actor):
            pages.remove("support")
        api["navigate"] = "По прямой просьбе открыть раздел. page из " + ", ".join(pages)
        if "iam" in pages:
            api["navigate"] += ". Для iam поле tab=pending" + ("|people|groups|applications" if iam.is_admin(actor) else "")
        material = {"API":api, "история":work.turns, "возможности и согласование":profile["policy"]}
        if forms:
            material["шаблоны"] = {k:planning.public_fields(t) for k,t in forms.items()}
        if sheets:
            material["вложение"] = {"доступно":True, "листы":tables.outline(sheets)}
            material["фрагменты"] = tables.excerpt(sheets[0]["rows"], 9000)
            api["table"] = tables.SELECT
            if "create" in api:
                api["create"] += " Для переноса названий из таблицы: column.title=буква, first/last, sheet, до 8 строк."
            if "document" in api:
                api["document"] += " Для переноса строк вместо row.N используй column.код=буква, first/last, sheet, до 200 строк."
            for op in ("create","document"):
                if op in api:
                    api[op] += " source=result для заполнения из рабочего CSV."
            if "inventory" in modes:
                stock.access(actor,caps)
                api["inventory"] = tables.MAP
                if work.mapping:
                    material["предыдущее сопоставление"] = work.mapping
                if work.spec and work.spec.get("tool") == "inventory":
                    api["revise"] = REVISE
                    material["справочник"] = [r["title"] for r in list(stock.local_rooms(s,actor).values())[:100]]
        elif work.file:
            material["файл"] = "Прикреплён " + work.file[0] + ", содержимое приложено к запросу."
        if work.spec:
            material["текущий черновик"] = public_spec(work.spec)
        tables.include_outputs(material, work)
        return material, forms, pages


def public_spec(spec):
    if spec.get("tool") != "inventory":
        return {k:v for k,v in spec.items() if k not in ("id","version","project","project_version","token")}
    return {"карточки":{str(i):row["title"] for i,row in enumerate(spec["rows"][:60],1)},
            "помещения":{str(i):p["title"] for i,p in enumerate(spec["places"][:40],1)},
            "карточек":len(spec["rows"]), "категория":spec["category"]}


def inventory(request, user, caps, work, sheets, choice):
    args = choice.args()
    if choice.tool == "inventory":
        source = tables.choose_source(sheets, work, args)
        parsed, labels = tables.import_data(source, args)
        category = args.get("category", work.mapping.get("category", "free"))
    else:
        spec = stock.Import.model_validate(work.spec)
        parsed = spec.places, spec.rows, work.count
        labels = []
        category = spec.category
    with transaction() as s:
        actor = tools.principal(s, request, "propose", force=True)
        require(actor.id == user and tools.turn_grants(actor) == caps, "Доступ изменился", 409)
        stock.access(actor,caps)
        draft = stock.draft(s, actor, parsed, category, number_all=args.get("numbered","").lower()=="true")
    if choice.tool == "revise":
        try:
            draft = planning.propose_inventory(draft,args)
        except ValueError:
            raise Problem(422,"Уточните название или помещение в черновике.") from None
    else:
        work.mapping = dict(args)
        if args.get("source") == "result":
            work.mapping["source"] = source[0]["ref"]
    work.count = draft["count"]
    work.spec = draft["spec"]
    output = work.publish(tables.export_inventory(draft))
    work.draft_ref = output["ref"]
    draft["audit_ref"] = work.draft_ref
    draft["mapping"] = labels
    unresolved = [p["title"] for p in draft["spec"]["places"] if not p["room"]]
    if unresolved:
        draft["answer"] = ("Какое помещение выбрать для «" + "», «".join(unresolved[:4]) +
                           "»? Уточните в сообщении или выберите в списке.")
    draft["ready"] = not unresolved
    return draft


def articles(request, user, caps, query):
    with transaction() as s:
        actor = tools.principal(s,request)
        require(actor.id == user and tools.turn_grants(actor) == caps, "Доступ изменился",409)
        return agent.wiki_sources(s, actor, query)


def go(actor, pages, args):
    page, tab = args.get("page"), args.get("tab","")
    require(page in pages, "Раздел недоступен", 403)
    if tab:
        require(page == "iam" and (tab == "pending" or
                tab in {"people","groups","applications"} and iam.is_admin(actor)), "Вкладка недоступна",403)
    return {"state":"navigate", "tab":tab, **agent.navigation(actor,page,direct=True)}


def from_columns(choice, sheets, work, forms):
    args = choice.args()
    base = tables.choose_source(sheets, work, args)
    args.pop("source",None)
    if choice.tool == "create":
        rows = tables.bind(base, args, {"title"}, 8)
        fields = [planning.Argument(key=f"title.{i}",value=row["title"]) for i,row in enumerate(rows,1)]
        return planning.offer(choice.model_copy(update={"fields":fields}), {}, {}, None)
    form = forms.get(args.get("template"))
    require(form, "Укажите шаблон для заполнения.")
    projection = {k:v for k,v in args.items() if k.startswith("column.") or k in tables.RANGE}
    rows = tables.bind(base, projection, set(form["fields"]["row"]), 200)
    fields = [field for field in choice.fields if field.key not in projection and field.key != "source"]
    proposal = planning.offer(choice.model_copy(update={"fields":fields}), forms, {}, None)
    require(not proposal["rows"],"Выберите один способ переноса строк документа.")
    require(all(len(value) <= 3000 for row in rows for value in row.values()),"Сократите длинные поля документа.")
    proposal["rows"] = rows
    return proposal


def limit_context(material):
    # The inference service then checks actual tokens and trims whole old exchanges first.
    data = dict(material)
    turns = list(material["история"])
    data["история"] = turns
    while len(pack(data)) > 128000 and len(turns) > 1:
        turns.pop(0)
    if len(pack(data)) > 128000:
        data.pop("фрагменты",None)
    require(len(pack(data)) <= 140000, "Слишком много материалов для одного шага. Выберите диапазон строк.")
    return pack(data)


def visible_rows(records):
    return {i:{k:v for k,v in row.items() if k not in ("id","version")} for i,row in records.items()}


def record_result(work, query, progress, result, notes):
    turn = {"пользователь":query.question, "состояние":result["state"]}
    text = result.get("answer") or progress.get("answer")
    if text:
        turn["ответ"] = text
    if notes:
        turn["шаги"] = notes
    if result.get("spec"):
        work.spec = result["spec"]
        turn["предложено"] = public_spec(work.spec)
        if work.spec.get("tool") != "inventory":
            work.draft_ref = ""
    if result.get("titles"):
        turn["предложены задачи"] = result["titles"]
    if result.get("page"):
        turn["раздел"] = result["page"]
    if result.get("fields"):
        turn["поля"] = result["fields"]
    work.add(turn)


async def run(request, query, user, caps, selected, sources, progress, history):
    # Finish permission checks and publish completed files before the outer stream expires.
    deadline = asyncio.get_running_loop().time() + assistant.local_deadline() - 10
    work = selected["work"]
    attachment = work.file
    await run_in_threadpool(agent.check,request,user,caps,work.pages,history,force=True)
    progress["steps"] = []
    sheets = []
    if attachment and attachment[0].endswith(TABLE_EXTENSIONS):
        progress["stage"] = "Читаю таблицу"
        sheets = await tables.read(attachment)
        progress["steps"].append("Листов в таблице · " + str(len(sheets)))
        attachment = None
    material, forms, pages = await run_in_threadpool(catalog,request,user,caps,work,sheets)
    if query.previous and not work.turns:
        material["предыдущие сообщения"] = query.previous
    if query.prior:
        material["правки пользователя"] = query.prior
    api = material["API"]
    notes = []
    records = {}
    repairs = 0
    seen = set()
    initial_tables = set(work.tables)
    progress["generations"] = 0

    async def verify():
        return await run_in_threadpool(agent.check,request,user,caps,work.pages + sources,history.copy(),force=True)

    async def generate(mode, effort, *, role="lead", context=None, question=None):
        await verify()
        require(progress["generations"] < specialists.MAX_CALLS, "Достигнут лимит вызовов модели.")
        progress["generations"] += 1
        progress.pop("thinking",None)
        job = {"mode":mode, "question":question or query.question,
               "context":limit_context(material if context is None else context), "effort":effort}
        if role != "lead":
            job["role"] = role
        try:
            async with asyncio.timeout_at(deadline):
                result = await agent.call_service(job, attachment if role == "lead" else None, progress)
        except (TimeoutError, httpx.HTTPError):
            progress["answer"] = ""
            result = {"state":"timeout" if asyncio.get_running_loop().time() >= deadline else "unavailable"}
        if role != "lead":
            await verify()
        return result

    async def remap(role, data, budget):
        return await generate("action", budget, role=role, context=data)

    async def read_records(params):
        require(params["section"] in caps["sections"], "Раздел недоступен", 403)
        data, details = await run_in_threadpool(agent.rows_for,request,user,caps,params)
        history.extend(data["rows"])
        return data, details

    async def read_guide(search):
        hits = await run_in_threadpool(articles,request,user,caps,query.model_copy(update={"question":search, "previous":""}))
        for hit in hits:
            if hit not in sources:
                sources.append(hit)
        progress["sources"] = sources
        material["инструкции"] = assistant.numbered_sources(sources) or "Совпадений нет"
        return [{**hit, "citation":sources.index(hit)+1} for hit in hits]

    async def delegate(role, task):
        async def consult(worker, data, effort):
            return await generate("action",effort,role=worker,context=data,question=task)

        # Reserve a coordinator decision and the final answer.
        remaining = specialists.MAX_CALLS - progress["generations"] - 2
        report = await specialists.run(role, task, material, work, sheets, progress, consult,
                                       read_records, read_guide, remaining)
        material.setdefault("итоги специалистов", []).append(report)
        notes.append({"подзадача":task, "итог":report.get("вывод") or report.get("ограничение")})
        tables.include_outputs(material, work)
        return report

    def remember_search(data, details=None):
        work.search = data
        for key in planning.arguments_for(records):
            api.pop(key,None)
        records.clear()
        records.update({str(i):r for i,r in enumerate(data["rows"],1)})
        found = {"раздел":data["section"], "всего":data["count"], "записи":visible_rows(records)}
        material["результат поиска"] = found
        if details is not None:
            notes.append(found)
        api["show"] = "Показать последний список записей пользователю."
        if records:
            api.update(planning.arguments_for(records))
            if details:
                material["карточка"] = details
                api.pop("inspect",None)
            else:
                material.pop("карточка",None)
                api["inspect"] = "Прочитать карточку. record — номер из последнего результата."
        else:
            material.pop("карточка",None)
            api.pop("inspect",None)

    async def lookup(params):
        data, details = await read_records(params)
        progress.update(data, page=data["section"])
        progress["steps"].append("Карточка открыта" if params.get("record_id") else f"Найдено записей · {data['count']}")
        remember_search(data, details if params.get("record_id") else "")

    if work.search:
        remember_search(work.search)
    if query.record:
        progress["stage"] = "Читаю открытую карточку"
        await lookup({"section":query.section, "record_id":query.record})

    if query.audit:
        comparison = tables.reconcile(sheets, work)
        material["сверка по выбранным столбцам"] = comparison
        report = await delegate("review", "Сравни исходную таблицу и предложение. Проверь комнаты, пропуски, дубли, номера и количество.")
        result = {"state":"review", "answer":report.get("вывод") or report["ограничение"], "comparison":comparison}
        record_result(work,query,progress,result,notes)
        selected["remember"] = True
        return result

    for step in range(1, STEPS+1):
        progress.update(step=step, stage="Уточняю план" if repairs else "Выбираю действие")
        remaining = specialists.MAX_CALLS - progress["generations"]
        final_step = step == STEPS or remaining <= 2
        if final_step:
            for key in ("table","lookup","inspect"):
                api.pop(key,None)
        can_delegate = len(progress.get("team", [])) < specialists.MAX_JOBS
        if can_delegate and remaining >= 5 and not final_step:
            api["delegate"] = specialists.delegation_api(material)
        else:
            api.pop("delegate", None)
        # Keep short table routing cheap. Spend the larger budget on validation feedback.
        effort = "work" if step == 1 and (work.spec or sheets and "inventory" not in api) else "select"
        if "проверка" in material:
            effort = "repair"
        if can_delegate and material.get("проверка",{}).get("шаг") == "inventory":
            decision = await specialists.repair_mapping(material, progress, remap)
        else:
            decision = await generate("action", effort)
        if not isinstance(decision,planning.Choice):
            if decision.get("state") != "invalid_action":
                result = decision
                break
            if repairs or final_step:
                result = {"state":"clarify", "answer":"Не удалось разобрать действие. Уточните нужный результат одним предложением."}
                break
            repairs += 1
            progress["steps"].append("Исправляю формат ответа модели")
            material["проверка"] = {"ошибка":specialists.FORMAT_ERRORS[decision["reason"]]}
            if decision["reason"] == "inventory" and "inventory" in api:
                material["проверка"]["шаг"] = "inventory"
            continue
        op = decision.tool
        material.pop("проверка",None)
        require(op in api, "Эта операция недоступна в текущей сессии.",403)
        actor = await verify()
        try:
            args = decision.args()
            if op in ("lookup","inspect","table","delegate"):
                signature = (op,tuple(sorted(args.items())),len(records) if op=="inspect" else 0)
                require(signature not in seen, "Этот шаг уже выполнен. Используйте его результат.")
                seen.add(signature)
            if op == "delegate":
                require(set(args) == {"role","task"}, "Для делегирования нужны role и task.")
                await delegate(args["role"],args["task"])
                continue
            if op in ("lookup","inspect"):
                progress["stage"] = "Сверяю записи портала"
                if op == "inspect":
                    row = records.get(args.get("record"))
                    require(row, "Укажите номер найденной записи.")
                    await lookup({"section":row["kind"],"record_id":row["id"]})
                else:
                    section = args.get("section")
                    require(section in caps["sections"],"Раздел недоступен",403)
                    # Keep earlier results for comparison, never for resolving current record numbers.
                    if records:
                        material["предыдущие поиски"] = notes[-3:]
                    await lookup({"section":section, "query":args.get("query",""), "mine":args.get("mine")=="true"})
                continue
            if op == "table":
                progress["stage"] = "Вычисляю по всем выбранным строкам"
                base = tables.choose_source(sheets,work,args)
                work.publish(tables.transform(base,args))
                progress["steps"].append(f"Строк в результате · {len(work.artifact['rows'])-1}")
                tables.include_outputs(material, work)
                notes.append({"таблица":args, "строк":len(work.artifact["rows"])-1})
                continue
            if op == "guide":
                progress["stage"] = "Ищу в доступных инструкциях"
                search = args.get("query") or query.question
                hits = await read_guide(search)
                progress["steps"].append(f"Найдено инструкций · {len(hits)}")
                if hits:
                    progress.update(agent.navigation(actor,agent.HINTS.get(hits[0]["id"],"")))
                op = "answer"
            if op in ("answer","tasks"):
                progress.update(stage="Готовлю ответ" if op == "answer" else "Составляю план задач", step=step+1)
                if sheets:
                    material["фрагменты"] = tables.excerpt(sheets[0]["rows"],18000)
                # An answer needs evidence, not argument schemas and unused templates.
                material.pop("шаблоны",None)
                material["действия"] = list(material.pop("API"))
                material["справка"] = [d["description"] for d in agent.profile(actor)["modes"].values()]
                result = await generate(op,"work")
                break
            if op == "show":
                progress.update(work.search,page=work.search["section"])
                result = {"state":"records"}
            elif op == "navigate":
                result = go(actor,pages,args)
            elif op in ("inventory","revise"):
                progress["stage"] = "Проверяю строки и сопоставляю помещения"
                result = await run_in_threadpool(inventory,request,user,caps,work,sheets,decision)
                progress["steps"].append("Проверено строк · " + str(result["count"]))
            elif op == "ask":
                require(decision.message, "Укажите, что именно требуется уточнить.")
                options = [args[k] for k in ("option.1","option.2","option.3") if 0 < len(args.get(k,"")) <= 140]
                if work.file and not options and not repairs and not final_step:
                    material["сверка вопроса"] = (
                        "Предыдущий вопрос: " + decision.message +
                        " Проверь, есть ли ответ во вложении или истории. Файл уже прочитан. "
                        "Если данных хватает, выполни запрос. Если нет, задай только недостающий вопрос.")
                    notes.append({"проверено":"доступность вложения"})
                    repairs += 1
                    continue
                result = {"state":"clarify","answer":decision.message,"options":options}
                if args:
                    notes.append({"предварительные поля":args})
            elif sheets and op in ("create","document") and any(k.startswith("column.") for k in args):
                result = from_columns(decision, sheets, work, forms)
            else:
                result = planning.offer(decision, forms, records, None)
            break
        except Problem as exc:
            if exc.status != 422:
                raise
            repairs += 1
            if repairs > 1 or final_step:
                result = {"state":"clarify","answer":exc.message}
                break
            progress["steps"].append("Повторная проверка аргументов")
            material["проверка"] = {"шаг":op, "поля":decision.model_dump()["fields"],
                                    "ошибка":exc.message, "инструкция":"Исправь по данным или спроси о спорном поле."}
            notes.append({"проверка":exc.message})
    else:
        result = {"state":"clarify","answer":"До какого результата продолжить работу с найденными данными?"}
    created = [v for key,v in work.tables.items() if key not in initial_tables]
    if result["state"] in {"busy","unavailable","too_long","bad_file","timeout"}:
        if not (created or sources or any("вывод" in r for r in material.get("итоги специалистов",[]))):
            return result
        progress["answer"] = ""
        result = {"state":"partial", "answer":"Сохранил результаты завершённых шагов. Напишите «Продолжай», чтобы вернуться к поручению."}
    if created:
        result["artifact"] = created[-1]
        result["intermediate"] = created[:-1]
        notes.append({"созданы таблицы": [v["ref"] for v in created]})
    work.references = list({(ref["kind"], ref["id"]):{k:ref[k] for k in ("kind","id","version")} for ref in history}.values())
    work.pages = list({(ref["space"],ref["id"]):{k:ref[k] for k in ("id","space","version")} for ref in work.pages+sources}.values())
    record_result(work,query,progress,result,notes)
    selected["remember"] = True
    return result
