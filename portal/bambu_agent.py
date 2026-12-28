"""Loopback-only Bambuddy connector. The web app connects via its private Unix socket."""
import json
from pathlib import Path
import re

import httpx
from fastapi import FastAPI, Request, HTTPException
import uvicorn

app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
SOCKET = "/bb/agent.sock"
BASE = "http://127.0.0.1:8000/api/v1"
ROUTES = {"printers":"/printers/", "queue":"/queue/", "library":"/library/files/",
          "pipelines":"/slicer-pipelines/", "archives":"/archives/", "projects":"/projects/"}
KEYS = {"id","title","name","filename","model","printer_name","status","state","progress",
        "file_type","file_size","printer_id","target_model","scheduled_time","manual_start",
        "print_time","created_at","plate_id","position","archive_id","library_file_id","plate_name",
        "current_layer","total_layers","percent","remaining_time","is_online","target_printer_id"}


def query(client, path, method="GET"):
    with client.stream(method,BASE+path) as res:
        if res.status_code in {401,403,404,409,429}:
            raise HTTPException(res.status_code)
        if res.status_code>=300:
            raise HTTPException(502)
        if method=="POST":
            return {"ok":True}
        body=bytearray()
        for block in res.iter_bytes(32768):
            body.extend(block)
            if len(body)>3*1024**2:
                raise HTTPException(413)
    return json.loads(body)


def summary(data, resource):
    if isinstance(data,dict):
        for name in (resource,"items","files","entries","jobs","results","data"):
            if isinstance(data.get(name),list):
                data=data[name]
                break
    if not isinstance(data,list):
        raise HTTPException(502)
    return [{k:v[:200] if isinstance(v,str) else v for k,v in row.items()
             if k in KEYS and type(v) in (str,int,float,bool)}
            for row in data[:150] if isinstance(row,dict)]


def serve(client, data, mapping):
    owner = mapping.get(data.get("uuid"))
    if type(owner) is not int or owner<=0:
        raise HTTPException(412)
    me = query(client,"/auth/me")
    if not isinstance(me,dict) or type(me.get("id")) is not int or me["id"]!=owner:
        raise HTTPException(403)
    op=data.get("resource")
    if op=="me":
        return {"id":owner,"username":str(me.get("username",""))[:100]}
    if op in ROUTES:
        return {"rows":summary(query(client,ROUTES[op]),op)}
    if op=="cancel":
        job=data.get("job")
        if type(job) is not int or not 0<job<2**63:
            raise HTTPException(422)
        current=summary(query(client,ROUTES["queue"]),"queue")
        if not any(row.get("id")==job and row.get("status") in ("pending","queued","scheduled")
                   and row==data.get("expected") for row in current):
            raise HTTPException(409)
        return query(client,f"/queue/{job}/cancel","POST")
    raise HTTPException(404)


@app.get("/healthz")
def health():
    return {"ok":True}


@app.post("/access")
def access(request:Request,data:dict):
    key = request.headers.get("x-api-key","")
    if not re.fullmatch(r"[!-~]{12,512}",key):
        raise HTTPException(401)
    try:
        mapping = json.loads(Path("/etc/texgroup-bb-users.json").read_text())
        with httpx.Client(trust_env=False,follow_redirects=False,timeout=8,headers={"X-API-Key":key}) as client:
            return serve(client,data,mapping)
    except (ValueError,TypeError,OSError,httpx.HTTPError,RecursionError):
        raise HTTPException(502) from None


if __name__=="__main__":
    Path(SOCKET).unlink(missing_ok=True)
    uvicorn.run(app,uds=SOCKET,access_log=False)
