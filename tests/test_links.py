"""Acceptance scenarios spanning registries, actor permissions and the worker."""
from concurrent.futures import ThreadPoolExecutor
import json
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from portal import delivery
from portal.config import Endpoint, cfg
from portal.db import transaction
from portal.main import app
from tests.test_portal import PortalFixture, START, END, BASE


class CrossLinks(PortalFixture):
    def project(self, key, kind, role="chief"):
        return self.get(role,kind+"?project="+key)

    def change(self,r,**p):
        return self.cmd("organizer","request.change",{"id":r["id"],**p})

    def test_move_manual_fields_deadlines_documents_and_stale_decisions(self):
        r=self.approve(self.apply_request(setup_start="2031-03-20T08:30:00Z",teardown_end="2031-03-20T12:00:00Z"))
        pid=r["id"]
        task=self.project(pid,"tasks")[0]
        doc=self.project(pid,"documents")[0]
        self.cmd("chief","document.save",{"id":doc["id"],"text":"Ручные правки","status":"sent"})
        old=self.change(r,title="Устаревшее предложение")
        move=self.change(r,start="2031-03-22T13:00:00Z",title="Новый заголовок")
        self.assertEqual(move["setup_start"],"2031-03-22T12:30:00+00:00")
        self.assertEqual(move["teardown_end"],"2031-03-22T16:00:00+00:00")
        self.assertEqual(self.get("chief","tasks/"+task["id"])["end"],task["end"])
        self.approve(move)
        self.assertEqual(self.get("chief","requests/"+old["id"])["status"],"superseded")
        self.approve(old,409)
        task=self.get("chief","tasks/"+task["id"])
        self.assertEqual(task["end"],move["setup_start"])
        self.assertIn(move["title"],task["title"])
        prev=self.get("chief","documents/"+doc["id"])
        self.assertEqual((prev["status"],prev["prior_status"],prev["text"]),("superseded","sent","Ручные правки"))
        self.cmd("chief","document.save",{"id":prev["id"],"status":"confirmed"},409)
        self.assertEqual(len([d for d in self.project(pid,"documents") if d["current"]]),1)
        self.cmd("chief","task.save",{"id":task["id"],"title":"Свой заголовок","end":END})
        self.approve(self.change(r,start="2031-03-24T13:00:00Z",title="Другая дата"))
        t=self.get("chief","tasks/"+task["id"])
        self.assertEqual((t["end"],t["title"]),(END,"Свой заголовок"))

    def test_approval_and_doc_review_are_separate(self):
        r=self.approve(self.apply_request())
        b=next(b for b in self.project(r["id"],"bookings") if b["policy"]=="urm")
        doc=self.project(r["id"],"documents")[0]
        self.cmd("chief","document.save",{"id":doc["id"],"status":"confirmed"})
        def read(): return self.get("store","bookings/"+b["id"])
        self.assertEqual((read()["approval"],read()["document_state"]),("pending","confirmed"))
        self.cmd("store","stock.approval",{"id":b["id"],"status":"confirmed"})
        self.approve(self.change(r,description="Уточнение программы"))
        self.assertEqual(read()["status"],"reserved")
        self.cmd("chief","document.save",{"id":doc["id"],"status":"declined"})
        self.assertEqual((read()["status"],read()["approval"]),("awaiting","pending"))
        self.cmd("store","stock.approval",{"id":b["id"],"status":"confirmed"},409)
        self.cmd("store","stock.issue",{"id":b["id"],"qty":1},409)

    def test_rehearsal_has_its_own_links(self):
        r=self.approve(self.apply_request())
        reh=self.approve(self.change(r,change_type="rehearsal",start="2031-03-21T09:00:00Z",equipment=[{"item":self.mic["id"]}]))
        self.approve(self.change(reh,start="2031-03-23T08:00:00Z"))
        self.assertEqual(self.get("chief","events/"+r["event"])["start"],START)
        self.assertIn("2031-03-23",self.get("chief","events/"+reh["event"])["start"])
        tasks={t["event_id"]:t for t in self.project(r["id"],"tasks")}
        self.assertEqual(tasks[r["event"]]["end"],START)
        self.assertIn("2031-03-23",tasks[reh["event"]]["end"])
        self.assertEqual([d["event_id"] for d in self.project(r["id"],"documents")],[r["event"]])

    def test_archive_restore_capacity_and_loans_are_atomic(self):
        r=self.approve(self.apply_request())
        pending=self.change(r,title="Другая версия")
        b=next(x for x in self.project(r["id"],"bookings") if x["policy"]=="none")
        arg={"id":r["event"]}
        with patch("portal.stock.now",return_value=START):
            self.cmd("store","stock.issue",{"id":b["id"],"qty":1})
        self.cmd("chief","event.archive",arg)
        self.assertEqual(self.get("store","bookings/"+b["id"])["status"],"issued")
        self.cmd("chief","event.delete",arg,409)
        self.cmd("store","stock.return",{"id":b["id"],"qty":1})
        self.assertEqual(self.get("chief","requests/"+pending["id"])["status"],"superseded")
        task=self.project(r["id"],"tasks")[0]
        self.assertEqual(task["status"],"archived")
        self.cmd("chief","task.comment",{"id":task["id"],"text":"уже закрыто"},409)
        other=self.cmd("store","stock.reserve",{"item":self.urm["id"],"start":START,"end":END})
        self.cmd("chief","event.restore",arg,409)
        self.assertEqual(self.get("chief","events/"+r["event"])["status"],"archived")
        self.cmd("store","stock.cancel",{"id":other["id"]})
        self.cmd("chief","event.restore",arg)
        self.assertEqual(self.project(r["id"],"tasks")[0]["status"],"todo")
        self.assertEqual({x["status"] for x in self.project(r["id"],"bookings")},{"awaiting","returned"})
        self.cmd("chief","event.archive",arg)
        self.cmd("chief","event.delete",arg)
        with transaction(False) as s:
            self.assertFalse(s.one("SELECT 1 FROM history WHERE target=?",(task["id"],)))

    def test_task_project_and_stock_closure(self):
        r=self.approve(self.apply_request(equipment=[]))
        other=self.approve(self.apply_request(room="studio",equipment=[]))
        task=self.project(r["id"],"tasks")[0]
        reserve=dict(item=self.mic["id"],task=task["id"],qty=2,start=START,end=END)
        p=dict(title="Стойка",task=task["id"],lines=[dict(title="Стойка",qty=1)])
        self.cmd("chief","stock.reserve",{**reserve,"project":other["id"]},409)
        self.cmd("chief","purchase.save",{**p,"project":other["id"]},409)
        self.assertEqual(self.cmd("chief","purchase.save",p)["project"],r["id"])
        b=self.cmd("chief","stock.reserve",reserve)
        self.assertEqual(b["project"],r["id"])
        self.cmd("chief","task.save",{"id":task["id"],"project":other["id"]},409)
        with patch("portal.stock.now",return_value=START):
            self.cmd("store","stock.issue",{"id":b["id"],"qty":1})
        self.cmd("chief","task.save",{"id":task["id"],"status":"done"})
        kept = self.get("chief","bookings/"+b["id"])
        self.assertEqual((kept["status"],kept["qty"],len(kept["instances"])),("issued",1,1))
        self.cmd("store","stock.return",{"id":b["id"],"qty":1})
        self.assertEqual(self.get("chief","bookings/"+b["id"])["status"],"returned")

    def test_consumption_cannot_break_future_reservation(self):
        item=self.cable["id"]
        b=self.cmd("store","stock.reserve",dict(item=item,qty=8,start=START,end=END))
        self.cmd("store","stock.reserve",dict(item=item,qty=28,start=END,end="2031-03-20T13:00:00Z"))
        self.cmd("store","stock.issue",{"id":b["id"],"qty":8})
        self.cmd("store","stock.consume",{"id":b["id"],"qty":3},409)
        self.cmd("store","stock.consume",{"id":b["id"],"qty":2})
        self.assertEqual(self.get("store","equipment/"+item)["qty"],28)

    def test_webhooks_include_generated_records_but_not_rollbacks(self):
        sub=Endpoint(url="https://subscriber.invalid/",secret_ref="TEST_HOOK",owner=self.people["chief"],
                     events=["events.created","tasks.created","documents.created","bookings.created"],
                     entities=["events","tasks","documents","bookings"])
        cfg().webhooks["effects"]=sub
        blocked=self.cmd("store","stock.reserve",dict(item=self.urm["id"],qty=1,start=START,end=END))
        r=self.apply_request()
        self.approve(r,409)
        self.assertEqual([x["kind"] for x in self.get("chief","changes?project="+r["id"])["items"]],["requests","requests"])
        self.cmd("store","stock.cancel",{"id":blocked["id"]})
        self.approve(r)
        with transaction(False) as s:
            jobs=s.rows("SELECT target,body FROM outbox WHERE kind='webhook'")
            jobs=[j for j in jobs if s.get(j["target"])["project"]==r["id"]]
            self.assertEqual(len(jobs),5)
            for j in jobs:
                record=s.get(j["target"])
                self.assertEqual(json.loads(j["body"])["version"],record["version"])
        seen=[]
        def receive(url,**kw):
            seen.append(json.loads(kw["content"])["record"]["id"])
            return httpx.Response(204)
        with patch("portal.delivery.httpx.post",side_effect=receive):
            self.drain()
        self.assertTrue(all(j["target"] in seen for j in jobs))

    def test_idempotent_automation_scopes_and_cursor(self):
        perms=dict(name="Планировщик",operations=["task.save"],entities=["tasks","requests","rooms","equipment"],directions=["sound"])
        token=self.cmd("chief","token.create",perms)
        c=self.browsers["chief"]
        auth={"Authorization":"Bearer "+token["token"],"Idempotency-Key":"annual-plan"}
        self.assertTrue(c.get("/api/v1/rooms",headers=auth).json())
        self.assertTrue(c.get("/api/v1/equipment",headers=auth).json())
        def write(p):
            return c.post("/api/v1/commands/task.save",headers=auth,json=p)
        body={"title":"Задача через API","directions":["sound"]}
        item=write(body).json()
        self.assertEqual(write(dict(reversed(list(body.items())))).json()["id"],item["id"])
        self.assertEqual(write({**body,"title":"Другая задача"}).status_code,409)
        self.assertEqual(c.post("/api/v1/commands/calendar.block",json={},headers={**auth,"Idempotency-Key":"no-calendar"}).status_code,403)
        secret=self.cmd("chief","task.save",{"title":"Свет","directions":["light"]})
        changes=[]
        after=0
        for i in range(100):
            data=c.get("/api/v1/changes?limit=1&after="+str(after),headers=auth).json()
            changes.extend(data["items"])
            after=data["next_cursor"]
            if not data["has_more"]: break
        self.assertEqual([x["id"] for x in changes if x["id"]==item["id"]],[item["id"]])
        self.assertFalse(any(x["id"]==secret["id"] for x in changes))
        self.cmd("chief","token.revoke",{"id":token["id"]})
        self.assertEqual(c.get("/api/v1/changes",headers=auth).status_code,401)

    def test_series_isolated_years_worker_skip_and_retention(self):
        r=self.approve(self.apply_request())
        series=self.cmd("organizer","series.create",dict(id=r["event"],years_ahead=2,through_year=2035))
        ident=series["id"]
        self.assertEqual([e["year"] for e in series["editions"]],[2031,2032,2033])
        self.assertNotIn("pattern",series)
        self.assertEqual(self.get("other","series"),[])
        self.assertEqual(self.browsers["other"].get("/api/v1/series/"+ident).status_code,404)
        project=series["editions"][1]["project"]
        for k in ("events","bookings","tasks","documents","messages","files","purchases"):
            self.assertFalse(self.project(project,k))
        draft=self.get("organizer","requests/"+project)
        submitted=self.cmd("organizer","request.submit",dict(id=project,version=draft["version"]))
        approved=self.approve(submitted)
        self.approve(self.change(approved,start="2032-04-02T10:00:00Z"))
        self.assertEqual(self.get("chief","events/"+r["event"])["start"],START)
        self.cmd("organizer","series.skip",dict(id=ident,year=2033))
        with patch("portal.annual.now",return_value="2032-01-02T00:00:00+00:00"):
            delivery.schedule()
            delivery.schedule()
        editions=self.get("organizer","series/"+ident)["editions"]
        self.assertEqual([e["year"] for e in editions],[2031,2032,2033,2034])
        self.assertEqual(editions[2]["status"],"skipped")
        self.assertIn("2034-03-20",editions[3]["start"])
        self.cmd("chief","event.archive",{"id":r["event"]})
        self.cmd("chief","event.delete",{"id":r["event"]})
        self.assertEqual(self.get("organizer","series/"+ident)["editions"][0]["status"],"deleted")
        self.cmd("organizer","series.generate",dict(id=ident,year=2036),422)

    def test_leap_day_offset_and_concurrent_generation(self):
        r=self.approve(self.apply_request(start="2032-02-28T23:30:00Z",end="2032-02-29T01:30:00Z"))
        ser=self.cmd("organizer","series.create",dict(id=r["event"],timezone="Europe/Moscow",leap_day="mar1"))
        self.assertEqual(ser["editions"][1]["start"],"2033-02-28T23:30:00+00:00")
        def generate(_):
            with TestClient(app,base_url=BASE,follow_redirects=False,headers={"Origin":BASE}) as c:
                c.get("/auth/demo/organizer")
                resp=c.post("/api/v1/commands/series.generate",json=dict(id=ser["id"],year=2036))
                return resp.json()["editions"][-1]["project"]
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(len(set(pool.map(generate,range(3)))),1)
        projects=[r for r in self.get("organizer","requests") if r.get("edition_year")==2036]
        self.assertEqual(len(projects),1)
        self.assertEqual(projects[0]["start"],"2036-02-28T23:30:00+00:00")
        ser=self.get("organizer","series/"+ser["id"])
        updated=self.cmd("organizer","series.update",dict(id=ser["id"],version=ser["version"],status="paused"))
        self.cmd("organizer","series.generate",dict(id=ser["id"],year=2037),409)
        self.cmd("organizer","series.update",dict(id=ser["id"],version=ser["version"],status="active"),409)
        self.assertEqual(updated["status"],"paused")

    def test_worker_rechecks_organizer_access(self):
        r=self.approve(self.apply_request())
        ser=self.cmd("organizer","series.create",dict(id=r["event"]))
        with transaction() as s:
            s.run("UPDATE principals SET active=0 WHERE id=?",(self.people["organizer"],))
        with patch("portal.annual.now",return_value="2032-01-02T00:00:00+00:00"):
            delivery.schedule()
        result=self.get("chief","series/"+ser["id"])
        self.assertTrue(result["generation_error"])
        with transaction(False) as s:
            self.assertEqual(len(s.rows("SELECT * FROM annual_editions WHERE series_id=?",(ser["id"],))),2)

    def test_event_state_shortages_and_restricted_view(self):
        r=self.approve(self.apply_request())
        url="events/"+r["event"]+"/state"
        original=self.get("chief",url)
        self.assertEqual({row["state"] for row in original["equipment"]},{"awaiting","reserved"})
        self.assertEqual(len(original["open_tasks"]),1)
        self.assertEqual(len(original["pending_documents"]),1)
        mic=next(v for v in original["equipment"] if v["item"]==self.mic["id"])
        self.cmd("store","stock.cancel",{"id":mic["bookings"][0]})
        self.approve(self.change(r,description="Правка программы"))
        self.assertIn("shortage",{e["state"] for e in self.get("chief",url)["equipment"]})
        c=self.browsers["chief"]
        key=self.cmd("chief","token.create",dict(name="Расписание",entities=["events"],directions=["sound"]))
        state=c.get("/api/v1/"+url,headers={"Authorization":"Bearer "+key["token"]}).json()
        self.assertEqual(set(state),{"id","version","project","status"})
        self.assertEqual(self.browsers["other"].get("/api/v1/"+url).status_code,404)

    def test_manual_booking_opt_in_transfer_rollback(self):
        r=self.approve(self.apply_request(equipment=[]))
        data=dict(start=START,end=END,project=r["id"],item=self.mic["id"],qty=1)
        joined=self.cmd("chief","stock.reserve",{**data,"follow_event":True})
        fixed=self.cmd("chief","stock.reserve",{**data,"follow_event":False})
        move=self.change(r,start="2031-04-05T09:00:00Z")
        block=self.cmd("store","stock.reserve",dict(start=move["start"],end=move["end"],item=self.mic["id"],qty=2))
        self.approve(move,409)
        self.assertEqual(self.get("chief","bookings/"+joined["id"])["start"],START)
        self.cmd("store","stock.cancel",{"id":block["id"]})
        self.approve(move)
        self.assertEqual(self.get("chief","bookings/"+joined["id"])["start"],move["start"])
        self.assertEqual(self.get("chief","bookings/"+fixed["id"])["start"],START)

    def test_block_room_cannot_overlap_then_unblock(self):
        r=self.apply_request(equipment=[])
        block=self.cmd("store","calendar.block",dict(start=START,end=END,room="hall",directions=["sound"]))
        self.approve(r,409)
        self.cmd("store","calendar.unblock",{"id":block["id"]})
        ev=self.approve(r)
        self.cmd("store","calendar.block",dict(start=START,end=END,room="hall"),409)
        self.cmd("chief","calendar.unblock",{"id":ev["event"]},409)

    def test_conversion_no_self_conflict_and_later_source_removed(self):
        from portal import sources
        ext={"entity":"calendar","external_id":"conf","version":"1","data":{"title":"Конференция","start":START,"end":END}}
        def sync(data):
            with transaction() as s:
                sources.apply(s,s.get("lab"),{"records":data,"complete":True})
        sync([ext])
        external=self.get("organizer","external")[0]
        create={"id":external["id"]}
        draft=self.cmd("organizer","external.convert",create)
        self.cmd("organizer","external.convert",create,409)
        submitted=self.cmd("organizer","request.submit",{"id":draft["id"],"version":draft["version"]})
        approved=self.approve(submitted)
        state="events/"+approved["event"]+"/state"
        self.assertEqual(self.get("chief",state)["external_origin"]["status"],"current")
        self.assertEqual(len(self.get("organizer","calendar?start=2031-03-20T00:00:00Z&end=2031-03-21T00:00:00Z")),1)
        sync([{**ext,"version":"2","data":{**ext["data"],"title":"Другое название"}}])
        self.assertEqual(self.get("chief",state)["external_origin"]["status"],"changed")
        sync([])
        self.assertEqual(self.get("chief",state)["external_origin"]["status"],"removed")
        self.assertEqual(self.get("chief","events/"+approved["event"])["status"],"confirmed")

    def test_yearly_rule_leap_skip_dst_and_user_scope(self):
        from portal.annual import occurrence
        from datetime import datetime, timedelta
        def rule(start,year,leap="feb28",tz="Europe/Berlin"):
            dt=datetime.fromisoformat(start)
            dates={key:(dt+timedelta(hours=i)).isoformat() for i,key in enumerate(["setup_start","start","end","teardown_end"],-1)}
            return occurrence(dict(pattern=dates,leap_day=leap,timezone=tz),year)
        self.assertIsNone(rule("2032-02-29T10:00:00+00:00",2033,"skip"))
        self.assertEqual(rule("2032-02-29T10:00:00+00:00",2033)["start"],"2033-02-28T10:00:00+00:00")
        dst=rule("2024-03-30T01:30:00+00:00",2025)
        self.assertEqual(dst["start"],"2025-03-30T01:30:00+00:00")
        self.assertEqual(dst["end"],"2025-03-30T02:30:00+00:00")
        self.assertEqual(rule("2024-03-30T10:00:00+00:00",2025)["start"],"2025-03-30T09:00:00+00:00")
        r=self.approve(self.apply_request())
        self.cmd("organizer","series.create",dict(id=r["event"],timezone="Nowhere/Invalid"),422)
        self.cmd("organizer","series.create",dict(id=r["event"],years_ahead=0),422)
        key=self.cmd("organizer","token.create",dict(name="Без создания",entities=["series","events","requests"],operations=["series.create"]))
        denied=self.browsers["organizer"].post("/api/v1/commands/series.create",headers={"Authorization":"Bearer "+key["token"]},json={"id":r["event"]})
        self.assertEqual(denied.status_code,403)
        self.assertEqual(self.get("organizer","series"),[])
        series = self.cmd("organizer","series.create",dict(id=r["event"],years_ahead=6, through_year=2200))
        self.assertEqual(len(series["editions"]),7)

    def test_edit_directions_and_attachments(self):
        draft=self.apply_request()
        upload=self.browsers["organizer"].post("/api/v1/files",params={"kind":"requests","id":draft["id"]},
            files={"file":("brief.txt",b"schedule","text/plain")})
        self.assertEqual(upload.status_code,200)
        f=upload.json()["id"]
        r=self.approve(self.get("chief","requests/"+draft["id"]))
        self.assertEqual(self.browsers["sound"].get("/api/v1/events/"+r["event"]).status_code,200)
        changed=self.change(r,directions=["light"])
        self.approve(changed)
        self.assertEqual(self.browsers["sound"].get("/api/v1/events/"+r["event"]).status_code,404)
        self.assertEqual(self.browsers["sound"].get("/api/v1/requests/"+r["id"]).status_code,404)
        self.cmd("organizer","message.send",dict(id=r["id"],direction="sound",text="Старое направление"),422)
        self.cmd("organizer","message.send",dict(id=r["id"],direction="light",text="Новое направление"))
        self.assertEqual(self.get("chief","files/"+f)["directions"],["light"])
        self.assertEqual(self.browsers["sound"].get("/api/v1/files/"+f+"/download").status_code,404)
        self.assertEqual(self.project(r["id"],"tasks")[0]["directions"],["light"])
        self.assertTrue(all(b["directions"]==["light"] for b in self.project(r["id"],"bookings")))

    def test_no_side_effect_on_failed_version_or_concurrent_request(self):
        r=self.approve(self.apply_request())
        ev=self.get("organizer","events/"+r["event"])
        self.approve(self.change(r,title="Программа 2"))
        self.cmd("organizer","request.change",dict(id=r["id"],event_version=ev["version"],title="Старая версия"),409)
        task=self.project(r["id"],"tasks")[0]
        self.cmd("chief","task.save",dict(id=task["id"],version=task["version"]-1,status="done"),409)
        self.assertEqual(self.get("chief","tasks/"+task["id"])["status"],"todo")
