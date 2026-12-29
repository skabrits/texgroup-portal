"""Deterministic import. Only typed catalog fields can enter the review ticket."""
import csv
from collections import Counter
import io
import re
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import commands, transfers
from .access import can_read
from .db import Problem, digest, pack, require

MAX_ROWS = 1000
MAX_UNITS = 5000
HEADINGS = {
    "title": {"название", "наименование", "оборудование", "название оборудования"},
    "inventory": {"инвентарный номер", "инв номер", "инв №", "инв. №", "инвентарный №", "инв. номер"},
    "room": {"адрес", "помещение", "аудитория", "комната"},
    "qty": {"шт", "штук", "количество", "кол-во", "количество, шт"},
    "building": {"здание", "корпус"},
}
CLEAN = r"^[^\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]+$"
Title = Annotated[str, Field(min_length=1, max_length=200, pattern=CLEAN)]
Text = Annotated[str, Field(max_length=100, pattern=r"^$|" + CLEAN)]


class Row(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    title: Title
    inventory: Text = ""
    qty: int = Field(ge=1, le=1000)
    place: int = Field(ge=0, lt=MAX_ROWS)


class Place(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    title: Title
    building: Text = ""
    room: Text = ""
    warehouse: bool = False


class Import(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool: Literal["inventory"]
    category: Literal["free", "dean"]
    rows: list[Row] = Field(min_length=1, max_length=MAX_ROWS)
    places: list[Place] = Field(min_length=1, max_length=MAX_ROWS)


def access(actor, caps):
    require(caps.get("attach") and caps.get("propose") and caps.get("lookup"),
            "Для импорта нужны права помощника на вложения, поиск и подготовку действий", 403)
    actor.action("equipment.save")
    require(actor.allows_kind("rooms"), "Нужно право читать помещения", 403)


def key(text):
    return transfers.building_key(text)


# Fold look-alikes only in column names. Stored codes and names keep their original spelling.
HEADER_LETTERS = str.maketrans("acehkmoptxy", "асенкмортху")


def heading(value):
    clean = "".join(ch for ch in value if unicodedata.category(ch) != "Cf")
    return key(clean).translate(HEADER_LETTERS).strip(" .")


HEADER_FIELDS = {heading(label): field for field, labels in HEADINGS.items() for label in labels}
REQUIRED = {"title", "room", "qty"}


def near_heading(label):
    # Compatibility with direct CSV clients. The chat infers roles from data and headings.
    if len(label) < 7:
        return None
    matches = {field for name, field in HEADER_FIELDS.items() if len(name) == len(label)
               and sum(a != b for a, b in zip(name, label)) == 1}
    return next(iter(matches)) if len(matches) == 1 else None


def columns(header):
    result = {}
    errors = []
    for pos, value in enumerate(header):
        label = heading(value)
        field = HEADER_FIELDS.get(label) or near_heading(label)
        if not field and re.fullmatch(r"инв(?:ентарный)?[. _-]*(?:ном(?:ер)?|nо|n|#)(?:\s*\(.*\))?", label):
            field = "inventory"
        if field:
            if field in result:
                errors.append(f"Столбцы {result[field]+1} и {pos+1} обозначают одно поле. Оставьте один.")
            result[field] = pos
        elif label.startswith("инв"):
            errors.append(f"Столбец {pos+1} «{value[:80]}» не распознан. Для инвентарных номеров укажите «Инв. №».")
    # A different delimiter can turn the whole header into one apparent inventory field.
    if REQUIRED <= result.keys() and errors:
        raise Problem(422, errors[0])
    return result


def align(cells, width, fields, line):
    # Pasted tables can include blank margins. Never shift an optional first column
    # or discard a populated value to make a damaged row fit.
    start = 0
    if fields["title"] == 0:
        while len(cells) - start > width and not cells[start].strip():
            start += 1
    require(len(cells) - start >= width and not any(c.strip() for c in cells[start+width:]),
            line + "Проверьте разделители и кавычки вокруг значений.")
    return {field: cells[start+pos].strip() for field, pos in fields.items()}


def parse(data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("cp1251")
        except UnicodeDecodeError:
            raise Problem(422, "Сохраните таблицу в CSV в кодировке UTF-8") from None
    require("\x00" not in text, "Загрузите текстовый CSV в кодировке UTF-8")
    stream = io.StringIO(text.lstrip("\r\n"), newline="")
    for sep in (",", ";", "\t"):
        stream.seek(0)
        reader = csv.reader(stream, delimiter=sep, strict=True, skipinitialspace=True)
        try:
            header = next(reader, [])
        except csv.Error:
            continue
        while header and not header[-1].strip():
            header.pop()
        fields = columns(header)
        if REQUIRED <= fields.keys():
            break
    else:
        raise Problem(422, "Нужны столбцы «Название», «Адрес», «Шт». Можно добавить «Инвентарный номер» и «Здание».")
    def values():
        try:
            for cells in reader:
                if any(value.strip() for value in cells):
                    yield reader.line_num, align(cells, len(header), fields, f"Строка {reader.line_num}. ")
        except csv.Error:
            raise Problem(422, f"Строка {reader.line_num}. Проверьте кавычки.") from None
    return from_rows(values())


def from_rows(values_by_line):
    """Typed fields come from original cells. A model cannot supply codes or quantities."""
    places, indices, rows, seen = [], {}, [], set()
    count = total = 0
    for number, values in values_by_line:
        line = f"Строка {number}. "
        try:
            count += 1
            require(re.fullmatch(r"[0-9]{1,4}", values["qty"]), line + "Укажите целое количество в штуках.")
            qty = int(values["qty"])
            require(0 < qty <= 1000, line + "Укажите от 1 до 1000 штук.")
            total += qty
            require(total <= MAX_UNITS, f"Разделите таблицу на части до {MAX_UNITS} экземпляров.")
            label = values["room"]
            building = values.get("building", "")
            address = (key(label), key(building))
            if address not in indices:
                indices[address] = len(places)
                places.append(Place(title=label, building=building))
            parts = values.get("inventory", "")
            codes = [x.strip() for x in re.split(r"[;,\r\n]+", parts)] if parts else []
            require(not codes or len(codes) == qty and all(codes),
                    line + "Число инвентарных номеров должно совпадать с количеством. Отделите номера точкой с запятой или оставьте ячейку пустой.")
            for code in codes or [""]:
                if code:
                    require(key(code) not in seen, line + "Инвентарный номер повторяется.")
                    seen.add(key(code))
                rows.append(Row(title=values["title"], inventory=code, qty=1 if code else qty, place=indices[address]))
                require(len(rows) <= MAX_ROWS, f"Разделите таблицу на части до {MAX_ROWS} карточек.")
        except ValidationError:
            raise Problem(422, line + "Проверьте название, помещение и длину полей.") from None
    require(rows, "Таблица пуста")
    return places, rows, count


def local_rooms(s, actor):
    return {r["id"]:r for r in s.all("rooms") if not r["source"] and can_read(s, actor, r)}


def room_candidates(rooms, place):
    def building(value):
        name = key(value)
        return "фф" if name in {"фф", "физфак", "физический факультет"} else name

    possible = [r for r in rooms.values() if not place.building or not r.get("building")
                or building(r["building"]) == building(place.building)]
    title = key(place.title)
    exact = [r for r in possible if key(r["title"]) == title]
    if exact:
        return exact

    def parts(name):
        text = re.sub(r"^(?:аудитория|ауд|комната|помещение|каб)\.?\s*(?:no)?\s*", "", key(name))
        match = re.fullmatch(r"([a-zа-яё]{0,5})[\s‑–—-]*(\d{1,6}[а-яa-z]?)", text)
        return (match[1].replace("e", "е"), match[2]) if match else None

    wanted = parts(title)
    if not wanted:
        return []
    return [r for r in possible if (pair := parts(r["title"])) and pair[1] == wanted[1]
            and (not wanted[0] or pair[0] == wanted[0])]


def number_rows(rows, all_titles=True):
    def group(row):
        return key(row.title) if all_titles else (row.place, key(row.title), key(row.inventory))
    totals = Counter(group(row) for row in rows)
    taken = {key(row.title) for row in rows}
    indices = Counter()
    for row in rows:
        ref = group(row)
        if totals[ref] < 2:
            continue
        while True:
            indices[ref] += 1
            name = row.title[:192].rstrip() + " №" + str(indices[ref])
            if key(name) not in taken:
                break
        row.title = name
        taken.add(key(name))


def draft(s, actor, parsed, category, *, number_all=False):
    places, rows, count = parsed
    rooms = local_rooms(s, actor)
    number_rows(rows, number_all)
    ambiguous = []
    for index, place in enumerate(places):
        if place.room in rooms:
            continue
        matches = room_candidates(rooms, place)
        if len(matches) > 1:
            ambiguous.append(index)
        if len(matches) == 1:
            place.room = matches[0]["id"]
            place.building = matches[0].get("building") or place.building
    spec = Import(tool="inventory", places=places, rows=rows, category=category)
    return {"state":"inventory", "spec":spec.model_dump(), "count":count, "ambiguous":ambiguous,
            **room_options(s, actor, rooms)}


def room_options(s, actor, rooms):
    manage = "room.save" in actor.actions()
    return {"manage_rooms":manage,
            "buildings":transfers.directory(s, actor) if manage else [],
            "rooms":[{"id":r["id"], "title":r["title"], "building":r.get("building","")} for r in rooms.values()]}


def map_places(s, actor, places):
    rooms = local_rooms(s, actor)
    used, mappings = set(), []
    for place in places:
        room = rooms.get(place.room)
        require(room or not place.room, "Помещение недоступно. Проверьте выбор.", 409)
        data = {}
        if room:
            building = room.get("building", "")
            require(not building or not place.building or key(building) == key(place.building),
                    "Здание выбранного помещения отличается от таблицы. Проверьте выбор.", 409)
            title = room["title"]
            if place.building and not building:
                data = {"id":room["id"], "version":room["version"], "title":title,
                        "visible":room.get("visible", False), "building":place.building}
                building = place.building
            label = "Привязать к зданию" if data else "Помещение"
        else:
            title, building = place.title, place.building
            require(not any(key(r["title"]) == key(title) and
                            (not building or not r.get("building") or key(r["building"]) == key(building))
                            for r in rooms.values()), f"Выберите существующее помещение «{title}»", 409)
            data = {"title":title, "building":building, "warehouse":place.warehouse, "visible":False}
            label = "Добавить склад" if place.warehouse else "Добавить помещение"
        if data:
            require("room.save" in actor.actions(), "Для новых помещений и привязки здания нужно право «Редактировать помещения»", 403)
        identity = (key(title), key(building))
        require(identity not in used, "Одно и то же помещение выбрано дважды")
        used.add(identity)
        caption = " · ".join(filter(None, (building, title)))
        mappings.append({"room":place.room, "change":data, "caption":caption, "label":label})
    return mappings


def plan(s, actor, body):
    require({row.place for row in body.rows} == set(range(len(body.places))), "Проверьте помещения таблицы")
    require(sum(row.qty for row in body.rows) <= MAX_UNITS, "Слишком много экземпляров")
    mappings = map_places(s, actor, body.places)
    existing = set()
    for item in s.all("equipment"):
        if item.get("source"):
            continue
        if item.get("inventory"):
            existing.update(("id", key(x)) for x in re.split(r"[,;\r\n]+", item["inventory"]))
        else:
            existing.add(("name", item.get("room"), key(item["title"])))
    items, details, seen = [], [], set()
    rows = [row.model_copy() for row in body.rows]
    number_rows(rows, False)
    skipped = total = 0
    for row in rows:
        place = mappings[row.place]
        number = row.inventory
        require(not number or row.qty == 1, "Каждому инвентарному номеру нужна отдельная карточка")
        ref = ("id", key(number)) if number else ("name", place["room"] or key(place["caption"]), key(row.title))
        require(ref not in seen, "Повтор инвентарного номера у позиции «" + row.title + "»")
        seen.add(ref)
        receipt = digest(pack(ref if number else ("name", key(place["caption"]), key(row.title))))
        line = f"{row.qty} шт. · {row.title} · {number or 'без номера'} · {place['caption']}"
        if ref in existing or s.one("SELECT reference FROM receipts WHERE domain='stock-csv' AND reference=?", (receipt,)):
            skipped += row.qty
            details.append("Пропустить совпадение · " + line)
            continue
        total += row.qty
        details.append(line)
        items.append({"place":row.place, "receipt":receipt, "data":{
            "title":row.title, "inventory":number, "qty":row.qty, "category":body.category,
            "tracking":"serial", "owner_type":"texgroup", "visible":False}})
    require(items, "Все позиции уже есть в каталоге или ранее импортированы. Новых карточек нет.", 409)
    category = "Приказ при переносе между зданиями" if body.category == "dean" else "Свободное использование"
    lines = ["TeXgroup · " + category, "Только для команды · отдельный QR для каждой штуки"]
    for index, place in enumerate(mappings):
        if any(i["place"] == index for i in items):
            lines.append(place["label"] + " · " + place["caption"])
        else:
            place["change"] = {}
    if skipped:
        lines.append(f"Совпадения · пропустить {skipped} шт. без изменения карточек")
    return {"op":"equipment.save", "items":items, "places":mappings, "lines":lines + details,
            "label":f"Добавить {total} шт. · карточек {len(items)}", "total":total, "skipped":skipped}


def apply(s, actor, proposed):
    ids = []
    for place in proposed["places"]:
        if place["change"]:
            ids.append(commands.execute(s, actor, "room.save", place["change"])["id"])
        else:
            ids.append(place["room"])
    results = []
    for item in proposed["items"]:
        row = commands.execute(s, actor, "equipment.save", {**item["data"], "room":ids[item["place"]]})
        s.run("INSERT INTO receipts VALUES('stock-csv',?,?)", (item["receipt"], pack({"id":row["id"]})))
        results.append({"kind":"equipment", "id":row["id"], "title":row["title"]})
    return results
