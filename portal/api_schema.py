"""Concrete request shapes and examples shared by OpenAPI and the offline API explorer."""
from fastapi.openapi.utils import get_openapi

REQUEST="title description contacts room start end setup_start teardown_end directions equipment note readers"
ITEM="title category tracking unit room shelf qty inventory visible links condition responsible owner_name private_note"
TASK="title description project status priority directions assignees equipment start end checklist subtasks links"
SOURCE="title adapter entities directions visibility room impact url interval_minutes config slot"
FIELDS={
    "series.create":"id timezone years_ahead through_year leap_day","series.generate":"id year","series.skip":"id year",
    "series.update":"id version status years_ahead through_year leap_day template_event",
    "request.create":REQUEST,"request.edit":"id version "+REQUEST,"request.submit":"id version","request.change":"id event_version change_type "+REQUEST,
    "request.decide":"id version decision reason","message.send":"id direction text files as_team","message.reply":"id direction text files",
    "stock.reserve":"item qty start end project task follow_event note","stock.issue":"id qty room shelf holder to_room to_shelf","stock.move":"id qty room shelf from_room from_shelf",
    "stock.return":"id qty room shelf from_room from_shelf","stock.consume":"id qty from_room from_shelf","stock.cancel":"id","stock.approval":"id status note assessment",
    "equipment.save":"id "+ITEM,"room.save":"id title visible","calendar.block":"title directions room start end","calendar.unblock":"id",
    "task.save":"id "+TASK,"task.comment":"id text","document.save":"id text status","event.archive":"id","event.restore":"id","event.delete":"id",
    "purchase.save":"id title amount currency date category buyer project task need_comp lines","purchase.receive":"id line qty room shelf item new reference",
    "purchase.correct":"id line qty room shelf item reference","compensation.create":"title purchases","compensation.send":"id",
    "source.save":"id "+SOURCE,"source.activate":"id","source.test":"id","source.preview":"id","source.sync":"id full",
    "external.convert":"id room directions note","external.note":"id note local_links","token.create":"name operations entities directions",
    "token.revoke":"id","telegram.link":"","telegram.unlink":"","job.retry":"id confirm","job.resolve":"id external_id","calendar.export":"id source_id"}
ARRAYS={"directions","assignees","entities","purchases","files","operations","links","local_links","readers"}
BOOLS={"follow_event","visible","need_comp","new","confirm","as_team","full"}
REQ={
 "series.generate":"id year","series.skip":"id year","series.update":"id version",
 "request.create":"title room start end directions","request.edit":"id version","request.submit":"id version",
 "request.change":"id","request.decide":"id version decision","message.send":"id direction","message.reply":"id direction",
 "stock.reserve":"item qty start end","equipment.save":"title room","room.save":"title","task.save":"title",
 "purchase.save":"title lines","purchase.receive":"id line qty reference","purchase.correct":"id line qty reference",
 "source.save":"title","compensation.create":"purchases","token.create":"name entities","external.convert":"id",
 "calendar.block":"start end","calendar.export":"id source_id"}
DEFAULT={"year":2032,"id":"RECORD_ID","title":"Лекция физфака","room":"hall","start":"2031-05-22T15:00:00+03:00",
    "end":"2031-05-22T17:00:00+03:00","directions":["sound"],"version":2,"decision":"approve","text":"Уточните состав оборудования.",
    "direction":"sound","qty":1,"item":"ITEM_ID","line":0,"reference":"nakladnaya-17-1","name":"Чтение заявок","entities":["requests"],
    "equipment":[{"item":"ITEM_ID","qty":1,"note":"Один микрофон"}],"purchases":["PURCHASE_ID"],
    "lines":[{"title":"Кабель","qty":8,"unit":"м","category":"free","tracking":"consumable"}]}


def prop(k,action):
    if k=="year": return {"type":"integer"}
    if k=="years_ahead": return {"type":"integer","minimum":1,"maximum":5,"default":1}
    if k=="through_year": return {"type":["integer","null"]}
    if k=="leap_day": return {"type":"string","enum":["feb28","mar1","skip"]}
    if action=="series.update" and k=="status": return {"type":"string","enum":["active","paused"]}
    if k in ARRAYS: return {"type":"array","items":{"type":"string"}}
    if k in BOOLS: return {"type":"boolean"}
    if k in {"version","event_version","line","interval_minutes"}: return {"type":"integer"}
    if k in {"qty","amount"}: return {"oneOf":[{"type":"number"},{"type":"string"}]}
    if k in {"start","end","setup_start","teardown_end"}: return {"type":["string","null"],"format":"date-time"}
    if k=="config": return {"type":"object"}
    if k in {"subtasks","checklist"}: return {"type":"array","items":{"oneOf":[{"type":"string"},{"type":"object","properties":{"text":{"type":"string"},"done":{"type":"boolean"}}}]}}
    if k=="equipment":
        if action=="task.save": return {"type":"array","items":{"type":"string"}}
        return {"type":"array","items":{"type":"object","required":["item"],"properties":{k:prop(k,"") for k in ("item","qty","note")}}}
    if k=="lines":
        return {"type":"array","items":{"type":"object","required":["title"],"properties":{**{k:prop(k,"") for k in ("item","qty","title","tracking","unit","category","room","shelf")},"service":{"type":"boolean"}}}}
    if k=="decision":return {"type":"string","enum":["approve","reject","revise","clarify"]}
    return {"type":"string"}


def install(app,actions):
    def schema():
        if app.openapi_schema: return app.openapi_schema
        doc=get_openapi(title=app.title,version=app.version,description=app.description,routes=app.routes)
        doc.setdefault("components",{})["securitySchemes"]={"ApiToken":{"type":"http","scheme":"bearer"},"Session":{"type":"apiKey","in":"cookie","name":"portal_session"}}
        for path,endpoints in doc["paths"].items():
            if path.startswith("/api/v1/") and path!="/api/v1/public":
                for obj in endpoints.values(): obj["security"]=[{"ApiToken":[]},{"Session":[]}]
        for action in actions:
            op=doc["paths"]["/api/v1/commands/"+action]["post"]
            fields=FIELDS[action].split()
            if action in {"task.save","document.save","purchase.save","equipment.save","room.save","event.archive","event.restore","event.delete"}:
                fields.append("version")
            required=REQ.get(action,"id" if "id" in fields else "").split()
            shape={"type":"object","properties":{k:prop(k,action) for k in fields}}
            if required: shape["required"]=required
            example={k:DEFAULT.get(k,"") for k in required}
            if action.startswith("message."): example["text"]=DEFAULT["text"]
            if action=="purchase.correct": example["qty"]=-1
            if action not in {"token.create","telegram.link"}:
                op.setdefault("parameters",[]).append({"in":"header","name":"Idempotency-Key","required":False,
                    "schema":{"type":"string","maxLength":120},"description":"Одинаковый ключ и тело возвращают актуальную запись без повторного действия."})
            op["summary"]=action
            op["requestBody"]={"required":bool(required),"content":{"application/json":{"schema":shape,"example":example}}}
        app.openapi_schema=doc
        return doc
    app.openapi=schema
