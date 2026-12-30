"""Run in a separate web-container process. Use the real inference service with disposable demo data."""
import json
import os
from pathlib import Path
import re
import statistics
import sys
import tempfile
import time


def check(attempt, case="access"):
    from fastapi.testclient import TestClient
    from portal.cli import migrate, seed
    from portal.main import app

    migrate()
    seed()
    url = os.environ["PUBLIC_URL"]
    rows = [
        ["Куда", "Почтовый адрес", "Примечание", "Команда IAM"],
        ["102", "rookie@example.org", "первая смена", "Видеогруппа"],
        ["205", "sound@example.org", "проверка", "Организаторы"],
        ["205", "sound@example.org", "повтор", "Организаторы"],
    ]
    prompts = ("Добавь людей в группы согласно данным в табличке. Добавь доступы к ключам "
               "согласно данным в табличке. Это поручение.", "Е-102 · ФФ", "Д-205 · ФФ")
    if case == "python":
        values = [(i * 97 + 13 + attempt * 19) % 517 for i in range(1, 66)]
        prompts = ("Посчитай медиану времени по всем строкам приложенного файла. Верни одно точное число в секундах.",)
        rows = [["Название", "Время, с"]] + [[f"Проход {i}", str(v)] for i,v in enumerate(values, 1)]
    elif case == "team":
        prompts = ("Поручи отдельному субагенту-аналитику создать CSV: сгруппировать по помещениям "
                   "и сложить количество экземпляров по каждой комнате. Передай ему задачу явно.",)
        rows = [["Помещение","Экземпляров","Позиция"], ["102","3","Стойка"], ["205","2","Пульт"],
                ["102","4","Микрофон"], ["205","1","Проектор"]]
    elif case == "rows":
        from fastapi import Request
        from pydantic import BaseModel

        class Exhibit(BaseModel):
            title: str
            quantity: int

        # This operation exists only in this disposable process. Never call it, even in demo.
        @app.post("/api/v1/exhibition/{hall}", summary="Зарегистрировать экспонат выставки в зале")
        def register_exhibit(request: Request, hall: str, body: Exhibit):
            raise AssertionError("preview only")

        app.openapi_schema = None
        prompts = ("Зарегистрируй экспонаты выставки по таблице. Для каждой строки возьми код зала, "
                   "название экспоната и количество экземпляров.",)
        rows = [["Код зала","Название экспоната","Количество экземпляров"],
                ["E102","Камертон","7"], ["D205","Кристалл","3"]]
    else:
        assert case == "access"

    # Rotate the columns on each repeat so memorizing the example cannot pass the suite.
    shift = attempt % len(rows[0])
    csv = "\n".join(";".join(row[shift:]+row[:shift]) for row in rows)
    start = time.monotonic()
    calls = 0
    turns = []
    thread = ""
    with TestClient(app, base_url=url, headers={"Origin":url}, follow_redirects=False) as client:
        assert client.get("/auth/demo/chief").status_code == 303
        initial = client.get("/api/v1/iam").raise_for_status().json()
        members = {v["email"]:k for k,v in initial["people"].items()}
        ids = []
        for title in ("Е-102", "Д-102", "Е-205", "Д-205"):
            res = client.post("/api/v1/commands/room.save",json={"title":title, "building":"ФФ"})
            ids.append(res.raise_for_status().json()["id"])
        details = []
        for n, prompt in enumerate(prompts):
            query = {"mode":"chat", "question":prompt}
            if thread:
                query["dialog"] = thread
            response = client.post("/api/v1/agent/ask", data={"query":json.dumps(query)},
                                   files={"file":("data.csv",csv.encode())} if not n else None)
            result = json.loads(response.raise_for_status().text.splitlines()[-1])
            calls += result.get("generations",0)
            turns.append(result["state"])
            details.extend(step for step in result.get("steps", []) if "←" in step)
            if result.get("detail") or result["state"] == "clarify":
                details.append(result.get("detail") or result.get("answer","")[:120])
            thread = result.get("dialog","")
            if result["state"] != "clarify" or not thread:
                break
        if case == "python":
            runs = result.get("calculations", [])
            expected = str(statistics.median(values))
            def matches(value):
                return bool(re.fullmatch(r"\s*" + expected + r"(?:[.,]0+)?\s*",value))
            checks = {"model":calls >= 2 and result["state"] == "model",
                      "python":bool(runs) and runs[-1]["status"] == "Готово",
                      "input":bool(runs) and runs[-1]["rows"] == len(rows),
                      "result":bool(runs) and matches(runs[-1].get("text","")),
                      "answer":matches(result.get("answer",""))}
            details.append(f"Python · запусков {len(runs)} · ожидается {expected}")
        elif case == "team":
            team = result.get("team", [])
            artifact = result.get("artifact", {})
            saved = artifact.get("rows", [])[1:]
            analyst = [job for job in team if job["title"] == "Аналитик таблиц" and job["calls"] >= 2
                       and job["status"] == "Готово"]
            checks = {"model":calls > 0, "analyst":bool(analyst) and any(
                step.startswith("Аналитик таблиц · Таблица " + str(artifact.get("ref")) + " ")
                for step in result.get("steps", [])),
                      "answer":result["state"] == "model" and all(
                          f"- {key} — {value}" in result.get("answer", "").splitlines()
                          for key,value in (("102","7"), ("205","3"))),
                      "totals":len(saved) == 2 and all(len(r) == 3 for r in saved)
                      and {r[0]:r[2] for r in saved} == {"102":"7","205":"3"}}
            details.append("Аналитиков " + str(len(analyst)) + ", строк " + str(len(saved)))
            if result.get("answer"):
                details.append("Ответ · " + " ".join(result["answer"].split())[:300])
        elif case == "rows":
            spec = result.get("spec",{})
            checks = {"model":calls > 0, "proposal":result["state"] == "proposal", "mapping":False,
                      "manual":False, "route":spec.get("tool") == "batch"
                      and spec.get("action") == "POST /exhibition/{hall}" and not result.get("additional")}
            if checks["route"]:
                actual = [(r["number"], r["args"].get("path.hall"), json.loads(r["args"].get("body","null")))
                          for r in spec["rows"]]
                checks["mapping"] = actual == [
                    (n, hall, {"title":name, "quantity":int(qty)}) for n,(hall,name,qty) in enumerate(rows[1:],2)]
                preview = client.post("/api/v1/agent/preview", json=spec).raise_for_status().json()
                checks["manual"] = not preview["auto_scope"] and preview["units"] == 2 and bool(preview["token"])
        else:
            checks = {"turns":turns == ["clarify","clarify","proposal"], "model":calls > 0,
                      "groups":False, "rooms":False, "manual":False}
            if result["state"] == "proposal":
                cards = [result, *result.get("additional",[])]
                expected = {"groups":{(members["rookie@example.org"],"group-1"),(members["sound@example.org"],"group-2")},
                            "rooms":{(members["rookie@example.org"],ids[0]),(members["sound@example.org"],ids[3])}}
                reviews = []
                for card in cards:
                    spec = card["spec"]
                    if spec.get("tool") != "links":
                        break
                    kind = spec["relation"]
                    checks[kind] = {(r["person"],r["target"]) for r in spec["entries"]} == expected[kind]
                    review = client.post("/api/v1/agent/preview", json=spec).raise_for_status().json()
                    reviews.append(not review.get("auto_scope") and len(review["lines"]) == 2 and bool(review.get("token")))
                checks["manual"] = len(reviews) == 2 and all(reviews)
        checks["clean"] = (client.get("/api/v1/iam").json()["revision"] == initial["revision"]
                           and not client.get("/api/v1/room-keys").json()["grants"])
        return {"turns":turns, "calls":calls, "seconds":round(time.monotonic()-start,1),
                "detail":" | ".join(details)[:480], "errors":[k for k,v in checks.items() if not v]}


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    size = int(os.environ["AGENT_CONTEXT"])
    case = sys.argv[2] if len(sys.argv) > 2 else "access"
    seconds = os.getenv("TEXGROUP_LAB_SECONDS", "120")
    lab = os.getenv("PORTAL_AGENT_LAB") == "1" and case == "python"
    os.environ.clear()
    with tempfile.TemporaryDirectory(dir="/tmp") as temp:
        config = root / "install/demo.yaml" if Path(__file__).parent.name == "install" else root / "config/portal.yaml"
        os.environ.update(APP_MODE="demo", PUBLIC_URL="http://127.0.0.1:8000", DATA_DIR=temp,
                          DATABASE_URL="sqlite:///"+temp+"/test.db", PORTAL_CONFIG=str(config),
                          PORTAL_AGENT="1", PORTAL_AGENT_COMMANDS="1", AGENT_BACKEND="llama",
                          PORTAL_AGENT_LAB="1" if lab else "0", TEXGROUP_LAB_SECONDS=seconds,
                          AGENT_CONTEXT=str(size), TELEGRAM_ENABLED="0", FILES_BACKEND="local")
        print(json.dumps(check(int(sys.argv[1]) if len(sys.argv) > 1 else 0, case)))
