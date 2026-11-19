"""A standalone adapter for a small shared inventory and calendar. Portal adapter API v1."""

import hashlib
import json
from datetime import UTC, datetime, time, timedelta


API_VERSION = 1


def _fixture(config):
    today = datetime.now(UTC).date()
    day = config.get("day") or (today + timedelta(days=(2 - today.weekday()) % 7)).isoformat()
    start = datetime.combine(datetime.fromisoformat(day).date(), time(12), UTC)
    return {
        "equipment": [{"id": "hall-mixer", "title": "Микшер площадки", "category": "venue", "unit": "шт"}],
        "sessions": [{
            "id": "hall-workshop", "title": "Практикум в актовом зале", "start": start.isoformat(),
            "end": (start + timedelta(hours=2)).isoformat(), "private": False,
        }],
    }


def pull(config: dict, cursor: str | None, fetch) -> dict:
    """Load inventory and sessions from the configured JSON endpoint or bundled fixture."""
    document = _fixture(config)
    if config.get("url"):
        incoming = fetch("GET", config["url"], headers={"Accept": "application/json"})
        if len(incoming) > 1024 * 1024:
            raise ValueError("Демонстрационный JSON превышает 1 МиБ")
        document = json.loads(incoming)
    previous = json.loads(cursor) if cursor else {}
    current = {}
    records = []
    fields = {
        "equipment": ("title", "category", "unit"),
        "calendar": ("title", "start", "end", "private", "all_day"),
    }
    for collection, entity in (("equipment", "equipment"), ("sessions", "calendar")):
        # A broken or partial response must not retire the missing collection.
        if not isinstance(document.get(collection), list):
            raise ValueError(f"Ожидается массив {collection}")
        for row in document[collection]:
            item_id = str(row["id"])
            if not item_id or not row.get("title"):
                raise ValueError("Пустой идентификатор или заголовок")
            key = json.dumps([entity, item_id], ensure_ascii=False)
            if key in current:
                raise ValueError("Повтор внешнего идентификатора")
            data = {name: row[name] for name in fields[entity] if name in row}
            if entity == "calendar":
                for name in ("start", "end"):
                    stamp = datetime.fromisoformat(row[name].replace("Z", "+00:00"))
                    if stamp.tzinfo is None:
                        raise ValueError("Дата календарной записи должна задавать часовой пояс")
                    data[name] = stamp.astimezone(UTC).isoformat()
                data.update(uid=item_id, recurrence_id="", all_day=bool(row.get("all_day")), private=bool(row.get("private")))
                if data["end"] <= data["start"]:
                    raise ValueError("Некорректный интервал")
            digest = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            current[key] = digest
            if previous.get(key) != digest:
                records.append({"entity": entity, "external_id": item_id, "version": digest, "data": data})
    for key in sorted(previous.keys() - current.keys()):
        entity, item_id = json.loads(key)
        records.append({"entity": entity, "external_id": item_id, "version": "deleted", "deleted": True, "data": {}})
    next_cursor = json.dumps(current, ensure_ascii=False, sort_keys=True)
    if len(next_cursor) > 8192:
        raise ValueError("Для такого размера реестра используйте журнал изменений с курсором на стороне источника")
    return {"records": records, "cursor": next_cursor, "complete": not bool(cursor)}
