"""Portal-side mailbox client. It handles bytes and JSON only."""
import json
import time
import uuid
from pathlib import Path

from .protocol import (MAX_BATCH, MAX_JOB, VERSION, RunnerError, bounded_file,
                       canonical_uuid, digest, json_bytes, make_payload,
                       valid_slot, validate_batch, write_once)


def submit(slot_dir: Path, code: bytes, config: dict, cursor: str | None,
           *, job_id: str | None = None) -> str:
    slot_dir = Path(slot_dir)
    job_id = canonical_uuid(job_id if job_id is not None else str(uuid.uuid4()))
    payload = make_payload(slot_dir.name, code, config, cursor)
    job = {"id": job_id, "digest": digest(payload), "payload": payload}
    serialized = json_bytes(job)
    path = slot_dir / "in" / (job_id + ".json")
    try:
        if not write_once(path, serialized) and bounded_file(path, MAX_JOB) != serialized:
            raise RunnerError("UUID задания уже относится к другой версии адаптера или параметрам")
    except OSError:
        raise RunnerError("Входная очередь слота недоступна") from None
    return job_id


def poll(slot_dir: Path, job_id: str) -> dict | None:
    slot_dir = Path(slot_dir)
    slot = valid_slot(slot_dir.name)
    name = canonical_uuid(job_id) + ".json"
    try:
        expected = json.loads(bounded_file(slot_dir / "in" / name, MAX_JOB))["digest"]
        path = slot_dir / "out" / name
        if not path.is_file():
            return None
        result = json.loads(bounded_file(path, MAX_BATCH + 4096))
        if result.get("protocol") != VERSION or result.get("slot") != slot or result.get("id") != job_id:
            raise RunnerError("Ответ адаптера относится к другому заданию")
        if result.get("digest") != expected:
            raise RunnerError("Ответ адаптера относится к другой версии входных данных")
        if result.get("status") != "ok":
            messages = {"timeout": "Адаптер превысил отведённое время", "batch": "Некорректный пакет адаптера",
                        "input": "Некорректные входные данные слота", "execution": "Сбой исполнения адаптера",
                        "broker": "Недоступен посредник источника", "stale": "Задание адаптера устарело"}
            raise RunnerError(messages.get(result.get("error"), "Сбой изолированного задания"))
        return validate_batch(result["batch"])
    except (OSError, KeyError, TypeError, AttributeError, json.JSONDecodeError, UnicodeError, RecursionError):
        raise RunnerError("Не удалось проверить файл результата адаптера") from None


def run(slot_dir: Path, code: bytes, config: dict, cursor: str | None,
        timeout: float = 90, *, job_id: str | None = None) -> dict:
    job_id = submit(slot_dir, code, config, cursor, job_id=job_id)
    deadline = time.monotonic() + timeout
    while True:
        result = poll(slot_dir, job_id)
        if result is not None:
            return result
        if time.monotonic() >= deadline:
            raise RunnerError("Истёк срок ожидания ответа изолированного воркера")
        time.sleep(min(0.2, max(0, deadline - time.monotonic())))
