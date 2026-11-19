"""Portal adapter v1. Read an ICS feed or a CalDAV collection through the host's fetch."""

import hashlib
import io
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

from dateutil.rrule import rrulestr
from dateutil.tz import datetime_exists, resolve_imaginary, tzical


API_VERSION = 1
MAX_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 5000
MAX_STEPS = 200000
DAV = "{DAV:}"
CAL = "{urn:ietf:params:xml:ns:caldav}"
_TEXT_ESCAPE = re.compile(r"\\([nN,;\\])")
_DURATION = re.compile(r"P(?:(?P<weeks>\d+)W|(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?)")
_TZ_PROPERTIES = {"BEGIN", "END", "TZID", "DTSTART", "TZOFFSETFROM", "TZOFFSETTO", "TZNAME", "RRULE", "RDATE"}


def _text(value):
    return _TEXT_ESCAPE.sub(lambda m: "\n" if m[1].lower() == "n" else m[1], value)


def _stamp(value):
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _bound(value, default, local_zone):
    if not value:
        return default
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime.combine(value, time.min)
    else:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return (moment if moment.tzinfo else moment.replace(tzinfo=local_zone)).astimezone(UTC)


def _window(config, zone):
    today = datetime.combine(datetime.now(UTC).date(), time.min, tzinfo=UTC)
    start = _bound(config.get("window_start"), today - timedelta(days=7), zone)
    end = _bound(config.get("window_end"), start + timedelta(days=190), zone)
    if not start < end <= start + timedelta(days=762):
        raise ValueError("Окно календаря должно составлять от одной секунды до 762 суток")
    return start, end


def _properties(line):
    """Split content-line parameters outside quoted parameter values (RFC 5545 §3.1)."""
    parts = []
    quoted = False
    previous = 0
    for index, char in enumerate(line):
        if char == '"':
            quoted = not quoted
        elif not quoted and char in ":;":
            parts.append(line[previous:index])
            previous = index + 1
            if char == ":":
                break
    else:
        raise ValueError("Повреждённая строка iCalendar")
    params = {}
    for part in parts[1:]:
        name, sep, value = part.partition("=")
        if not sep:
            raise ValueError("Повреждённый параметр iCalendar")
        params[name.upper()] = value.strip('"')
    return parts[0].upper(), params, line[previous:]


def _events(content, zone):
    if isinstance(content, str):
        content = content.encode()
    if len(content) > MAX_BYTES:
        raise ValueError("Файл календаря слишком большой")
    # Join folded octets before UTF-8 decoding: the folding may split a codepoint.
    unfolded = re.sub(br"\r?\n[ \t]", b"", content).decode("utf-8-sig")
    lines = unfolded.splitlines()
    stack = []
    events = []
    zones = {}
    calendar_count = 0
    tz_lines = []
    properties = {}
    method = ""
    for line in lines:
        if not line:
            continue
        name, params, value = _properties(line)
        marker = value.upper()
        if name == "BEGIN":
            if not stack and marker != "VCALENDAR":
                raise ValueError("Ожидается VCALENDAR")
            if marker == "VCALENDAR":
                if stack or calendar_count:
                    raise ValueError("Ожидается один VCALENDAR на ресурс")
                calendar_count += 1
            stack.append(marker)
            if stack == ["VCALENDAR", "VEVENT"]:
                properties = defaultdict(list)
            if stack == ["VCALENDAR", "VTIMEZONE"]:
                tz_lines = []
        if "VTIMEZONE" in stack and name in _TZ_PROPERTIES:
            tz_lines.append(line)
        if name == "END":
            if not stack or stack[-1] != marker:
                raise ValueError("Компоненты iCalendar закрыты в неправильном порядке")
            if stack == ["VCALENDAR", "VEVENT"]:
                events.append(properties)
                if len(events) > MAX_RECORDS:
                    raise ValueError("Слишком много компонентов VEVENT")
            elif stack == ["VCALENDAR", "VTIMEZONE"]:
                parser = tzical(io.StringIO("\n".join(tz_lines)))
                zones.update({key: parser.get(key) for key in parser.keys()})
            stack.pop()
        elif name != "BEGIN":
            if not stack:
                raise ValueError("Свойство вне VCALENDAR")
            if stack == ["VCALENDAR", "VEVENT"]:
                properties[name].append((params, value))
            elif stack == ["VCALENDAR"] and name == "METHOD":
                method = value.upper()
    if stack or not calendar_count:
        raise ValueError("Календарь получен не полностью")
    return [_event(properties, zones, zone, method) for properties in events]


def _as_date(prop, zones, zone, value=None):
    params, raw = prop
    raw = raw if value is None else value
    all_day = params.get("VALUE", "").upper() == "DATE" or len(raw) == 8
    local = zone
    if params.get("TZID"):
        name = params["TZID"]
        try:
            local = zones[name] if name in zones else ZoneInfo(name)
        except KeyError as exc:
            raise ValueError("Неизвестный часовой пояс события") from exc
    if all_day:
        parsed = datetime.strptime(raw, "%Y%m%d").replace(tzinfo=local)
    elif raw.endswith("Z"):
        parsed = datetime.strptime(raw, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    else:
        parsed = datetime.strptime(raw, "%Y%m%dT%H%M%S").replace(tzinfo=local)
    return parsed, all_day


def _duration(raw):
    match = _DURATION.fullmatch(raw)
    if not match or not any(match.groupdict().values()):
        raise ValueError("Некорректная длительность события")
    return timedelta(**{key: int(value) for key, value in match.groupdict().items() if value})


def _event(props, zones, zone, method):
    def first(key):
        return props[key][0][1] if key in props else ""

    uid = _text(first("UID")).strip()
    if not uid:
        raise ValueError("В событии отсутствует UID")
    recid, rid_is_date = _as_date(props["RECURRENCE-ID"][0], zones, zone) if "RECURRENCE-ID" in props else (None, False)
    if recid is not None and props["RECURRENCE-ID"][0][0].get("RANGE", "").upper() not in ("", "THISANDFUTURE"):
        raise ValueError("Неизвестный диапазон исключения повторения")
    cancelled = method == "CANCEL" or first("STATUS").upper() == "CANCELLED"
    if "DTSTART" in props:
        start, all_day = _as_date(props["DTSTART"][0], zones, zone)
    elif cancelled:
        start, all_day = recid, rid_is_date
    else:
        raise ValueError("В событии отсутствует DTSTART")

    duration = None
    exact = False
    if "DTEND" in props:
        finish, end_is_date = _as_date(props["DTEND"][0], zones, zone)
        if start is None or all_day != end_is_date:
            raise ValueError("DTSTART и DTEND должны иметь одинаковый тип")
        exact = not all_day
        duration = finish.astimezone(UTC) - start.astimezone(UTC) if exact else finish - start
    elif "DURATION" in props:
        duration = _duration(first("DURATION"))
    if duration is not None and duration < timedelta():
        raise ValueError("Конец события предшествует началу")
    propset = {}
    for key, internal in (("SUMMARY", "title"), ("DESCRIPTION", "description"), ("LOCATION", "location")):
        if key in props:
            propset[internal] = _text(first(key))
    if "CLASS" in props:
        propset["private"] = first("CLASS").upper() in {"PRIVATE", "CONFIDENTIAL"}
    if "TRANSP" in props:
        propset["transparent"] = first("TRANSP").upper() == "TRANSPARENT"
    if "URL" in props:
        url = first("URL")
        parts = urlsplit(url)
        if parts.scheme == "https" and parts.hostname and not parts.username and not parts.password:
            propset["url"] = url

    rdates = {}
    for prop in props.get("RDATE", []):
        for value in prop[1].split(","):
            begin, period, end = value.partition("/")
            point, _ = _as_date(prop, zones, zone, begin)
            special = None
            if period:
                special = _duration(end) if end.startswith("P") else _as_date(prop, zones, zone, end)[0] - point
                if special < timedelta():
                    raise ValueError("Отрицательная длительность RDATE")
            rdates[point] = special
    exclusions = set()
    for prop in props.get("EXDATE", []):
        for raw in prop[1].split(","):
            point, date_value = _as_date(prop, zones, zone, raw)
            exclusions.add(_instance(point, date_value))
    range_kind = props["RECURRENCE-ID"][0][0].get("RANGE", "") if recid else ""
    return Event(
        uid=uid, start=start, all_day=all_day, recid=recid, rid_is_date=rid_is_date,
        future=range_kind.upper() == "THISANDFUTURE", cancelled=cancelled, duration=duration,
        exact=exact, fields=propset, rules=[value for _, value in props.get("RRULE", [])],
        rdates=rdates, exclusions=exclusions,
        ordering=(int(first("SEQUENCE") or 0), first("LAST-MODIFIED") or first("DTSTAMP")),
    )


@dataclass
class Event:
    uid: str
    start: datetime | None
    all_day: bool
    recid: datetime | None
    rid_is_date: bool
    future: bool
    cancelled: bool
    duration: timedelta | None
    exact: bool
    fields: dict
    rules: list
    rdates: dict
    exclusions: set
    ordering: tuple


def _instance(point, all_day):
    if point is None:
        return ""
    return point.date().isoformat() if all_day else _stamp(point)


def _calendar_data(config, fetch, start, end):
    if config.get("kind", "ics") != "caldav":
        content = config["content"] if "content" in config else fetch("GET", config["url"])
        return [content]
    body = ET.Element(CAL + "calendar-query")
    prop = ET.SubElement(body, DAV + "prop")
    ET.SubElement(prop, CAL + "calendar-data")
    comp = ET.SubElement(ET.SubElement(body, CAL + "filter"), CAL + "comp-filter", name="VCALENDAR")
    events = ET.SubElement(comp, CAL + "comp-filter", name="VEVENT")
    ET.SubElement(events, CAL + "time-range", start=start.strftime("%Y%m%dT%H%M%SZ"), end=end.strftime("%Y%m%dT%H%M%SZ"))
    xml = config["content"] if "content" in config else fetch(
        "REPORT", config["url"], headers={"Content-Type": "application/xml; charset=utf-8", "Depth": "1"},
        body=ET.tostring(body, encoding="utf-8", xml_declaration=True),
    )
    if isinstance(xml, str):
        xml = xml.encode()
    if len(xml) > MAX_BYTES or re.search(br"<!\s*(?:DOCTYPE|ENTITY)", xml, re.I) or b"\x00" in xml:
        raise ValueError("Неподдерживаемый или слишком большой XML CalDAV")
    root = ET.fromstring(xml)
    if root.tag != DAV + "multistatus":
        raise ValueError("Сервер CalDAV не вернул multistatus")
    calendars = []
    for response in root.findall(DAV + "response"):
        direct_status = response.findtext(DAV + "status")
        if direct_status and direct_status.split()[1:2] != ["200"]:
            raise ValueError("Сервер CalDAV вернул ошибку ресурса")
        found = False
        for ps in response.findall(DAV + "propstat"):
            data = ps.find(DAV + "prop/" + CAL + "calendar-data")
            if data is not None and (ps.findtext(DAV + "status") or "").split()[1:2] == ["200"] and data.text:
                calendars.append(data.text)
                found = True
        if not found:
            raise ValueError("Неполный ответ CalDAV для выбранной коллекции")
    return calendars


class Budget:
    def __init__(self):
        self.steps = 0

    def tick(self):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise ValueError("Слишком сложное правило повторения для одного обновления")


def _rule_occurrences(event, start, stop, budget):
    points = dict(event.rdates)
    points.setdefault(event.start, None)
    for raw in event.rules:
        parts = []
        count = None
        for part in raw.upper().split(";"):
            name, _, value = part.partition("=")
            if name == "COUNT":
                count = int(value)
                if count < 1:
                    raise ValueError("COUNT должен быть положительным")
                continue
            if name == "UNTIL" and not value.endswith("Z"):
                # Resolve dates and floating UNTIL in the event's timezone.
                pattern = "%Y%m%d" if len(value) == 8 else "%Y%m%dT%H%M%S"
                local_end = datetime.strptime(value, pattern).replace(tzinfo=event.start.tzinfo)
                value = local_end.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
            parts.append(f"{name}={value}")
        rule = rrulestr(";".join(parts), dtstart=event.start, cache=False)
        valid = 0
        for point in rule:
            budget.tick()
            if point >= stop:
                break
            if not datetime_exists(point):
                continue
            if point >= start:
                points.setdefault(point, None)
            if len(points) > MAX_RECORDS:
                raise ValueError("Слишком много повторений в окне обновления")
            valid += 1
            if valid == count:
                break
    return points


def _record(uid, rid, fields, start, duration, all_day, exact, cancelled, order, left, right):
    if start is not None:
        if exact:
            finish = (start.astimezone(UTC) + duration).astimezone(start.tzinfo)
        else:
            finish = resolve_imaginary(start + duration)
        if not (start < right and (finish > left or (finish == start and start >= left))):
            return None
    data = {"title": "Без названия", "all_day": all_day, "private": False, "uid": uid, "recurrence_id": rid, **fields}
    url = data.pop("url", None)
    if start is not None:
        data.update(start=_stamp(start), end=_stamp(finish))
    record = {"entity": "calendar", "external_id": _digest([uid, rid]), "data": data, "deleted": cancelled}
    if url:
        record["url"] = url
    record["version"] = _digest([record, order])
    return record


def _expand(by_key, left, right, budget):
    master = by_key.get("")
    overrides = sorted((value for key, value in by_key.items() if key), key=lambda event: event.recid)
    records = []
    if master and master.cancelled:
        # The full snapshot retires stored children of a cancelled series.
        if not master.rules and not overrides:
            records.append(_record(master.uid, "", master.fields, master.start, master.duration or timedelta(),
                                   master.all_day, master.exact, True, master.ordering, left, right))
        return records

    if master:
        recurring = bool(master.rules or master.rdates or overrides or master.exclusions)
        ranges = [entry for entry in overrides if entry.future]
        durations = [master.duration or (timedelta(days=1) if master.all_day else timedelta())]
        shifts = [timedelta()]
        for entry in ranges:
            durations.append(entry.duration or durations[0])
            shifts.append(entry.start - entry.recid)
        durations.extend(value for value in master.rdates.values() if value is not None)
        left_origin = left - max(durations) - max(shifts) - timedelta(days=1)
        right_origin = right - min(shifts) + timedelta(days=1)
        points = _rule_occurrences(master, left_origin, right_origin, budget)
        range_index = 0
        current = None
        for point, special in sorted(points.items()):
            budget.tick()
            rid = _instance(point, master.all_day) if recurring else ""
            if recurring and (rid in master.exclusions or rid in by_key):
                continue
            while range_index < len(ranges) and ranges[range_index].recid <= point:
                current = ranges[range_index]
                range_index += 1
            fields = dict(master.fields)
            start, span, exact, cancelled, order = point, master.duration, master.exact, False, master.ordering
            if current:
                start = point + (current.start - current.recid)
                fields.update(current.fields)
                if current.duration is not None:
                    span, exact = current.duration, current.exact
                cancelled, order = current.cancelled, current.ordering
            if special is not None:
                span, exact = special, False
            if span is None:
                span = timedelta(days=1) if master.all_day else timedelta()
            records.append(_record(master.uid, rid, fields, start, span, master.all_day, exact, cancelled, order, left, right))

    for entry in overrides:
        fields = dict(master.fields) if master else {}
        fields.update(entry.fields)
        span = entry.duration if entry.duration is not None else (master.duration if master else None)
        exact = entry.exact if entry.duration is not None else bool(master and master.exact)
        if span is None:
            span = timedelta(days=1) if entry.all_day else timedelta()
        rid = _instance(entry.recid, entry.rid_is_date)
        records.append(_record(entry.uid, rid, fields, entry.start, span, entry.all_day, exact, entry.cancelled, entry.ordering, left, right))
    return records


def pull(config: dict, cursor: str | None, fetch) -> dict:
    """Return a full snapshot of the requested window and a content-based cursor."""
    zone = ZoneInfo(config.get("timezone", "Europe/Moscow"))
    start, end = _window(config, zone)
    groups = defaultdict(dict)
    for content in _calendar_data(config, fetch, start, end):
        for event in _events(content, zone):
            key = _instance(event.recid, event.rid_is_date)
            previous = groups[event.uid].get(key)
            if not previous or event.ordering > previous.ordering:
                groups[event.uid][key] = event
            elif event.ordering == previous.ordering and event != previous:
                raise ValueError("Календарь содержит несовместимые версии одного события")
    records = []
    budget = Budget()
    for group in groups.values():
        records.extend(row for row in _expand(group, start, end, budget) if row is not None)
        if len(records) > MAX_RECORDS:
            raise ValueError("Слишком много событий в окне обновления")
    records.sort(key=lambda row: row["external_id"])
    fingerprint = _digest([_stamp(start), _stamp(end), [row["version"] for row in records]])
    return {"records": records, "cursor": fingerprint, "complete": True}
