import hashlib
import hmac
import io
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit
import httpx
import jwt
import yaml
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from PIL import Image
from portal import delivery, identity, sources
from portal.access import from_row
from portal.cli import seed
from portal.config import ROOT, cfg
from portal.db import transaction, migrate, epoch, pack, uid, Problem
from portal.main import app

BASE="http://127.0.0.1:8000"
START="2031-03-20T09:00:00+00:00"
END="2031-03-20T11:00:00+00:00"
PERSONAS=("organizer","other","rookie","sound","chief","store","finance","integrator","service")


class PortalFixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        path=Path(self.tmp.name)
        conf=yaml.safe_load((ROOT/"config/portal.yaml").read_text())
        conf["telegram"].update(queue_chat=-1001,queue_thread=5,finance_chat=-1002,routes={"sound":-1003,"light":-1004,"general":-1005})
        conf["sources"]={"lab":{"adapter":"demo","title":"Публичный источник","entities":["calendar","equipment"],"visibility":"public",
                           "directions":["sound"],"room":"hall","impact":"block","hook_secret_ref":"TEST_HOOK"}}
        config=path/"portal.yaml"
        config.write_text(yaml.safe_dump(conf,allow_unicode=True))
        test_url=os.environ.get("PORTAL_TEST_PG_URL","")
        if test_url:
            import psycopg
            from psycopg import sql
            from urllib.parse import urlsplit,urlunsplit,parse_qsl
            ns="test_"+uid()
            conn=psycopg.connect(test_url,autocommit=True)
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(ns)))
            self.addCleanup(conn.close)
            self.addCleanup(conn.execute,sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(ns)))
            u=urlsplit(test_url)
            query=dict(parse_qsl(u.query),options="-csearch_path="+ns)
            test_url=urlunsplit(u._replace(query=urlencode(query)))
        env=patch.dict(os.environ,{"APP_MODE":"demo","PUBLIC_URL":BASE,"DATA_DIR":str(path/"data"),"DATABASE_URL":test_url,
             "POSTGRES_HOST":"","PORTAL_CONFIG":str(config),"BOT_TOKEN":"dummy-local-bot","TELEGRAM_WEBHOOK_SECRET":"local-hook",
             "TEST_HOOK":"test-secret-32-local","TELEGRAM_ENABLED":"0","BOT_NAME":"demobot","FILES_BACKEND":"local"})
        env.start(); self.addCleanup(env.stop)
        cfg.cache_clear(); self.addCleanup(cfg.cache_clear)
        migrate(); seed()
        self.browsers={}; self.people={}
        self.tsv={name:str(20200+i) for i,name in enumerate(PERSONAS)}
        for role in PERSONAS:
            client=TestClient(app,base_url=BASE,follow_redirects=False,headers={"Origin":BASE})
            self.addCleanup(client.close)
            self.assertEqual(client.get("/auth/demo/"+role).status_code,303)
            self.browsers[role]=client
            self.people[role]=client.get("/api/v1/me").json()["id"]
        with transaction() as s:
            for role,tg in self.tsv.items(): s.run("UPDATE principals SET telegram_id=? WHERE id=?",(tg,self.people[role]))
        self.seq=100
        self.catalog=self.get("store","equipment")
        self.mic=next(i for i in self.catalog if "Shure" in i["title"])
        self.urm=next(i for i in self.catalog if i["category"]=="urm")
        self.cable=next(i for i in self.catalog if i["tracking"]=="consumable")

    def get(self,role,path):
        r=self.browsers[role].get("/api/v1/"+path); self.assertEqual(r.status_code,200,r.text)
        return r.json()

    def cmd(self,role,action,p=None,status=200):
        r=self.browsers[role].post("/api/v1/commands/"+action,json=p or {})
        self.assertEqual(r.status_code,status,(action,r.text))
        return r.json()

    def base(self,**extra):
        return {"title":"Репетиция оркестра","contacts":"Организатор","description":"Пульт у сцены","room":"hall","start":START,"end":END,
            "directions":["sound"],"equipment":[{"item":self.mic["id"],"qty":1},{"item":self.urm["id"],"qty":1}],**extra}

    def apply_request(self,role="organizer",**extra):
        r=self.cmd(role,"request.create",self.base(**extra))
        return self.cmd(role,"request.submit",{"id":r["id"],"version":r["version"]})

    def approve(self,r,status=200):
        return self.cmd("chief","request.decide",{"id":r["id"],"version":r["version"],"decision":"approve"},status)

    def hook(self,update):
        self.seq+=1
        return self.browsers["chief"].post("/hooks/telegram",json={"update_id":self.seq,**update},
            headers={"X-Telegram-Bot-Api-Secret-Token":"local-hook"}).json()

    def button(self,role,r):
        return self.hook({"callback_query":{"id":str(self.seq),"from":{"id":int(self.tsv[role])},
            "message":{"chat":{"id":-1001,"type":"supergroup"},"message_thread_id":5,"message_id":8},
            "data":f"approve|{r['id']}|{r['version']}"}})

    def drain(self):
        for _ in range(120):
            if not delivery.once(): break

class PortalCase(PortalFixture):
    def test_onboarding_is_optional_and_only_offered_in_first_dashboard_session(self):
        path = "/api/v1/onboarding/"
        user = self.browsers["rookie"]
        headers = {"X-Portal-Actor": self.people["rookie"]}
        self.assertEqual(self.get("rookie", "me")["onboarding"], {"state":"new", "bio":False})
        self.assertEqual(user.post(path+"start").status_code, 409)
        self.assertEqual(user.post(path+"dismiss", headers={"X-Portal-Actor":self.people["other"]}).status_code, 409)
        self.assertEqual(user.post(path+"start", headers=headers).json()["state"], "open")
        self.assertEqual(user.post(path+"start", headers=headers).json()["state"], "open")
        with TestClient(app, base_url=BASE, follow_redirects=False, headers={"Origin":BASE}) as second:
            second.get("/auth/demo/rookie")
            self.assertEqual(second.post(path+"start", headers=headers).json()["state"], "closed")
        response = user.post("/api/v1/forms/bio", headers=headers, json={"revision":0,"values":{"phone":"only-in-bio"}})
        self.assertEqual(response.status_code, 200)
        data = self.get("rookie", "me")
        self.assertEqual(data["onboarding"], {"state":"open", "bio":True})
        self.assertNotIn("only-in-bio", str(data))
        self.assertEqual(user.post(path+"dismiss", headers=headers).json()["state"], "closed")
        self.assertEqual(user.post(path+"start", headers=headers).json()["state"], "closed")
        self.assertEqual(self.get("other", "me")["onboarding"]["state"], "new")
        other = self.browsers["other"]
        other_headers = {"X-Portal-Actor":self.people["other"]}
        other.post(path+"start", headers=other_headers)
        other.post("/auth/logout")
        other.get("/auth/demo/other")
        self.assertEqual(other.post(path+"start", headers=other_headers).json()["state"], "closed")

    def test_service_and_delegated_access_cannot_skip_onboarding(self):
        self.assertIsNone(self.get("service","me")["onboarding"])
        path = "/api/v1/onboarding/dismiss"
        self.assertEqual(self.browsers["service"].post(path,headers={"X-Portal-Actor":self.people["service"]}).status_code,403)
        token = self.cmd("chief","token.create",dict(name="Тест", entities=["tasks"], operations=[]))
        auth = {"Authorization":"Bearer "+token["token"], "X-Portal-Actor":self.people["chief"]}
        self.assertEqual(self.browsers["chief"].post(path,headers=auth).status_code,403)
        self.assertEqual(self.get("chief","me")["onboarding"]["state"],"new")

    def test_live_telegram_approval_versions_newcomer_and_threads(self):
        r=self.apply_request()
        self.assertIn(r["id"],{x["id"] for x in self.get("rookie","requests")})
        msg=self.cmd("organizer","message.send",{"id":r["id"],"direction":"sound","text":"Сколько радиоканалов?"})
        self.assertIn(msg["id"],{x["id"] for x in self.get("rookie","messages")})
        with transaction() as s:
            s.run("INSERT INTO topic_map VALUES(?,?,?,?)",(r["id"],"sound","-1003","12"))
            s.run("INSERT INTO bot_messages VALUES(?,?,?,?)",("-1003","15",r["id"],"sound"))
        def reply(role):
            return self.hook({"message":{"message_id":23,"chat":{"id":-1003,"type":"supergroup"},"message_thread_id":12,
                "from":{"id":int(self.tsv[role])},"text":"Проверенный ответ","reply_to_message":{"message_id":15}}})
        with transaction(False) as s: before=len(s.rows("SELECT id FROM outbox WHERE kind='notice'"))
        self.assertFalse(self.button("rookie",r)["accepted"]); self.assertFalse(reply("rookie")["accepted"])
        self.assertFalse(self.hook({"message":{"chat":{"id":-1001,"type":"supergroup"},"from":{"id":int(self.tsv["rookie"])},
            "text":f"/approve {r['id']} {r['version']}"}})["accepted"])
        self.assertEqual(len(self.get("organizer","messages?project="+r["id"])),1)
        with transaction(False) as s: self.assertEqual(before,len(s.rows("SELECT id FROM outbox WHERE kind='notice'")))
        self.assertTrue(reply("sound")["accepted"]); self.assertFalse(self.button("sound",r)["accepted"])
        self.assertEqual(self.get("organizer","requests/"+r["id"])["version"],r["version"])
        edited=self.cmd("organizer","request.edit",{"id":r["id"],"version":r["version"],"description":"Новая редакция"})
        self.assertFalse(self.button("chief",r)["accepted"])
        self.assertTrue(self.button("chief",edited)["accepted"])
        self.assertFalse(self.button("chief",edited)["accepted"])
        self.assertEqual(len(self.get("chief","events?project="+r["id"])),1)
        reserve=self.get("store","bookings?project="+r["id"])
        self.assertEqual({b["status"] for b in reserve},{"reserved","awaiting"})
        self.assertEqual(len(self.get("chief","tasks?project="+r["id"])),1)
        self.assertEqual(len(self.get("chief","documents?project="+r["id"])),1)
        general=self.cmd("organizer","message.send",{"id":r["id"],"direction":"general","text":"Вопрос главе"})
        self.assertNotIn(general["id"],{x["id"] for x in self.get("rookie","messages")})
        self.assertEqual(self.browsers["other"].get("/api/v1/requests/"+r["id"]).status_code,404)

    def test_live_group_revocation_and_service_identity(self):
        r=self.apply_request()
        self.assertFalse(self.button("service",r)["accepted"])
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?",(pack(["tg-team","tg-chief"]),self.people["chief"]))
        self.assertNotIn("request.decide",self.get("chief","me")["permissions"])
        self.assertFalse(self.button("chief",r)["accepted"])
        self.approve(r,403)
        self.cmd("rookie","request.create",self.base(),403)
        self.cmd("rookie","token.create",{"name":"лишние права","operations":["request.decide"],"entities":["requests"]},403)
        c=self.cmd("rookie","token.create",{"name":"чтение","operations":[],"entities":["requests","messages"],"directions":["sound"]})
        for action,p in [("request.decide",{"id":r["id"],"version":r["version"],"decision":"approve"}),
                         ("message.send",{"id":r["id"],"direction":"sound","text":"Чужой ответ"})]:
            res=self.browsers["rookie"].post("/api/v1/commands/"+action,json=p,headers={"Authorization":"Bearer "+c["token"]})
            self.assertEqual(res.status_code,403)

    def test_CHANGE_rehearsal_conflict_preserves_live_version(self):
        r=self.apply_request()
        decided=self.approve(r); eid=decided["event"]
        old=self.get("chief","events/"+eid)
        change=self.cmd("organizer","request.change",{"id":r["id"],"change_type":"change","start":"2031-03-21T09:00:00Z","end":"2031-03-21T11:00:00Z"})
        self.assertEqual(self.get("chief","events/"+eid)["start"],old["start"])
        clash=self.apply_request("other",start="2031-03-21T09:30:00Z",end="2031-03-21T12:30:00Z",equipment=[])
        self.approve(clash)
        self.approve(change,409)
        self.assertEqual(self.get("chief","events/"+eid)["version"],old["version"])
        self.assertEqual(len(self.get("store","bookings?project="+r["id"])),2)
        valid=self.cmd("organizer","request.change",{"id":r["id"],"change_type":"change","start":"2031-03-22T09:00:00Z","end":"2031-03-22T11:00:00Z"})
        self.approve(valid)
        reh=self.cmd("organizer","request.change",{"id":r["id"],"change_type":"rehearsal","start":"2031-03-23T09:00:00Z","end":"2031-03-23T11:00:00Z"})
        self.assertEqual(len(self.get("chief","events?project="+r["id"])),1)
        self.approve(reh); self.approve(reh,409)
        self.assertEqual(len(self.get("chief","events?project="+r["id"])),2)
        self.assertEqual(len(self.get("chief","tasks?project="+r["id"])),2)
        slot=self.get("other","calendar?start=2031-03-22T00:00:00Z&end=2031-03-23T00:00:00Z")
        self.assertEqual((slot[0]["title"],slot[0]["id"]),("Занято",""))

    def test_concurrent_interval_capacity_and_peak(self):
        p={"item":self.mic["id"],"qty":2,"start":START,"end":END}
        def attempt(_):
            c=TestClient(app,base_url=BASE,headers={"Origin":BASE},follow_redirects=False)
            with c:
                c.get("/auth/demo/store")
                return c.post("/api/v1/commands/stock.reserve",json=p).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt,range(2))),[200,409])
        self.cmd("store","stock.reserve",{**p,"start":END,"end":"2031-03-20T13:00:00Z"})
        row=self.cmd("store","equipment.save",{"title":"Штатив","category":"free","tracking":"bulk","room":"store","qty":3})
        for lo,hi in [(START,"2031-03-20T10:00:00Z"),("2031-03-20T10:00:00Z",END)]:
            self.cmd("store","stock.reserve",{"item":row["id"],"start":lo,"end":hi,"qty":2})
        self.cmd("store","stock.reserve",{"item":row["id"],"start":START,"end":END,"qty":1})

    def test_add_receipt_to_draft_before_confirming_latest_preview(self):
        purchase = self.cmd("finance","purchase.save",{"title":"Доставка","amount":"320.00",
            "lines":[{"title":"Доставка","service":True}]})
        draft = self.cmd("finance","compensation.create",{"purchases":[purchase["id"]]})
        send = {"id":draft["id"], "version":draft["version"]}
        self.cmd("finance","compensation.send",send,422)
        image = io.BytesIO()
        Image.new("RGB",(4,4)).save(image,format="PNG")
        def upload():
            return self.browsers["finance"].post("/api/v1/files",params={"kind":"purchases","id":purchase["id"]},
                files={"file":("receipt.png",image.getvalue(),"image/png")})
        receipt = upload().json()
        updated = self.get("finance","compensations/"+draft["id"])
        self.assertEqual(updated["files"], [receipt["id"]])
        self.cmd("finance","compensation.send",send,409)
        self.cmd("finance","compensation.send",{**send,"version":updated["version"]})
        self.assertEqual(upload().status_code,409)

    def test_receiving_consumption_finance_and_archive(self):
        r=self.apply_request(); ev=self.approve(r)["event"]
        purchase=self.cmd("finance","purchase.save",{"title":"Сценическое оборудование","amount":"5000.00","date":"2031-03-05","lines":[
            {"title":"Новый рекордер","tracking":"serial","category":"free","qty":2,"unit":"шт."},
            {"title":self.cable["title"],"item":self.cable["id"],"tracking":"consumable","qty":10,"unit":"м"},
            {"title":"Доставка","service":True,"qty":1,"unit":"усл."}]})
        def rec(index,qty,ref,**more):
            return self.cmd("finance","purchase.receive",{"id":purchase["id"],"line":index,"qty":qty,"room":"store","shelf":"А-2","reference":ref,**more})
        first=rec(0,1,"R1"); self.assertEqual(first["status"],"partial")
        rec(0,1,"R1"); rec(0,1,"R2"); final=rec(1,10,"R3")
        self.assertEqual(final["status"],"received")
        recorder=self.get("store","equipment/"+first["lines"][0]["item"])
        self.assertEqual((recorder["qty"],len(recorder["instances"])),(2,2))
        self.assertEqual(final["lines"][2]["received"],0)
        bal=self.get("store","equipment/"+self.cable["id"])["qty"]
        self.assertEqual(bal,40)
        booking=self.cmd("store","stock.reserve",{"item":self.cable["id"],"start":START,"end":END,"qty":8})
        for op,p in [("issue",{"qty":8}),("move",{"room":"studio","qty":8}),("consume",{"qty":5}),("return",{"qty":3})]:
            self.cmd("store","stock."+op,{"id":booking["id"],**p})
        item=self.get("store","equipment/"+self.cable["id"])
        self.assertEqual((item["qty"],item["on_hand"]),(35,35))
        image=io.BytesIO(); Image.new("RGB",(4,4)).save(image,format="PNG")
        up=self.browsers["finance"].post("/api/v1/files",params={"kind":"purchases","id":purchase["id"]},
            files={"file":("receipt.png",image.getvalue(),"image/png")})
        self.assertEqual(up.status_code,200,up.text)
        fid=up.json()["id"]
        self.assertEqual(self.browsers["organizer"].get("/api/v1/files/"+fid+"/download").status_code,404)
        comp=self.cmd("finance","compensation.create",{"purchases":[purchase["id"]]})
        self.assertIn("5000.00 RUB",comp["text"])
        self.cmd("finance","compensation.send",{"id":comp["id"]})
        self.drain(); self.assertEqual(self.get("finance","compensations/"+comp["id"])["status"],"sent")
        self.cmd("chief","event.archive",{"id":ev})
        self.cmd("organizer","message.send",{"id":r["id"],"direction":"sound","text":"Закрыт"},409)
        self.cmd("chief","event.restore",{"id":ev}); self.cmd("chief","event.archive",{"id":ev}); self.cmd("chief","event.delete",{"id":ev})
        self.assertEqual(self.browsers["chief"].get("/api/v1/requests/"+r["id"]).status_code,404)
        self.assertEqual(self.browsers["finance"].get("/api/v1/files/"+fid+"/download").content,image.getvalue())
        self.assertTrue(self.get("store","movements"))

    def test_sources_signatures_private_conflicts_and_owner_subscription(self):
        ext={"entity":"calendar","external_id":"one","version":"1","data":{"title":"Секретная лекция","start":START,"end":END,"private":True}}
        raw={"action":"import","batch":{"records":[ext],"complete":True}}
        def hook(obj,ident,ts=None):
            data=json.dumps(obj).encode(); ts=str(ts or epoch())
            return self.browsers["integrator"].post("/hooks/sources/lab",content=data,headers={"X-Delivery-Id":ident,"X-Timestamp":ts,
                "X-Signature":sources.signature("test-secret-32-local",ts,ident,data)})
        self.assertEqual(hook(raw,"old",epoch()-400).status_code,403)
        self.assertTrue(hook(raw,"full").json()["accepted"]); self.assertTrue(hook(raw,"full").json()["duplicate"])
        self.assertEqual(self.get("organizer","external"),[])
        self.assertEqual(self.get("integrator","external"),[])
        busy=self.get("organizer","calendar?start=2031-03-20T00:00:00Z&end=2031-03-21T00:00:00Z")
        self.assertEqual((busy[0]["title"],busy[0]["id"]),("Занято",""))
        r=self.apply_request(); self.approve(r,409)
        row=self.get("chief","external")[0]
        self.cmd("chief","external.note",{"id":row["id"],"note":"Уточнить у площадки"})
        updated={**ext,"version":"2","data":{**ext["data"],"title":"Новое название"}}
        self.assertEqual(hook({"action":"import","batch":{"records":[updated]}},"second").status_code,200)
        self.assertEqual(self.get("chief","external")[0]["local_note"],"Уточнить у площадки")
        self.assertEqual(hook({"action":"approve","id":r["id"]},"bogus").status_code,422)
        self.assertEqual(hook({"action":"import","batch":{"records":[{**ext,"deleted":True,"data":{}}]}},"cancel").status_code,200)
        self.approve(r)
        from portal.config import Endpoint
        cfg().webhooks["private"]=Endpoint(url="https://subscriber.invalid/",secret_ref="TEST_HOOK",owner=self.people["other"],entities=["requests"],events=["request.edit"])
        with transaction() as s:
            result=delivery.deliver(s,{"kind":"webhook","target":r["id"],"id":"d","body":pack({"key":"private","action":"request.edit","version":2})})
            self.assertIsNone(result)

    def test_switch_account_retry_and_stale_tabs(self):
        client = self.browsers["chief"]
        original = client.cookies.get("portal_session")
        provider = {"authorization_endpoint": "https://id.example.test/authorize"}
        issuer = "https://id.example.test/application/o/texgroup/"
        with patch.dict(os.environ, OIDC_CLIENT_ID="portal", OIDC_ISSUER=issuer), \
                patch.object(identity, "metadata", return_value=provider) as discovery:
            self.assertTrue(client.get("/api/v1/public").json()["has_session_cookie"])
            screen = client.get("/auth/switch")
            self.assertIn('method="post" action="/auth/switch"', screen.text)
            self.assertEqual(screen.headers["referrer-policy"], "same-origin")
            self.assertEqual(client.post("/auth/switch", headers={"Origin":"https://other.test"}).status_code, 403)
            self.assertEqual(client.post("/auth/switch?page=//example.org").status_code, 422)
            self.assertEqual(client.cookies.get("portal_session"), original)
            first = parse_qs(urlsplit(client.get("/auth/login").headers["location"]).query)
            self.assertNotIn("prompt", first)
            request = client.post("/auth/switch?page=guide/tasks")
            self.assertEqual(request.status_code, 303)
            self.assertEqual(request.headers["location"], "/auth/switch?page=guide%2Ftasks")
            self.assertNotIn("oidc_state", client.cookies)
            self.assertNotIn("portal_session", client.cookies)
            screen = client.get(request.headers["location"])
            self.assertEqual(screen.status_code, 200)
            self.assertIn('href="https://id.example.test/flows/-/default/invalidation/"', screen.text)
            self.assertIn('href="https://id.example.test/flows/-/cancel/"', screen.text)
            self.assertIn('href="https://e.mail.ru/inbox/"', screen.text)
            self.assertIn('target="_blank"', screen.text)
            self.assertIn('href="/auth/login?page=guide%2Ftasks"', screen.text)
            self.assertEqual(discovery.call_count, 1)
            with transaction() as s:
                self.assertFalse(s.one("SELECT * FROM sessions WHERE digest=?",
                                       (identity.credential_digest("session", original),)))
            retry = client.get("/auth/login?page=guide%2Ftasks")
            second = parse_qs(urlsplit(retry.headers["location"]).query)
            for field in ("nonce", "state", "code_challenge"):
                self.assertNotEqual(first[field], second[field])
            stale = client.get("/auth/callback", params={"code":"old", "state":first["state"][0]})
            self.assertEqual(stale.headers["location"], "/?login=stale")
            self.assertEqual(client.cookies.get("oidc_state"), second["state"][0])
            params = {"code":"denied", "state":second["state"][0]}
            with patch.object(identity, "finish_login", side_effect=Problem(403,"Доступ к порталу отозван")):
                response = client.get("/auth/callback", params=params)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["location"], "/auth/switch?denied=1&page=guide%2Ftasks")
            self.assertEqual(response.headers["referrer-policy"], "no-referrer")
            self.assertNotIn("oidc_state", client.cookies)
            denied = client.get(response.headers["location"])
            self.assertIn("нет доступа", denied.text)
            self.assertNotIn(params["state"], denied.text)
            self.assertIn('href="/auth/login?page=guide%2Ftasks"', denied.text)
            retry = client.get("/auth/login?page=guide%2Ftasks")
            state = parse_qs(urlsplit(retry.headers["location"]).query)["state"][0]
            with patch.object(identity, "finish_login", side_effect=AssertionError("unexpected code exchange")):
                callback = client.get("/auth/callback", params={"state":state, "error":"access_denied"})
            self.assertEqual(callback.headers["location"], "/auth/switch?denied=1&page=guide%2Ftasks")
            self.assertNotIn("oidc_state", client.cookies)
            self.assertEqual(client.get("/auth/callback", params={"state":state, "error":"access_denied"})
                             .headers["location"], "/?login=stale")
            self.assertEqual(client.get("/api/v1/me").status_code, 401)
            fresh = client.get("/auth/login")
            state = parse_qs(urlsplit(fresh.headers["location"]).query)["state"][0]
            with transaction() as s:
                token = identity.session(s, self.people["sound"])
            with patch.object(identity, "finish_login", return_value=(token, "/")):
                result = client.get("/auth/callback", params={"code":"next", "state":state})
            self.assertEqual(result.headers["location"], "/")
            self.assertEqual(client.get("/auth/callback", params=params).headers["location"], "/?login=stale")
            self.assertEqual(client.get("/api/v1/me").json()["id"], self.people["sound"])
            stale = client.get("/api/v1/me", headers={"X-Portal-Actor":self.people["chief"]})
            self.assertEqual(stale.status_code, 409)

    def test_switch_screen_is_available_without_session_or_discovery(self):
        client = self.browsers["chief"]
        client.cookies.clear()
        self.assertFalse(client.get("/api/v1/public").json()["has_session_cookie"])
        tag = self.mic["id"] + "/" + self.mic["instances"][1]
        with patch.dict(os.environ, OIDC_ISSUER="https://id.example.test/application/o/texgroup/"), \
                patch.object(identity, "metadata", side_effect=AssertionError("Unexpected discovery")):
            for params in ({"equipment": tag}, {"room": "Зал 1"}, {"page": "guide/tasks"}):
                response = client.get("/auth/switch", params=params)
                self.assertEqual(response.status_code, 200)
                self.assertIn('href="/auth/login?' + urlencode(params) + '"', response.text)
                self.assertIn("no-store", response.headers["cache-control"])
                self.assertFalse(response.cookies)
            for params in ({"page": "//example.com"}, {"room": "'><a"}, {"page": "board", "room": "A"}):
                self.assertEqual(client.get("/auth/switch", params=params).status_code, 422)
            self.assertEqual(identity.switch_url("/auth/apps/fusion?state=secret"), "/auth/switch")
        with patch.dict(os.environ, OIDC_ISSUER="https://bad@id.example.test/"):
            self.assertEqual(client.get("/auth/switch").status_code, 503)

    def test_actual_oidc_callback_refresh_and_fail_closed(self):
        private=rsa.generate_private_key(public_exponent=65537,key_size=2048)
        jwk=json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(private.public_key())); jwk["kid"]="test"
        issuer="https://id.example.test/application/o/texgroup/"
        meta={"issuer":issuer,"authorization_endpoint":"https://id.example.test/authorize","token_endpoint":"https://id.example.test/token","jwks_uri":"https://id.example.test/jwks"}
        with patch.dict(os.environ,{"OIDC_ISSUER":issuer,"OIDC_CLIENT_ID":"portal","OIDC_CLIENT_SECRET":"test","AUTHENTIK_API_TOKEN":"readonly"}):
            flags={"groups":["tg-team","tg-chief","tg-verified"],"down":False}
            def get(url,**kwargs):
                req=httpx.Request("GET",url)
                if url.endswith("openid-configuration"): data=meta
                elif url.endswith("jwks"): data={"keys":[jwk]}
                else:
                    if flags["down"]: raise httpx.ConnectError("unavailable")
                    data={"pk":7,"groups_obj":[{"name":g} for g in flags["groups"]],"is_active":True,"type":"internal"}
                return httpx.Response(200,json=data,request=req)
            claims={"iss":issuer,"sub":"subject-7","email":"x@example.invalid","aud":"portal","iat":epoch(),"exp":epoch()+600,"ak_pk":"7","portal_groups":flags["groups"]}
            with patch("portal.identity.httpx.get",side_effect=get):
                with transaction() as s:
                    to,state=identity.login_url(s)
                    params=parse_qs(urlsplit(to).query)
                    claims["nonce"]=params["nonce"][0]
                    signed=jwt.encode(claims,private,algorithm="RS256",headers={"kid":"test"})
                    def exchange(url,**kwargs):
                        code=kwargs["data"]["code_verifier"]
                        import base64
                        self.assertEqual(base64.urlsafe_b64encode(hashlib.sha256(code.encode()).digest()).decode().rstrip("="),params["code_challenge"][0])
                        return httpx.Response(200,json={"id_token":signed},request=httpx.Request("POST",url))
                    with patch("portal.identity.httpx.post",side_effect=exchange):
                        session=identity.callback(s,"sample-code",state,state)
                tag = self.mic["id"] + "/" + self.mic["instances"][1]
                phone = self.browsers["sound"]
                started = phone.get("/auth/login", params={"equipment":tag})
                params = parse_qs(urlsplit(started.headers["location"]).query)
                claims["nonce"] = params["nonce"][0]
                signed = jwt.encode(claims,private,algorithm="RS256",headers={"kid":"test"})
                with patch("portal.identity.httpx.post",side_effect=exchange):
                    response = phone.get("/auth/callback", params={"code":"sample-code", "state":params["state"][0]})
                self.assertEqual(response.status_code,303,response.text)
                self.assertEqual(response.headers["location"],"/#/equipment/"+tag)
                client=self.browsers["other"]; client.cookies.clear(); client.cookies.set("portal_session",session)
                self.assertIn("request.decide",client.get("/api/v1/me").json()["permissions"])
                account = client.get("/api/v1/me").json()["id"]
                def reset_login(owner):
                    nonlocal params, signed
                    with transaction() as s:
                        to, challenge = identity.login_url(s, signature_reset={"account":owner, "revision":4})
                        params = parse_qs(urlsplit(to).query)
                        self.assertEqual(params["prompt"], ["login"])
                        claims["nonce"] = params["nonce"][0]
                        signed = jwt.encode(claims, private, algorithm="RS256", headers={"kid":"test"})
                        with patch("portal.identity.httpx.post",side_effect=exchange):
                            return identity.callback(s, "sample-code", challenge, challenge, with_destination=True)
                with self.assertRaises(Problem):
                    reset_login("someone-else")
                token, destination = reset_login(account)
                self.assertEqual(destination, "/#/documents/wf-profile-reset")
                self.assertNotEqual(token, session)
                flags["groups"]=["tg-team","tg-sound"]
                r=self.apply_request(); self.assertEqual(client.post("/api/v1/commands/request.decide",json={"id":r["id"],"decision":"approve","version":2}).status_code,403)
                flags["down"]=True
                self.assertEqual(client.post("/api/v1/commands/request.decide",json={"id":r["id"]}).status_code,503)
                self.assertEqual(self.get("organizer","requests/"+r["id"])["status"],"submitted")

    def test_mini_signed_init_and_unlink(self):
        payload={"user":json.dumps({"id":int(self.tsv["sound"])}),"auth_date":str(epoch()),"query_id":"sample"}
        check="\n".join(f"{k}={v}" for k,v in sorted(payload.items()))
        key=hmac.digest(b"WebAppData",b"dummy-local-bot","sha256")
        payload["hash"]=hmac.new(key,check.encode(),"sha256").hexdigest()
        client=self.browsers["other"]
        login=client.post("/auth/telegram",json={"init_data":urlencode(payload)})
        self.assertEqual(login.status_code,200)
        self.assertEqual(client.get("/api/v1/me").json()["id"],self.people["sound"])
        client.cookies.clear()
        client.headers["X-Mini-Session"]=login.json()["mini_session"]
        self.assertEqual(client.get("/api/v1/me").json()["id"],self.people["sound"])
        self.assertIsNone(client.get("/api/v1/me").json()["onboarding"])
        self.assertEqual(client.post("/api/v1/onboarding/start",headers={"X-Portal-Actor":self.people["sound"]}).status_code,403)
        self.cmd("sound","telegram.unlink")
        self.assertEqual(client.get("/api/v1/me").status_code,401)
        self.assertEqual(client.post("/auth/telegram",json={"init_data":urlencode({**payload,"hash":"bad"})}).status_code,403)

    def test_outage_and_uncertain_delivery_remain_visible(self):
        r=self.apply_request()
        self.approve(r)
        with transaction() as s:
            s.run("UPDATE outbox SET status='done' WHERE kind!='notice' OR target!=?",(r["id"],))
        with patch("portal.delivery.tg",side_effect=delivery.Retry("Нет связи")):
            delivery.once()
        with transaction() as s:
            j=s.one("SELECT * FROM outbox WHERE target=? AND kind='notice'",(r["id"],))
            self.assertEqual(j["status"],"retry")
            s.run("UPDATE outbox SET next_at=0 WHERE id=?",(j["id"],))
        with patch("portal.delivery.tg",side_effect=delivery.Uncertain("Доставка неизвестна")):
            delivery.once()
        self.cmd("integrator","job.retry",{"id":j["id"]},409)
        self.cmd("integrator","job.retry",{"id":j["id"],"confirm":True})
        self.drain()
        self.assertEqual(self.get("organizer","requests/"+r["id"])["status"],"approved")
