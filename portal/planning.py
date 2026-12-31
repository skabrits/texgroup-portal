"""The model selects operations and proposes typed arguments. Only the portal resolves records."""
import re

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from . import agent_tools as tools, form_docs as forms, inventory_csv as inventory
from .db import Problem, require, transaction, pack


class Argument(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    key: str = Field(pattern=r"^[a-z][a-z0-9_.]{0,79}$")
    value: str = Field(max_length=3000)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    tool: str = Field(pattern="^[a-z]{1,20}$")
    fields: list[Argument] = Field(max_length=100)
    message: str = Field(max_length=500)

    def args(self):
        result = {x.key:x.value for x in self.fields}
        require(len(result) == len(self.fields), "В ответе повторяются поля. Уточните поручение.")
        return result


class Fill(forms.Strict):
    question: str = Field(min_length=1, max_length=4000)
    template: forms.Label
    draft_id: str = Field(default="", max_length=40)
    values: dict[forms.Key, forms.Value] = Field(max_length=64)
    rows: list[dict[forms.Key, forms.Value]] = Field(max_length=200)


def public_fields(form):
    fields = form["fields"]
    return {"название":form["title"], "общие поля":fields["doc"], "столбцы":fields["row"]}


DOC_RULES = ("Для шаблона заполни только известные общие поля по их кодам. Строки предметов передай ключами "
             "row.1.title, row.1.qty и т.д. строго по списку столбцов. При правке строк верни весь список строк. "
             "Не заполняй за людей личные поля. Неизвестные значения пропусти.")


def populate(choice, form):
    require(choice.tool == "document", "Нужен ответ с полями документа.")
    cols = form["fields"]
    entries, changes = {}, []
    args = choice.args()
    args.pop("template", None)
    for key, value in args.items():
        key = key.removeprefix("doc.")
        match = re.fullmatch(r"row\.([1-9]\d?)\.([a-z][a-z0-9_]*)", key)
        if match:
            require(match[2] in cols["row"], "Предложен неизвестный столбец")
            entries.setdefault(int(match[1]), {})[match[2]] = value
        else:
            require(key in cols["doc"] and key not in {"constructor","prototype"}, "Предложено неизвестное поле")
            changes.append({"key":key,"value":value})
    return {"message":choice.message, "fields":changes, "rows":[entries[k] for k in sorted(entries)]}


def operation_info(s, actor, csv=False):
    caps = tools.capabilities(actor)
    actor_actions = actor.actions()
    require(caps["propose"] and caps["lookup"], "Нужны права на поиск и предложения", 403)
    api = {"ask":"задать уточняющий вопрос в message", "answer":"передать вопрос помощнику по инструкциям",
           "lookup":"найти записи: section из "+", ".join(caps["sections"])+", query (часть названия), mine=true для своих",
           "show":"показать найденные записи"}
    forms_by_number = {}
    if "task.save" in actor_actions:
        api["create"] = "новые задачи. Повтори работы отдельными ключами title.1 ... title.8"
    if "room.save" in actor_actions:
        api["room"] = ("Создать помещение. title — название, building — здание, passage=true для проходного, "
                       "warehouse=true для склада. У обычного помещения оба флага false.")
    if caps["invite"]:
        api["invite"] = "черновик приглашения, email. Группы выбирает пользователь"
    if forms.member(actor) and actor.channel == "web" and "document.save" in actor_actions:
        api["blueprint"] = (
            "предложи новый шаблон Word с метками. Поля title и body. В body пиши абзацы с новой строки, "
            "общие поля {{ doc.year }} и другие коды латиницей, строка с | разделяет ячейки таблицы. "
            "Пример таблицы: № | Имя | Подпись\\n{{ loop.index }} | {{ person.fio }} | {{ person.signature }}. "
            "Для предметов используй отдельную таблицу {{ row.title }} | {{ row.qty }}. "
            "Доступные коды person: "+", ".join([*forms.categories(s),"signature"])+".")
        forms_by_number = {str(i): t for i,t in enumerate(forms.templates(s)[:40],1)}
        if forms_by_number:
            api["document"] = "ключ template — номер формы. "+DOC_RULES
    if csv:
        inventory.access(actor, caps)
        api = {"ask":api["ask"], "inventory":(
            "Импорт оборудования из разобранного CSV. category=dean (вынос по приказу) или free, "
            "numbered=true для нумерации одинаковых названий. Существующие помещения уже сопоставлены, "
            "для исправления укажи room.N=точное название из справочника, для переименования title.N=название. "
            "N — номер помещения в CSV или позиции, начиная с 1. Если всё уже сопоставлено и названия подходят, "
            "верни inventory с пустым fields. Меняй соответствия только по явной просьбе пользователя.")}
    return api,forms_by_number


def setup(request, user, source, prior, *, number_all=False):
    with transaction() as s:
        actor = tools.principal(s, request, "propose")
        require(actor.id == user, "Аккаунт изменился", 409)
        api, available = operation_info(s, actor, source is not None)
        model = {"API":api}
        if available and source is None:
            model["шаблоны"] = {k:public_fields(t) for k,t in available.items()}
        draft = None
        if source is not None:
            parsed, category = source
            draft = inventory.draft(s, actor, parsed, category, number_all=number_all)
            spec = draft["spec"]
            matched = {r["id"]: r["title"] for r in draft["rooms"]}
            model["CSV"] = {"помещения":{str(i):p["title"] for i,p in enumerate(spec["places"][:40],1)},
                "сопоставлено":{str(i):matched[p["room"]] for i,p in enumerate(spec["places"][:40],1)
                                if p["room"] in matched},
                "справочник":[r["title"] for r in draft["rooms"][:80]],
                "позиции":{str(i):r["title"] for i,r in enumerate(spec["rows"][:60],1)}, "категория":category}
        if prior:
            model["черновик для правки"]=prior
        return model, available, draft


def propose_inventory(draft, args):
    spec = draft["spec"]
    rows, places = spec["rows"], spec["places"]
    for key, value in args.items():
        if key in ("category","numbered"):
            continue
        match = re.fullmatch(r"(room|title)\.([1-9]\d{0,3})", key)
        require(match, "Неизвестная правка в импорте. Уточните номер строки или помещения.")
        i = int(match[2])-1
        if match[1] == "room":
            require(i < len(places), "Проверьте номер помещения в таблице.")
            rooms = {room["id"]: room for room in draft["rooms"]}
            matches = inventory.room_candidates(rooms, inventory.Place(title=value))
            require(len(matches)==1, "Уточните помещение и здание в списке")
            places[i].update(room=matches[0]["id"],building=matches[0]["building"])
        else:
            require(i < len(rows), "Строка отсутствует в таблице")
            rows[i]["title"]=value
    spec["category"] = args.get("category",spec["category"])
    typed = inventory.Import.model_validate(spec)
    if args.get("numbered","").lower()=="true":
        inventory.number_rows(typed.rows)
    draft["spec"] = typed.model_dump()
    return draft


def prepare_edit(tool, args, records):
    if tool == "room":
        require(set(args) <= {"title","building","warehouse","passage"}, "Неизвестное поле помещения")
        flags = {key:args.get(key, "false").lower() for key in ("warehouse","passage")}
        require(all(value in ("true", "false") for value in flags.values()), "Укажите true или false для типа помещения.")
        require(not all(value == "true" for value in flags.values()), "Проходное помещение не может быть складом.")
        body = tools.Room(tool="room", title=args.get("title",""), building=args.get("building",""),
                          warehouse=flags["warehouse"]=="true", passage=flags["passage"]=="true")
        fields = [("title","Название","text"),("building","Здание","text"),
                  ("warehouse","Это склад","boolean"),("passage","Проходное помещение","boolean")]
        heading = "Новое помещение"
    elif tool == "create":
        require(all(re.fullmatch(r"title(?:\.[1-8])?", k) for k in args), "Нужен список названий задач")
        body = tools.Create(tool="create",titles=[args[k] for k in sorted(args)])
        heading = "Новые задачи"
        fields = [("titles","По одной задаче на строку","list")]
    else:
        require(args.get("record") in records, "Сначала выберите запись из результатов поиска")
        row = records[args["record"]]
        require(tool in row["tools"], "Операция недоступна для выбранной записи",403)
        heading = row["title"]
        base = {"tool":tool,"id":row["id"],"version":row["version"]}
        if tool == "status":
            body = tools.Move(**base,status=args.get("status"))
            fields = [("status","Статус","enum")]
        elif tool == "comment":
            body = tools.Comment(**base,text=args.get("text",""))
            fields = [("text","Комментарий","multiline")]
        else:
            body = tools.Custody(**base)
            fields = []
    names = {"status":"Изменить статус", "comment":"Комментарий", "take":"Получить", "return":"Вернуть"}
    return {"state":"proposal", "title":names.get(tool,"")+" "+heading, "spec":body.model_dump(),
            "controls":[{"key":k,"label":label,"kind":typ} for k,label,typ in fields]}


def arguments_for(records):
    options = {"status":"status=todo|doing|blocked|done","comment":"text — текст комментария",
               "take":"получить одну единицу","return":"вернуть всю выдачу"}
    return {op:"record — номер результата, "+options[op] for r in records.values() for op in r["tools"]}


def offer(choice, available, records, draft):
    tool = choice.tool
    args = choice.args()
    try:
        if tool == "ask":
            return {"state":"clarify","answer":choice.message}
        if tool == "blueprint":
            template = forms.Blueprint.model_validate(args)
            return {"state":"blueprint","spec":{"tool":"blueprint",**template.model_dump()}}
        if tool == "document":
            form = available.get(args.get("template"))
            require(form, "Выберите конкретный шаблон")
            changes = populate(choice,form)
            return {"state":"form","template":form["id"], "title":form["title"], **changes}
        if tool == "invite":
            return {"state":"invite","email":args.get("email","")[:254]}
        if tool == "inventory":
            require(draft, "Прикрепите CSV с оборудованием")
            return propose_inventory(draft,args)
        return prepare_edit(tool,args,records)
    except ValidationError:
        raise Problem(422, "Помощник предложил некорректные значения. Уточните поля и повторите.") from None


def form_context(request, body, user=None):
    with transaction() as s:
        actor=tools.principal(s,request,"propose",force=True)
        require(not user or user==actor.id, "Учётная запись изменилась",409)
        actor.action("document.save")
        require(forms.member(actor) and actor.channel=="web" and tools.capabilities(actor)["lookup"], "Нет доступа",403)
        saved = forms.draft(s, body.draft_id, actor.id) if body.draft_id else None
        form,cols=forms.template(s, body.template, document=saved)
        require(set(body.values)<=set(cols["doc"]) and all(set(row)<=set(cols["row"]) for row in body.rows),
                "Заполнять можно только общие поля")
        context = pack({"API":{"document":DOC_RULES, "ask":"если нужно уточнение"},
                        "шаблон":public_fields({"title":form["title"],"fields":cols}),
                        "текущие поля":body.values,"строки":body.rows})
        require(len(context)<=30000,"Сократите таблицу перед отправкой помощнику")
        return actor.id,{**form,"fields":cols},context,tools.turn_grants(actor)
