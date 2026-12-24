"""Loopback-only Bambuddy client. The web service connects over a private Unix socket."""
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import time

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .db import Problem, require

API = "http://127.0.0.1:8000/api/v1"
SOCKET = "/qr/print.sock"
CONFIG = Path("/run/secrets/qr_bambuddy")
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
STATES = {"queued","pending","slicing","dispatching","in_progress","completed","failed",
          "partial_failure","cancelled","running","printing"}


def valid_id(value):
    return type(value) is int and 0 < value < 2**63


def description(data):
    return {k:data.get(k) for k in ("name","printer_preset","process_preset","filament_presets","bed_type")}


def run_status(run):
    status = run.get("status")
    require(status in STATES, "Неизвестный этап печати. Проверьте очередь Bambuddy.", 502)
    return {"status":status, "detail":"Проверьте причины в Print Queue → Pipelines."
            if status in {"failed", "partial_failure"} else ""}


class Bambuddy:
    def __init__(self, config, client):
        self.config = config
        self.client = client
        self.pipeline = config["pipeline_id"]

    def call(self, path, step, **kwargs):
        try:
            response = self.client.request("POST" if kwargs else "GET", API + path,
                                           headers={"X-API-Key": self.config["key"]}, **kwargs)
            if response.status_code >= 300:
                hint = " Проверьте права ключа." if response.status_code in (401,403) else ""
                raise Problem(502, f"{step} · HTTP {response.status_code}.{hint}")
            return response.json()
        except (ValueError, httpx.HTTPError):
            raise Problem(502, step + " · проверьте ответ Bambuddy.") from None

    def profile(self):
        listing = self.call("/slicer-pipelines/", "Список профилей")
        pipe = next((p for p in listing["pipelines"] if p["id"] == self.pipeline), None)
        target = self.config["printer_id"]
        require(pipe and pipe.get("target_kind") == "specific_printer" and
                pipe.get("target_printer_id") == target and description(pipe) == self.config["recipe"],
                "Изменён профиль QR или назначение A1. Повторите qr-print.", 409)
        devices = self.call("/printers/", "Список принтеров")
        machine = next((p for p in devices if p["id"] == target), None)
        require(machine and machine.get("model") == self.config["model"] and machine.get("name"),
                "Назначенный A1 недоступен или заменён", 409)
        profile = {"printer":machine["name"], "printer_id":target, "pipeline_id":self.pipeline,
                   "name":pipe["name"], "plate":pipe["bed_type"], "filament":pipe["filament_presets"][0]["id"]}
        bound = [profile, description(pipe), pipe.get("updated_at"), machine.get("serial_number")]
        profile["revision"] = hashlib.sha256(json.dumps(bound, sort_keys=True).encode()).hexdigest()
        return profile

    def upload(self, key, content):
        name = "tg-qr-" + key + ".stl"
        # Distinguish new print orders even if a previous STL has identical geometry.
        header = (b"TeXgroup QR | mm | PLA | relief up | " + key.encode("ascii")).ljust(80, b"\0")
        content = header + content[80:]
        response = self.call("/library/files/", "Загрузка STL", files={"file":(name,content,"model/stl")})
        ident = response.get("id")
        require(valid_id(ident), "В ответе библиотеки отсутствует ID нового файла", 502)
        require(response.get("filename") == name and response.get("file_size") == len(content),
                "Имя или размер STL в библиотеке изменились. Сверьте файл в Bambuddy.", 409)
        require(response.get("duplicate_of") is None,
                "Bambuddy обнаружил копию STL. Сначала проверьте историю заказов.", 409)
        return ident

    def dispatch(self, key, content, revision):
        file_id = None
        sent = False
        try:
            require(self.profile()["revision"] == revision, "Профиль изменён. Откройте просмотр заново.", 409)
            file_id = self.upload(key, content)
            require(self.profile()["revision"] == revision, "Назначение изменилось после загрузки STL.", 409)
            sent = True
            run = self.call(f"/slicer-pipelines/{self.pipeline}/run", "Отправка в очередь",
                            json={"source_library_file_id":file_id, "copies":1, "force":False})
            require(valid_id(run.get("id")) and run.get("pipeline_id") == self.pipeline and
                    run.get("source_library_file_id") == file_id and run.get("copies") == 1,
                    "Проверьте номер запуска и файл в Bambuddy", 502)
            return {"file_id": file_id, "run_id": run["id"], **run_status(run)}
        except (Problem, KeyError, TypeError, AttributeError) as exc:
            detail = exc.message if isinstance(exc, Problem) else "Неожиданный ответ Bambuddy."
            return {"file_id":file_id, "detail":detail, "status":"uncertain" if sent else "failed"}

    def progress(self, ident):
        path = "/pipeline-runs/" + str(ident)
        if self.config["run_detail"]:
            run = self.call(path, "Статус печати")
        else:
            runs = self.call("/pipeline-runs/", "Журнал печати")["runs"]
            run = next((r for r in runs if r["id"] == ident), None)
        require(run and run["id"] == ident and run["pipeline_id"] == self.pipeline,
                "Запуск отсутствует в журнале профиля", 404)
        return run_status(run)

    def verify_slice(self):
        """Test the installed presets, upload API and sidecar without any queue request."""
        from .qr_models import Plate, Tag, layout, stl
        self.profile()
        plate = Plate(tags=[Tag(item="0"*20, mount="eye")])
        content = stl(*layout(plate, ["TG-TEST-PRINT"]))
        source = self.upload("test-" + os.urandom(4).hex(), content)
        recipe = self.config["recipe"]
        payload = {k:recipe[k] for k in ("printer_preset","process_preset","filament_presets","bed_type")}
        result = self.call(f"/library/files/{source}/slice", "Слайсинг",
                           json={**payload,"export_3mf":True, "auto_orient":False, "auto_arrange":False})
        task = result.get("job_id") or result.get("slice_job_id") or result.get("id")
        require(valid_id(task) or isinstance(task, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,96}",task),
                "В ответе Bambuddy отсутствует номер задания слайсера", 502)
        for _ in range(60):
            check = self.call(f"/slice-jobs/{task}", "Проверка слайсинга")
            status = check.get("status")
            if status in ("completed", "succeeded", "done", "success"):
                output = check.get("result") if isinstance(check.get("result"), dict) else check
                require(not check.get("error") and output.get("success") is not False,
                        "Слайсер сообщил об ошибке. Проверьте профиль A1 в Bambuddy.", 502)
                target = output.get("library_file_id") or output.get("sliced_library_file_id") or output.get("file_id")
                if target is not None:
                    require(valid_id(target) and target != source, "Проверьте результат слайсинга в библиотеке", 502)
                return {"source":source, "job":task, "sliced":target}
            require(status in ("pending","queued","running","slicing","in_progress","processing","starting"),
                    f"Проверьте слайсинг #{task}, Slicer API, профили A1 и пластину в Bambuddy.", 502)
            time.sleep(2)
        raise Problem(504, f"Слайсинг #{task} занимает больше двух минут")


def connection():
    return httpx.Client(timeout=10, trust_env=False, follow_redirects=False)


def connector(client):
    return Bambuddy(json.loads(CONFIG.read_text()), client)


@app.exception_handler(Problem)
async def problem(request, exc):
    return JSONResponse({"detail": exc.message}, status_code=exc.status)


@app.get("/health")
def health():
    return {"configured": bool(json.loads(CONFIG.read_text())["pipeline_id"])}


@app.get("/profile")
def profile():
    with connection() as client:
        return connector(client).profile()


@app.get("/runs/{ident}")
def progress(ident: int):
    with connection() as client:
        return connector(client).progress(ident)


@app.post("/dispatch/{key}")
async def dispatch(key: str, request: Request):
    from starlette.concurrency import run_in_threadpool
    require(re.fullmatch("[a-f0-9]{24}",key), "Неверный номер партии")
    content = await request.body()
    require(content.startswith(b"TeXgroup QR | mm | PLA | relief up") and 84 < len(content) <= 32 << 20
            and len(content) == 84 + 50 * struct.unpack_from("<I",content,80)[0], "Неверная геометрия")
    with connection() as client:
        return await run_in_threadpool(connector(client).dispatch, key, content, request.headers["X-QR-Profile"])


if __name__ == "__main__":
    if sys.argv[1:] == ["verify"]:
        try:
            with connection() as client:
                print(json.dumps(Bambuddy(json.load(sys.stdin), client).verify_slice()))
        except Problem as error:
            print(json.dumps({"error":error.message}))
        except (ValueError, TypeError, KeyError, AttributeError):
            print(json.dumps({"error":"Проверьте формат API Bambuddy и тип загруженного файла"}))
    else:
        import uvicorn
        Path(SOCKET).unlink(missing_ok=True)
        uvicorn.run(app, uds=SOCKET, access_log=False)
