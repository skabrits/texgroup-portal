"""Only traffic to the Telegram Bot API uses this proxy, including setup and attachments."""

import json
import os
import sys
from urllib.parse import urlsplit

import httpx

from .config import secret

UPDATES = ["message", "callback_query", "chat_join_request", "chat_member", "my_chat_member"]


def transport(proxy=None):
    if proxy is None:
        if os.getenv("TELEGRAM_UPDATES") == "polling" and not os.getenv("TELEGRAM_PROXY_FILE"):
            raise ValueError("Отсутствует файл настроек подключения Telegram")
        proxy = secret("TELEGRAM_PROXY")
        if os.getenv("TELEGRAM_UPDATES") == "polling" and not proxy:
            raise ValueError("Укажите прокси или direct")
    if proxy == "direct":
        proxy = None
    if proxy:
        parsed = urlsplit(proxy)
        if (
            parsed.scheme not in {"http", "https", "socks5", "socks5h"}
            or not parsed.hostname
            or not parsed.port
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or any(ch.isspace() for ch in proxy)
        ):
            raise ValueError("Проверьте адрес прокси Telegram")
        # Parse early so invalid credentials or missing SOCKS support stop setup.
        httpx.Proxy(proxy)
    return {"proxy": proxy or None, "trust_env": False, "follow_redirects": False}


def post(token, method, args, document=None, *, proxy=None):
    url = f"https://api.telegram.org/bot{token}/{method}"
    if document:
        return httpx.post(url, data=args, files={"document": document}, timeout=30, **transport(proxy))
    return httpx.post(url, json=args, timeout=15 + int(args.get("timeout", 0)), **transport(proxy))


def setup_call():
    """Run inside the release image. Read credentials from stdin and suppress URLs on errors."""
    try:
        data = json.load(sys.stdin)
        response = post(data["token"], data["method"], data["args"], proxy=data["proxy"])
        if response.status_code != 200:
            return {"ok": False, "status": response.status_code}
        packet = response.json()
        if packet.get("ok"):
            return {"ok": True, "result": packet["result"]}
        return {"ok": False, "status": packet.get("error_code")}
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, ImportError, OSError) as exc:
        return {"ok": False, "error": type(exc).__name__}


if __name__ == "__main__":
    print(json.dumps(setup_call()))
