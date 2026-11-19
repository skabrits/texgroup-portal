"""Small authenticated Mattermost v4 REST adapter for per-direction threads."""

import json
import re
from urllib.parse import urlsplit

import httpx


PREFIX = "!организатору"
_ID = re.compile(r"[a-z0-9]{26}\Z")
_MAX_RESPONSE = 4 * 1024 * 1024


class MattermostError(RuntimeError):
    def __init__(self, message, *, uncertain=False, status=None):
        super().__init__(message)
        self.uncertain = uncertain
        self.status = status


def _id(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("Некорректный ID Mattermost")
    return value


def _access(base, token):
    parts = urlsplit(base)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment or "\\" in base or any(ch.isspace() or ord(ch) < 32 for ch in base)):
        raise ValueError("Укажите HTTPS-адрес сайта Mattermost")
    if not isinstance(token, str) or not token or not token.isascii() or any(ord(c) < 33 or ord(c) >= 127 for c in token):
        raise ValueError("Недействительная настройка токена Mattermost")
    return base.rstrip("/") + "/api/v4", {"Authorization": "Bearer " + token, "Accept": "application/json"}


def _client():
    return httpx.Client(timeout=httpx.Timeout(15, connect=5), follow_redirects=False, trust_env=False)


def _json(client, method, url, headers, **kwargs):
    sending = method == "POST"
    try:
        with client.stream(method, url, headers=headers, **kwargs) as reply:
            if reply.status_code not in (200, 201):
                raise MattermostError(f"Mattermost вернул HTTP {reply.status_code}",
                                      uncertain=sending and (reply.status_code >= 500 or reply.status_code == 408
                                                             or 300 <= reply.status_code < 400), status=reply.status_code)
            body = bytearray()
            for chunk in reply.iter_bytes(65536):
                if len(body) + len(chunk) > _MAX_RESPONSE:
                    raise MattermostError("Ответ Mattermost превышает допустимый размер", uncertain=sending)
                body.extend(chunk)
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError()
            return result
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise MattermostError("Не удалось подключиться к Mattermost") from None
    except (httpx.HTTPError, ValueError, RecursionError):
        raise MattermostError("Не удалось подтвердить ответ Mattermost", uncertain=sending) from None


def post(base: str, token: str, channel: str, text: str, root: str = "") -> str:
    """Post one message; no automatic retry after an uncertain response."""
    prefix, headers = _access(base, token)
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Пустое сообщение Mattermost")
    payload = {"channel_id": _id(channel), "message": text}
    if root:
        payload["root_id"] = _id(root)
    with _client() as client:
        result = _json(client, "POST", prefix + "/posts", headers, json=payload)
    identifier = result.get("id")
    if (not isinstance(identifier, str) or not _ID.fullmatch(identifier)
            or result.get("channel_id") != channel or (result.get("root_id") or "") != root):
        raise MattermostError("Не удалось подтвердить маршрут отправленного сообщения", uncertain=True)
    return identifier


def _marked(row, channel, root, since):
    if (row.get("root_id") != root or row.get("channel_id") != channel or row.get("type")
            or row.get("delete_at") or (row.get("props") or {}).get("from_webhook") in (True, "true")):
        return None
    timestamp = row.get("create_at")
    if not isinstance(timestamp, int) or timestamp < since or not isinstance(row.get("message"), str):
        return None
    parts = row["message"].split(maxsplit=1)
    if len(parts) != 2 or parts[0].casefold() != PREFIX:
        return None
    return {"id": _id(row["id"]), "user_id": _id(row["user_id"]), "channel_id": channel,
            "text": parts[1].strip(), "at": timestamp}


def read_replies(base: str, token: str, root: str, since: int) -> list[dict]:
    """Read explicitly marked human replies. since is an inclusive Unix millisecond cursor."""
    prefix, headers = _access(base, token)
    _id(root)
    if type(since) is not int or since < 0:
        raise ValueError("Курсор Mattermost задаётся в миллисекундах Unix")
    url = f"{prefix}/posts/{root}/thread"
    params = {"direction": "down", "perPage": 100, "fromCreateAt": max(0, since - 1)}
    marked, pointers = {}, set()
    with _client() as client:
        for _ in range(100):
            page = _json(client, "GET", url, headers, params=params)
            rows, order = page.get("posts"), page.get("order")
            if not isinstance(rows, dict) or not isinstance(order, list) or not isinstance(rows.get(root), dict):
                raise MattermostError("Получен неполный список сообщений Mattermost")
            thread = rows[root]
            if thread.get("id") != root or thread.get("root_id") or thread.get("delete_at"):
                raise MattermostError("Корневая запись Mattermost недоступна")
            channel = _id(thread.get("channel_id"))
            for key in order:
                if key == root:
                    continue
                row = rows.get(key)
                if not isinstance(row, dict) or row.get("id") != key:
                    raise MattermostError("Получена неполная страница ответов Mattermost")
                item = _marked(row, channel, root, since)
                if item:
                    marked[key] = item
            if not page.get("has_next"):
                return sorted(marked.values(), key=lambda item: (item["at"], item["id"]))
            if not order or order[-1] == root or order[-1] in pointers:
                raise MattermostError("Не удалось прочитать следующую страницу Mattermost")
            pointer = rows[order[-1]]
            pointers.add(order[-1])
            params.update(fromPost=_id(pointer["id"]), fromCreateAt=pointer["create_at"])
    raise MattermostError("Превышен предел страниц одной ветки Mattermost")
