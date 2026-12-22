import base64
import io
import json
import os
from pathlib import Path
from unittest.mock import patch
import httpx
from docx import Document
from portal import delivery, sources, writeback
from portal.config import cfg, ROOT, Endpoint
from portal.db import transaction, pack, epoch, uid
from tests.test_portal import PortalFixture, START, END


class FeatureChecks(PortalFixture):
    def test_calendar_ics_to_database_and_external_files(self):
        content=(ROOT/"examples/calendar.ics").read_text()
        src=self.cmd("integrator","source.save",{"title":"Внешнее расписание","entities":["calendar"],"adapter":"ics",
            "room":"hall","visibility":"public","impact":"warn","directions":["sound"],"config":{"content":content,"window_start":"2026-11-01","window_end":"2027-02-01"}})
        preview=self.cmd("integrator","source.preview",{"id":src["id"]})
        self.assertGreater(preview["counts"]["created"],0)
        self.cmd("integrator","source.sync",{"id":src["id"]}); self.drain()
        orig={r["external_id"]:r["id"] for r in self.get("chief","external") if r["source"]==src["id"]}
        self.cmd("integrator","source.sync",{"id":src["id"]}); self.drain()
        again={r["external_id"]:r["id"] for r in self.get("chief","external") if r["source"]==src["id"]}
        self.assertEqual(orig,again)
        with transaction() as s:
            src=s.get("lab")
            src=s.update(src,entities=["document"],visibility="team")
            cfg().sources["lab"].entities=["document"]
            package={"records":[{"entity":"document","external_id":"draft","version":"1","data":{"title":"Письмо в УРМ","text":"Черновик"},
                         "attachments":[{"name":"brief.txt","base64":base64.b64encode("Материалы".encode()).decode()}]}]}
            sources.apply(s,src,package)
        row=next(r for r in self.get("chief","external") if r["entity"]=="document")
        fid=row["files"][0]
        self.assertEqual(self.browsers["chief"].get("/api/v1/files/"+fid+"/download").text,"Материалы")
        self.assertEqual(self.browsers["integrator"].get("/api/v1/files/"+fid+"/download").status_code,404)
        self.assertEqual(self.browsers["other"].get("/api/v1/files/"+fid+"/download").status_code,404)

    def test_permissioned_caldav_put_idempotence_and_foreign_update(self):
        r=self.apply_request(); ev=self.approve(r)["event"]
        conf=cfg().sources["lab"]
        conf.url="https://cal.example.invalid/collection/"; conf.adapter="caldav"
        with transaction() as s: s.update(s.get("lab"),adapter="caldav",url=conf.url)
        self.cmd("chief","calendar.export",{"id":ev,"source_id":"lab"},403)
        conf.writeback_calendar=True
        self.cmd("chief","calendar.export",{"id":ev,"source_id":"lab"})
        self.cmd("chief","calendar.export",{"id":ev,"source_id":"lab"})
        remote=[]
        def put(url,**kw):
            self.assertTrue(url.endswith("/texgroup-"+ev+".ics"))
            self.assertEqual(kw["headers"]["If-None-Match"],"*")
            remote.append(kw["content"])
            return httpx.Response(201,headers={"ETag":'"one"'})
        with patch("portal.writeback.httpx.put",side_effect=put): self.drain()
        self.assertEqual(len(remote),1)
        self.assertIn(b"BEGIN:VEVENT",remote[0])
        with transaction(False) as s:
            actual=s.get(ev)
            body={"source":"lab","actor":self.people["chief"],"version":actual["version"]}
            from portal.db import Problem
            with patch("portal.writeback.httpx.put",return_value=httpx.Response(412)),patch("portal.writeback.httpx.get",return_value=httpx.Response(200,content=b"another editor")):
                with self.assertRaises(Problem): writeback.send(s,actual,body)

    def test_scope_downloads_docx_actions_and_api_docs(self):
        r=self.apply_request(); self.approve(r)
        doc=self.get("chief","documents?project="+r["id"])[0]
        edit=self.cmd("chief","document.save",{"id":doc["id"],"text":"Заявка в УРМ. Проверено.","status":"sent"})
        resp=self.browsers["chief"].get("/api/v1/documents/"+doc["id"]+"/export")
        self.assertEqual(Document(io.BytesIO(resp.content)).paragraphs[1].text,edit["text"])
        self.assertEqual(self.browsers["other"].get("/api/v1/documents/"+doc["id"]+"/export").status_code,404)
        schema=self.browsers["other"].get("/api/v1/openapi.json").json()
        path=schema["paths"]["/api/v1/commands/request.decide"]["post"]
        self.assertEqual(path["requestBody"]["content"]["application/json"]["schema"]["required"],["id","version","decision"])
        self.assertEqual(self.browsers["organizer"].get("/api/v1/docs").status_code,200)
        self.assertEqual(self.browsers["organizer"].post("/api/v1/commands/request.create",headers={"Origin":"https://foreign.invalid"},json=self.base()).status_code,403)
        task=self.get("chief","tasks?project="+r["id"])[0]
        self.cmd("chief","task.save",{"id":task["id"],"title":"Ручная работа","status":"done","assignees":[self.people["sound"]]})
        self.cmd("sound","task.comment",{"id":task["id"],"text":"Проверено"})
        edit=self.cmd("organizer","request.change",{"id":r["id"],"start":"2031-04-01T12:00:00Z","end":"2031-04-01T13:00:00Z"})
        self.approve(edit)
        task=self.get("chief","tasks/"+task["id"])
        self.assertEqual((task["status"],task["assignees"],task["comments"][0]["text"]),("done",[self.people["sound"]],"Проверено"))

    def test_python_source_code_activation_through_api_and_cursor(self):
        cfg().runner_slots.append("demo")
        entry=Endpoint(title="Доверенный слот",slot="demo",adapter="python",directions=["sound"],entities=["equipment","calendar"],visibility="public")
        cfg().sources["uploaded"]=entry
        with transaction() as s: sources.declared(s)
        code=(ROOT/"adapters/demo.py").read_bytes()
        url="/api/v1/sources/uploaded/code"
        self.assertEqual(self.browsers["rookie"].post(url,files={"file":("demo.py",code)}).status_code,403)
        ok=self.browsers["integrator"].post(url,files={"file":("demo.py",code)})
        self.assertEqual(ok.status_code,200,ok.text)
        self.cmd("integrator","source.activate",{"id":"uploaded"})
        calls=[]
        def bounded_runner(slot,submitted,public,cursor,timeout):
            self.assertEqual(code,submitted); self.assertEqual(slot.name,"demo")
            self.assertNotIn("secret",public)
            calls.append(cursor)
            from adapters.demo import pull
            return pull(public,cursor,None)
        with patch.dict(os.environ,{"RUNNER_ENABLED":"1"}),patch("runner.client.run",side_effect=bounded_runner):
            for _ in range(2):
                self.cmd("integrator","source.sync",{"id":"uploaded"}); self.drain()
        self.assertIsNone(calls[0]); self.assertTrue(calls[1])
        imported=[r for r in self.get("chief","external") if r["source"]=="uploaded"]
        self.assertEqual({r["entity"] for r in imported},{"calendar","equipment"})
        self.assertTrue(all(r["external"] for r in imported))

    def test_purchase_correction_reserves_and_file_type(self):
        q=self.cmd("finance","purchase.save",{"title":"Шнур","amount":"24.50","lines":[{"title":"Кабель для монтажа","tracking":"consumable","qty":6,"unit":"м"}]})
        p={"id":q["id"],"line":0,"qty":6,"reference":"A","room":"store"}
        row=self.cmd("finance","purchase.receive",p); item=row["lines"][0]["item"]
        self.cmd("store","stock.reserve",{"item":item,"qty":5,"start":START,"end":END})
        self.cmd("finance","purchase.correct",{**p,"reference":"B","qty":-2},409)
        self.cmd("finance","purchase.correct",{**p,"reference":"C","qty":-1})
        self.cmd("finance","purchase.correct",{**p,"reference":"C","qty":-1})
        self.assertEqual(self.get("store","equipment/"+item)["qty"],5)
        self.assertEqual(self.browsers["finance"].post("/api/v1/files",params={"kind":"purchases","id":q["id"]},
            files={"file":("receipt.pdf",b"ordinary plain text","application/pdf")}).status_code,422)

    def test_telegram_setup_and_managed_chat_boundary(self):
        start = {"message": {"chat": {"type": "private", "id": 981}, "from": {"id": 981}, "text": "/start"}}
        self.assertFalse(self.hook(start)["linked"])
        foreign = {"chat": {"id": -100998}, "from": {"id": 981}}
        self.assertTrue(self.hook({"chat_join_request": foreign})["ignored"])
        foreign["new_chat_member"] = {"status": "member", "user": {"id": 981}}
        self.assertTrue(self.hook({"chat_member": foreign})["ignored"])
        with transaction() as s, patch.object(delivery, "tg") as api:
            self.assertIsNone(s.one("SELECT id FROM outbox WHERE kind IN ('member.remove','member.join')"))
            job = {"kind": "member.remove", "target": "", "body": pack({"chat": "-100998", "tgid": "981"})}
            delivery.deliver(s, job)
            api.assert_not_called()
            job["body"] = pack({"chat": "-1003", "tgid": "981"})
            for status in ("left", "kicked", "creator", "administrator"):
                api.return_value = {"status": status}
                delivery.deliver(s, job)
            self.assertEqual([c.args[0] for c in api.call_args_list], ["getChatMember"] * 4)
            api.return_value = {"status": "member"}
            delivery.deliver(s, job)
            api.assert_called_with("unbanChatMember", {"chat_id": "-1003", "user_id": 981})

    def test_link_confirm_replay_and_unlink_old_codes(self):
        self.cmd("sound","telegram.unlink")
        link=self.cmd("sound","telegram.link")
        number=int(self.tsv["sound"])
        start={"message":{"chat":{"type":"private","id":number},"from":{"id":number},"text":"/start "+link["code"]}}
        self.assertTrue(self.hook(start)["accepted"])
        with transaction() as s:
            rows=s.rows("SELECT body FROM outbox WHERE kind='tg.raw'")
            callback=next(v for r in rows if (v:=json.loads(r["body"])["args"]).get("reply_markup"))
        data=callback["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        cb={"callback_query":{"id":"link-confirm","from":{"id":number},"message":{"chat":{"id":number,"type":"private"}},"data":data}}
        self.assertTrue(self.hook(cb)["accepted"])
        self.assertFalse(self.hook(cb)["accepted"])
        self.assertEqual(self.get("sound","me")["telegram_id"],str(number))
        stale=self.cmd("sound","telegram.link")
        self.cmd("sound","telegram.unlink")
        start["message"]["text"]="/start "+stale["code"]
        self.assertFalse(self.hook(start)["accepted"])

    def test_record_specific_readers_join_and_webhook_deliver(self):
        r=self.apply_request(readers=[self.people["chief"]])
        self.assertEqual(self.browsers["rookie"].get("/api/v1/requests/"+r["id"]).status_code,404)
        self.cmd("organizer","message.send",{"id":r["id"],"direction":"sound","text":"Только допущенным"})
        self.drain()
        with transaction(False) as s:
            self.assertFalse(s.one("SELECT project FROM topic_map WHERE project=?",(r["id"],)))
        def join(role):
            return self.hook({"chat_join_request":{"from":{"id":int(self.tsv[role])},"chat":{"id":-1003}}})
        self.assertTrue(join("rookie")["accepted"]); self.assertFalse(join("other")["accepted"])
        cfg().webhooks["allowed"]=Endpoint(url="https://subscriber.invalid/",events=["request.edit"],entities=["requests"],
            owner=self.people["organizer"],secret_ref="TEST_HOOK")
        payload={"id":r["id"],"version":r["version"],"description":"Проверка отправки"}
        self.cmd("organizer","request.edit",payload)
        calls=[]
        def post(url,**kwargs):
            data=json.loads(kwargs["content"]); hdr=kwargs["headers"]
            self.assertEqual(hdr["X-Signature"],sources.signature("test-secret-32-local",hdr["X-Timestamp"],hdr["X-Delivery-Id"],kwargs["content"]))
            self.assertEqual(set(data["record"]),{"id","version","kind","status","title"})
            calls.append(data)
            return httpx.Response(204)
        with patch("portal.delivery.httpx.post",side_effect=post): self.drain()
        self.assertEqual(len(calls),1)

    def test_forum_lifecycle_and_shared_content_cleanup(self):
        import hashlib
        r=self.apply_request()
        client=self.browsers["organizer"]
        content=b"%PDF-1.4\n%shared fixture\n%%EOF"
        def upload(c,kind,ident,filename,data):
            reply=c.post("/api/v1/files",params={"kind":kind,"id":ident},files={"file":(filename,data)})
            self.assertEqual(reply.status_code,200,reply.text)
            return reply.json()
        shared=upload(client,"requests",r["id"],"brief.pdf",content)
        unique=upload(client,"requests",r["id"],"details.txt",b"private project note")
        r=self.get("organizer","requests/"+r["id"])
        ev=self.approve(r)["event"]
        q=self.cmd("chief","purchase.save",{"title":"Покупка","project":r["id"],"lines":[{"title":"Услуга","service":True}]})
        receipt=upload(self.browsers["chief"],"purchases",q["id"],"receipt.pdf",content)
        with transaction() as s: s.run("INSERT INTO topic_map VALUES(?,?,?,?)",(r["id"],"sound","-1003","9"))
        called=[]
        def tg(method,args,*parts):
            called.append(method)
            return {"message_id":700+len(called),"message_thread_id":9}
        with patch("portal.delivery.tg",side_effect=tg):
            for action in ["archive","restore","archive","delete"]:
                self.cmd("chief","event."+action,{"id":ev})
                self.drain()
        self.assertIn("closeForumTopic",called); self.assertIn("reopenForumTopic",called); self.assertIn("deleteForumTopic",called)
        self.assertEqual(client.get("/api/v1/files/"+shared["id"]+"/download").status_code,404)
        self.assertEqual(self.browsers["finance"].get("/api/v1/files/"+receipt["id"]+"/download").content,content)
        root=Path(os.environ["DATA_DIR"])/"files"
        self.assertFalse((root/hashlib.sha256(b"private project note").hexdigest()).exists())
        self.assertTrue((root/hashlib.sha256(content).hexdigest()).exists())

    def test_mattermost_inbound_permissions_and_deduplication(self):
        r=self.apply_request()
        cfg().mattermost["sound"]=Endpoint(url="https://team.invalid",secret_ref="TEST_HOOK",channel="room-id")
        cfg().mattermost_users.update({"mm-tech":self.people["sound"],"mm-rookie":self.people["rookie"]})
        with transaction() as s:
            s.run("INSERT INTO receipts VALUES('mm-thread',?,?)",(r["id"]+":sound","root-id"))
        messages=[{"id":"mm-1","user_id":"mm-rookie","channel_id":"room-id","text":"Не должно уйти","at":100},
                  {"id":"mm-2","user_id":"mm-tech","channel_id":"room-id","text":"Проверено","at":101}]
        with patch("adapters.mattermost.read_replies",return_value=messages):
            delivery.poll_mattermost(); delivery.poll_mattermost()
        result=self.get("organizer","messages?project="+r["id"])
        self.assertEqual([row["text"] for row in result],["Проверено"])
        with transaction() as s:
            self.assertFalse(s.one("SELECT id FROM outbox WHERE kind='mattermost' AND target=?",(result[0]["id"],)))

    def test_ambiguous_catalog_match_and_explicit_selection(self):
        p={"title":"Одинаковый кабель","room":"store","qty":0,"tracking":"consumable","category":"free","unit":"м"}
        first=self.cmd("store","equipment.save",p)
        self.cmd("store","equipment.save",p)
        purchase=self.cmd("finance","purchase.save",{"title":"Частичная поставка","lines":[{**p,"qty":5}]})
        rec={"id":purchase["id"],"line":0,"qty":2,"reference":"chosen","room":"store"}
        self.cmd("finance","purchase.receive",rec,409)
        self.cmd("finance","purchase.receive",{**rec,"item":first["id"]})
        self.assertEqual(self.get("store","equipment/"+first["id"])["qty"],2)
