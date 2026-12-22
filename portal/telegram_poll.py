"""Receive Telegram updates over outbound HTTPS. Exactly one consumer per bot."""

import os
from pathlib import Path
import sys
import time

from . import telegram, telegram_api
from .config import enabled, secret
from .db import transaction

HEARTBEAT = Path("/tmp/telegram-poll-ok")


class PollError(Exception):
    def __init__(self, code, delay=0):
        super().__init__(code)
        self.delay = delay


def updates(offset, *, timeout=25):
    args = {"timeout": timeout, "allowed_updates": telegram_api.UPDATES, "limit": 30}
    if offset is not None:
        args["offset"] = offset
    reply = telegram_api.post(secret("BOT_TOKEN"), "getUpdates", args)
    if reply.status_code == 409:
        raise PollError("409 · проверьте webhook и другие процессы getUpdates", 30)
    if reply.status_code == 429:
        delay = int(reply.json().get("parameters", {}).get("retry_after", 30))
        raise PollError("429 · ограничение Telegram", delay)
    if reply.status_code != 200:
        raise PollError(f"HTTP {reply.status_code}")
    payload = reply.json()
    if not payload.get("ok") or not isinstance(payload.get("result"), list):
        raise PollError("Некорректный ответ Bot API")
    return payload["result"]


def receive(offset, *, timeout=25):
    # Telegram confirms IDs below offset on the next request. If a commit fails or
    # the container restarts, the existing receipts handle any replay.
    batch = updates(offset, timeout=timeout)
    for update in batch:
        with transaction() as store:
            telegram.process(store, update)
        offset = update["update_id"] + 1
        HEARTBEAT.touch()
    HEARTBEAT.touch()
    return offset


def serve():
    if not enabled("TELEGRAM_ENABLED") or os.getenv("TELEGRAM_UPDATES") != "polling":
        sys.exit("Проверьте режим Telegram")
    HEARTBEAT.unlink(missing_ok=True)
    offset = None
    last_update = time.monotonic()
    failures = 0
    ready = False
    while True:
        # After a week of inactivity Telegram may assign a random next ID.
        if time.monotonic() - last_update > 6 * 86400:
            offset = None
        try:
            current = receive(offset, timeout=25 if ready else 0)
            if current != offset:
                last_update = time.monotonic()
            offset = current
            if failures or not ready:
                print("OK Telegram getUpdates", flush=True)
                ready = True
            failures = 0
        except Exception as exc:
            # Do not expose a token, a proxy URL, or update contents in the log.
            failures = min(failures + 1, 6)
            delay = max(2**failures, exc.delay if isinstance(exc, PollError) else 0)
            reason = str(exc) if isinstance(exc, PollError) else type(exc).__name__
            print(f"Telegram · {reason} · повтор через {delay} с", flush=True)
            time.sleep(delay)


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        try:
            updates(None, timeout=0)
        except Exception as exc:
            sys.exit(f"СТОП. Telegram getUpdates · {type(exc).__name__}. Проверьте прокси и токен.")
        sys.exit(0)
    if sys.argv[1:] == ["--health"]:
        sys.exit(0 if HEARTBEAT.is_file() and time.time() - HEARTBEAT.stat().st_mtime < 105 else 1)
    serve()
