from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import os
import re
import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

ROOT = Path(__file__).resolve().parent.parent


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Auth(Schema):
    groups_claim: str
    membership_ttl: int = Field(ge=0, le=900)
    trusted_group: str
    team_group: str
    chief_group: str
    organiser_group: str
    stock_group: str
    finance_group: str
    integrations_group: str


class Direction(Schema):
    name: str
    members: str
    leads: str
    replies: str
    decisions: str


class Service(Schema):
    name: str
    url: str
    groups: list[str]
    icon: str = "link"
    order: int = 0


class Category(Schema):
    name: str
    approval: str = Field(pattern="^(none|owner|dean|urm|venue)$")


class Room(Schema):
    id: str
    title: str
    visible: bool = False
    warehouse: bool | None = None


class Telegram(Schema):
    queue_chat: int = 0
    queue_thread: int = 0
    finance_chat: int = 0
    finance_thread: int = 0
    routes: dict[str, int] = {}


class Notifications(Schema):
    queue: bool = True
    status_to_organizer: bool = True
    messages_to_organizer: bool = True
    direction_topics: bool = True


class TaskTemplate(Schema):
    key: str
    trigger: str
    title: str
    directions: list[str] = []
    priority: str = "normal"


class DocumentTemplate(Schema):
    key: str
    version: int
    categories: list[str]
    title: str
    text: str
    hint: str


SOURCE_OPERATIONS = {
    "source.test": "Проверка подключения", "source.preview": "Пробный импорт",
    "source.sync": "Ручное обновление", "source.scheduled": "Обновление по расписанию",
    "hook.sync": "Вебхук · запустить обновление", "hook.import": "Вебхук · принять записи",
    "source.code": "Загрузка кода", "source.activate": "Активация версии",
    "calendar.export": "Публикация в CalDAV", "external.convert": "Создание заявок",
    "external.note": "Локальные примечания и связи",
}


def source_limits(key):
    endpoint = cfg().sources.get(key)
    allowed = set(SOURCE_OPERATIONS)
    if endpoint and endpoint.operations is not None:
        allowed.intersection_update(endpoint.operations)
    if not endpoint or not endpoint.writeback_calendar:
        allowed.discard("calendar.export")
    if not endpoint or not endpoint.hook_secret_ref:
        allowed -= {"hook.sync", "hook.import"}
    return allowed


def source_operations(row):
    return source_limits(row["id"]).intersection(row.get("operations", SOURCE_OPERATIONS))


class Endpoint(Schema):
    url: str = ""
    secret_ref: str = ""
    username: str = ""
    slot: str = ""
    directions: list[str] = []
    entities: list[str] = []
    owner: str = ""
    events: list[str] = []
    adapter: str = ""
    title: str = ""
    visibility: str = "team"
    room: str = ""
    impact: str = "info"
    interval_minutes: int = Field(default=0, ge=0)
    hook_secret_ref: str = ""
    channel: str = ""
    operations: list[str] | None = None
    writeback_calendar: bool = False
    owners: dict[str, str] = {}
    links: dict[str, str] = {}


class Config(Schema):
    timezone: str
    auth: Auth
    directions: dict[str, Direction]
    services: list[Service]
    categories: dict[str, Category]
    rooms: list[Room]
    telegram: Telegram
    notifications: Notifications = Field(default_factory=Notifications)
    retention_days: int = Field(ge=1)
    max_upload_mb: int = Field(ge=1, le=20)
    task_templates: list[TaskTemplate]
    document_templates: list[DocumentTemplate]
    compensation_template: str
    sources: dict[str, Endpoint]
    runner_slots: list[str]
    webhooks: dict[str, Endpoint]
    mattermost: dict[str, Endpoint]
    mattermost_users: dict[str, str] = {}
    calendar_window_days: int = Field(ge=1, le=730)
    calendar_urls: list[str] = []

    @model_validator(mode="before")
    @classmethod
    def legacy_checkout_config(cls, values):
        if isinstance(values, dict) and "quick_loan_hours" in values:
            return {k:v for k,v in values.items() if k != "quick_loan_hours"}
        return values

    @model_validator(mode="after")
    def validate_links(self):
        ZoneInfo(self.timezone)
        if not set(self.telegram.routes) <= self.directions.keys():
            raise ValueError("Маршрут Telegram указывает неизвестное направление")
        audiences = {}
        for key, chat in self.telegram.routes.items():
            direction = self.directions[key]
            readers = frozenset({direction.members, direction.leads} - {self.auth.chief_group})
            if not chat or audiences.setdefault(chat, readers) != readers:
                raise ValueError("Для разного круга читателей укажите разные приватные группы")
        for chat in (self.telegram.queue_chat, self.telegram.finance_chat):
            if chat and chat in audiences:
                raise ValueError("Для очереди и финансов нужны отдельные приватные чаты")
            if chat:
                audiences[chat] = None
        if set(self.categories) != {"personal","free","dean","urm","venue"}:
            raise ValueError("Требуются пять категорий выдачи")
        # Read existing portal.yaml installations with the previous approval label.
        dean = self.categories["dean"]
        if dean.approval == "dean":
            dean.approval = "none"
        if dean.name == "Вынос по приказу":
            dean.name = "ТГ · приказ между зданиями"
        if len({r.id for r in self.rooms}) != len(self.rooms):
            raise ValueError("Повтор ID помещения")
        for s in self.services:
            if urlsplit(s.url).scheme != "https":
                raise ValueError("Ссылка сервиса должна использовать HTTPS")
        for slot in self.runner_slots:
            if not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", slot):
                raise ValueError("Некорректное имя слота")
        configured_slots=[e.slot for e in self.sources.values() if e.slot]
        if len(configured_slots)!=len(set(configured_slots)) or not set(configured_slots)<=set(self.runner_slots):
            raise ValueError("Каждому Python-источнику назначьте свой разрешённый слот")
        for entry in self.sources.values():
            if entry.operations is not None and not set(entry.operations) <= SOURCE_OPERATIONS.keys():
                raise ValueError("Источник указывает неизвестную операцию")
        for collection in (self.sources,self.webhooks,self.mattermost):
            for entry in collection.values():
                if not set(entry.directions)<=set(self.directions):
                    raise ValueError("Источник или маршрут ссылается на неизвестное направление")
                for ref in (entry.secret_ref,entry.hook_secret_ref):
                    if ref and not re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}",ref):
                        raise ValueError("Ожидается имя переменной секрета")
        entity_types={"equipment","stock","room","calendar","event","request","task","purchase","document","message"}
        for key,src in self.sources.items():
            if src.adapter not in {"","demo","python","ics","caldav"} or not src.entities or not set(src.entities)<=entity_types:
                raise ValueError(f"Проверьте adapter и entities источника {key}")
            if src.visibility not in {"private","team","public"} or src.impact not in {"info","warn","block"} or src.impact=="block" and not src.room:
                raise ValueError(f"Проверьте видимость, режим и помещение источника {key}")
        if any(not url.startswith("https://") for url in self.calendar_urls):
            raise ValueError("Для общих календарей требуется HTTPS")
        if set(self.mattermost)-set(self.directions):
            raise ValueError("Неизвестное направление Mattermost")
        for t in self.task_templates:
            if not set(t.directions)<=set(self.directions):
                raise ValueError(f"Шаблон {t.key} ссылается на неизвестное направление")
        return self


@lru_cache
def cfg():
    path = Path(os.environ.get("PORTAL_CONFIG", ROOT / "config/portal.yaml"))
    return Config.model_validate(yaml.safe_load(path.read_text()))


def secret(name, default=""):
    file = os.environ.get(name + "_FILE")
    return Path(file).read_text().strip() if file else os.environ.get(name, default)


def demo():
    return os.environ.get("APP_MODE", "production") == "demo"


def data_dir():
    return Path(os.environ.get("DATA_DIR", "./var")).resolve()


def base_url():
    return os.environ.get("PUBLIC_URL", "http://127.0.0.1:8000" if demo() else "").rstrip("/")


def enabled(key):
    return os.environ.get(key, "0").lower() in {"1", "true", "yes"}


def check_runtime():
    cfg()
    if not demo():
        if len(secret("APP_SECRET")) < 32 or not base_url().startswith("https://"):
            raise ValueError("Production требует APP_SECRET длиной от 32 символов и PUBLIC_URL c HTTPS")
        if not os.environ.get("OIDC_ISSUER","").startswith("https://") or not os.environ.get("OIDC_CLIENT_ID") or not secret("OIDC_CLIENT_SECRET"):
            raise ValueError("Настройте отдельный OIDC provider и секрет клиента")
        if not secret("AUTHENTIK_API_TOKEN"):
            raise ValueError("Нужен AUTHENTIK_API_TOKEN для актуализации прав")
