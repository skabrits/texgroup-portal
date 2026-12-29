"""A bounded read/answer loop. Operations that write live exclusively in agent_tools."""
import asyncio
import json
import logging
import re
from contextlib import suppress
from pathlib import Path
from typing import Literal

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.concurrency import run_in_threadpool

from . import agent_tools as tools, assistant, dialog_memory, iam, inventory_csv, wiki, workspace, planning, web_search
from .access import present, readable
from .agent_tools import capabilities
from . import personal_apps, drive
from .config import enabled
from .db import Problem, join_request, pack, require, transaction

router = APIRouter()
router.include_router(tools.router)
router.include_router(personal_apps.router)
log = logging.getLogger("uvicorn.error")
LIMIT = 180
HINTS = {
    "task-visibility": "board", "drive-files": "drive", "private-docs": "documents", "team-profiles": "profile",
    "access-apps": "iam", "access-work": "iam", "access-tech": "iam", "access-agent": "iam",
    "team-invite": "iam", "access": "iam", "invite": "iam", "tasks": "board", "planning": "timeline",
    "catalog": "equipment", "qr": "equipment", "reserve": "bookings", "request": "requests",
    "organizing": "calendar", "telegram": "profile", "services": "desk", "discuss": "messages",
}
PAGES = {
    "drive": r"\bдиск", "support": r"техподдерж",
    "desk": r"рабоч\w* стол", "board": r"канбан|kanban|доск\w* задач", "tasks": r"задач",
    "calendar": r"календар", "timeline": r"таймлайн", "events": r"мероприят|событи",
    "equipment": r"оборуд|склад|инвентар", "bookings": r"выдач|брон", "rooms": r"помещен|зал",
    "requests": r"заяв", "documents": r"документ", "profile": r"профил", "guide": r"инструкц|справ",
    "messages": r"переписк", "iam": r"центр\w* доступа|iam|приглашен", "purchases": r"закуп",
    "compensations": r"компенсац", "roster": r"\bсостав(?:а|е|у)?\b",
}
FILE_TYPES = {".txt", ".md", ".csv", ".docx", ".pdf", ".jpg", ".jpeg", ".png", ".webp"}
MAX_BYTES = 8 * 1024**2
ERRORS = (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError, TimeoutError)


class Attachment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9]{20}$")
    version: int = Field(ge=1)


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=8192)
    previous: str = Field(default="", max_length=4096)
    topic: str = Field(default="", pattern=r"^[a-z0-9-]{0,80}$")
    dialog: str = Field(default="", pattern=r"^[A-Za-z0-9_-]{32}$")
    detach: bool = False
    attachment: Attachment | None = None
    dialog_revision: int | None = Field(default=None, ge=1)
    reply_to: int = Field(default=0, ge=0)
    apply_to: list[int] = Field(default_factory=list, max_length=100)
    resume: bool = False
    quote: str = Field(default="", max_length=3000)
    quote_occurrence: int = Field(default=0, ge=0)
    audit: str = Field(default="", pattern=r"^t[0-9]{1,12}$")
    web_page: int = Field(default=0, ge=0, le=5)
    web_part: int = Field(default=0, ge=0, le=64)
    web_url: str = Field(default="", max_length=2048)
    web_confirm: str = Field(default="", pattern=r"^(?:[A-Za-z0-9_-]{32})?$")
    mode: Literal["chat", "auto", "tasks", "find", "card", "help", "inventory", "actions"] = "auto"
    with_tools: bool = False
    prior: str = Field(default="", max_length=12000)
    revision: inventory_csv.Import | None = None
    section: str = Field(default="", pattern=r"^[a-z]{0,20}$")
    record: str = Field(default="", max_length=80)
    mine: bool = False


def quote_for(work, query, *, with_context=False):
    require(0 < query.reply_to <= len(work.turns), "Сообщение недоступно в этом диалоге.", 409)
    turn = work.turns[query.reply_to-1]
    text = turn.get("ответ") or turn.get("сводка из интернета", "")
    # A selection in the browser contains rendered text, with Markdown markup removed.
    def visible(value):
        return re.sub(r"[\s*_\x60#|~>\\\[\]–—-]", "", value)
    fragment = visible(query.quote)
    matches = list(re.finditer(re.escape(fragment), visible(text))) if fragment else []
    require(query.quote_occurrence < len(matches), "Выберите текст внутри одного ответа помощника.", 422)
    quote = {"сообщение":query.reply_to, "вопрос":turn.get("пользователь","")[:1000],
             "фрагмент":query.quote, "вхождение":query.quote_occurrence,
             "из интернета":bool(turn.get("сводка из интернета"))}
    if with_context:
        # Resolve repeated labels against their own line, even across Markdown spans.
        match = matches[query.quote_occurrence]
        positions = [i for i,ch in enumerate(text) if visible(ch)]
        position = positions[match.start()]
        end = positions[match.end()-1]+1
        left = text.rfind("\n", 0, position) + 1
        right = text.find("\n", end)
        quote["строка ответа"] = text[max(left, position-400):min(right if right >= 0 else len(text), end+400)]
        quote["контекст"] = text[max(0,position-650):end+650]
    return quote


def attach_drive(s, actor, work, attachment):
    from . import knowledge
    ref = {"kind":"drive", **attachment.model_dump()}
    row = knowledge.verify_drive(s, actor, drive.entries(s,actor), ref)
    require(row["kind"] == "file" and Path(row["name"]).suffix.lower() in FILE_TYPES | {".xlsx",".tsv"},
            "Выберите документ, изображение или таблицу.")
    require(0 < (row["bytes"] or 0) <= MAX_BYTES, "Выберите непустой файл до 8 МиБ", 413)
    ref.update(title=row["name"], revision=row["revision"])
    if work.origin != ref:
        work.replace_file(row["name"], origin=ref)
    if ref not in work.references:
        work.references = [item for item in work.references if not (
            item["kind"] == "drive" and item["id"] == ref["id"] and item["version"] == ref["version"])]
        work.references.append(ref)


def attach_upload(request, user, caps, selected, title, raw):
    """Legacy multipart clients and users with attachment rights only."""
    work = selected["work"]
    if selected["can_store"]:
        saved = drive.store_attachment(request, user, title, raw)
        with transaction() as s:
            actor = tools.principal(s,request,"attach",force=True)
            require(user == actor.id and tools.turn_grants(actor) == caps, "Изменились права.", 409)
            attach_drive(s, actor, work, Attachment(id=saved["id"],version=saved["version"]))
    else:
        work.replace_file(title, uploaded=True)
    selected["raw"] = raw


def dialog_info(work):
    info = {"has_file":bool(work.file), "file_name":work.file, "dialog_revision":work.revision,
            "message_id":len(work.turns)}
    if work.pending:
        info["unresolved"] = [raw[:120] for _,raw in work.pending.get("unresolved", [])]
    if work.paused:
        info["paused"] = {"question":work.paused.get("question") or work.paused["goal"],
                          "options":work.paused.get("options", []),
                          "unresolved":[raw[:120] for _,raw in work.paused.get("unresolved", [])]}
    if work.origin and work.origin["kind"] == "drive":
        info["drive_file"] = {k:work.origin[k] for k in ("id","version","revision")}
    return info


@router.post("/api/v1/agent/attachments", include_in_schema=False)
async def upload_attachment(request: Request):
    user = await run_in_threadpool(authenticated, request)
    async with request.form(max_files=1, max_fields=0) as form:
        file = form.get("file")
        title = drive.clean_name(getattr(file,"filename","") or "")
        require(Path(title).suffix.lower() in FILE_TYPES | {".xlsx",".tsv"},
                "Выберите документ, изображение или таблицу.")
        raw = await file.read(MAX_BYTES+1)
        require(0 < len(raw) <= MAX_BYTES, "Выберите непустой файл до 8 МиБ", 413)
    return await run_in_threadpool(drive.store_attachment, request, user, title, raw)


@router.get("/api/v1/agent/dialogs", include_in_schema=False)
def dialogs(request: Request):
    with transaction() as s:
        actor = tools.principal(s, request, force=True)
        owner = tools.dialog_owner(request, actor.id, tools.turn_grants(actor))
        return {"dialogs":dialog_memory.listing(s, owner)}


@router.get("/api/v1/agent/dialogs/{handle}", include_in_schema=False)
def reopen(request: Request, handle: str):
    with transaction(threaded=True) as s, join_request(s):
        actor = tools.principal(s, request, force=True)
        caps = tools.turn_grants(actor)
        work = dialog_memory.read(handle, tools.dialog_owner(request, actor.id, caps))
        detail = ""
        try:
            check(request, actor.id, caps, work.pages, work.references, force=True)
        except Problem as exc:
            if exc.status not in (403,404,409) or not (work.pages or work.references):
                raise
            work = refresh_sources(request, actor.id, caps, handle, work)
            detail = "Доступ или версия источника изменились. Сохранены ваши сообщения и квитанции."
        messages = []
        for n, turn in enumerate(work.turns, 1):
            messages.append({"id":n, "question":turn.get("пользователь"), "quote":turn.get("цитата"),
                "answer":turn.get("ответ") or turn.get("сводка из интернета",""),
                "state":turn.get("состояние","model"), "receipt":turn.get("портал"),
                "resolved":turn.get("принятые уточнения", []),
                "file":turn.get("вложение"), "titles":turn.get("предложены задачи")})
        pending = work.pending or {}
        invitation = None
        if pending.get("tool") == "invite" and pending.get("field") == "group" and caps["invite"]:
            from . import agent_invites
            # Rebuild recipients under today's IAM, without persisting preview tickets.
            invitation = agent_invites.prepare(request, actor.id, caps, work.content.get("sheets", []),
                                               work, pending["goal"], pending["args"])
            if invitation.get("revision") == pending["revision"]:
                invitation["groups"] = pending.get("picked", [])
            elif invitation["state"] == "invite":
                detail = "Состав IAM изменился. Проверьте получателей и выберите группы заново."
        for review in work.reviews:
            if review["spec"]["tool"] == "inventory":
                inventory_csv.access(actor, caps)
                review.update(inventory_csv.room_options(s, actor, inventory_csv.local_rooms(s, actor)))
        return {"dialog":handle, **dialog_info(work), "messages":messages, "detail":detail,
                "options":pending.get("options",[]), "pending":pending.get("question",""),
                "reviews":work.reviews, "artifacts":list(work.tables.values()), "invitation":invitation}


def wiki_sources(s, actor, query, *, focused=False):
    pages = []
    for space in wiki.spaces(actor):
        pages.extend(s.rows("SELECT id,title,body,space,version FROM wiki_pages WHERE space=? ORDER BY position",
                            (space,)))
    search = query.question
    if query.previous and re.match(r"^(а |ещ[её] |потом|дальше|подробнее|уточни)", search, re.I):
        search = query.previous + " " + search
    return assistant.search(pages, search, query.topic, formatted=True, focused=focused,
                            passages=3 if assistant.local_context() and not focused else 1)


def navigation(actor, page, *, direct=False):
    if page not in PAGES:
        return {}
    if page == "iam" and not (iam.is_admin(actor) or iam.delegation(actor)):
        return {}
    if page == "drive" and not workspace.drive_permissions(actor):
        return {}
    if page == "roster" and not actor.roster_reader:
        return {}
    kind = {"support": "tasks", "board": "tasks", "timeline": "tasks", "calendar": "events"}.get(page, page)
    if kind not in ("desk", "iam", "guide", "profile", "roster") and not actor.allows_kind(kind):
        return {}
    if kind == "tasks" and not actor.team:
        return {}
    return {"page": page, "direct": direct}


def profile(actor):
    """A capability catalog for the help panel and the local model."""
    caps = capabilities(actor)
    if not caps:
        return {}
    actions = actor.actions()
    modes = {}

    def add(key, label, description):
        modes[key] = {"label": label, "description": description}

    add("auto", "Диалог", "подбирает способ ответа по вопросу. По просьбе откроет раздел портала.")
    tools_allowed = caps["lookup"] and caps["propose"]
    if tools_allowed:
        add("actions", "Поручение", "ищет записи и готовит черновик действия. Для правок нажмите «Уточнить».")
    add("help", "Инструкции", "отвечает по доступным вам статьям вики и показывает источники.")
    if caps["web"] and assistant.local_context():
        add("web", "Поиск в интернете", "после «Загугли» отправляет текст после команды в поисковики. Запрос от Qwen можно изменить и подтвердить. Вложения и история остаются на сервере.")
    if caps.get("apps") and assistant.local_context():
        add("apps","Приложения","проверяет доступ через IAM. Для очереди и библиотеки Bambuddy нужен личный ключ. В Vaultwarden можно выбрать поля одной записи в браузере.")
    if caps.get("code") and assistant.local_context():
        add("python","Вычисления","программист запускает Python в одноразовом контейнере без сети. Можно обработать таблицу, текст или предыдущий CSV, проверить расчёт и скачать результат.")
    if caps["lookup"] and assistant.local_context():
        add("materials","Материалы","Поиск по содержимому доступных записей" +
            (", документов, вложений и Диска." if caps["attach"] else " и документов."))
    if caps["sections"]:
        add("find", "Поиск", "находит записи по названию в выбранном разделе. Есть фильтр «Только мои».")
        add("card", "По карточке", "отвечает по доступным полям открытой записи. Сначала откройте карточку.")
    if caps["propose"] and "task.save" in actions:
        add("tasks", "План задач", "предлагает до восьми задач и назначает вас исполнителем при создании.")
    if tools_allowed and caps["attach"] and "equipment.save" in actions and "rooms" in caps["sections"]:
        add("inventory", "Импорт CSV", "сопоставляет столбцы CSV, TSV и XLSX по примерам и сверяет помещения. Показывает партию перед записью.")

    policy = ["Портал выполняет действия от вашего имени и проверяет права IAM на каждую запись. Модель получает только материалы для ответа и список доступных инструментов."]
    if assistant.local_context():
        policy.append("Для сложных запросов помощник может поручить поиск, расчёты по таблице и проверку отдельным субагентам. Они могут только читать доступные материалы и готовить выводы.")
    if caps["attach"]:
        policy.append("Можно приложить документ или изображение до 8 МиБ.")
    if tools_allowed:
        changes = [name for op, name in (
            ("task.save", "сменить статус задачи"), ("task.comment", "оставить комментарий"),
            ("stock.take", "взять оборудование"), ("stock.give_back", "вернуть свою выдачу"),
            ("room.save", "создать помещение")
        ) if op in actions]
        if actor.channel == "web" and actor.team and "document.save" in actions:
            changes.append("подготовить шаблон Word или заполнить общие поля")
        if changes:
            policy.append("Можно поручить " + ", ".join(changes) + ".")
    if caps["lookup"] and enabled("PORTAL_AGENT_COMMANDS"):
        policy.append("Для подбора операции OpenAPI помощник может вызвать отдельного специалиста. Доступ к каждой записи проверяет сам раздел.")
        if caps["propose"]:
            if iam.is_admin(actor):
                policy.append("Для IAM доступны создание групп, изменение прав, состава и доступа участников.")
            if caps["attach"] and (actor.key_manager or iam.is_admin(actor)):
                policy.append("По таблице можно подготовить назначения участникам. Каждую партию подтверждаете лично.")
    if caps["invite"]:
        policy.append("Можно подготовить приглашение в разрешённые вам группы IAM.")
        if caps["attach"] and assistant.local_context():
            policy.append("Для приглашений из таблицы портал сверяет адреса с IAM и показывает получателей и группы.")
    if caps["auto"]:
        policy.append("После ручной проверки можно разрешить повторы или автоподтверждение в диалоге.")
        if caps["invite"]:
            policy.append("Приглашения включаются отдельной галочкой." if caps["auto_invite"] else
                          "Приглашения всегда подтверждаете вручную.")
        if caps["lookup"] and enabled("PORTAL_AGENT_COMMANDS"):
            policy.append("Через OpenAPI можно автоматически подтверждать задачи, комментарии, черновики, "
                          "правки вики и каталога, папки и обычные брони. Повторы относятся к одному виду действия.")
        policy.append("Подтверждайте вручную изменение прав, допуски к ключам, финансовые операции, выдачу, "
                      "возврат, удаление, отправку, массовый импорт и изменения во внешних приложениях.")
    elif caps["propose"]:
        policy.append("Каждое изменение требует вашего подтверждения.")
    else:
        policy.append("Для вашей учётной записи подготовка изменений через помощника отключена.")
    return {**caps, "modes": modes, "policy": policy}


def describe(profile, *, rights_first=False):
    lines = [f"**{mode['label']}** — {mode['description']}" for mode in profile["modes"].values()]
    rights = ["**Ваши права**", *profile["policy"]]
    if rights_first:
        return "\n\n".join([*rights, "**Доступные режимы**", *lines])
    return "\n\n".join(lines + rights)


def self_question(text):
    if re.fullmatch(r"привет|кто ты|что (?:ты )?умеешь(?: делать)?|чем (?:ты )?можешь помочь|"
                    r"как ты работаешь|режимы(?: работы)?|режимы и права|что тебе доступно|что ты можешь", text):
        return True
    bot = r"(?:помощника|(?:ии[- ]?)?агента)"
    topic = r"(?:режим\w*|возможност\w*|прав[ао]|полномочи\w*|доступ)"
    if re.search(rf"\b(?:тво\w+|у тебя|у {bot})\s+(?:есть\s+)?{topic}\b", text):
        return True
    if re.search(rf"\b{topic}\s+(?:работы\s+)?(?:у тебя|{bot})\b", text):
        return True
    return bool(re.search(r"\b(?:ты|агент|помощник)\b", text)
                and re.search(r"\b(?:от моего имени|моими правами|уважа\w* iam|соблюда\w* iam)\b", text))


def route(query, actor, attached):
    text = query.question.casefold().strip(" .!?")
    if query.mode in {"auto", "actions", "help"} and self_question(text):
        return {"tool": "capabilities", "rights_first": bool(re.search(r"прав|доступ|полномоч|iam|моего имени", text))}
    if query.mode == "inventory" or (
        query.mode in {"auto","actions"} and attached
        and re.match(r"^(?:пожалуйста[ ,]+)?(?:добавь\w*|добавить|внеси\w*|внести|занеси\w*|импорт\w*|загрузи\w*|заведи\w*|поставь на уч[её]т)\b", text)
        and re.search(r"\b(?:оборуд\w*|техник[ауи]|инвентар[ья]|на склад|в каталог)\b", text)
        and not re.match(r"^\w+ (?:мне )?задач", text)
    ):
        marked = re.search(r"\bприказ\w*", text) and not re.search(r"\b(?:без приказ|не треб\w* приказ|приказ\w* не )", text)
        return {"tool":"inventory", "category":"dean" if marked else "free"}
    if query.mode == "tasks":
        if query.record:
            return {"tool": "tasks", "section": query.section, "record_id": query.record}
        return {"tool": "tasks"}
    if query.mode in {"find", "card"}:
        return {"tool": "lookup", "section": query.section, "mine": query.mine,
                "query": query.question if query.mode == "find" else "",
                "record_id": query.record if query.mode == "card" else ""}
    if query.mode == "help":
        return {"tool": "help"}
    if attached:
        if query.mode == "auto" and re.search(r"^(создай|составь|разбей|подготовь|выдели|сделай).*(задач|чек-лист|план)", text):
            return {"tool": "tasks"}
        return {"tool": "answer"}
    if re.match(r"^(открой\w*|перейди\w*|переключи\w*|покажи раздел)\b", text):
        for word, tab in (("приглашен", "pending"), ("групп", "groups"), ("участник", "people"), ("приложен", "applications")):
            if re.search(r"\b" + word, text):
                if tab != "pending":
                    require(iam.is_admin(actor), "Вкладка недоступна", 403)
                return {"tool": "navigate", "tab": tab, **navigation(actor, "iam", direct=True)}
        page = next((p for p, pattern in PAGES.items() if re.search(pattern, text)), "")
        if page:
            return {"tool": "navigate", **navigation(actor, page, direct=True)}
    if re.match(r"^(пригласи\w*|приглашение\b|добавь участник)", text):
        return {"tool": "invite"}
    if re.match(r"^(создай\w*|добавь\w*|заведи|запиши|поставь)\s+(?:мне\s+)?задач[уиа]\b", text):
        parts = re.split(r"задач[уиа]\b", query.question, flags=re.I, maxsplit=1)[1].strip(" :«»")
        return {"tool": "create", "titles": [t.strip() for t in re.split(r"[;\n]+", parts) if t.strip()]}
    if re.match(r"^(составь|разбей|подготовь|выдели|сделай).*(задач|чек-лист|план)", text):
        return {"tool": "tasks"}
    if re.match(r"^(как\b|где кнопка|инструкци|зачем\b|объясни|помоги\b)", text):
        return {"tool": "help"}
    if re.fullmatch(r"(?:покажи\s+)?(?:мои задачи|что у меня в задачах|что мне поручено)", text):
        return {"tool": "lookup", "section": "tasks", "mine": True}
    if re.fullmatch(r"(?:покажи\s+)?(?:что на мне|мои выдачи|что я взял[а]?)", text):
        return {"tool": "lookup", "section": "bookings", "mine": True}
    task = re.match(r"^(закрой|заверши|начни|заблокируй|возьми в работу)\s+(?:задачу\s+)?(.+)", text)
    if task:
        state = {"начни":"doing", "возьми в работу":"doing", "заблокируй":"blocked"}.get(task[1], "done")
        return {"tool": "lookup", "section": "tasks", "query": task[2].strip(" «»"), "suggest": state}
    match = re.match(r"^(?:найди|покажи|ищи|возьми|верни|найти)\s+(.+)", text)
    if match:
        target = match[1].strip(" «»")
        section = "bookings" if text.startswith("верни") else "equipment"
        for kind in tools.SECTIONS:
            what = re.match(r"^(?:" + PAGES[kind] + r")\w*\s*", target)
            if what:
                section = kind
                target = target[what.end():].strip(" «»")
                break
        return {"tool": "lookup", "section": section, "query": target, "mine": text.startswith("верни")}
    return {"tool": "route" if capabilities(actor)["sections"] else "help"}


def prepare(request, query, attached):
    if not assistant.local_context():
        require(len(query.question) <= 1600 and len(query.previous) <= 600, "Сократите вопрос")
    with transaction() as s:
        actor = tools.principal(s, request, force=True)
        caps = tools.turn_grants(actor)
        require(not query.web_part or query.web_page, "Выберите источник.")
        if query.web_page:
            require(query.mode == "chat" and query.dialog and caps["web"] and not (query.web_confirm or attached or query.audit or query.detach), "Выберите ссылку из текущего поиска.")
        if query.web_confirm:
            require(query.mode == "chat" and query.dialog and not (query.audit or attached or query.revision
                    or query.prior or query.record or query.detach), "Подтвердите поиск отдельно в исходном диалоге.")
        if query.web_confirm or (query.mode == "chat" and web_search.explicit(query.question) is not None):
            require(caps["web"], "Поиск в интернете отключён или недоступен вашим группам.", 403)
        if query.audit:
            require(query.mode == "chat" and not (attached or query.detach or query.prior or query.revision or query.record),
                    "Проверяйте сохранённое предложение отдельно от правок.")
        if attached:
            require(caps["attach"], "Группы не разрешают вложения", 403)
            require(query.mode in {"tasks", "auto", "help", "inventory", "actions", "chat"}, "Выберите диалог, импорт или план задач")
        if query.mode == "chat":
            require(assistant.local_context(), "Для диалога нужен локальный профиль Qwen.")
            owner = tools.dialog_owner(request, actor.id, caps)
            with join_request(s):
                work = dialog_memory.read(query.dialog,owner)
            require(query.dialog_revision is None or query.dialog_revision == work.revision,
                    "В диалоге есть новые сообщения. Откройте его из истории.", 409)
            require(bool(query.reply_to) == bool(query.quote), "Выберите фрагмент ответа.")
            if query.reply_to:
                quote_for(work, query)
            if query.resume:
                require(work.paused and not attached and not query.detach, "Нет приостановленного уточнения.",409)
                work.pending, work.paused = work.paused, None
            elif (work.paused and not work.pending and not attached and not query.detach and not query.reply_to
                  and query.question in work.paused.get("options", [])):
                work.pending, work.paused = work.paused, None
            if query.apply_to:
                choices = (work.pending or {}).get("unresolved", [])
                require(query.dialog_revision and not attached and not query.detach and 0 in query.apply_to and
                        all(0 <= n < len(choices) for n in query.apply_to), "Обновите уточнение.",409)
                work.pending["apply_to"] = [choices[n][0] for n in query.apply_to]
            if query.attachment:
                attach_drive(s, actor, work, query.attachment)
            if query.web_confirm:
                require(work.pending_web and work.pending_web["id"] == query.web_confirm,
                        "У этого запроса уже нет активного подтверждения.", 409)
                web_search.validate(query.question)
            if query.audit:
                inventory_csv.access(actor, caps)
                require(work.spec and work.spec.get("tool") == "inventory" and query.audit == work.draft_ref
                        and query.audit in work.tables and work.file,
                        "Предложение уже изменилось. Проверьте актуальный черновик.")
            if query.detach and not attached:
                work.replace_file(None)
            if work.file:
                require(caps["attach"], "Доступ к вложениям изменился",403)
            if query.record:
                require(query.section in caps["sections"],"Нет доступа к разделу",403)
                readable(s,actor,query.record,query.section)
            if query.revision:
                inventory_csv.access(actor,caps)
                require(work.spec and work.spec.get("tool")=="inventory" and not attached, "Нет партии для правки")
                work.spec = query.revision.model_dump()
                work.draft_ref = ""
            return actor.id, caps, {"tool":"chat", "work":work, "can_store":"drive.write" in workspace.drive_permissions(actor)}, []
        selected = route(query, actor, attached)
        if selected["tool"] == "capabilities":
            selected["answer"] = describe(profile(actor), rights_first=selected["rights_first"])
            return actor.id, caps, selected, []
        if selected["tool"] == "inventory":
            inventory_csv.access(actor, caps)
        if query.mode == "actions" or (query.mode == "auto" and query.with_tools and
                 (selected["tool"] in {"route","inventory","tasks","create"} or
                  (attached and re.search(r"шаблон|заполни|внеси|загруз\w* в|импорт|добавь|создай", query.question,re.I)))):
            require(caps["lookup"] and caps["propose"], "Нет права поручать изменения",403)
            selected = {"tool":"actions","initial":selected}
        if query.revision:
            inventory_csv.access(actor, caps)
            require(query.mode == "actions" and not attached, "Для правки используется текущая таблица")
        tool = selected["tool"]
        if tool == "inventory":
            require(attached, "Прикрепите CSV со списком оборудования")
        if tool == "navigate":
            require(selected.get("page"), "Раздел недоступен", 403)
            if selected["page"] == "support":
                require("internal-support" in workspace.task_choices(s, actor), "Нет доступа к техподдержке", 403)
        if tool == "invite":
            require(caps["invite"], "Нет права приглашать участников", 403)
        if tool in {"create", "tasks"}:
            require(caps["propose"], "Группы не разрешают поручения", 403)
            actor.action("task.save")
        sources = wiki_sources(s, actor, query) if tool in {"route", "help", "actions"} else []
        if (not attached and tool != "actions" and sources and sources[0]["id"] == "team-invite"
                and re.search(r"пригла|участник|член|пользовател|человек", query.question, re.I)):
            selected = {"tool": "verified", **navigation(actor, "iam")}
        if tool == "lookup" or selected.get("record_id"):
            require(selected["section"] in caps["sections"], "Нет доступа к разделу", 403)
        if query.mode == "card" or selected.get("record_id"):
            require(query.record, "Сначала откройте карточку")
            readable(s, actor, query.record, query.section)
        if tool in {"answer", "route", "help", "actions"} and (
                query.previous == "Режимы и права помощника" or re.search(
                    r"\b(?:режим|меню|помощник|чат|диалог|поручени|тебя|тебе|тво[ияеё]|умеешь|можешь ли ты)", query.question, re.I)):
            selected["manual"] = describe(profile(actor))
        return actor.id, caps, selected, sources


def check(request, user, caps, sources, records=None, *, force=False):
    with transaction(threaded=True) as s:
        actor = tools.principal(s, request, force=force)
        require(actor.id == user and tools.turn_grants(actor) == caps, "Доступ изменился. Повторите запрос.", 409)
        for hit in sources:
            require(hit["space"] in wiki.spaces(actor) and
                    s.one("SELECT id FROM wiki_pages WHERE id=? AND version=? AND space=?",
                          (hit["id"], hit["version"], hit["space"])), "Инструкция изменилась", 409)
        visible_drive = None
        for ref in records or []:
            if ref["kind"] == "api":
                if force:
                    from . import agent_api
                    agent_api.verify(s, request, actor, ref)
                continue
            if ref["kind"] == "drive":
                from . import drive, knowledge
                if visible_drive is None:
                    visible_drive = drive.entries(s,actor)
                knowledge.verify_drive(s,actor,visible_drive,ref)
                continue
            row = readable(s, actor, ref["id"], ref["kind"])
            require(row["version"] == ref["version"], "Карточка изменилась", 409)
        return actor


def refresh_sources(request, user, caps, handle, work):
    """Preserve a valid attachment when another record goes stale."""
    check(request, user, caps, [], force=True)
    keep = False
    if work.origin:
        try:
            check(request, user, caps, [], [work.origin], force=True)
            keep = True
        except Problem as exc:
            if exc.status not in (403,404,409):
                raise
    dialog_memory.refresh(handle, work.owner, work.revision, keep_origin=keep)
    return dialog_memory.read(handle, work.owner)


def rows_for(request, user, caps, selected):
    with transaction() as s:
        actor = tools.principal(s, request, "lookup", force=True)
        require(actor.id == user and tools.turn_grants(actor) == caps, "Доступ изменился. Повторите запрос.", 409)
        data = tools.lookup(s, actor, selected["section"], selected.get("query", ""),
                            selected.get("mine", False), selected.get("record_id", ""))
        context = []
        expanded = assistant.local_context()
        for record in data["rows"]:
            entry = {k: v for k, v in record.items() if k not in {"id", "version", "tools"}}
            if selected.get("record_id"):
                row = present(s, actor, readable(s, actor, record["id"], data["section"]))
                for field in ("description", "text", "note", "checklist"):
                    if row.get(field):
                        entry[field] = str(row[field])[:7200 if expanded else 1600]
            context.append(entry)
        s.audit(actor.id, "agent.lookup", data["section"], {"returned": len(context)})
        return data, pack(context)[:32768 if expanded else 2600]


async def call_service(job, attachment, progress, legacy_tokens=None):
    """Only the fixed private endpoint receives the scoped material. No headers are forwarded."""
    max_chars = assistant.answer_chars()
    if isinstance(attachment, dict):
        job = {**job, "document":attachment.get("text", ""), "picture":attachment.get("image", "")}
        attachment = None
    files = {"file": attachment} if attachment else None
    async with httpx.AsyncClient(timeout=httpx.Timeout(None, connect=4, write=15), trust_env=False) as client:
        async with client.stream("POST", "http://agent:8010/generate", data={"payload_json": pack(job)},
                                 files=files) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line:
                    continue
                if len(line) > 16000:
                    raise ValueError
                chunk = json.loads(line)
                state = chunk["state"]
                if state == "thinking":
                    progress["thinking"] = True
                elif state == "text":
                    progress.pop("thinking", None)
                    if job["mode"] != "answer" or not isinstance(chunk["text"], str):
                        raise ValueError
                    if legacy_tokens is not None:
                        legacy_tokens.append(chunk["text"])
                    progress["answer"] += chunk["text"]
                    if len(progress["answer"]) > max_chars:
                        raise ValueError
                elif state in {"file", "context"}:
                    progress.pop("thinking", None)
                    if job["mode"] != "route":
                        progress["clipped"] = bool(chunk.get("clipped"))
                        if assistant.local_context():
                            progress.update(tokens=int(chunk["tokens"]), context=int(chunk["context"]))
                            if "thinking_budget" in chunk:
                                progress["thinking_budget"] = int(chunk["thinking_budget"])
                            progress["history_used"] = int(chunk.get("history_used", 0))
                            progress["history_total"] = int(chunk.get("history_total", 0))
                elif state in {"busy", "bad_file", "unavailable", "too_long"}:
                    return {"state": state}
                elif state == "end" and job["mode"] == "answer" and progress["answer"].strip():
                    return {"state": "truncated" if chunk.get("truncated") else "model"}
                elif state == "draft" and job["mode"] == "tasks":
                    return {"state": "draft", "titles": valid_titles(chunk["titles"])}
                elif state == "invalid_action" and job["mode"] == "action":
                    if job.get("effort", "default") == "default":
                        return {"state":"unavailable"}
                    reason = chunk.get("reason")
                    return {"state":"invalid_action", "reason":reason if reason in
                            ("json","fields","key","duplicate","truncated","empty","inventory") else "fields"}
                elif state == "action" and job["mode"] == "action":
                    try:
                        return planning.Choice.model_validate({k:chunk.get(k) for k in ("tool","message","fields")})
                    except ValidationError:
                        if job.get("effort", "default") == "default":
                            return {"state":"unavailable"}
                        return {"state":"invalid_action", "reason":"fields"}
                elif state == "route" and job["mode"] == "route":
                    if chunk["tool"] == "lookup" and chunk["section"] in job["sections"]:
                        require(isinstance(chunk["query"], str) and len(chunk["query"]) <= 100,
                                "Уточните название для поиска")
                        return {"tool": "lookup", "section": chunk["section"], "query": chunk["query"],
                                "mine": chunk["mine"] is True}
                    return {"tool": "help"}
                else:
                    raise ValueError
    raise ValueError


def valid_titles(titles):
    require(isinstance(titles, list) and 0 < len(titles) <= 8, "Нужны названия от 1 до 8 задач")
    require(all(isinstance(t, str) and 1 <= len(t.strip()) <= 200 for t in titles),
            "Сократите названия задач до 200 символов")
    return [tools.safe_text(t.strip()) for t in titles]


def simple_lookup(selected, query):
    return (selected["tool"] == "lookup" and not selected.get("record_id")
            and not re.search(r"сводк|итог|резюм|опиши|сравн|кратко|проанализ|суммир", query.question, re.I))


async def process(request, query, attachment, user, caps, selected, sources, progress, history):
    job = {"question": query.question, "previous": query.previous}
    if selected["tool"] == "chat":
        from . import dialog
        return await dialog.run(request,query,user,caps,selected,sources,progress,history)
    if selected["tool"] == "fill":
        result = await suggest_fields(request, selected["body"], user, selected["form"], selected["context"], progress)
        return {"state":"form", **result}
    if selected["tool"] == "actions":
        return await actions(request, user, caps, query, selected, attachment, progress, sources, history)
    manual = selected.get("manual", "")
    typed_status = bool(selected.get("suggest"))
    if selected["tool"] == "route":
        selected = await call_service({**job, "mode": "route", "sections": caps["sections"]}, None, progress)
        if "state" in selected:
            return selected
    if selected["tool"] == "lookup" or selected.get("record_id"):
        data, context = await run_in_threadpool(rows_for, request, user, caps, selected)
        history.extend(data["rows"])
        if selected["tool"] == "tasks":
            progress.update(data, sources=[])
        else:
            progress.update(data, sources=[], page=data["section"])
        if selected.get("suggest"):
            progress["suggest"] = selected["suggest"]
            progress["exact"] = (typed_status and data["count"] == 1 and
                                 data["rows"][0]["title"].casefold() == selected["query"].casefold())
        if not data["count"] or simple_lookup(selected, query):
            return {"state": "records"}
    else:
        context = ""
        if selected["tool"] == "help" and not (sources or manual or attachment):
            return {"state": "empty"}
        if selected["tool"] == "help" and sources:
            progress["sources"] = sources
            first = sources[0]
            context = (assistant.numbered_sources(sources) if assistant.local_context()
                       else first["title"] + "\n" + first["text"])
            actor = await run_in_threadpool(check, request, user, caps, sources)
            progress.update(navigation(actor, HINTS.get(first["id"], "")))
        if manual:
            context = ("Справка портала для текущей сессии\n" + manual + "\n\n" + context)[:32768]
    mode = "tasks" if selected["tool"] == "tasks" else "answer"
    return await call_service({**job, "mode": mode, "context": context}, attachment, progress)


async def stream(request, query, attachment, user, caps, selected, sources):
    progress = {"sources": sources if selected["tool"] == "help" else [], "answer": ""}
    uses_model = not simple_lookup(selected, query)
    if uses_model and not assistant.BUSY.acquire(blocking=False):
        yield pack({"state": "busy", "sources": sources}) + "\n"
        return
    # The panel only shows the latest search. Earlier records may still inform the model.
    work = selected.get("work")
    history = list(work.references) if work else []
    sent_text = False
    task = asyncio.create_task(process(request, query, attachment, user, caps, selected, sources, progress, history))
    try:
        limit = assistant.local_deadline() if assistant.local_context() else LIMIT
        if work:
            from . import dialog
            limit = dialog.time_limit()
        if selected["tool"] == "chat" and caps.get("code"):
            from . import lab
            limit += lab.MAX_RUNS * lab.wait_limit()
        async with asyncio.timeout(limit):
            yield pack({**progress, "state": "generating", "limit": limit}) + "\n"
            while True:
                await asyncio.wait({task}, timeout=1.5)
                snapshot = progress.copy()
                snapshot["sources"] = list(progress["sources"])
                if "team" in snapshot:
                    snapshot["team"] = [dict(item) for item in progress["team"]]
                done = task.done()
                result = task.result() if done else {"state": "generating"}
                if done:
                    snapshot.pop("thinking", None)
                    if result["state"] in {"unavailable", "busy"}:
                        snapshot["answer"] = ""
                        if not snapshot.get("rows"):
                            snapshot["sources"] = list(sources)
                first_text = not sent_text and bool(snapshot["answer"])
                checked = work.pages + snapshot["sources"] if work else snapshot["sources"]
                await run_in_threadpool(check, request, user, caps, checked,
                                        history.copy(), force=done or first_text)
                if done and selected.get("remember"):
                    if work.turns and (query.attachment or selected.get("raw") or progress.get("opened_file")):
                        work.turns[-1]["вложение"] = work.file
                    result["dialog"] = await run_in_threadpool(dialog_memory.save, query.dialog, work)
                    result.update(dialog_info(work))
                sent_text = sent_text or first_text
                yield pack({**snapshot, **result}) + "\n"
                if done:
                    return
    except Problem as exc:
        if work and query.dialog and exc.status in (403,404,409) and (work.references or work.pages):
            with suppress(Problem):
                fresh = await run_in_threadpool(refresh_sources, request, user, caps, query.dialog, work)
                yield pack({"state":"changed", "dialog":query.dialog, **dialog_info(fresh),
                            "detail":exc.message + " Ваши сообщения сохранены. Повторите запрос."}) + "\n"
                return
        yield pack({"state": "changed", "detail": exc.message, "access_changed":exc.status in (401,403,404,409)}) + "\n"
    except ERRORS as exc:
        log.warning("agent stopped: %s", type(exc).__name__)
        yield pack({"state": "timeout" if isinstance(exc, TimeoutError) else "unavailable"}) + "\n"
    finally:
        task.cancel()
        try:
            with suppress(asyncio.CancelledError, Problem, *ERRORS):
                await task
        finally:
            if uses_model:
                assistant.BUSY.release()


class Forget(BaseModel):
    dialog: str = Field(pattern=r"^[A-Za-z0-9_-]{32}$")


@router.post("/api/v1/agent/forget", tags=["Помощник"])
def forget(request: Request, body: Forget):
    with transaction() as s:
        actor = tools.principal(s, request)
        with join_request(s):
            dialog_memory.forget(body.dialog,tools.dialog_owner(request, actor.id, tools.turn_grants(actor)))
    return {"state":"cleared"}


@router.post("/api/v1/agent/ask", tags=["Помощник"])
async def ask(request: Request):
    # Authenticate before reading multipart content. Close Starlette spool files before streaming.
    with_session = await run_in_threadpool(authenticated, request)
    async with request.form(max_files=1, max_fields=1) as form:
        try:
            query = Query.model_validate_json(form.get("query", ""))
        except (ValidationError, TypeError):
            raise Problem(422, "Проверьте вопрос и выбранный режим") from None
        # Older portal tabs send auto + with_tools. Route these requests through the same planner.
        if query.mode == "auto" and query.with_tools and assistant.local_context():
            query.mode = "chat"
        file = form.get("file")
        require(not (file and query.attachment), "Выберите одно вложение.")
        require(query.mode == "chat" or not (query.attachment or query.quote or query.reply_to),
                "Откройте диалог.")
        attached = file is not None or query.attachment is not None
        user, caps, selected, sources = await run_in_threadpool(prepare, request, query, attached)
        require(user == with_session, "Аккаунт сменился", 409)
        attachment = None
        if file is not None:
            ext = Path(getattr(file, "filename", "") or "").suffix.lower()
            require(ext in FILE_TYPES or query.mode == "chat" and ext in (".tsv",".xlsx"),
                    "Поддерживаются PDF, DOCX, TXT, MD, CSV, TSV, XLSX, PNG, JPEG и WebP")
            data = await file.read(MAX_BYTES + 1)
            require(0 < len(data) <= MAX_BYTES, "Выберите непустой файл до 8 МиБ", 413)
            attachment = ("upload" + ext, data, "application/octet-stream")
    tool = selected["tool"]
    if tool == "chat" and attachment:
        title = drive.clean_name(file.filename)
        await run_in_threadpool(attach_upload, request, user, caps, selected, title, attachment[1])
    if tool == "actions":
        if query.revision:
            spec = query.revision
            selected["source"] = ((spec.places, spec.rows, len(spec.rows)), spec.category)
        elif attachment and attachment[0].endswith(".csv") and (selected["initial"]["tool"] == "inventory" or
                re.search(r"оборуд|инвентар|каталог|склад|импорт", query.question,re.I)):
            require(caps["attach"] and "rooms" in caps["sections"] and "equipment" in caps["sections"],
                    "Нет доступа к импорту оборудования", 403)
            selected["source"] = (await run_in_threadpool(inventory_csv.parse,attachment[1]),
                                  selected["initial"].get("category","free"))
    if tool == "inventory":
        require(attachment and attachment[0].endswith(".csv"), "Для импорта оборудования сохраните таблицу как CSV")
        return await run_in_threadpool(inventory_draft, request, user, attachment[1], selected["category"], query.question)
    if tool == "capabilities":
        return {"state":"capabilities", "answer":selected["answer"]}
    if tool == "navigate":
        return {"state": "navigate", "page": selected["page"], "tab": selected.get("tab"), "direct": True}
    if tool == "invite":
        match = re.search(r"[^\s,;<>]+@[^\s,;<>]+", query.question)
        return {"state": "invite", "email": match[0].rstrip(".") if match else ""}
    if tool == "create":
        return {"state": "draft", "titles": valid_titles(selected["titles"]), "typed": True}
    if tool == "verified":
        return {"state": "verified", "answer": sources[0]["text"], "sources": sources,
                "page": selected.get("page"), "tab": "pending" if selected.get("page") else None}
    return StreamingResponse(stream(request, query, attachment, user, caps, selected, sources),
                             media_type="application/x-ndjson", headers={"X-Accel-Buffering": "no"})


def number_duplicates(question):
    text = question.casefold()
    if re.search(r"\b(?:не (?:про)?нумеру|без (?:номеров|нумерац))", text):
        return False
    return bool(re.search(r"нумер|переимен|(?:добав|постав|простав|присво)\w*\s+(?:цифр|номер)|"
                          r"(?:дубл|совпад|повтор|одинаков)\w*.{0,50}\b1\s*[,./-]\s*2\b", text))


def inventory_draft(request, user, data, category, question):
    parsed = inventory_csv.parse(data)
    with transaction() as s:
        actor = tools.principal(s, request, force=True)
        require(actor.id == user, "Аккаунт сменился", 409)
        inventory_csv.access(actor, capabilities(actor))
        return inventory_csv.draft(s, actor, parsed, category, number_all=number_duplicates(question))


def authenticated(request):
    with transaction() as s:
        return tools.principal(s, request).id


async def actions(request, user, caps, query, selected, attachment, progress, sources, history):
    source = selected.get("source")
    assistant_input, forms, inventory = await run_in_threadpool(
        planning.setup, request, user, source, query.prior, number_all=not query.revision and number_duplicates(query.question))
    if selected.get("manual") and not inventory:
        assistant_input["справка помощника"] = selected["manual"]
    if inventory:
        attachment = None  # The original codes and quantities stay in the portal.
    records = {}
    job = {"question":query.question, "previous":query.previous}
    for step in range(3):
        await run_in_threadpool(check, request, user, caps, [], history)
        material = pack(assistant_input)
        require(len(material) <= 32768, "Слишком много данных для выбора операции. Сократите таблицу или запрос.")
        decision = await call_service({**job, "mode":"action", "context":material}, attachment, progress)
        if not isinstance(decision, planning.Choice):
            return decision
        op = decision.tool
        require(op in assistant_input["API"], "Операция не входит в доступный список. Уточните поручение.",403)
        if op == "answer":
            selected = {"tool": "help" if sources and not attachment else "answer",
                        "manual": selected.get("manual", "")}
            return await process(request, query, attachment, user, caps, selected, sources, progress, history)
        if op == "lookup":
            args = decision.args()
            section = args.get("section")
            require(section in caps["sections"], "Запросите поиск в доступном разделе",403)
            data,_ = await run_in_threadpool(rows_for,request,user,caps,
                {"section":section,"query":args.get("query",""),"mine":args.get("mine")=="true"})
            history.extend(data["rows"])
            progress.update(data, page=section)
            records = {str(i):r for i,r in enumerate(data["rows"],1)}
            assistant_input["результат поиска"] = {i:{k:v for k,v in r.items() if k not in ("id","version")}
                                                for i,r in records.items()}
            assistant_input["API"].update(planning.arguments_for(records))
            if step == 1:
                assistant_input["API"].pop("lookup",None)
            continue
        if op == "show":
            require(progress.get("section"), "Уточните раздел для поиска.")
            return {"state":"records"}
        await run_in_threadpool(check, request, user, caps, [], history, force=True)
        result = planning.offer(decision, forms, records, inventory)
        if op == "ask" and inventory:
            result["revision"] = inventory["spec"]
        if op == "inventory" and not query.revision and selected["initial"].get("category") == "dean":
            result["spec"]["category"] = "dean"
        result["proposal_note"] = decision.message
        return result
    return {"state":"records"}


async def suggest_fields(request, body, user, form, context, progress):
    result = await call_service({"mode":"action","context":context,"question":body.question},None,progress)
    await run_in_threadpool(planning.form_context,request,body,user)
    require(isinstance(result,planning.Choice),"Помощник не смог заполнить шаблон",503)
    if result.tool=="ask":
        return {"fields":[],"rows":[],"message":result.message}
    return planning.populate(result,form)


@router.post("/api/v1/agent/compose-form", tags=["Помощник"])
async def compose_form(request: Request, body: planning.Fill):
    user,form,context,caps = await run_in_threadpool(planning.form_context,request,body)
    if "application/x-ndjson" in request.headers.get("accept",""):
        selected = {"tool":"fill","body":body,"form":form,"context":context}
        return StreamingResponse(stream(request, Query(question=body.question), None, user, caps, selected, []),
                                 media_type="application/x-ndjson", headers={"X-Accel-Buffering":"no"})
    require(assistant.BUSY.acquire(blocking=False),"Помощник занят. Повторите чуть позже.",409)
    try:
        async with asyncio.timeout(assistant.local_deadline() if assistant.local_context() else LIMIT):
            return await suggest_fields(request,body,user,form,context,{})
    except ERRORS:
        raise Problem(503,"Не удалось получить предложение. Попробуйте ещё раз.") from None
    finally:
        assistant.BUSY.release()
