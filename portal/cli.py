import argparse
import os
from datetime import datetime,timedelta,timezone
from . import sources, stock, events
from .access import from_row
from .config import cfg, demo, check_runtime
from .db import transaction, migrate, require, now
from .identity import upsert

PERSONAS={
    "organizer":("Мария Волкова",["tg-organizers"]),
    "other":("Илья Тихонов",["tg-organizers"]),
    "rookie":("Антон Макаров",["tg-team","tg-sound"]),
    "sound":("Вера Новикова",["tg-team","tg-sound","tg-verified","tg-sound-reply"]),
    "chief":("Алексей Миронов",["tg-team","tg-chief","tg-verified"]),
    "store":("Николай Котов",["tg-stock"]),
    "finance":("Елена Белова",["tg-finance"]),
    "integrator":("София Левина",["tg-integrations"]),
    "service":("Сервис импорта",["tg-chief","tg-team","tg-verified"]),
}


def seed():
    require(demo(),"Демо-данные доступны только в режиме demo",403)
    with transaction() as s:
        people={}
        for persona,(title,groups) in PERSONAS.items():
            old=s.one("SELECT * FROM principals WHERE issuer='local-demo' AND subject=?",(persona,))
            people[persona]=old or upsert(s,"local-demo",persona,persona,title,groups,"service_account" if persona=="service" else "internal")
        if not s.all("equipment"):
            a=from_row(people["chief"])
            for title,category,tracking,qty,unit in [("Радиомикрофон Shure SLX","free","serial",2,"шт."),("Камера УРМ Sony","urm","serial",1,"шт."),
                ("Кабель XLR на отрез","free","consumable",30,"м"),("Проектор Epson","dean","serial",1,"шт."),("Микшер площадки","venue","bulk",1,"шт.")]:
                stock.item_save(s,a,dict(title=title,category=category,tracking=tracking,room="store",qty=qty,unit=unit,visible=True,shelf="А-2"))
        if not s.get("demo-source",required=False):
            s.put("sources",dict(adapter="demo",entities=["calendar","equipment"],visibility="public",room="hall",impact="info",url="",
                interval_minutes=0,slot="",config={},cursor=None,last_success=None,last_error="",active_code="",pending_code=""),
                key="demo-source",owner=people["integrator"]["id"],title="Календарь площадки",directions=["sound"])
        if not s.get("demo-program",required=False):
            # One real submitted request and one event make the first local login useful.
            a=from_row(people["organizer"]); lead=from_row(people["chief"])
            day=datetime.now(timezone.utc).replace(hour=15,minute=0,second=0,microsecond=0)+timedelta(days=5)
            item=next(i for i in s.all("equipment") if i["category"]=="free" and i["tracking"]=="serial")
            for idx,title in enumerate(("Вечер физических демонстраций","Открытая лекция кафедры оптики")):
                t=day+timedelta(days=idx)
                row=events.change_request(s,a,"request.create",dict(title=title,description="Подготовить сцену и проверить звук перед началом.",
                    contacts="Организатор в портале",directions=["sound"],start=t.isoformat(),end=(t+timedelta(hours=2)).isoformat(),
                    room="hall",equipment=[{"item":item["id"],"qty":1}]))
                row=events.change_request(s,a,"request.submit",{"id":row["id"],"version":row["version"]})
                if idx==0: events.decide(s,lead,{"id":row["id"],"version":row["version"],"decision":"approve"})
            s.put("seed",{},key="demo-program",title="Демо")
        sources.declared(s)


def main():
    parser=argparse.ArgumentParser(description="Управление порталом техгруппы")
    parser.add_argument("command",choices=["check","migrate","seed","worker","once","serve-demo"])
    cmd=parser.parse_args().command
    if cmd=="serve-demo":
        os.environ.setdefault("APP_MODE","demo")
        require(demo(),"Выберите demo")
        os.environ.setdefault("PUBLIC_URL","http://127.0.0.1:8000")
        migrate(); seed()
        import uvicorn
        import threading
        from .delivery import worker
        threading.Thread(target=worker,daemon=True).start()
        uvicorn.run("portal.main:app",host="127.0.0.1",port=int(os.environ.get("PORT","8000")),access_log=False)
    elif cmd=="check":
        check_runtime()
        print("Конфигурация проверена")
    elif cmd=="migrate":
        migrate()
        with transaction() as s: sources.declared(s)
    elif cmd=="seed": seed()
    elif cmd=="once":
        from .delivery import once
        print("Обработано" if once() else "Нет готовых заданий")
    elif cmd=="worker":
        from .delivery import worker
        worker()


if __name__=="__main__": main()
