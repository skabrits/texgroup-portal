"""Small, shared data contract. This module never loads an adapter."""
import base64
import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path

VERSION = 1
MAX_CODE = 256 * 1024
MAX_CONFIG = 192 * 1024
MAX_JOB = 1024 * 1024
MAX_BATCH = 4 * 1024 * 1024
MAX_RECORDS = 5000
SLOT = re.compile(r"[a-z][a-z0-9_-]{0,47}\Z")


class RunnerError(ValueError):
    """Safe to display. Error messages contain no remote data or traceback."""


def lab_seconds() -> int:
    value = os.environ.get("TEXGROUP_LAB_SECONDS", "120")
    if not re.fullmatch(r"[0-9]{1,4}", value) or not 1 <= int(value) <= 3600:
        raise RunnerError("TEXGROUP_LAB_SECONDS должен быть от 1 до 3600")
    return int(value)


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                      allow_nan=False).encode("utf-8")


def canonical_uuid(value):
    try:
        normalized = str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise RunnerError("Неверный UUID задания") from None
    if value != normalized:
        raise RunnerError("Требуется канонический UUID задания")
    return normalized


def valid_slot(slot):
    if not isinstance(slot, str) or not SLOT.fullmatch(slot):
        raise RunnerError("Недопустимое имя слота адаптера")
    return slot


def bounded_file(path, limit):
    with Path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise RunnerError("Превышен допустимый размер данных адаптера")
    return data


def make_payload(slot, code, config, cursor):
    valid_slot(slot)
    if not isinstance(code, bytes) or not 0 < len(code) <= MAX_CODE:
        raise RunnerError("Недопустимый размер файла адаптера")
    try:
        code.decode("utf-8")
        raw_config = json_bytes(config)
    except (ValueError, TypeError, RecursionError):
        raise RunnerError("Некорректная кодировка или конфигурация адаптера") from None
    if not isinstance(config, dict) or len(raw_config) > MAX_CONFIG:
        raise RunnerError("Некорректный размер конфигурации адаптера")
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 8192):
        raise RunnerError("Некорректный курсор адаптера")
    return {"protocol": VERSION, "slot": slot, "code": base64.b64encode(code).decode("ascii"),
            "config": config, "cursor": cursor}


def digest(payload):
    return hashlib.sha256(json_bytes(payload)).hexdigest()


def validate_batch(value):
    if not isinstance(value, dict):
        raise RunnerError("Адаптер вернул неверный формат пакета")
    if set(value) != {"records", "complete", "cursor"} or type(value["complete"]) is not bool:
        raise RunnerError("Адаптер вернул неверные поля пакета")
    if value["cursor"] is not None and (not isinstance(value["cursor"], str) or len(value["cursor"]) > 8192):
        raise RunnerError("Адаптер вернул неверный курсор")
    rows = value["records"]
    if not isinstance(rows, list) or len(rows) > MAX_RECORDS:
        raise RunnerError("Превышен лимит записей в пакете адаптера")
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) - {"entity", "external_id", "version", "url", "deleted", "data","owner_ref","attachments"}:
            raise RunnerError("Некорректная запись адаптера")
        if not all(isinstance(row.get(key), str) and 0 < len(row[key]) <= 1024
                   for key in ("entity", "external_id", "version")):
            raise RunnerError("Отсутствует строковый тип, внешний идентификатор или версия")
        if type(row.get("deleted", False)) is not bool or not isinstance(row.get("data", {}), dict):
            raise RunnerError("Некорректные поля или признак удаления записи")
        if not row.get("deleted") and "data" not in row:
            raise RunnerError("Отсутствуют данные записи")
        if not isinstance(row.get("owner_ref",""),str) or len(row.get("owner_ref",""))>256 or not isinstance(row.get("attachments",[]),list) or len(row.get("attachments",[]))>12:
            raise RunnerError("Некорректный владелец или вложения")
        if row.get("url") is not None and (not isinstance(row["url"], str) or len(row["url"]) > 4096):
            raise RunnerError("Некорректная ссылка в записи")
        key = (row["entity"], row["external_id"])
        if key in seen:
            raise RunnerError("Повторяется внешний идентификатор в одном пакете")
        seen.add(key)
    if len(json_bytes(value)) > MAX_BATCH:
        raise RunnerError("Превышен размер пакета адаптера")
    return value


def write_once(path, data):
    """Publish a fully written regular file, with no overwrite on a race."""
    path = Path(path)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".write-")
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o640)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            return False
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent_fd)
        finally:
            os.close(parent_fd)
        return True
    finally:
        os.unlink(temp)
