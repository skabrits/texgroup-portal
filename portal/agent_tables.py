"""Bounded table operations. The model names columns; only source cells supply stock values."""
import re
from collections import Counter
from decimal import Decimal
from string import ascii_uppercase

import httpx
from . import inventory_csv as stock
from .db import pack, require

LETTERS = list(ascii_uppercase) + ["A" + c for c in ascii_uppercase]
NAMES = {"title":"Название", "room":"Помещение", "qty":"Количество",
         "inventory":"Инвентарный номер", "building":"Здание"}
RANGE = {"sheet", "first", "last"}
FILTER = "Для точного отбора filter — буква столбца условия, equals — значение из ячейки. "
SELECT = (
    "sheet — номер листа, rows=all — весь лист с заголовком. Номера строк задавай только по просьбе, например 2:15. "
    "columns — буквы через запятую. " + FILTER +
    "group — буква для группировки, sum — буква числовой колонки для суммы. С пустым sum считай строки. "
    "Сохраняет выборку как новый CSV. Исходный файл доступен без поля source."
)
MAP = (
    "Импорт оборудования. По смыслу заголовков и примерам выбери букву для каждого поля. "
    "title — название предмета, room — помещение, qty — количество штук, "
    "inventory — инвентарный или учётный номер, building — здание. Для title и room нужны "
    "заполненные ячейки. Номера inventory могут отсутствовать, но обязаны быть уникальными. "
    "Если нет количества и одна строка означает один экземпляр, qty=one. "
    "Если общее помещение задано пользователем, передай room_value. "
    "Для каждого непустого столбца выбери одно поле или явно пропусти его через ignore. "
    "Если есть несколько подходящих вариантов, уточни у пользователя через ask. "
    "Нумерация дублей по просьбе пользователя: numbered=true, иначе false. "
    "Приказ при выносе между зданиями: category=dean, иначе free. "
    "Справочник помещений сверит портал. Не изменяй номера. "
    "По умолчанию бери весь файл со второй строки до конца. Для части таблицы укажи first, last "
    "(номера строк данных включительно). Для нескольких листов укажи номер sheet. "
    "Для правок названий используй fix."
)


async def read(attachment):
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        response = await client.post("http://agent:8010/table", files={"file":attachment})
        data = response.raise_for_status().json()
    require(data.get("sheets"), "Не удалось прочитать таблицу. Проверьте листы, значения формул и размер. "
            "Можно прислать CSV, TSV или XLSX до 52 столбцов и 350 000 знаков.")
    return data["sheets"]


def outline(sheets):
    descriptions = {}
    for i, sheet in enumerate(sheets, 1):
        rows = sheet["rows"]
        cols = {}
        for key, col in zip(LETTERS, zip(*rows)):
            if not any(col):
                continue
            samples = list(dict.fromkeys(v[:60] for v in col[1:] if v))[:3]
            cols[key] = [col[0][:100], *samples]
        details = {"лист":sheet["name"], "строк с заголовком":len(rows), "столбцы (первая ячейка и примеры)":cols}
        if len(pack(details)) > 6000 or len(sheets) > 3:
            details["столбцы (первая ячейка и примеры)"] = {k:v[0][:30] for k,v in cols.items()}
        descriptions[str(i)] = details
    return descriptions


def excerpt(rows, limit):
    parts = {}
    for i, row in enumerate(rows, 1):
        if not any(row):
            continue
        values = {c:v[:500] for c,v in zip(LETTERS,row) if v}
        limit -= len(pack(values)) + 10
        if limit < 0:
            parts["ещё"] = "Запроси следующие строки инструментом table."
            break
        parts[str(i)] = values
    return parts


def index(value, size, field):
    require(re.fullmatch(r"[0-9]{1,5}", value) and 1 <= int(value) <= size,
            f"{field} — укажите номер от 1 до {size}.")
    return int(value) - 1


def area(sheets, args):
    if len(sheets) > 1:
        require(args.get("sheet"), "Какой лист использовать? " +
                ", ".join(f"{i} · {s['name']}" for i,s in enumerate(sheets,1)))
    sheet = sheets[index(args.get("sheet", "1"), len(sheets), "Лист")]
    rows = sheet["rows"]
    start = index(args.get("first","2"), len(rows), "Первая строка")
    end = index(args.get("last", str(len(rows))), len(rows), "Последняя строка")
    data = [(i+1, rows[i]) for i in range(start, end+1) if any(rows[i])]
    require(data, "В этом диапазоне нет данных. Какие строки взять?")
    header = rows[start-1] if start else LETTERS[:len(rows[0])]
    return header, data


def column(ref, header):
    label = ref.strip().upper()
    if label in LETTERS[:len(header)]:
        return LETTERS.index(label)
    if label.isdecimal():
        return index(label, len(header), "Столбец")
    matches = [i for i, name in enumerate(header) if name and name.upper() == label]
    require(len(matches) == 1, f"Уточните букву столбца «{ref[:60]}».")
    return matches[0]


def columns(text, header):
    return [column(v, header) for v in re.split(r"[,;\s]+", text) if v]


def choose_source(sheets, work, args):
    source = args.get("source", "file")
    if source == "file":
        return sheets
    artifact = work.artifact if source == "result" else work.tables.get(source)
    require(artifact, "Какую таблицу взять? Укажите исходный файл или номер доступного результата.")
    return [artifact]


def summary(file, limit=6000):
    return {"код": file["ref"], "имя": file["name"], "строк в результате": len(file["rows"]) - 1,
            **file.get("totals", {}), "данные": excerpt(file["rows"], limit)}


def display_groups(file, choice):
    """Only the layout and order come from the model. Always read the measured values from the file."""
    header, *rows = file["rows"]
    values = {row[0]:row[-1] for row in rows}
    order = [field.value for field in choice.fields]
    if not order:
        order = list(values)
    if len(order) != len(values) or set(order) != values.keys():
        # A partial or repeated order must not silently associate a value with the wrong group.
        order = list(values)
    elif choice.message == "values":
        return " ".join(values[key] for key in order)
    elif choice.message == "total":
        totals = file["totals"]
        return str(totals.get("сумма значений", totals["исходных строк после отбора"]))
    lines = [header[-1]]
    lines.extend(f"- {key} — {values[key]}" for key in order)
    return "\n".join(lines)


def include_outputs(material, work):
    if work.tables:
        material["источники таблиц"] = {"file": "вложение по умолчанию", "result": work.artifact["ref"],
                                        "допустимые коды source": list(work.tables)}
        material["рабочий CSV"] = summary(work.artifact)
        material["сохранённые таблицы"] = {
            ref: {"имя": file["name"], "строк": len(file["rows"]) - 1,
                  "заголовки": [v[:48] for v in file["rows"][0]]}
            for ref, file in work.tables.items()
        }


async def calculate(sheets, args):
    require(args.keys() <= RANGE | {"source", "expression", "digits"}, "Укажите формулу и точность.")
    header, data = area(sheets, args)
    expression = args.get("expression", "").strip().upper()
    digits = args.get("digits", "2")
    require(len(header) < len(LETTERS), "Сначала выберите меньше столбцов.")
    require(re.fullmatch(r"[A-Z0-9.+*/() -]{1,120}", expression) and re.fullmatch("[0-8]", digits),
            "Задайте арифметическую формулу с буквами столбцов и точность 0–8.")
    keys = set(re.findall("[A-Z]+", expression))
    require(keys and keys <= set(LETTERS[:len(header)]), "Используйте буквы столбцов этой таблицы.")
    series = {}
    for key in sorted(keys):
        index = LETTERS.index(key)
        series[key] = [row[index] for _,row in data]
    job = {"expression":expression, "digits":int(digits), "series":series, "size":len(data)}
    async with httpx.AsyncClient(timeout=20, trust_env=False) as client:
        response = await client.post("http://agent:8010/calculate", files={"payload":("data", pack(job).encode())})
        output = response.raise_for_status().json()
    i = output.get("index")
    if isinstance(i,int) and 0 <= i < len(data):
        require(False, f"Строка {data[i][0]}. Проверьте формулу, числа и деление на ноль.")
    values = output.get("values", [])
    require(isinstance(values,list) and len(values) == len(data)
            and all(isinstance(v,str) and re.fullmatch(r"-?\d{1,14}(?:\.\d{1,8})?",v) for v in values),
            "Проверьте арифметические операции и буквы столбцов.")
    rows = [[*header, "Расчёт " + expression]] + [[*row, value] for (_,row),value in zip(data,values)]
    require(len(pack(rows)) < 950000, "Сократите диапазон строк для вычисления.")
    return {"name":"calculation.csv", "rows":rows}


def profile(sheets, args):
    """Compute coverage on every selected row, even when the prompt only includes examples."""
    require(args.keys() <= RANGE | {"columns", "source"}, "Укажите лист, строки или колонки.")
    header, data = area(sheets, args)
    selected = columns(args.get("columns", ""), header) or list(range(len(header)))
    require(len(selected) == len(set(selected)), "Уберите повторы столбцов.")
    report = {}
    for col in selected:
        values = [row[col] for _, row in data if row[col]]
        counts = Counter(values)
        report[LETTERS[col]] = {"поле": header[col][:60], "пусто": len(data) - len(values),
                                "различных": len(counts), "лишних повторов": len(values) - len(counts)}
    return {"строк": len(data), "столбцы": report}


def inventory_evidence(sheets, rooms):
    """Describe the data, not inferred labels. Bound room matching across large uploads."""
    if len(sheets) != 1 or len(sheets[0]["rows"]) < 2:
        return {}
    rows = [row for row in sheets[0]["rows"][1:] if any(row)]
    if not rows:
        return {}
    hints = {"пропуски": [], "повторы": [], "целые количества": [], "совпадают с помещениями": []}
    matches = {}
    for letter, column_data in zip(LETTERS, zip(*rows)):
        values = [value.strip() for value in column_data if value.strip()]
        if not values:
            continue
        unique = dict.fromkeys(values)
        if len(values) < len(rows):
            hints["пропуски"].append(letter)
        if len(unique) < len(values):
            hints["повторы"].append(letter)
        if len(values) == len(rows) and all(re.fullmatch(r"[0-9]{1,4}", v) and 0 < int(v) <= 1000 for v in unique):
            hints["целые количества"].append(letter)
        for value in list(unique)[:3]:
            if len(value) > 120 or not re.fullmatch(stock.CLEAN, value):
                continue
            if value not in matches:
                matches[value] = bool(stock.room_candidates(rooms, stock.Place(title=value)))
            if matches[value]:
                hints["совпадают с помещениями"].append(letter)
                break
    return hints


def import_data(sheets, args):
    header, data = area(sheets, args)
    edits = {k:v for k,v in args.items() if re.fullmatch(r"fix\.[1-9]\d{0,3}", k)}
    require(args.keys() <= RANGE | NAMES.keys() | edits.keys() | {"numbered","category","ignore","room_value","source"},
            "Проверьте названия полей сопоставления.")
    single = args.get("qty") == "one"
    fields = {k:column(args[k],header) for k in NAMES if args.get(k) and not (single and k == "qty")}
    missing = [NAMES[k] for k in ("title","room","qty") if k not in fields
               and not (k == "qty" and single) and not (k == "room" and args.get("room_value"))]
    require(not missing, "Какой столбец соответствует полю «" + "», «".join(missing) + "»?")
    require(not ("room" in fields and args.get("room_value")), "Уточните, откуда взять помещение.")
    ignored = columns(args.get("ignore",""), header)
    used = [*fields.values(), *ignored]
    require(len(used) == len(set(used)), "Один столбец выбран дважды. Уточните соответствие столбцов.")
    extra = [f"{LETTERS[i]} «{v[:50]}»" for i,v in enumerate(header)
             if i not in used and any(row[i] for _,row in data)]
    require(not extra, "Как использовать столбцы " + ", ".join(extra) + "? Можно указать, какие пропустить.")
    require(args.get("category", "free") in ("free","dean"), "Нужен ли приказ между зданиями?")
    require(args.get("numbered","false").lower() in ("true","false"), "Пронумеровать одинаковые названия?")
    changes = {int(k[4:]):v for k,v in edits.items()}
    require(changes.keys() <= {i for i,_ in data}, "Для исправления нужно указать номер строки данных.")
    lines, corrections = [], []
    for i,row in data:
        values = {k:row[pos] for k,pos in fields.items()}
        if single:
            values["qty"] = "1"
        if args.get("room_value"):
            values["room"] = args["room_value"]
        if i in changes and changes[i] != values["title"]:
            corrections.append(f"{i} · {values['title']} → {changes[i]}")
            values["title"] = changes[i]
        lines.append((i, values))
    parsed = stock.from_rows(lines)
    names = [stock.key(row.title) for row in parsed[1]]
    if len(set(names)) < len(names):
        require("numbered" in args and "category" in args,
                "Пронумеровать повторяющиеся названия? Уточните также, нужен ли приказ при переносе между зданиями.")
    labels = [f"{LETTERS[i]} · {header[i][:80]} → {NAMES[k]}" for k,i in fields.items()]
    if args.get("source", "file") != "file":
        labels.insert(0, "Источник · " + sheets[0]["ref"])
    if single:
        labels.append("Одна штука на строку")
    if ignored:
        labels.append("Пропущены столбцы " + ", ".join(LETTERS[i] for i in ignored))
    return parsed, labels + corrections


def filtered_area(sheets, args):
    header, data = area(sheets, args)
    if "filter" in args or "equals" in args:
        require("filter" in args and "equals" in args, "Для отбора нужны столбец и значение.")
        pos = column(args["filter"], header)
        data = [(i,row) for i,row in data if row[pos].casefold() == args["equals"].casefold()]
    return header, data


def transform(sheets, args, *, rechecked=False):
    require(args.keys() <= RANGE | {"filter","equals","columns","sum","group","source"},
            "Доступны отбор, выбор столбцов, группировка, подсчёт и сумма.")
    header, data = filtered_area(sheets, args)
    if not rechecked and "group" in args and "filter" in args:
        group = column(args["group"], header)
        require(group != column(args["filter"], header),
                f"Отбор и группировка по «{header[group][:100]}» оставят только одну группу. "
                "Сверьте столбец условия с запросом. Повторите выбор, если нужна именно эта группа.")
    totals = {"исходных строк после отбора": len(data)}
    if "filter" in args:
        totals["отбор"] = {"столбец":header[column(args["filter"], header)][:100],
                             "равно":args["equals"][:300]}
    else:
        totals["отбор"] = "все строки выбранного диапазона"
    if "group" in args:
        totals["группировка"] = header[column(args["group"],header)][:100]
    if "group" in args or "sum" in args:
        group = column(args["group"],header) if "group" in args else None
        total = column(args["sum"],header) if "sum" in args else None
        counts, sums = Counter(), Counter()
        for i,row in data:
            key = row[group] if group is not None else "Всего"
            counts[key] += 1
            if total is not None:
                number = row[total].replace(",", ".")
                require(re.fullmatch(r"[-+]?\d{1,14}(?:\.\d{1,8})?", number),
                        f"Строка {i}. Для суммы выберите числовой столбец.")
                sums[key] += Decimal(number)
        result = [[header[group] if group is not None else "Итого","Строк"]]
        if total is not None:
            result[0].append("Сумма · " + header[total])
            totals["столбец суммы"] = header[total][:100]
            totals["сумма значений"] = str(sum(sums.values()))
        for key, count in counts.items():
            result.append([key, str(count)] + ([str(sums[key])] if total is not None else []))
    else:
        cols = columns(args.get("columns",""), header) or list(range(len(header)))
        require(len(cols) == len(set(cols)), "Уберите повторы столбцов.")
        result = [[header[c] for c in cols]] + [[row[c] for c in cols] for _,row in data]
    require(len(pack(result)) < 950000, "Сократите диапазон строк результата.")
    return {"name":"result.csv","rows":result,"totals":totals}


def export_inventory(draft):
    spec = draft["spec"]
    rooms = {r["id"]:r["title"] for r in draft["rooms"]}
    result = [["Название", "Инвентарный номер", "Помещение", "Здание", "Количество"]]
    for row in spec["rows"]:
        place = spec["places"][row["place"]]
        result.append([row["title"], row["inventory"], rooms.get(place["room"],place["title"]),
                       place["building"], str(row["qty"])])
    return {"name":"equipment.csv","rows":result}

def bind(sheets, args, allowed, maximum):
    """The same column projection fills task titles and the row fields of the selected Word template."""
    require(args.keys() <= RANGE | {"column." + key for key in allowed},
            "Выберите столбцы из текущего списка полей.")
    header, data = area(sheets,args)
    require(len(data) <= maximum, f"Укажите диапазон до {maximum} строк включительно.")
    projection = {k[7:]:column(v,header) for k,v in args.items() if k.startswith("column.")}
    require(projection, "Укажите столбец с данными для заполнения.")
    require(len(set(projection.values())) == len(projection), "Один столбец сопоставлен дважды.")
    return [{k:row[pos] for k,pos in projection.items()} for _,row in data]

def reconcile(sheets, work):
    """Repeat the projection on the pinned source, independently of any model report."""
    args = work.mapping
    spec = work.spec
    source = choose_source(sheets, work, args)
    (places, incoming, count), _ = import_data(source, args)
    units = sum(r.qty for r in incoming)
    codes = Counter(r.inventory for r in incoming if r.inventory)
    draft = spec["rows"]
    received = Counter(r["inventory"] for r in draft if r["inventory"])
    by_room = Counter()
    for row in incoming:
        by_room[row.place] += row.qty
    target = Counter()
    for row in draft:
        target[row["place"]] += row["qty"]
    checks = [
        ["Экземпляры", units, sum(target.values())],
        ["Инвентарные номера", sum(codes.values()), sum(received.values())],
    ]
    issues = []
    if codes != received:
        issues.append("Состав инвентарных номеров различается.")
    if by_room != target or len(places) != len(spec["places"]):
        issues.append("Проверьте распределение техники по помещениям.")
    for i, place in enumerate(places[:12]):
        label = " · ".join(x for x in (place.building, place.title) if x)
        checks.append(["Помещение " + label, by_room[i], target[i]])
    if len(places) > 12:
        checks.append(["Остальные помещения", sum(v for i,v in by_room.items() if i >= 12),
                       sum(v for i,v in target.items() if i >= 12)])
    return {"source":args.get("source","file"), "rows":count, "checks":checks, "issues":issues}

