"""Optional building directory and stock transfer paperwork."""
import io
import unicodedata

from .access import can_read, readable
from .db import require
from .fields import display, name, number


def building_key(title):
    return " ".join(unicodedata.normalize("NFKC", title).casefold().split())


def register(s, actor, value):
    actor.action("room.save")
    title = name(value, "Здание", 100)
    key = building_key(title)
    require(key and not any(ord(c) < 32 for c in title), "Проверьте название здания")
    existing = s.one("SELECT title FROM buildings WHERE title_key=?", (key,))
    if existing:
        return existing["title"]
    s.run("INSERT INTO buildings(title_key,title) VALUES(?,?)", (key, title))
    s.audit(actor.id, "building.create", title)
    return title


def directory(s, actor):
    actor.action("room.save")
    return [row["title"] for row in s.rows("SELECT title FROM buildings ORDER BY title_key")]


def between(s, source, target):
    if not source or not target or source == target:
        return False
    src = s.get(source, "rooms", False) or {}
    dst = s.get(target, "rooms", False) or {}
    return bool(src.get("building") and dst.get("building")
                and building_key(src["building"]) != building_key(dst["building"]))


def carried_origins(booking):
    from .stock import CARRIED, held
    carried = held(booking).get(CARRIED, 0)
    if not carried:
        return {}
    if "carried_origins" in booking:
        return {key: number(qty) for key, qty in booking["carried_origins"].items()}
    # Older self-service loans recorded the pickup shelf but no intermediate legs.
    return {booking.get("pickup_place", "").partition("|")[0]: carried}


def storage_rooms(item, booking):
    # pickup_place follows the original issue, even across a handoff or a split.
    # carried_origins tracks the last leg and can point at the event instead.
    pickup = booking.get("pickup_place", "").partition("|")[0]
    return {item.get("room"), pickup, booking.get("issue_room")} - {"", None}


def route(s, item, booking, fields, taken, where):
    """Attribute carried amounts to the rooms actually visited, including split returns."""
    from .stock import CARRIED, draw
    origins = carried_origins(booking)
    sources = {}
    for place, amount in taken.items():
        if place == CARRIED:
            parts = draw(origins, amount, next(iter(origins), ""), False)
        else:
            parts = {place.partition("|")[0]: amount}
        for room, qty in parts.items():
            sources[room] = sources.get(room, 0) + qty
    if where == CARRIED:
        for room, qty in sources.items():
            origins[room] = origins.get(room, 0) + qty
    if CARRIED in taken or where == CARRIED:
        fields["carried_origins"] = {room:display(qty) for room, qty in origins.items() if qty}
    target = (where or "").partition("|")[0]
    if "issue_room" in fields:
        booking = {**booking, "issue_room": fields["issue_room"]}
    return crossings(s, item, booking, sources, target)


def crossings(s, item, booking, sources, target):
    if target in storage_rooms(item, booking):
        return []
    return [{"source":room, "target":target, "qty":display(qty)}
            for room, qty in sources.items() if between(s, room, target)]


def visible(s, actor, legs):
    return all(can_read(s, actor, s.get(key, "rooms"))
               for leg in legs for key in (leg["source"], leg["target"]))


def draft_rows(s, actor, refs, target=""):
    """Read the planned delivery or a completed move again under today's permissions."""
    require(actor.human and not actor.scope and actor.allows_kind("rooms")
            and actor.allows_kind("equipment"), "Нужен доступ к помещениям и оборудованию", 403)
    require(refs and len(set(refs)) == len(refs), "Выберите оборудование")
    if target:
        readable(s, actor, target, "rooms")
    result = []
    for ref in refs:
        if target:
            booking = readable(s, actor, ref, "bookings")
            require(booking["owner"] == actor.id and booking.get("self_service")
                    and booking["status"] == "issued", "Проверьте состав выдачи", 409)
            item = readable(s, actor, booking["item"], "equipment")
            if item["category"] != "dean":
                continue
            legs = crossings(s, item, booking, carried_origins(booking), target)
        else:
            move = s.get(ref, "movements")
            if not can_read(s, actor, move):
                require(move.get("actor") == actor.id and move.get("booking"), "Перемещение недоступно", 403)
                readable(s, actor, move["booking"], "bookings")
            legs = move.get("crossings", [])
            item = readable(s, actor, move["item"], "equipment")
        for leg in legs:
            rooms = [readable(s, actor, leg[k], "rooms") for k in ("source", "target")]
            route = " → ".join(r.get("building", "") + " · " + r["title"] for r in rooms)
            result.append([item["title"], item.get("inventory") or "—",
                           f"{leg['qty']} {item['unit']}", route])
    require(result, "В этом переносе нет оборудования с отметкой о приказе между зданиями", 409)
    return result


def order_file(rows, person):
    from docx import Document
    doc = Document()
    doc.add_paragraph("Проект · для согласования")
    doc.add_heading("Приказ о перемещении оборудования", level=1)
    doc.add_paragraph("№ ____________      от «___» ____________ 20___ г.")
    doc.add_paragraph("Разрешить перенос следующего оборудования между зданиями.")
    table = doc.add_table(rows=0, cols=4)
    table.style = "Table Grid"
    for values in [["Наименование", "Инв. номер", "Количество", "Откуда и куда"], *rows]:
        for cell, value in zip(table.add_row().cells, values):
            cell.text = "".join(c for c in value if c.isprintable())
    doc.add_paragraph("Ответственный за перенос · " + person)
    doc.add_paragraph("Сроки и основание ___________________________________")
    doc.add_paragraph("Подпись _____________________________________________")
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()
