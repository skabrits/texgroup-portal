"""Group role presets and optional, explicit subsets of operations."""
from .config import cfg

ACTIONS={
 "series.create":"series","series.generate":"series","series.skip":"series","series.update":"series",
 "request.create":"requests","request.edit":"requests","request.submit":"requests","request.change":"requests","request.decide":"requests",
 "message.send":"messages","message.reply":"messages","room.save":"rooms","equipment.save":"equipment","equipment.autoapprove":"equipment",
 "calendar.block":"events","calendar.unblock":"events",
 "stock.consent":"bookings","stock.reserve":"bookings","stock.approval":"bookings","stock.issue":"bookings","stock.return":"bookings","stock.consume":"bookings",
 "stock.take":"bookings","stock.give_back":"bookings","stock.ask":"bookings","stock.withdraw":"bookings",
 "stock.deliver":"bookings","stock.collect":"bookings",
 "stock.move":"bookings","stock.cancel":"bookings","task.save":"tasks","task.comment":"tasks","document.save":"documents",
 "purchase.save":"purchases","purchase.receive":"purchases","purchase.correct":"purchases","compensation.create":"compensations",
 "compensation.send":"compensations","event.archive":"events","event.restore":"events","event.delete":"events",
 "source.save":"sources","source.activate":"sources","source.test":"sources","source.preview":"sources","source.sync":"sources",
 "external.convert":"external","external.note":"external","telegram.link":"profile","telegram.unlink":"profile",
 "token.create":"tokens","token.revoke":"tokens","job.retry":"jobs","job.resolve":"jobs","calendar.export":"events"}
KINDS={"series","rooms","equipment","requests","events","bookings","tasks","documents","purchases","compensations","sources","external","messages","movements","files","jobs","tokens"}

SECTIONS = {
    "Заявки и переписка": {
        "request.create": "Создавать черновики", "request.edit": "Редактировать заявки",
        "request.submit": "Подавать заявки", "request.change": "Предлагать изменения",
        "request.rehearsal": "Запрашивать репетицию",
        "message.send": "Писать как организатор", "message.reply": "Отвечать от техгруппы",
        "request.approve": "Утверждать", "request.reject": "Отклонять",
        "request.revise": "Возвращать на доработку", "request.clarify": "Запрашивать уточнения",
        "external.convert": "Создавать заявку по внешнему событию",
    },
    "Календарь и мероприятия": {
        "series.create": "Создавать серии", "series.update": "Изменять серии",
        "series.generate": "Готовить следующий год", "series.skip": "Пропускать год",
        "calendar.block": "Блокировать время", "calendar.unblock": "Снимать блокировку",
        "calendar.export": "Публиковать в CalDAV", "event.archive": "Архивировать",
        "event.restore": "Восстанавливать", "event.delete": "Удалять",
    },
    "Самообслуживание": {
        "stock.take": "Брать оборудование на себя", "stock.give_back": "Возвращать взятое",
        "stock.deliver": "Переносить всё своё в помещение", "stock.collect": "Забирать оборудование из помещения",
        "stock.ask": "Запрашивать личную вещь", "stock.withdraw": "Отменять свой запрос",
    },
    "Склад": {
        "room.save": "Редактировать помещения", "equipment.save": "Вести каталог",
        "stock.reserve": "Бронировать", "stock.cancel": "Отменять бронь",
        "stock.approval": "Фиксировать внешние согласования", "stock.issue": "Выдавать",
        "stock.return": "Принимать возвраты", "stock.move": "Перемещать", "stock.consume": "Списывать",
    },
    "Задачи и документы": {
        "task.save": "Вести задачи", "task.comment": "Комментировать задачи",
        "document.save": "Редактировать черновики", "document.sent": "Фиксировать отправку",
        "document.confirmed": "Подтверждать документы", "document.declined": "Фиксировать отказ",
        "external.note": "Дополнять внешние записи",
    },
    "Закупки и компенсации": {
        "purchase.save": "Вести закупки и чеки", "purchase.receive": "Оформлять приход",
        "purchase.correct": "Исправлять приход", "compensation.create": "Собирать пакеты",
        "compensation.send": "Отправлять на компенсацию",
    },
    "Интеграции": {
        "source.save": "Настраивать источники", "source.sync": "Запускать импорт",
        "source.test": "Проверять подключение", "source.preview": "Пробный импорт",
        "source.code": "Загружать адаптер", "source.activate": "Активировать адаптер",
        "job.retry": "Повторять задания", "job.resolve": "Подтверждать доставку",
    },
    "Личный кабинет": {
        "token.create": "Выпускать ключи API", "telegram.link": "Привязывать Telegram",
        "stock.consent": "Согласовывать выдачу своей вещи",
        "equipment.autoapprove": "Настраивать автосогласование своих вещей",
    },
}
PERSONAL = set(SECTIONS["Личный кабинет"])
SELF_SERVICE = set(SECTIONS["Самообслуживание"])
STOCK = set(SECTIONS["Склад"]) | {"calendar.block", "calendar.unblock"}
FINANCE = set(SECTIONS["Закупки и компенсации"])
INTEGRATE = set(SECTIONS["Интеграции"]) | {"external.note"}
WORK = set(SECTIONS["Задачи и документы"])
DECISIONS = {"request.approve", "request.clarify", "request.revise", "request.reject"}
LIFECYCLE = {"event.archive", "event.restore", "event.delete"}
ORGANIZE = (set(SECTIONS["Заявки и переписка"]) - DECISIONS - {"message.reply"}) | {
    "series.create", "series.generate", "series.update", "series.skip"}
LIMIT = "portal:ops:"
READ = LIMIT + "read:"
RESOURCE_KINDS = KINDS - {"tokens"}
GUIDE_EDITOR = "portal:guide-editor"
DEV_READER = "portal:dev-reader"
DEV_EDITOR = "portal:dev-editor"
KEY_MANAGER = "portal:room-keys"
ROSTER_READER = "portal:roster-reader"
KEY_OPERATIONS = {"room.keys": "Вести допуски к ключам и готовить списки для вахты"}
WIKI_OPERATIONS = {
    "wiki.guide.create": "Создавать инструкции для пользователей",
    "wiki.guide.edit": "Править, перемещать и восстанавливать инструкции",
    "wiki.dev.create": "Создавать страницы для разработчиков",
    "wiki.dev.edit": "Править, перемещать и восстанавливать страницы разработчиков",
}
# The handbook has its own session-only routes. It is not a record registry or a token scope.
AGENT_OPERATIONS = {
    "agent.lookup": "Искать и разбирать доступные записи",
    "agent.code": "Запускать изолированные вычисления Python",
    "agent.apps": "Обращаться к подключённым приложениям",
    "agent.web": "Искать в интернете",
    "agent.attach": "Загружать документы и фото в диалог",
    "agent.propose": "Поручать изменения в портале",
    "agent.auto": "Включать автоподтверждение в диалоге",
    "agent.auto_invite": "Разрешать автоподтверждение приглашений IAM",
}
DRIVE_OPERATIONS = {
    "drive.read": "Открывать Диск и скачивать файлы",
    "drive.write": "Загружать файлы и вести папки",
    "drive.share": "Предоставлять группам доступ к своим материалам",
}
GROUP_SECTIONS = {**SECTIONS, "Ключи помещений": KEY_OPERATIONS, "Диск": DRIVE_OPERATIONS,
                  "База знаний": WIKI_OPERATIONS, "Помощник": AGENT_OPERATIONS}
# Existing v1 endpoints dispatch several business operations based on the payload.
ENDPOINT = {**{op:"request.decide" for op in DECISIONS}, "request.rehearsal":"request.change",
            "document.sent":"document.save", "document.confirmed":"document.save", "document.declined":"document.save"}
ACTION_KIND = {**ACTIONS, "source.code":"sources", **{op:ACTIONS[parent] for op, parent in ENDPOINT.items()}}
ACTION_KIND.update(dict.fromkeys(WIKI_OPERATIONS, "wiki"))
ACTION_KIND.update(dict.fromkeys(AGENT_OPERATIONS, "agent"))
ACTION_KIND.update(dict.fromkeys(DRIVE_OPERATIONS, "drive"))
ACTION_KIND.update(dict.fromkeys(KEY_OPERATIONS, "rooms"))


def resource_bundles():
    auth = cfg().auth
    result = {}
    common = {"rooms", "equipment", "events", "bookings", "sources", "external", "files"}
    organizer = common | {"series", "requests", "messages"}
    team = organizer | {"tasks", "documents"}
    def add(role, resources):
        result.setdefault(role, set()).update(resources)
    add(auth.team_group, team)
    add(auth.organiser_group, organizer)
    add(auth.chief_group, RESOURCE_KINDS - {"jobs"})
    add(auth.stock_group, common | {"movements"})
    add(KEY_MANAGER, {"rooms"})
    add(auth.finance_group, {"purchases","compensations","rooms","equipment","external","files","sources"})
    add(auth.integrations_group, {"jobs", "sources", "external", "files"})
    return result


def resources(roles):
    mapping = resource_bundles()
    return {"bookings","equipment"}.union(*(mapping.get(role, set()) for role in roles))


def actions_for_resources(roles, allowed):
    actions = {op for op in available(roles) if ACTION_KIND[op] not in RESOURCE_KINDS or ACTION_KIND[op] in allowed}
    if "rooms" not in allowed:
        actions -= {"stock.deliver", "stock.collect"}
    return actions if "equipment" in allowed else actions - SELF_SERVICE


DIRECTIONAL = DECISIONS | {"message.reply", "calendar.export"}


def bundles():
    auth = cfg().auth
    result = {}
    def add(role, actions):
        result.setdefault(role, set()).update(actions)
    add(auth.stock_group, STOCK | SELF_SERVICE)
    add(auth.finance_group, FINANCE)
    add(auth.integrations_group, INTEGRATE)
    add(auth.organiser_group, ORGANIZE)
    add(auth.trusted_group, WORK | SELF_SERVICE)
    add(auth.chief_group, STOCK | SELF_SERVICE | FINANCE | ORGANIZE | LIFECYCLE | DIRECTIONAL)
    add(auth.chief_group, WIKI_OPERATIONS)
    add(auth.chief_group, KEY_OPERATIONS)
    add(KEY_MANAGER, KEY_OPERATIONS)
    add(auth.team_group, DRIVE_OPERATIONS)
    add(auth.chief_group, DRIVE_OPERATIONS)
    add(GUIDE_EDITOR, {"wiki.guide.create", "wiki.guide.edit"})
    add(DEV_EDITOR, {"wiki.dev.create", "wiki.dev.edit"})
    for direction in cfg().directions.values():
        add(direction.replies, {"message.reply"})
        add(direction.decisions, DECISIONS | {"calendar.export"})
    return result


def available(roles):
    presets = bundles()
    return PERSONAL.union(AGENT_OPERATIONS, *(presets.get(role, set()) for role in roles))


def grants(state, ids):
    """Intersect projections per group before combining permissions across groups."""
    roles, operations = set(), set()
    limited = False
    restrict_read = False
    readable = set()
    for key in ids:
        want = state["desired"]["groups"].get(key)
        done = state["published"]["groups"].get(key)
        if not want or not done:
            continue
        common = set(want["roles"]) & set(done["roles"])
        roles.update(common)
        group_resources = resources(common)
        for group in (want, done):
            if group.get("resources") is not None:
                restrict_read = True
                group_resources.intersection_update(group["resources"])
        # An additive role grant must not restore a restricted user's implicit sections.
        if any(g.get("roles_only") or g.get("direction_only") for g in (want, done)):
            bundles_by_role = resource_bundles()
            group_resources.intersection_update(set().union(*(bundles_by_role.get(r, ()) for r in common)))
        readable.update(group_resources)
        allowed = available(common)
        for group in (want, done):
            if group.get("resources") is not None:
                # Directional roles may be held in a separate group from membership.
                limited = True
                allowed.intersection_update(actions_for_resources(common, group["resources"]))
            if group.get("operations") is not None:
                limited = True
                allowed.intersection_update(group["operations"])
        operations.update(allowed)
        for direction, info in cfg().directions.items():
            for action in allowed & DIRECTIONAL:
                role = info.replies if action == "message.reply" else info.decisions
                if {cfg().auth.chief_group, role} & common:
                    operations.add(action + "/" + direction)
    if restrict_read:
        roles.add(READ)
        roles.update(READ + kind for kind in readable)
    if limited:
        roles.add(LIMIT)
        roles.update(LIMIT + op for op in operations)
    return roles
