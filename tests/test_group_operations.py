"""Regression checks for scoped IAM, approval, sources and chat membership."""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from urllib.parse import quote
from unittest.mock import patch

from pydantic import ValidationError
from portal import commands, delivery, iam, identity, permissions, sources
from portal.access import Actor
from portal.config import Config, cfg
from portal.db import transaction, pack, uid, epoch, now
from tests.test_portal import PortalFixture, START, END


class GroupOperations(PortalFixture):
    def grants(self, role, *groups):
        policy = {"groups": {str(i): group for i, group in enumerate(groups)}}
        grants = permissions.grants({"desired":policy, "published":policy}, policy["groups"])
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(sorted(grants)), self.people[role]))

    def admin(self, action, status=202, **data):
        revision = self.get("chief", "iam")["revision"]
        reply = self.browsers["chief"].post("/api/v1/iam/commands",
            json={"action":action, "key":uid(), "revision":revision, "data":data})
        self.assertEqual(reply.status_code, status, reply.text)
        return reply.json()

    def test_complete_catalog_and_projection_changes(self):
        listed = set().union(*permissions.SECTIONS.values())
        expected = set(commands.ACTIONS) - {"token.revoke","telegram.unlink","request.decide"}
        self.assertEqual(listed, expected | set(permissions.ENDPOINT) | {"source.code"})
        self.admin("group", 422, name="Без склада", collections=[], roles=["tg-team"], operations=["stock.issue"])
        old = {"roles":["tg-stock"], "operations":["stock.issue","stock.move"]}
        new = {"roles":["tg-stock"], "operations":["stock.return","stock.move"]}
        state = {"desired":{"groups":{"x":new}}, "published":{"groups":{"x":old}}}
        who = Actor("id", "Operator", permissions.grants(state, ["x"]))
        self.assertEqual(who.operations() & permissions.STOCK, {"stock.move"})
        self.grants("store", new, {"roles":["tg-finance"]})
        allowed = set(self.get("store","me")["permissions"])
        self.assertEqual(allowed & permissions.STOCK, {"stock.return","stock.move"})
        self.assertTrue(allowed >= permissions.FINANCE)
        self.cmd("store", "stock.issue", {}, 403)
        self.cmd("store", "room.save", {"title":"Новая комната"}, 403)

    def test_read_only_roster_role_grant_and_revoke(self):
        path = "/api/v1/forms/roster"
        self.grants("sound", {"roles":[iam.ADMIN, permissions.KEY_MANAGER]})
        for role in ("store", "sound", "rookie", "service"):
            self.assertFalse(self.get(role, "me")["registries"]["roster"])
            self.assertEqual(self.browsers[role].get(path).status_code, 403)
        preview = self.browsers["chief"].post("/api/v1/iam/effective", json={"roles":["tg-chief"]}).json()
        self.assertEqual(preview["inherited"][permissions.ROSTER_READER], ["tg-chief"])
        group = dict(id="store", name="Сотрудники склада", collections=[], resources=[], operations=[])
        self.admin("group", **group, roles=[permissions.ROSTER_READER])
        self.assertTrue(self.get("store", "me")["registries"]["roster"])
        self.assertEqual(self.get("store", "forms/roster"), self.get("chief", "forms/roster"))
        for other in ("forms/bio/team", "forms/bio/team/"+self.people["sound"], "room-keys", "iam"):
            self.assertEqual(self.browsers["store"].get("/api/v1/"+other).status_code, 403)
        self.admin("group", **group, roles=["tg-stock"])
        self.assertEqual(self.browsers["store"].get(path).status_code, 403)

    def test_demo_group_edit_immediately_limits_logged_in_operator(self):
        self.admin("group", id="store", name="Сотрудники склада", roles=["tg-stock"], collections=[],
                   operations=["stock.return"], resources=["bookings","equipment"])
        info = self.get("store", "me")
        self.assertEqual(info["resources"], ["bookings","equipment"])
        self.assertEqual(set(info["permissions"]) & permissions.STOCK, {"stock.return"})
        self.cmd("store","room.save",{"title":"Склад"},403)
        self.assertEqual(self.browsers["store"].get("/api/v1/movements").status_code,403)

    def test_delegate_only_pending_in_approved_groups(self):
        grants = {"invite":["group-0"], "membership":["group-0","group-1"], "access":["group-0"]}
        params = dict(id="store", name="Сотрудники склада", roles=["tg-stock"], collections=[])
        self.admin("group", **params, delegation=grants)
        current = self.get("store", "me")
        self.assertTrue(current["iam_access"])
        self.assertFalse(current["iam_admin"])
        scoped = self.get("store", "iam")
        self.assertEqual(set(scoped["groups"]), {"group-0","group-1"})
        self.assertEqual(set(scoped["people"]), {"pending1","pending2"})
        self.assertFalse(scoped["events"] or scoped["services"])
        self.assertFalse(iam.delegation(Actor("api","API",{iam.DELEGATE + "invite/group-0"}, channel="api")))

        def post(action, expect, **data):
            revision = self.get("store", "iam")["revision"]
            response = self.browsers["store"].post("/api/v1/iam/commands",
                json={"action":action, "key":uid(), "revision":revision, "data":data})
            self.assertEqual(response.status_code, expect, response.text)

        post("invite", 403, email="one@vk.com", groups=[])
        post("invite", 403, email="one@vk.com", groups=["group-1"])
        post("invite", 202, email="one@vk.com", groups=["group-0"])
        pending = self.get("store","iam")["people"]
        key = next(k for k,p in pending.items() if p["email"]=="one@vk.com")
        self.assertEqual(pending[key]["groups"], ["group-0"])
        self.assertEqual(pending[key]["source"], "Mail.ru")
        post("membership", 403, id=self.people["rookie"], groups=["group-1"])
        post("membership", 403, id=key, groups=["finance"])
        post("membership", 202, id=key, groups=["group-1"])
        post("access", 403, id=key, enabled=False)
        post("membership", 202, id=key, groups=["group-0"])
        post("access", 202, id=key, enabled=False)
        post("access", 403, id=key, enabled=True)
        post("group", 403, **params)
        post("service.save", 403, name="Denied", groups=["store"], enabled=True)
        self.admin("group", 422, id="group-0", name="Звуковая группа", roles=[iam.ADMIN], collections=[])
        self.admin("group", **params, delegation={})
        self.assertEqual(self.browsers["store"].get("/api/v1/iam").status_code, 403)

    def test_invitation_delegation_intersects_each_published_group(self):
        group = {"roles":[]}
        limited = {"roles":[], "delegation":{"invite":["members"]}}
        state = {"desired":{"groups":{"one":limited,"two":group,"members":group}},
                 "published":{"groups":{"one":group,"two":limited,"members":group}}}
        marker = iam.DELEGATE + "invite/members"
        self.assertNotIn(marker, iam.human_grants(state, ["one","two"]))
        state["published"]["groups"]["one"] = limited
        self.assertIn(marker, iam.human_grants(state, ["one","two"]))
        state["desired"]["groups"]["members"] = {"roles":[iam.ADMIN]}
        self.assertNotIn(marker, iam.human_grants(state, ["one","two"]))

    def test_rehearsal_only_and_document_confirmation(self):
        root = self.approve(self.apply_request())
        self.grants("organizer", {"roles":["tg-organizers"], "operations":["request.rehearsal"]})
        self.cmd("organizer","request.change",{"id":root["id"],"title":"Перенос"},403)
        self.cmd("organizer","request.change",{"id":root["id"],"change_type":"rehearsal",
                                              "start":"2031-03-21T10:00:00Z"})
        doc = next(r for r in self.get("chief","documents") if r["project"]==root["id"])
        self.grants("sound",{"roles":["tg-team","tg-verified","tg-sound"],"operations":["document.confirmed"]})
        self.cmd("sound","document.save",{"id":doc["id"],"status":"declined"},403)
        self.cmd("sound","document.save",{"id":doc["id"],"status":"confirmed","text":"Замена"},403)
        self.cmd("sound","document.save",{"id":doc["id"],"status":"confirmed"})

    def test_explicit_group_roles_only_supplement_existing_sections(self):
        initial = self.get("chief", "iam")
        self.admin("groups.create", entries=[
            {"name":"Звук", "roles":["tg-sound"]},
            {"name":"Звук old", "roles":["tg-sound","tg-sound-lead","tg-sound-reply","tg-sound-decide"]},
        ])
        groups = self.get("chief", "iam")["groups"]
        added = {g["name"]: key for key,g in groups.items() if key not in initial["groups"]}
        for suffix in ("", " old"):
            key = added["Звук" + suffix]
            group = groups[key]
            self.admin("group", id=key, name=group["name"], roles=group["roles"],
                       collections=[], people=[self.people["sound"]], operations=group["operations"])
            group = self.get("chief", "iam")["groups"][key]
            basic = {"roles":["tg-team", "tg-verified"], "resources":["requests", "messages", "events"],
                     "operations":[]}
            policy = {"groups":{"base": basic, key: group}}
            grants = permissions.grants({"desired":policy, "published":policy}, policy["groups"])
            user = Actor("member","Member",grants)
            self.assertEqual(user.directions(), {"sound"})
            self.assertEqual(user.directions("replies"), {"sound"} if suffix else set())
            self.assertEqual(user.directions("decisions"), {"sound"} if suffix else set())
            self.assertEqual(user.actions() & permissions.DIRECTIONAL, permissions.DIRECTIONAL if suffix else set())
            self.assertFalse(user.allows_kind("equipment") or user.allows_kind("bookings") or user.chief)
            self.assertNotIn(permissions.LIMIT + "agent.auto", grants)

    def test_registry_permissions_limit_api_chat_and_attachments(self):
        self.grants("sound", {"roles":["tg-team","tg-sound","tg-verified","tg-sound-reply"],
                              "resources":["requests"], "operations":["token.create"]})
        row = self.apply_request()
        self.assertEqual(self.get("sound","requests/"+row["id"])["title"], row["title"])
        for path in ("messages", "tasks", "equipment", "files"):
            self.assertEqual(self.browsers["sound"].get("/api/v1/"+path).status_code,403)
        self.cmd("sound","token.create",{"name":"Read","entities":["equipment"]},403)
        self.cmd("sound","message.reply",{"id":row["id"],"direction":"sound","text":"нет"},403)
        self.assertFalse(self.hook({"chat_join_request":{"from":{"id":int(self.tsv["sound"])},
                                                       "chat":{"id":-1003}}})["accepted"])

    def test_individual_decisions_web_bot_key_and_directions(self):
        self.grants("sound", {"roles":["tg-team","tg-verified","tg-sound","tg-sound-decide"],
                              "operations":["request.clarify","token.create"]},
                             {"roles":["tg-light","tg-light-decide"],"operations":["request.approve"]})
        row = self.apply_request()
        data = {"id":row["id"],"version":row["version"],"decision":"approve"}
        self.cmd("sound", "request.decide", data, 403)
        self.assertFalse(self.button("sound",row)["accepted"])
        self.cmd("sound","message.reply",{"id":row["id"],"direction":"sound","text":"нет"},403)
        key = self.cmd("sound","token.create",{"name":"Bot","entities":["requests"],"operations":["request.decide"]})
        def call(decision):
            return self.browsers["sound"].post("/api/v1/commands/request.decide",
                headers={"Authorization":"Bearer "+key["token"]},json={**data,"decision":decision,"reason":"Время?"})
        self.assertEqual(call("approve").status_code,403)
        self.assertEqual(call("clarify").status_code,200)
        self.grants("sound", {"roles":["tg-team","tg-sound","tg-sound-decide"],"operations":["request.approve"]})
        self.assertEqual(call("approve").status_code,403)

    def test_personal_gear_owner_and_legacy_binding(self):
        item = self.cmd("store","equipment.save",{"title":"Камера","category":"personal","room":"hall","owner_name":"Вера"})
        booking = self.cmd("store","stock.reserve",{"item":item["id"],"start":START,"end":END})
        action = {"id":booking["id"],"version":booking["version"],"status":"confirmed"}
        self.cmd("store","stock.approval",action,403)
        self.cmd("store","stock.consent",action,403)
        self.cmd("store","equipment.save",{"id":item["id"],"owner_id":self.people["service"]},422)
        self.cmd("store","equipment.save",{"id":item["id"],"owner_id":self.people["sound"]})
        self.cmd("store","equipment.save",{"id":item["id"],"owner_id":self.people["chief"]},409)
        self.cmd("sound","stock.consent",action,409)
        view = self.get("sound","bookings/"+booking["id"])
        self.assertTrue(view["my_equipment"])
        self.assertNotIn("shelf",view)
        action["version"] = view["version"]
        agreed = self.cmd("sound","stock.consent",action)
        self.assertEqual(agreed["consent"]["owner"],self.people["sound"])
        self.cmd("sound","stock.consent",action,409)
        self.cmd("store","stock.issue",{"id":booking["id"],"holder":"Техник"})
        self.cmd("sound","stock.consent",{**action,"version":agreed["version"]+1,"status":"pending"},409)

    def test_quick_loan_for_scanned_instance_and_return(self):
        code = self.mic["instances"][1]
        data = {"item":self.mic["id"], "version":self.mic["version"], "instance":code}
        client = self.browsers["sound"]
        url = "/api/v1/commands/stock.take"
        def acquire():
            return client.post(url, json=data, headers={"Idempotency-Key":"scan-one"})
        result = acquire()
        self.assertEqual(result.status_code, 200, result.text)
        loan = result.json()
        self.assertEqual(loan["instances"], [code])
        self.assertEqual((loan["owner"],loan["status"],loan["issued"]), (self.people["sound"],"issued",1))
        self.assertIsNone(loan["end"])
        self.assertEqual((loan["carried"],loan["room"]), (1,""))
        self.assertEqual(acquire().json()["id"], loan["id"])
        item = self.get("sound", "equipment/"+data["item"])
        self.assertEqual((item["available"],item["on_hand"],item["busy_instances"]), (1,1,[code]))
        self.cmd("chief", "stock.take", {**data,"version":item["version"]}, 409)
        self.cmd("chief", "stock.take", {**data,"version":item["version"],"instance":uid()}, 422)
        back = {"id":loan["id"],"version":loan["version"]}
        self.cmd("chief","stock.give_back",back,403)
        self.cmd("sound","stock.give_back",{**back,"room":"hall"},422)
        self.assertEqual(self.cmd("sound","stock.give_back",back)["status"],"returned")
        self.cmd("sound","stock.give_back",back,409)
        self.assertEqual(self.get("sound","equipment/"+data["item"])["on_hand"],2)
        rows = self.get("store","movements?item="+data["item"])
        moves = [row for row in rows if row.get("booking")==loan["id"]]
        self.assertCountEqual([row["action"] for row in moves], ["reserve","issue","return"])
        self.assertTrue(all(row["actor"]==self.people["sound"] for row in moves))
        self.assertTrue(all(row["instances"] == [code] for row in moves))
        later = self.cmd("store","stock.reserve",{"item":item["id"],"instance":code,"start":START,"end":END})
        self.assertEqual(later["instances"], [code])

    def test_quick_loan_requires_human_and_exact_permissions(self):
        data = {"item":self.cable["id"], "version":self.cable["version"], "qty":2.25}
        for role in ("organizer","rookie","service","finance"):
            self.cmd(role,"stock.take",data,403)
        for changes in ({"holder":self.people["chief"]}, {"project":uid()}, {"to_room":"hall"}):
            self.cmd("sound","stock.take",{**data,**changes},422)
        roles = ["tg-team","tg-verified"]
        self.grants("sound", {"roles":roles, "resources":["bookings"]})
        self.cmd("sound","stock.take",data,403)
        self.grants("sound", {"roles":roles, "operations":["stock.take"]})
        loan = self.cmd("sound","stock.take",data)
        self.assertEqual(loan["issued"],2.25)
        self.cmd("sound","stock.issue",{"id":loan["id"]},403)
        back = {"id":loan["id"], "version":loan["version"]}
        self.cmd("sound","stock.give_back",back,403)
        self.grants("sound", {"roles":roles, "operations":["stock.give_back"]})
        self.cmd("sound","stock.give_back",back)
        self.assertEqual(self.get("sound","equipment/"+data["item"])["locations"],self.cable["locations"])

    def test_quick_take_auto_and_manual_owner_workflow(self):
        item = self.cmd("store","equipment.save",{"title":"Штатив", "category":"personal", "room":"hall",
                                                   "owner_id":self.people["chief"]})
        data = {"item":item["id"],"version":item["version"]}
        auto = self.cmd("sound","stock.take",data)
        self.assertTrue(auto["consent"]["by_default"])
        self.cmd("sound","stock.give_back",{"id":auto["id"],"version":auto["version"]})
        latest = self.get("chief","equipment/"+item["id"])
        manual = self.cmd("chief","equipment.autoapprove",{"id":item["id"],"version":latest["version"],"enabled":False})
        data["version"] = manual["version"]
        self.cmd("sound","stock.take",data,409)
        self.assertEqual(len(self.get("store","bookings?item="+item["id"])),1)
        pending = self.cmd("sound","stock.ask",data)
        self.assertEqual(pending["status"],"awaiting")
        self.cmd("sound","stock.take",{"booking":pending["id"],"version":pending["version"]},409)
        self.cmd("sound","stock.withdraw",{"id":pending["id"],"version":pending["version"]})
        again = self.cmd("sound","stock.ask",data)
        approved = self.cmd("chief","stock.consent",{"id":again["id"],"version":again["version"],"status":"confirmed"})
        pickup = {"booking":again["id"],"version":approved["version"]}
        self.cmd("chief","stock.take",pickup,403)
        loan = self.cmd("sound","stock.take",pickup)
        self.assertEqual(loan["status"],"issued")
        self.cmd("sound","stock.withdraw",{"id":loan["id"],"version":loan["version"]},409)
        self.cmd("sound","stock.give_back",{"id":loan["id"],"version":loan["version"]})
        self.assertFalse(self.get("chief","equipment/"+item["id"])["auto_approve"])

    def test_no_quick_take_for_external_approval_or_event_reservation(self):
        for item in self.catalog:
            if item.get("category") in {"urm","venue"}:
                data = {"item":item["id"],"version":item["version"]}
                self.cmd("sound","stock.take",data,409)
                self.cmd("sound","stock.ask",data,409)
        start = datetime.fromisoformat(now()) + timedelta(hours=1)
        data = {"item":self.mic["id"],"version":self.mic["version"]}
        existing = self.cmd("store","stock.reserve",{"item":data["item"],"start":start.isoformat(),
            "end":(start+timedelta(hours=1)).isoformat(),"qty":2})
        self.cmd("store","stock.take",{"booking":existing["id"],"version":existing["version"]},403)
        taken = self.cmd("sound","stock.take",data)
        self.assertIsNone(taken["end"])
        self.cmd("store","stock.issue",{"id":existing["id"]},409)
        with patch("portal.stock.now",return_value=start.isoformat()):
            self.cmd("store","stock.issue",{"id":existing["id"]},409)
            self.cmd("sound","stock.give_back",{"id":taken["id"],"version":taken["version"]})
            current = self.get("sound","equipment/"+data["item"])
            self.cmd("sound","stock.take",{**data,"version":current["version"]},409)
            self.cmd("store","stock.issue",{"id":existing["id"]})

    def test_draft_needs_only_title_and_repeated_lines_are_merged(self):
        draft = self.cmd("organizer", "request.create", {"title":"Встреча"})
        self.assertFalse(draft["room"] or draft["directions"] or draft["start"] or draft["end"])
        key = {"id":draft["id"], "version":draft["version"]}
        self.cmd("organizer", "request.submit", key, 422)
        mic = self.mic["id"]
        edit = self.cmd("organizer","request.edit",{**key, **self.base(equipment=[
            {"item":mic,"note":"Левый"}, {"item":mic,"note":"Правый"}])})
        self.assertEqual(edit["equipment"], [{"item":mic,"qty":2,"note":"Левый\nПравый"}])
        self.cmd("organizer","request.submit", {**key, "version":edit["version"]})

    def test_carried_items_stay_issued_and_can_be_planned_for_later(self):
        item = self.cmd("store","equipment.save",{"title":"Планшет", "room":"store"})
        loan = self.cmd("sound","stock.take",{"item":item["id"],"version":item["version"]})
        future = {"item":item["id"],"start":START, "end":END}
        booking = self.cmd("store","stock.reserve",future)
        self.cmd("store","stock.reserve",future,409)
        with patch("portal.stock.now",return_value=START):
            card = self.get("sound","equipment/"+item["id"])
            self.assertEqual(card["positions"][0]["holder"],self.people["sound"])
            self.assertEqual(card["positions"][0]["room"],"")
            self.assertEqual(card["available"], 0)
            self.cmd("store","stock.issue", {"id":booking["id"]},409)
            self.cmd("sound","stock.give_back",{"id":loan["id"],"version":loan["version"]})
            self.cmd("store","stock.issue",{"id":booking["id"]})

    def test_batch_to_hall_is_atomic_scoped_and_not_a_return(self):
        event = self.approve(self.apply_request(equipment=[]))["event"]
        def take(item, qty):
            return self.cmd("sound","stock.take",{"item":item["id"],"version":item["version"],"qty":qty})
        def ref(loan):
            return {"id":loan["id"], "version":loan["version"]}
        one = take(self.mic,1)
        two = take(self.cable,2.5)
        other = self.cmd("chief","stock.take",{"item":self.mic["id"],"version":self.mic["version"]+1})
        data = {"room":"hall","loans":[ref(one),ref(two)]}
        self.cmd("sound","stock.deliver",{**data,"loans":[ref(one)]},409)
        self.cmd("sound","stock.deliver",{**data,"loans":[ref(one),ref(other)]},409)
        self.cmd("sound","stock.deliver",{**data,"room":"studio","event":event},409)
        self.cmd("sound","stock.deliver",{**data,"room":"missing"},404)
        for b in (one,two):
            self.assertEqual(self.get("sound","bookings/"+b["id"])["carried"],b["qty"])
        with patch("portal.stock.now",return_value=START):
            def send():
                return self.browsers["sound"].post("/api/v1/commands/stock.deliver",json=data,
                    headers={"Idempotency-Key":"hall-scan"})
            self.assertEqual(send().json(),{"id":"hall","count":2})
            self.assertEqual(send().json(),{"id":"hall","count":2})
            self.cmd("sound","stock.deliver",data,409)
        self.assertEqual(self.get("chief","bookings/"+other["id"])["carried"],1)
        self.assertEqual(self.get("sound","equipment/"+self.mic["id"])["on_hand"],0)
        state_url = "events/"+event+"/state"
        self.assertEqual(len(self.get("sound",state_url)["delivered"]),2)
        self.assertNotIn("delivered",self.get("organizer",state_url))
        self.assertEqual(len([m for m in self.get("chief","movements") if m.get("placed_event")==event]),2)
        self.assertFalse(any(m.get("placed_event") for m in self.get("store","movements")))
        placed = self.get("sound","bookings/"+one["id"])
        self.assertEqual((placed["room"],placed["carried"],placed["placed_events"]), ("hall",0,[event]))
        self.cmd("chief","stock.collect",ref(placed),403)
        back = self.cmd("sound","stock.collect",ref(placed))
        self.assertEqual((back["room"],back["carried"]),("",1))
        self.cmd("sound","stock.deliver",{"room":"studio","loans":[ref(back)]})
        second = self.get("sound","bookings/"+two["id"])
        self.assertEqual(second["room"],"hall")
        self.cmd("sound","stock.give_back",ref(second))
        self.assertEqual(self.get("store","equipment/"+self.cable["id"])["locations"],self.cable["locations"])
        self.assertFalse(self.get("sound",state_url)["delivered"])

    def test_delivery_respects_iam_and_staff_partial_movements(self):
        data = {"item":self.cable["id"],"version":self.cable["version"],"qty":2.5}
        loan = self.cmd("sound","stock.take",data)
        move = {"room":"hall","loans":[{"id":loan["id"],"version":loan["version"]}]}
        updated = self.cmd("store","stock.move",{"id":loan["id"],"room":"studio","qty":1})
        self.cmd("sound","stock.deliver",move,409)
        move["loans"][0]["version"] = updated["version"]
        roles = ["tg-team","tg-verified"]
        self.grants("sound", {"roles":roles,"operations":["stock.take"]})
        self.cmd("sound","stock.deliver",move,403)
        self.grants("sound", {"roles":roles,"operations":["stock.deliver"]})
        self.cmd("sound","stock.deliver",move)
        b = self.get("store","bookings/"+loan["id"])
        self.assertEqual(b["held_locations"], {"studio|":1,"hall|":1.5})
        self.cmd("sound","stock.collect",{"id":b["id"],"version":b["version"]},403)
        self.assertEqual(self.browsers["sound"].get("/auth/demo/sound?room=hall").headers["location"],"/#/rooms/hall")
        self.assertEqual(self.browsers["sound"].get("/auth/login?room=//external.invalid").status_code,422)

    def test_reservation_and_custody_of_same_unit_do_not_block_another_unit(self):
        first, second = self.mic["instances"]
        item = self.mic["id"]
        self.cmd("sound", "stock.take", {"item":item, "version":self.mic["version"], "instance":first})
        self.cmd("store", "stock.reserve", {"item":item, "start":START, "end":END, "instance":first})
        with patch("portal.stock.now",return_value=START):
            card = self.get("sound", "equipment/"+item)
            self.assertEqual((card["available"],card["busy_instances"]), (1,[first]))
            self.cmd("sound","stock.take",{"item":item,"version":card["version"],"instance":second})

    def test_volunteer_takes_from_hall_and_returns_all_to_storage(self):
        def ref(row):
            return {"id":row["id"], "version":row["version"]}

        # Both are ordinary members. Neither has the stock operator role.
        self.grants("rookie", {"roles":["tg-team","tg-verified"]})
        event = self.approve(self.apply_request(equipment=[]))["event"]
        original = [self.cmd("sound", "stock.take", {"item":i["id"], "version":i["version"]})
                    for i in (self.mic, self.cable)]
        with patch("portal.stock.now", return_value=START):
            self.cmd("sound","stock.deliver",{"room":"hall","loans":list(map(ref,original))})
        delivered = self.get("sound","events/"+event+"/state")["delivered"]
        self.assertEqual(len(delivered), 2)
        self.assertTrue(all(p["responsible_id"] == self.people["sound"] and p["pickup"] for p in delivered))
        picked = []
        for b in original:
            card = self.get("rookie", "equipment/"+b["item"])
            position = next(p for p in card["positions"] if p["room"] == "hall")
            self.assertEqual(position["responsible_id"], self.people["sound"])
            self.assertEqual(self.browsers["rookie"].get("/api/v1/bookings/"+b["id"]).status_code,404)
            data = dict(position["pickup"])
            if b["instances"]:
                data["instance"] = b["instances"][0]
            self.cmd("rookie","stock.collect",{**data,"holder":self.people["chief"]},422)
            self.cmd("rookie","stock.collect",{**data,"place":"studio|"},409)
            response = self.browsers["rookie"].post("/api/v1/commands/stock.collect",json=data,
                headers={"Idempotency-Key":b["id"]})
            self.assertEqual(response.status_code, 200, response.text)
            loan = response.json()
            self.assertEqual((loan["owner"],loan["carried"],loan["end"]), (self.people["rookie"],1,None))
            self.assertEqual(self.browsers["rookie"].post("/api/v1/commands/stock.collect",json=data,
                headers={"Idempotency-Key":b["id"]}).json()["version"],loan["version"])
            self.cmd("chief","stock.collect",data,409)
            self.cmd("sound","stock.give_back",ref(loan),404)
            picked.append(ref(loan))
        self.assertFalse(self.get("sound","events/"+event+"/state")["delivered"])
        self.assertTrue(self.get("rookie","rooms/store")["warehouse"])
        self.cmd("rookie","stock.give_back",{"room":"hall","loans":picked},409)
        self.cmd("rookie","stock.give_back",{"room":"store","loans":picked[:1]},409)
        self.assertTrue(all(self.get("rookie","bookings/"+p["id"])["carried"] for p in picked))
        batch = {"room":"store","loans":picked}
        self.assertEqual(self.cmd("rookie","stock.give_back",batch)["count"],2)
        self.cmd("rookie","stock.give_back",batch,409)
        for item in (self.mic, self.cable):
            card = self.get("sound","equipment/"+item["id"])
            self.assertEqual((card["locations"],card["available"]),(item["locations"],item["qty"]))
            self.assertEqual(card["responsible_id"], self.people["rookie"])
            self.assertEqual(card["owner_name"], "TeXgroup")
            self.assertTrue(all(p["status"]=="stored" for p in card["positions"]))
            self.assertNotIn("responsible_id",self.get("organizer","equipment/"+item["id"]))
            self.assertNotIn("unit_state",self.get("organizer","equipment/"+item["id"]))
            edited = self.cmd("store","equipment.save",{"id":card["id"],"responsible":"Подмена"})
            self.assertEqual(edited["responsible"],card["responsible"])
            log = self.get("store","movements?item="+item["id"])
            handoff = next(m for m in log if m.get("previous_holder"))
            self.assertEqual((handoff["previous_holder"],handoff["actor"]),
                             (self.people["sound"],self.people["rookie"]))

    def test_one_scanned_serial_transfers_without_other_unit(self):
        first, second = self.mic["instances"]
        ident = self.mic["id"]
        loan = self.cmd("sound","stock.take",{"item":ident,"version":self.mic["version"],"qty":2})
        self.cmd("sound","stock.deliver",{"room":"hall","loans":[{"id":loan["id"],"version":loan["version"]}]})
        placed = self.get("chief","equipment/"+ident)["positions"][0]["pickup"]
        self.cmd("chief","stock.collect",placed,409)
        self.cmd("rookie","stock.collect",{**placed,"instance":second},403)
        taken = self.cmd("chief","stock.collect",{**placed,"instance":second})
        self.assertEqual((taken["instances"],taken["carried"]),([second],1))
        remaining = self.get("sound","bookings/"+loan["id"])
        self.assertEqual((remaining["instances"],remaining["room"],remaining["issued"]),([first],"hall",1))
        warehouse = self.cmd("store","room.save",{"title":"Склад света","warehouse":True})
        batch = {"room":warehouse["id"],"loans":[{"id":taken["id"],"version":taken["version"]}]}
        self.cmd("chief","stock.deliver",batch)
        item = self.get("sound","equipment/"+ident)
        self.assertEqual((item["available"],item["on_hand"]), (1,1))
        by_code = {p["instances"][0]:p for p in item["positions"]}
        self.assertEqual((by_code[first]["room"],by_code[first]["responsible_id"]), ("hall",self.people["sound"]))
        self.assertEqual((by_code[second]["room"],by_code[second]["responsible_id"]), (warehouse["id"],self.people["chief"]))
        pickup = self.cmd("sound","stock.take",{"item":ident,"version":item["version"],"instance":second})
        self.assertEqual(pickup["pickup_place"],warehouse["id"]+"|")

    def test_collecting_a_personal_item_keeps_the_owner_and_respects_return_permission(self):
        item = self.cmd("store","equipment.save",{"title":"Рекордер","category":"personal",
            "room":"store","owner_id":self.people["chief"]})
        loan = self.cmd("sound","stock.take",{"item":item["id"],"version":item["version"]})
        self.cmd("sound","stock.deliver",{"room":"hall","loans":[{"id":loan["id"],"version":loan["version"]}]})
        current = self.get("chief","equipment/"+item["id"])
        self.cmd("chief","equipment.autoapprove",{"id":item["id"],"version":current["version"],"enabled":False})
        roles = ["tg-team","tg-verified"]
        self.grants("rookie", {"roles":roles,"operations":["stock.collect","stock.deliver"]})
        data = self.get("rookie","equipment/"+item["id"])["positions"][0]["pickup"]
        taken = self.cmd("rookie","stock.collect",{**data,"instance":item["instances"][0]})
        batch = {"room":"store","loans":[{"id":taken["id"],"version":taken["version"]}]}
        self.cmd("rookie","stock.deliver",batch,403)
        self.cmd("rookie","stock.give_back",batch,403)
        self.grants("rookie", {"roles":roles,"operations":["stock.give_back"]})
        self.cmd("rookie","stock.give_back",batch)
        card = self.get("chief","equipment/"+item["id"])
        self.assertEqual((card["owner_id"],card["responsible_id"]), (self.people["chief"],self.people["rookie"]))
        self.assertFalse(card["auto_approve"])
        self.cmd("sound","stock.take",{"item":item["id"],"version":card["version"]},409)

    def test_partial_collection_and_return_only_touch_carried_quantity(self):
        item = self.cable
        booking = self.cmd("sound","stock.take",{"item":item["id"],"version":item["version"],"qty":4})
        moved = self.cmd("store","stock.move",{"id":booking["id"],"room":"hall","qty":2.5})
        card = self.get("chief","equipment/"+item["id"])
        position = next(p for p in card["positions"] if p["room"] == "hall")
        self.assertEqual(position["responsible_id"], self.people["store"])
        self.cmd("chief","stock.collect",{**position["pickup"],"qty":3},409)
        self.cmd("chief","stock.collect",{**position["pickup"],"place":"|"},409)
        self.cmd("chief","stock.collect",{**position["pickup"],"qty":1.25})
        stale = {"id":moved["id"],"version":moved["version"]}
        self.cmd("sound","stock.give_back",{"room":"store","loans":[stale]},409)
        current = self.get("sound","bookings/"+moved["id"])
        self.cmd("sound","stock.give_back",{"room":"store","loans":[{**stale,"version":current["version"]}]})
        card = self.get("chief","equipment/"+item["id"])
        self.assertEqual(card["on_hand"],item["qty"]-2.5)
        self.assertEqual({p["status"]:p["qty"] for p in card["positions"] if p["status"]!="stored"},
                         {"carried":1.25,"issued":1.25})

    def test_competing_hall_pickups_choose_one_responsible_person(self):
        loan = self.cmd("sound","stock.take",{"item":self.mic["id"],"version":self.mic["version"]})
        self.cmd("sound","stock.deliver",{"room":"hall","loans":[{"id":loan["id"],"version":loan["version"]}]})
        card = self.get("store","equipment/"+self.mic["id"])
        pickup = next(p["pickup"] for p in card["positions"] if p.get("pickup"))
        def scan(role):
            response = self.browsers[role].post("/api/v1/commands/stock.collect",
                json={**pickup,"instance":loan["instances"][0]})
            return role, response.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(scan, ["store","chief"]))
        self.assertCountEqual(results.values(), [200,409])
        winner = next(role for role,status in results.items() if status==200)
        latest = self.get("sound","equipment/"+self.mic["id"])
        self.assertEqual(latest["responsible_id"], self.people[winner])
        self.assertEqual(latest["on_hand"],1)

    def test_concurrent_room_scans_choose_only_one_destination(self):
        rows = [self.cmd("sound","stock.take",{"item":item["id"],"version":item["version"]})
                for item in (self.mic,self.cable)]
        snapshot = [{"id":b["id"],"version":b["version"]} for b in rows]
        def move(room):
            result = self.browsers["sound"].post("/api/v1/commands/stock.deliver",
                json={"loans":snapshot,"room":room},headers={"Idempotency-Key":room})
            return room,result.status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = dict(pool.map(move, ["hall","studio"]))
        self.assertCountEqual(results.values(), [200,409])
        winner = next(room for room in results if results[room] == 200)
        for row in rows:
            placed = self.get("sound","bookings/"+row["id"])
            self.assertEqual((placed["room"],placed["carried"]), (winner,0))

    def test_competing_phone_scans(self):
        item = self.cmd("store","equipment.save",{"title":"Переходник", "room":"store"})
        data = {"item":item["id"],"version":item["version"],"instance":item["instances"][0]}
        def scan(role):
            return self.browsers[role].post("/api/v1/commands/stock.take",json=data).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(scan, ["chief","sound"])), [200,409])
        self.assertEqual(len(self.get("store","bookings?item="+item["id"])),1)

    def test_equipment_lookup_respects_visibility_and_login_route(self):
        item = self.cmd("store","equipment.save",{"title":"Съёмочный комплект", "room":"store","shelf":"Г-19",
            "inventory":"AV-00123","visible":True})
        for term in ("КОМПЛ съемо", "AV-00123", "Аппаратная Г-19", item["instances"][0]):
            results = self.get("sound","equipment?q="+quote(term))
            self.assertEqual([row["id"] for row in results],[item["id"]])
        for term in ("AV-00123","Аппаратная",item["instances"][0]):
            self.assertFalse(self.get("organizer","equipment?q="+quote(term)))
        visible = self.get("organizer","equipment/"+item["id"])
        self.assertFalse({"inventory","instances","busy_instances","shelf"} & visible.keys())
        tag = item["id"] + "/" + item["instances"][0]
        client = self.browsers["sound"]
        self.assertEqual(client.get("/auth/demo/sound?equipment="+tag).headers["location"], "/#/equipment/"+tag)
        self.assertEqual(client.get("/auth/login?equipment=https://elsewhere.invalid").status_code,422)
        self.assertIn("camera=(self)",client.get("/").headers["permissions-policy"])

    def test_organization_ownership_keeps_the_issue_policy(self):
        fields = {"title":"Проектор", "room":"hall", "owner_type":"texgroup", "responsible":"Вера"}
        self.cmd("store","equipment.save",{**fields, "category":"personal"},422)
        for category in ("free", "dean"):
            item = self.cmd("store","equipment.save",{**fields, "category":category})
            self.assertEqual((item["owner_name"], item["owner_id"]), ("TeXgroup", ""))
            self.assertEqual(item["responsible"], "Вера")
            self.cmd("store","equipment.autoapprove",{"id":item["id"],"version":item["version"],"enabled":True},403)
            booking = self.cmd("store","stock.reserve",{"item":item["id"],"start":START,"end":END})
            self.assertEqual(booking["status"], "reserved")
            self.cmd("store","stock.issue",{"id":booking["id"]})
        external = self.cmd("store","equipment.save",{"title":"Свет","room":"hall","owner_name":"СК"})
        self.assertEqual((external["owner_type"], external["owner_name"]), ("other", "СК"))

    def test_only_owner_can_change_defaults_and_only_for_future_bookings(self):
        item = self.cmd("store","equipment.save",{"title":"Камера","category":"personal","qty":4,
                        "room":"hall","visible":True,"owner_id":self.people["organizer"]})
        self.assertTrue(item["auto_approve"])
        disable = {"id":item["id"], "version":item["version"], "enabled":False}
        self.cmd("store","equipment.autoapprove",disable,403)
        item = self.cmd("organizer","equipment.autoapprove",disable)
        self.assertFalse(item["auto_approve"])
        request = {"item":item["id"], "start":START, "end":END}
        pending = self.cmd("store","stock.reserve",request)
        enable = {"id":item["id"], "version":item["version"], "enabled":True}
        self.cmd("store","equipment.save",{"id":item["id"],"auto_approve":True},403)
        self.cmd("store","equipment.autoapprove",enable,403)
        self.cmd("other","equipment.autoapprove",enable,403)
        self.cmd("organizer","equipment.autoapprove",{**enable,"enabled":"false"},422)
        grant = self.cmd("organizer","equipment.autoapprove",enable)
        self.assertTrue(grant["my_equipment"] and grant["auto_approve"])
        self.assertNotIn("owner_id", grant)
        self.assertNotIn("auto_approval", grant)
        self.cmd("organizer","equipment.autoapprove",enable,409)
        self.assertEqual(self.get("store","bookings/"+pending["id"])["approval"],"pending")
        self.cmd("organizer","stock.consent",{"id":pending["id"],"version":pending["version"],"status":"confirmed"})
        automatic = self.cmd("store","stock.reserve",request)
        self.assertTrue(automatic["consent"]["automatic"])
        self.assertEqual(automatic["status"], "reserved")
        self.assertEqual(automatic["issued"], 0)
        loan = self.cmd("store","stock.reserve",request)
        self.cmd("store","stock.issue",{"id":loan["id"]})
        current = self.get("organizer","equipment/"+item["id"])
        off = self.cmd("organizer","equipment.autoapprove",{"id":item["id"],"version":current["version"],"enabled":False})
        self.assertFalse(off["auto_approve"])
        self.assertEqual(self.get("store","bookings/"+pending["id"])["approval"],"confirmed")
        self.assertEqual(self.get("store","bookings/"+automatic["id"])["status"],"awaiting")
        self.cmd("store","stock.issue",{"id":automatic["id"]},409)
        self.cmd("store","stock.return",{"id":loan["id"]})
        self.assertEqual(self.cmd("store","stock.reserve",request)["status"], "awaiting")

    def test_explicit_withdrawal_and_revoked_iam_rights_block_auto_issue(self):
        item = self.cmd("store","equipment.save",{"title":"Линза","room":"hall","category":"personal",
                        "owner_id":self.people["sound"],"qty":3})
        item = self.cmd("sound","equipment.autoapprove",{"id":item["id"],"version":item["version"],"enabled":False})
        data = {"id":item["id"],"version":item["version"],"enabled":True}
        self.grants("sound", {"roles":["tg-team"], "operations":["stock.consent"]})
        self.cmd("sound","equipment.autoapprove",data,403)
        self.grants("sound", {"roles":["tg-team"], "operations":["equipment.autoapprove"]})
        self.cmd("sound","equipment.autoapprove",data,403)
        self.grants("sound", {"roles":["tg-team"]})
        self.cmd("sound","equipment.autoapprove",data)
        request = {"item":item["id"],"start":START,"end":END}
        held = self.cmd("store","stock.reserve",request)
        self.cmd("sound","stock.consent",{"id":held["id"],"version":held["version"],"status":"pending"})
        self.cmd("store","stock.issue",{"id":held["id"]},409)
        auto = self.cmd("store","stock.reserve",request)
        self.assertEqual(auto["status"], "reserved")
        self.grants("sound", {"roles":["tg-team"], "operations":["stock.consent"]})
        self.cmd("store","stock.issue",{"id":auto["id"]},409)
        self.assertEqual(self.cmd("store","stock.reserve",request)["status"], "awaiting")

    def test_auto_approval_follows_event_and_can_be_cancelled_in_archive(self):
        item = self.cmd("store","equipment.save",{"title":"Монитор","category":"personal","room":"hall",
                        "owner_id":self.people["sound"],"visible":True})
        current = self.get("sound", "equipment/" + item["id"])
        self.assertTrue(current["auto_approve"])
        root = self.approve(self.apply_request(equipment=[{"item":item["id"]}]))
        url = "bookings?project="+root["id"]
        self.assertTrue(self.get("store",url)[0]["consent"]["automatic"])
        change = self.cmd("organizer","request.change",{"id":root["id"], "title":"Концерт"})
        self.approve(change)
        self.assertTrue(self.get("store",url)[0]["consent"]["automatic"])
        self.cmd("chief","event.archive",{"id":root["event"]})
        self.cmd("sound","equipment.autoapprove",{"id":item["id"],"version":current["version"],"enabled":False})
        self.cmd("chief","event.restore",{"id":root["event"]})
        restored = self.get("store",url)[0]
        self.assertEqual(restored["status"], "awaiting")
        self.assertIsNone(restored["consent"])

    def test_auto_approval_is_bound_to_one_item_and_owner(self):
        fields = {"title":"Пульт","category":"personal","room":"hall","owner_id":self.people["sound"]}
        first = self.cmd("store","equipment.save",fields)
        second = self.cmd("store","equipment.save",fields)
        enabled = self.get("sound", "equipment/" + first["id"])
        self.assertTrue(enabled["auto_approve"])
        self.cmd("sound","equipment.autoapprove",{"id":second["id"],"version":second["version"],"enabled":False})
        self.assertFalse(self.get("sound","equipment/"+second["id"])["auto_approve"])
        kept = self.cmd("store","equipment.save",{"id":first["id"], "shelf":"2", "title":"Пульт для света", "version":enabled["version"]})
        self.assertTrue(kept["auto_approve"])
        changed = self.cmd("store","equipment.save",{"id":first["id"],"owner_id":self.people["rookie"]})
        self.assertFalse(changed["auto_approve"])
        self.cmd("sound","equipment.autoapprove",{"id":first["id"],"version":changed["version"],"enabled":True},403)
        self.assertTrue(self.get("rookie","equipment/"+first["id"])["my_equipment"])
        self.assertEqual(self.cmd("store","stock.reserve",{"item":first["id"],"start":START,"end":END})["status"],"awaiting")

    def test_rescheduling_cannot_undo_owner_hold(self):
        item = self.cmd("store","equipment.save",{"title":"Петличка","category":"personal","room":"hall",
                        "owner_id":self.people["sound"],"visible":True})
        self.assertTrue(item["auto_approve"])
        root = self.approve(self.apply_request(equipment=[{"item":item["id"]}]))
        url = "bookings?project="+root["id"]
        booking = self.get("sound",url)[0]
        self.cmd("sound","stock.consent",{"id":booking["id"],"version":booking["version"],"status":"pending"})
        change = self.cmd("organizer","request.change",{"id":root["id"],"start":"2031-04-08T15:00:00Z"})
        self.approve(change)
        active = [b for b in self.get("store",url) if b["status"] != "cancelled"]
        self.assertEqual([b["status"] for b in active], ["awaiting"])
        self.cmd("store","stock.issue",{"id":active[0]["id"]},409)

    def test_readers_and_private_owner_projection(self):
        owner = self.people["sound"]
        readers = {p["id"] for p in self.get("organizer","people/readers")}
        self.assertIn(owner,readers)
        self.assertNotIn(self.people["other"],readers)
        self.assertNotIn(self.people["service"],readers)
        item = self.cmd("store","equipment.save",{"title":"Камера","category":"personal","room":"hall",
                                                   "visible":True,"owner_id":owner})
        request = self.apply_request(readers=[self.people["chief"]], equipment=[{"item":item["id"], "note":"Закрыто"}])
        self.approve(request)
        booking = next(r for r in self.get("sound","bookings") if r["item"] == item["id"])
        for k in ("note","project","directions","request_id"):
            self.assertNotIn(k, booking)
        self.assertEqual(self.get("sound","bookings?project="+request["id"]), [])
        self.assertEqual(self.browsers["sound"].get("/api/v1/requests/"+request["id"]).status_code,404)
        decision = self.cmd("sound","stock.consent",{"id":booking["id"],"version":booking["version"],"status":"unavailable"})
        self.assertEqual(decision["status"],"cancelled")
        self.assertNotIn("project",decision)

    def test_shared_rooms_and_private_join_delivery(self):
        settings = cfg().model_dump()
        settings["telegram"]["routes"]["light"] = -1003
        with self.assertRaises(ValidationError):
            Config.model_validate(settings)
        for name in ("members","leads"):
            settings["directions"]["light"][name] = settings["directions"]["sound"][name]
        Config.model_validate(settings)
        self.drain()  # Clear notifications from the demo seed before tracking invites.
        tgid = int(self.tsv["sound"])
        chat = {"message":{"chat":{"type":"private","id":tgid},"from":{"id":tgid},"text":"/join"}}
        self.assertEqual(self.hook(chat)["chats"],2)
        calls = []
        def tg(method, args):
            calls.append((method,args))
            return {"invite_link":"https://t.me/+example","creates_join_request":True}
        with patch.object(delivery,"tg",side_effect=tg):
            self.drain()
            self.assertEqual({v["chat_id"] for m,v in calls if m=="createChatInviteLink"},{"-1001","-1003"})
            self.assertTrue(all(v["creates_join_request"] for m,v in calls if m=="createChatInviteLink"))
            self.assertTrue(all(v["chat_id"]==str(tgid) for m,v in calls if m=="sendMessage"))
            self.hook(chat)
            self.grants("sound", {"roles":["tg-organizers"]})
            calls.clear()
            self.drain()
            self.assertFalse(calls)

    def test_source_hooks_and_revoked_queue(self):
        action = {"id":"lab","operations":["source.sync","hook.sync"]}
        self.cmd("integrator","source.save",action)
        self.cmd("integrator","source.test",{"id":"lab"},403)
        def hook(obj):
            data, ts, ident = pack(obj).encode(), str(epoch()), uid()
            return self.browsers["integrator"].post("/hooks/sources/lab",content=data,
                headers={"X-Timestamp":ts,"X-Delivery-Id":ident,
                         "X-Signature":sources.signature("test-secret-32-local",ts,ident,data)})
        self.assertEqual(hook({"action":"import","batch":{"records":[]}}).status_code,403)
        self.assertEqual(hook({"action":"sync"}).status_code,200)
        self.cmd("integrator","source.sync",{"id":"lab"})
        cfg().sources["lab"].operations = ["source.sync"]
        self.cmd("integrator","source.save",action,403)
        self.grants("integrator",{"roles":["tg-integrations"],"operations":[]})
        with patch.object(sources,"load_batch") as fetch:
            self.drain()
            fetch.assert_not_called()
        with transaction() as s:
            rows=s.rows("SELECT status FROM outbox WHERE kind='source.sync'")
            self.assertEqual([r["status"] for r in rows],["failed","failed"])

    def test_independent_service_keys_have_no_privileged_session(self):
        self.admin("group", name="Приёмка", roles=["tg-stock","tg-team","tg-sound","tg-verified","tg-sound-decide",iam.ADMIN],
                   operations=["room.save","request.approve"], collections=[])
        group = next(k for k,v in self.get("chief","iam")["groups"].items() if v["name"]=="Приёмка")
        ident = self.admin("service.save", name="Bridge", groups=[group], enabled=True)["service_id"]
        issue = dict(id=ident, version=1, name="Adapter", entities=["rooms"])
        self.admin("service.key",403,**issue,operations=["equipment.save"])
        self.admin("service.key",403,**issue,operations=["request.decide"])
        issued = self.admin("service.key", **issue, operations=["room.save"])
        token = issued["token"]
        self.admin("service.key",409,**issue)
        client=self.browsers["other"]
        headers={"Authorization":"Bearer "+token}
        path="/api/v1/commands/room.save"
        self.assertEqual(client.post(path,headers=headers,json={"title":"Зал"}).status_code,200)
        self.assertEqual(client.get("/api/v1/iam",headers=headers).status_code,403)
        self.assertEqual(client.get("/api/v1/equipment",headers=headers).status_code,403)
        self.assertNotIn(token,json.dumps(self.get("chief","iam")))
        with transaction() as s:
            session=identity.session(s,ident)
            for table in ("audit", "iam_events", "tokens"):
                self.assertNotIn(token,pack(s.rows("SELECT * FROM "+table)))
        self.assertEqual(client.get("/api/v1/me",headers={"Cookie":"portal_session="+session}).status_code,403)
        self.admin("group",id=group,name="Приёмка",roles=["tg-stock"],operations=[],collections=[])
        self.assertEqual(client.post(path,headers=headers,json={"title":"Зал"}).status_code,403)
        self.admin("service.revoke", id=ident, version=2, token_id=issued["id"])
        self.assertEqual(client.get("/api/v1/me",headers=headers).status_code,401)
        other=self.admin("service.key",**{**issue,"version":3},operations=[])
        self.admin("service.save",id=ident,version=4,name="Bridge",groups=[group],enabled=False)
        self.assertEqual(client.get("/api/v1/me",headers={"Authorization":"Bearer "+other["token"]}).status_code,401)
