"""The only outbound search boundary. Results are for a terminal answer, never a tool call."""
import asyncio
import hashlib
from collections import OrderedDict, deque
from copy import deepcopy
from email.utils import parsedate_to_datetime
import time
import html
import ipaddress
import json
import re
from urllib.parse import urlsplit

import httpx

from .db import require

BASE = "http://searxng:8080"
MAX_QUERY = 320
MAX_RESULTS = 5
COMMAND = re.compile(r"^(?:пожалуйста[, ]+)?загугли(?:те)?(?=$|[\s,:])[\s,:]*", re.I)
SUGGEST = (
    "Предложить поиск публичных сведений в интернете, когда нужны свежие данные или внешняя документация. "
    "Поле query — короткая поисковая фраза до 320 знаков без личных или внутренних данных. "
    "Пользователь проверит запрос до отправки."
)
REUSE = "Ответить по уже найденным веб-источникам, например сравнить их или уточнить вывод. Поля пустые."
CONTROLS = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


def explicit(question):
    match = COMMAND.match(question)
    return question[match.end():].strip() if match else None


def validate(text):
    text = text.strip()
    require(0 < len(text) <= MAX_QUERY and not CONTROLS.search(text),
            "Укажите поисковый запрос в одну строку до 320 знаков.")
    require(not re.search(r"(^|\s)!!?\S", text), "Уберите команды с ! из поискового запроса.")
    return text


def plain(value, limit):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<[^>]{1,500}>", " ", html.unescape(value[:4096]))
    return " ".join(CONTROLS.sub(" ", text).split())[:limit]


def public_host(url):
    # The network reader validates each destination again before connecting.
    if not isinstance(url, str) or len(url) > 2048 or CONTROLS.search(url) or re.search(r"[\s\\]", url):
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or parts.username is not None or parts.port not in (None, 80, 443):
            return ""
        host = (parts.hostname or "").rstrip(".").encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError):
        return ""
    if len(host) > 253 or "." not in host or host.endswith((".local", ".localhost", ".internal", ".lan", ".home.arpa")):
        return ""
    try:
        return host if ipaddress.ip_address(host).is_global else ""
    except ValueError:
        # Disallow non-canonical numeric IP forms interpreted as local addresses by browsers.
        if not re.fullmatch(r"[a-z][a-z0-9-]*", host.rsplit(".", 1)[1]):
            return ""
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")):
            return ""
        return host


def results(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        raise ValueError("Invalid SearXNG response")
    hits, seen = [], set()
    for row in payload["results"][:60]:
        if not isinstance(row, dict):
            continue
        url = row.get("url")
        host = public_host(url)
        if not host:
            continue
        key = url.partition("#")[0].rstrip("/")
        title = plain(row.get("title"), 180)
        snippet = plain(row.get("content"), 700)
        if key in seen or not (title or snippet):
            continue
        hits.append({"url": url, "host": host, "title": title or host, "snippet": snippet})
        seen.add(key)
        if len(hits) == MAX_RESULTS:
            break
    if not hits and payload.get("unresponsive_engines"):
        raise ValueError("No usable results from search engines")
    return hits


async def request_payload(text, *, engine=None):
    form = {"q": validate(text), "format": "json", "categories": "general", "language": "ru-RU", "safesearch": "1"}
    if engine:  # Operator's synthetic single-engine diagnostic.
        form["engines"] = engine
        del form["categories"]
    async with asyncio.timeout(18), httpx.AsyncClient(trust_env=False, timeout=16) as client:
        async with client.stream("POST", BASE + "/search", data=form,
                                 headers={"Accept": "application/json", "Accept-Encoding": "identity"}) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes(32768):
                data.extend(chunk)
                if len(data) > 1024 * 1024:
                    raise ValueError("Search response too large")
    return json.loads(data)


async def request_results(text):
    return results(await request_payload(text))


def engine_health(payload, names):
    """Only expose fixed diagnostic labels. Engine error details can contain proxy URLs."""
    status = {name: "нет ссылок" for name in names}
    for row in payload.get("results", []):
        if not isinstance(row, dict):
            continue
        engines = row.get("engines") or [row.get("engine")]
        for name in names:
            if isinstance(engines, list) and name in engines:
                status[name] = "есть ссылки"
    for failure in payload.get("unresponsive_engines") or []:
        if not isinstance(failure, list) or len(failure) < 2 or failure[0] not in names:
            continue
        reason = str(failure[1]).casefold()
        if "captcha" in reason:
            label = "CAPTCHA"
        elif "429" in reason or "too many" in reason or "rate limit" in reason:
            label = "лимит"
        elif "timeout" in reason:
            label = "таймаут"
        elif "suspend" in reason:
            label = "пауза"
        else:
            label = "недоступен"
        status[failure[0]] = label
    return status


class CoolingDown(Exception):
    def __init__(self, seconds):
        self.seconds = max(1, int(seconds) + 1)


def wait_seconds(value, minimum):
    try:
        if value and value.isdigit():
            return max(minimum, int(value[:9]))
        if value:
            return max(minimum, parsedate_to_datetime(value).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return minimum


class SearchGate:
    """One web process, one inference slot. Count actual outbound attempts, including failures."""
    def __init__(self):
        self.recent = deque()
        self.cache = OrderedDict()
        self.pause_until = 0

    async def run(self, text, owner):
        now = time.monotonic()
        key = hashlib.sha256(text.encode()).digest()
        while self.cache and next(iter(self.cache.values()))[0] <= now:
            self.cache.popitem(last=False)
        if key in self.cache:
            return deepcopy(self.cache[key][1])
        while self.recent and now - self.recent[0][0] >= 60:
            self.recent.popleft()
        personal = [stamp for stamp, who in self.recent if who == owner]
        until = self.pause_until
        if self.recent:
            until = max(until, self.recent[-1][0]+5)
        if len(self.recent) >= 8:
            until = max(until, self.recent[0][0]+60)
        if len(personal) >= 4:
            until = max(until, personal[0]+60)
        if until > now:
            raise CoolingDown(until-now)
        self.recent.append((now,owner))
        try:
            rows = await request_results(text)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {429,403,503}:
                delay = wait_seconds(exc.response.headers.get("Retry-After"), 60)
                self.pause_until = time.monotonic() + delay
                raise CoolingDown(delay) from None
            raise
        self.cache[key] = (time.monotonic() + 600, deepcopy(rows))
        while len(self.cache) > 128:
            self.cache.popitem(last=False)
        return deepcopy(rows)


GATE = SearchGate()


async def search(text, owner="check"):
    return await GATE.run(validate(text), owner)


def evidence(terms, hits, page=0):
    return {"история": [], "поисковый запрос": terms, "веб-источники": [
        {"номер": i, "сайт": hit["host"], "заголовок": hit["title"], "фрагмент": hit["snippet"], "ответ читателя": hit.get("report","")}
        for i, hit in enumerate(hits, 1) if not page or i==page
    ]}
