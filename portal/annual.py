"""Yearly local-time series. A slot survives rejection, archiving and retention."""
import calendar
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from .access import readable, can_read, from_row
from .config import cfg
from .db import require, Problem, now, epoch
from .fields import expect
from .identity import fresh_person

TIMES = ("setup_start", "start", "end", "teardown_end")
FIELDS = (*TIMES, "description", "contacts", "note", "room", "equipment", "directions", "title")


def zone(value):
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, TypeError):
        raise Problem(422, "Укажите часовой пояс IANA, например Europe/Moscow") from None


def options(p, first):
    horizon = p.get("years_ahead", 1)
    until = p.get("through_year")
    rule = p.get("leap_day", "feb28")
    require(type(horizon) is int and 1 <= horizon <= 9998-first, "Укажите число лет в пределах календаря")
    require(until is None or type(until) is int and first < until <= 9998,
            "Последний год должен быть позже первого")
    require(rule in {"feb28","mar1","skip"}, "Неверное правило для 29 февраля")
    return dict(years_ahead=horizon, through_year=until, leap_day=rule)


def pattern(s, ev):
    root = s.get(ev["project"], "requests")
    return {**{k:ev[k] for k in FIELDS}, "readers":root.get("readers",[])}


def occurrence(series, year):
    template = series["pattern"]
    base = datetime.fromisoformat(template["start"])
    clock = base.astimezone(zone(series["timezone"]))
    if (clock.month,clock.day)==(2,29) and not calendar.isleap(year):
        if series["leap_day"]=="skip":
            return None
        month,day = (2,28) if series["leap_day"]=="feb28" else (3,1)
        clock = clock.replace(month=month,day=day)
    # fold=0 uses the earlier offset on overlap and shifts forward across a DST gap.
    delta = clock.replace(year=year,fold=0).astimezone(timezone.utc) - base
    try:
        return {**template, **{k:(datetime.fromisoformat(template[k])+delta).isoformat() for k in TIMES}}
    except OverflowError:
        raise Problem(422,"Интервал выходит за допустимые границы календаря") from None


def slots(s, series):
    return {r["edition_year"]:r["project"] for r in s.rows(
        "SELECT edition_year,project FROM annual_editions WHERE series_id=? ORDER BY edition_year", (series["id"],))}


def expose(s, a, row, result):
    result.pop("pattern",None)
    result["editions"] = []
    for year, ident in slots(s,row).items():
        if ident is None:
            result["editions"].append(dict(year=year,status="skipped"))
            continue
        req = s.get(ident,"requests",False)
        if not req:
            result["editions"].append(dict(year=year,status="deleted"))
            continue
        if not can_read(s,a,req):
            continue
        ev = s.get(req.get("event",""),"events",False)
        source = ev if ev and can_read(s,a,ev) else req
        result["editions"].append(dict(year=year,project=ident,status=source["status"],
            event=ev["id"] if source is ev else "",start=source["start"],title=source["title"]))


def due(s, series):
    current = datetime.fromisoformat(now()).astimezone(zone(series["timezone"])).year
    end = min(series["through_year"] or 9998,max(current,series["first_year"])+series["years_ahead"])
    occupied = slots(s,series)
    result=[]
    for year in range(max(current,series["first_year"]+1),end+1):
        if year in occupied: continue
        if year==current:
            proposed=occurrence(series,year)
            if proposed and proposed["end"]<=now(): continue
        result.append(year)
        # Long series continue on subsequent scheduler ticks, without monopolising the write lock.
        if len(result) == 12:
            break
    return result


def add(s, a, series, years, skip=False):
    from .events import change_request
    require(series["status"]=="active","Серия приостановлена",409)
    require(a.id==series["owner"],"Только владелец серии создаёт заявки",403)
    a.operation("request.create")
    require(a.allows_kind("requests"),"Требуется доступ к заявкам",403)
    occupied = slots(s,series)
    changed = False
    for year in years:
        require(type(year) is int and series["first_year"] < year <= (series["through_year"] or 9998),"Год вне диапазона серии")
        if year in occupied:
            if skip and occupied[year]:
                old = readable(s,a,occupied[year],"requests")
                require(old["status"]=="draft","Пропустить можно только год без согласования",409)
                row = s.update(old,status="skipped")
                s.snapshot(row,a.id)
                s.run("UPDATE annual_editions SET project=NULL WHERE series_id=? AND edition_year=?",(series["id"],year))
                changed = True
            continue
        proposal = None if skip else occurrence(series,year)
        project = None
        if proposal:
            require(a.scope_dirs(proposal["directions"]),"Направление вне области ключа",403)
            row = change_request(s,a,"request.create",proposal)
            project = row["id"]
            if a.channel=="scheduler" and cfg().notifications.status_to_organizer:
                s.enqueue("notice","annual:"+project,project,{"person":a.id,"annual_year":year})
            s.audit(a.id,"request.create",project,{"series":series["id"],"year":year,"channel":a.channel})
        s.run("INSERT INTO annual_editions VALUES(?,?,?)",(series["id"],year,project))
        changed = True
    return s.update(series,last_generated=now(),generation_error="") if changed else series


def command(s, a, op, p):
    if op=="series.create":
        a.operation("request.create")
        require(a.allows_kind("requests"),"Требуется доступ к заявкам",403)
        ev = readable(s,a,p.get("id",""),"events")
        require(ev.get("event_type")=="event" and ev["status"]=="confirmed","Выберите действующее основное мероприятие",409)
        require(ev["owner"]==a.id,"Серию создаёт организатор мероприятия",403)
        require(not s.one("SELECT 1 FROM annual_editions WHERE project=?",(ev["project"],)),"Мероприятие уже входит в серию",409)
        tz = zone(p.get("timezone",cfg().timezone))
        first = datetime.fromisoformat(ev["start"]).astimezone(tz).year
        require(first < 9998, "Нет доступного следующего года")
        data = dict(pattern=pattern(s,ev),first_year=first,timezone=tz.key,**options(p,first))
        series = s.put("series",data,title=ev["title"],directions=ev["directions"],owner=a.id)
        s.run("INSERT INTO annual_editions VALUES(?,?,?)",(series["id"],first,ev["project"]))
        if "series.generate" not in a.operations():
            return series
        return add(s,a,series,due(s,series))
    series = readable(s,a,p.get("id",""),"series")
    if op=="series.update":
        expect(series,p)
        status = p.get("status",series["status"])
        require(status in {"active","paused"},"Неизвестный статус серии")
        require(series["owner"]==a.id or a.chief and status=="paused" and set(p)<={"id","version","status"},
                "Настройки меняет организатор серии",403)
        data = options({**series,**p},series["first_year"])
        if p.get("template_event"):
            ev = readable(s,a,p["template_event"],"events")
            require(ev.get("event_type")=="event" and ev["status"]=="confirmed" and ev["project"] in slots(s,series).values(),
                    "Нужен подтверждённый выпуск этой серии",409)
            data.update(pattern=pattern(s,ev),title=ev["title"],directions=ev["directions"])
        return s.update(series,status=status,retry_after=0,generation_error="",**data)
    return add(s,a,series,[p.get("year")],skip=op=="series.skip")


def schedule(s):
    for series in s.all("series"):
        if series["status"]!="active" or series.get("retry_after",0)>epoch():
            continue
        years = due(s,series)
        if not years:
            continue
        s.run("SAVEPOINT annual_batch")
        try:
            actor = from_row(fresh_person(s,series["owner"],True),"scheduler")
            actor.operation("series.generate")
            add(s,actor,series,years)
            s.audit(actor.id,"series.generate",series["id"],{"years":years,"channel":"scheduler"})
        except Problem as exc:
            s.run("ROLLBACK TO SAVEPOINT annual_batch")
            s.update(series,generation_error=exc.message,retry_after=epoch()+3600)
            s.audit("scheduler","series.failed",series["id"],{"status":exc.status})
        finally:
            s.run("RELEASE SAVEPOINT annual_batch")
