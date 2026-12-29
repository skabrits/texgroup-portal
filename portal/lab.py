"""Calculation client. The web process only prepares input and validates JSON output."""
from hashlib import sha256
import json
from pathlib import Path

from runner import client
from runner.protocol import MAX_CONFIG, RunnerError, json_bytes, lab_seconds
from . import agent_tables as tables
from .db import Problem, require

MAX_RUNS = 6
MAX_ATTEMPTS = 3
SLOT = Path("/data/runner/agentlab")
PROGRAM = (Path(client.__file__).parent/"lab_payload.py").read_bytes()
HELP = ("Программист выполняет точные вычисления, статистику, алгоритмы и преобразования данных в Python 3. "
        "Для результата, который нельзя получить одним отбором, подсчётом строк или суммой, выбери python. "
        "Передай задачу словами в task. Данные подключаются автоматически. Запуск без сети и доступа к порталу.")


def inputs(sheets, work, text):
    """Send the schema to the programmer. Only the runner gets the selected rows."""
    sources = {f"file:{i}": sheet for i, sheet in enumerate(sheets, 1)}
    sources.update(work.tables)
    # Keep every selectable column, even across a workbook and several saved results.
    columns = sum(len(sheet["rows"][0]) for sheet in sources.values())
    label_size = min(80, 12000 // max(1, columns))
    result = {}
    for key, source in sources.items():
        rows = source["rows"]
        result[key] = {
            "лист":source["name"], "строк данных":len(rows)-1,
            "столбцы (индекс Python с нуля)": {str(i):str(cell)[:label_size] for i,cell in enumerate(rows[0])},
        }
    if text:
        result["text"] = {"символов":len(text), "начало текста":text[:450]}
    return result or {"none":"Входные данные в задаче"}


def prepare(args, sheets, work, text=""):
    code = args.get("code","").strip()
    require(0<len(code)<=3000 and set(args)<={"code","source","sheet","columns"},"Для расчёта нужен код Python.")
    rows = []
    args = dict(args)
    ref = args.get("source", "")
    if ref.startswith("file:"):
        args.update(source="file", sheet=ref[5:])
    if ref == "text" or (text and not ref and not sheets):
        require(text, "Нет текстового вложения.")
    elif ref != "none" and (ref or "sheet" in args or sheets or (work and work.artifact)):
        if not ref and not sheets:
            args["source"] = "result"
        require(work or args.get("source","file") == "file", "Нет сохранённых таблиц.")
        source = tables.choose_source(sheets,work,args)
        require(source,"Укажите таблицу для вычислений.")
        require(len(source) == 1 or "sheet" in args, "Выберите номер листа.")
        i = tables.index(args.get("sheet","1"),len(source),"Лист")
        rows = source[i]["rows"]
    data = {"code":code,"rows":rows}
    if "columns" in args:
        try:
            columns = json.loads(args["columns"])
        except (TypeError,ValueError,RecursionError):
            raise Problem(422,"Проверьте столбцы результата.") from None
        require(isinstance(columns,list) and 1 <= len(columns) <= 52 and
                all(isinstance(v,str) and 0 < len(v.strip()) <= 50 for v in columns),
                "Нужны текстовые названия столбцов результата.")
        data["columns"] = columns
    if text and not rows and ref != "none":
        data["text"] = text
    require(len(json_bytes(data))<=MAX_CONFIG,"Для расчёта выберите меньший фрагмент с помощью table.")
    return data


def fingerprint(config):
    return sha256(json_bytes(config)).digest()


def wait_limit():
    # Includes dispatcher polling, process cleanup and result delivery.
    return lab_seconds() + 30


def execute(config):
    try:
        batch = client.run(SLOT, PROGRAM, config, None, timeout=wait_limit())
        require(len(batch["records"])==1,"Пустой результат вычисления.")
        data = batch["records"][0]["data"]
        require(len(json_bytes(data))<=512000,"Слишком большой результат.")
    except (RunnerError,ValueError,KeyError,OSError,RecursionError):
        raise Problem(422,"Вычисление прервано. Проверьте размер данных, лимит времени и доступность runner.") from None
    if data.get("error"):
        raise Problem(422,"Ошибка Python · "+str(data["error"])[:310])
    text = data.get("text")
    require(isinstance(text,str) and len(text)<=6000,"Ожидается текстовый результат.")
    rows = data.get("rows")
    columns = config.get("columns")
    # Column labels describe tabular results. A scalar returned by Python is
    # already complete even if the model also echoed the input column names.
    if columns and rows is not None:
        require(isinstance(rows,list) and rows,"Запиши в result список строк данных без заголовка.")
        if rows[0] != columns:
            rows = [columns, *rows]
        require(columns not in rows[1:], "Убери заголовок из данных. Его вставит портал.")
    if rows is not None:
        require(isinstance(rows,list) and 2<=len(rows)<=5000 and isinstance(rows[0],list) and
                1<=len(rows[0])<=52 and all(isinstance(row,list) and len(row)==len(rows[0]) and
                all(isinstance(c,(str,int,float,bool)) and len(str(c))<=3000 for c in row) for row in rows),
                "Нужна прямоугольная таблица с заголовком и простыми значениями.")
        require(all(isinstance(label, str) and label.strip() for label in rows[0]),
                "Первая строка CSV должна содержать текстовые названия столбцов. "
                "Обрабатывай и сортируй только данные, заголовок добавь в начале при сборке result.")
        rows = [[str(c) for c in row] for row in rows]
    require(text or rows,"Выведите результат через print или result.")
    return text,rows
