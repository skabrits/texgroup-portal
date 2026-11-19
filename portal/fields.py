from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
from .config import cfg
from .db import require, Problem


def name(value, label="Название", limit=200):
    require(isinstance(value,str) and 0<len(value.strip())<=limit,f"{label}: требуется от 1 до {limit} символов")
    return value.strip()


def short(value,limit=10000):
    require(isinstance(value,str) and len(value)<=limit,"Превышена длина текста или неверный тип")
    return value


def number(value, *, positive=True):
    try:
        n=Decimal(str(value))
        valid=n.is_finite() and abs(n)<=10**9 and n==n.quantize(Decimal("0.001"))
        require(valid and (not positive or n>0),"Количество должно быть положительным, до трёх знаков после запятой")
        return int(n*1000)
    except (InvalidOperation,ValueError,TypeError):
        raise Problem(422,"Некорректное количество") from None


def display(n):
    return n//1000 if n%1000==0 else float(Decimal(n)/1000)


def stamp(value):
    try:
        dt=datetime.fromisoformat(value.replace("Z","+00:00"))
        require(dt.tzinfo is not None,"Укажите часовой пояс времени")
        return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (ValueError,TypeError,AttributeError):
        raise Problem(422,"Ожидается дата и время ISO 8601 с часовым поясом") from None


def interval(start,end):
    a,b=stamp(start),stamp(end)
    require(a<b,"Конец должен быть позже начала")
    return a,b


def directions(value):
    require(isinstance(value,list) and all(isinstance(k,str) and k in cfg().directions for k in value),"Неизвестное направление")
    return list(dict.fromkeys(value))


def urls(value):
    require(isinstance(value,list) and len(value)<=30,"Ожидается список ссылок")
    for url in value:
        require(isinstance(url,str) and urlsplit(url).scheme in {"https","http"} and len(url)<2048,"Некорректная ссылка")
    return value


def expect(row,payload):
    require(payload.get("version")==row["version"],"Версия изменилась. Откройте актуальную карточку",409)
