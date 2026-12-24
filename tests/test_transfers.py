import io
from docx import Document

from portal.config import cfg
from portal.db import transaction
from portal.upgrade import internal_loans
from tests.test_portal import PortalFixture, START, END


class Transfers(PortalFixture):
    def setUp(self):
        super().setUp()
        self.cmd("store", "room.save", {"id":"store", "title":"102", "building":"ФФ"})
        self.cmd("store", "room.save", {"id":"hall", "title":"205", "building":"фф", "visible":True})
        self.other = self.cmd("store", "room.save", {"title":"Зал", "building":"НИИФ"})["id"]
        self.item = self.cmd("store", "equipment.save", {
            "room":"store", "category":"dean", "inventory":"фз0001", "title":"Пульт", "visible":True})

    def take(self, actor="sound"):
        return self.cmd(actor, "stock.take", {"item":self.item["id"], "version":self.item["version"],
                                              "instance":self.item["instances"][0]})

    def transfer(self, actor, booking, room):
        data = {"room":room, "loans":[{"id":booking["id"], "version":booking["version"]}]}
        return self.cmd(actor, "stock.deliver", data)

    def draft(self, actor, refs, target="", status=200):
        r = self.browsers[actor].post("/api/v1/stock/order-draft", json={"refs":refs, "target":target})
        self.assertEqual(r.status_code, status, r.text if r.status_code != 200 else "")
        if status == 200:
            return Document(io.BytesIO(r.content)).tables[0].rows[1].cells

    def test_rooms_and_internal_use(self):
        self.assertEqual(self.get("store", "buildings"), ["НИИФ", "ФФ"])
        self.assertEqual(self.browsers["rookie"].post("/api/v1/buildings", json={"title":"X"}).status_code, 403)
        room = self.cmd("store", "room.save", {"id":"hall", "title":"Новая 205"})
        self.assertEqual(room["building"], "ФФ")
        b = self.take()
        self.assertEqual((b["status"], b["end"], b["order_origins"]), ("issued", None, ["store"]))
        self.draft("sound", [b["id"]], "hall", 409)
        self.assertNotIn("order_moves", self.transfer("sound", b, "hall"))
        self.assertNotIn("order_moves", self.cmd("sound", "stock.give_back", {
            "id":b["id"], "version":self.get("sound", "bookings/" + b["id"])["version"]}))

    def test_qr_handoff_return_skips_order_only_for_storage_room(self):
        b = self.take()
        draft = self.draft("sound", [b["id"]], self.other)
        self.assertEqual(draft[1].text, "фз0001")
        self.assertIn("ФФ · 102 → НИИФ", draft[3].text)
        result = self.transfer("sound", b, self.other)
        self.assertEqual(len(result["order_moves"]), 1)
        self.draft("sound", result["order_moves"])
        self.draft("rookie", result["order_moves"], status=403)
        item = self.get("chief", "equipment/" + self.item["id"])
        pickup = next(p["pickup"] for p in item["positions"] if "pickup" in p)
        loan = self.cmd("chief", "stock.collect", {**pickup, "instance":item["instances"][0]})
        self.assertEqual(loan["order_origins"], [self.other])
        self.assertEqual(loan["order_returns"], ["store"])
        self.assertEqual(item["room"], "store")
        self.draft("chief", [loan["id"]], "store", 409)
        self.assertIn("НИИФ · Зал → ФФ · 205", self.draft("chief", [loan["id"]], "hall")[3].text)
        result = self.transfer("chief", loan, "store")
        self.assertNotIn("order_moves", result)
        fresh = self.get("chief", "equipment/" + self.item["id"])
        self.assertEqual(fresh["responsible_id"], self.people["chief"])

    def test_author_template_uses_live_crossing(self):
        booking = self.take()
        client = self.browsers["sound"]
        actor = {"X-Portal-Actor":self.people["sound"]}
        template = client.post("/api/v1/forms/outline",headers=actor,json={
            "title":"Приказ", "body":"Вещь | Номер | Количество | Перенос\n{{ row.title }} | {{ row.inventory }} | {{ row.qty }} | {{ row.route }}"})
        self.assertEqual(template.status_code,200,template.text)
        data = {"refs":[booking["id"]], "target":self.other}
        draft = client.post("/api/v1/forms/transfer",headers=actor,json=data)
        self.assertEqual(draft.status_code,200,draft.text)
        self.assertEqual(draft.json()["templates"][0]["id"],template.json()["id"])
        self.assertEqual(draft.json()["rows"][0]["inventory"],"фз0001")
        self.assertIn("ФФ · 102 → НИИФ",draft.json()["rows"][0]["route"])
        self.assertEqual(client.post("/api/v1/forms/transfer",headers=actor,json={**data,"target":"hall"}).status_code,409)

    def test_manual_move_and_legacy_booking(self):
        b = self.cmd("store", "stock.reserve", {"item":self.item["id"], "start":START, "end":END})
        with transaction() as s:
            s.update(s.get(b["id"]), policy="dean", status="awaiting", approval="pending", document_state="declined")
            internal_loans(s)
        b = self.get("store", "bookings/" + b["id"])
        self.assertEqual((b["approval"], b["status"]), ("confirmed", "reserved"))
        issued = self.cmd("store", "stock.issue", {"id":b["id"], "to_room":"hall"})
        self.assertNotIn("order_moves", issued)
        moved = self.cmd("store", "stock.move", {"id":b["id"], "room":self.other})
        self.assertIn("ФФ · 205 → НИИФ", self.draft("store", moved["order_moves"])[3].text)
        returned = self.cmd("store", "stock.return", {"id":b["id"], "room":"store", "shelf":"Верхняя"})
        self.assertNotIn("order_moves", returned)

    def test_return_to_alternate_storage_for_manual_and_self_service(self):
        # Put the item in another building, while keeping its permanent room.
        b = self.cmd("store", "stock.reserve", {"item":self.item["id"], "start":START, "end":END})
        self.cmd("store", "stock.issue", {"id":b["id"]})
        self.assertIn("order_moves", self.cmd("store", "stock.return", {"id":b["id"], "room":self.other}))
        b = self.cmd("store", "stock.reserve", {"item":self.item["id"], "start":START, "end":END})
        out = self.cmd("store", "stock.issue", {"id":b["id"], "room":self.other, "to_room":"hall"})
        self.assertIn("order_moves", out)
        back = self.cmd("store", "stock.return", {"id":b["id"], "room":self.other})
        self.assertNotIn("order_moves", back)
        item = self.get("chief", "equipment/" + self.item["id"])
        self.assertEqual(item["room"], "store")
        b = self.cmd("chief", "stock.take", {"item":item["id"], "version":item["version"],
                                               "instance":item["instances"][0]})
        self.assertEqual(set(b["order_returns"]), {"store", self.other})
        self.transfer("chief", b, "hall")
        fresh = self.get("chief", "bookings/" + b["id"])
        result = self.cmd("chief", "stock.give_back", {"id":fresh["id"], "version":fresh["version"]})
        self.assertNotIn("order_moves", result)

    def test_event_in_home_room_after_external_storage(self):
        item = self.cmd("store", "equipment.save", {
            "room":"hall", "category":"dean", "inventory":"фз0002", "title":"Камера", "visible":True})
        loan = self.cmd("store", "stock.reserve", {"item":item["id"], "start":START, "end":END})
        self.cmd("store", "stock.issue", {"id":loan["id"]})
        away = self.cmd("store", "stock.return", {"id":loan["id"], "room":self.other})
        self.assertIn("order_moves", away)
        req = self.apply_request(equipment=[{"item":item["id"], "qty":1}])
        self.approve(req)
        self.assertEqual(self.get("chief", "documents?project=" + req["id"]), [])

    def test_event_documents_only_for_different_buildings(self):
        req = self.apply_request(equipment=[{"item":self.item["id"], "qty":1}])
        self.approve(req)
        self.assertEqual(self.get("chief", "documents?project=" + req["id"]), [])

    def test_cross_building_event_draft_is_advisory(self):
        self.cmd("store", "room.save", {"id":"hall", "title":"Зал", "building":"НИИФ", "visible":True})
        req = self.apply_request(equipment=[{"item":self.item["id"], "qty":1}])
        self.approve(req)
        docs = self.get("chief", "documents?project=" + req["id"])
        draft = next(d for d in docs if d["template"] == "order")
        self.cmd("chief", "document.save", {"id":draft["id"], "status":"declined"})
        booking = self.get("store", "bookings?project=" + req["id"])[0]
        self.assertEqual(booking["status"], "reserved")
        self.cmd("store", "stock.issue", {"id":booking["id"]})

    def test_legacy_yaml_and_partial_transfers(self):
        old = cfg().model_dump()
        old["categories"]["dean"] = {"name":"Вынос по приказу", "approval":"dean"}
        self.assertEqual(type(cfg()).model_validate(old).categories["dean"].approval, "none")
        batch = self.cmd("store", "equipment.save", {
            "room":"store", "category":"dean", "tracking":"bulk", "qty":5, "title":"Кабели"})
        b = self.cmd("chief", "stock.take", {"item":batch["id"], "version":batch["version"], "qty":5})
        split = self.cmd("chief", "stock.move", {"id":b["id"], "room":self.other, "qty":2})
        self.assertEqual(self.draft("chief", split["order_moves"])[2].text, "2 шт.")
        picked = self.cmd("chief", "stock.collect", {"id":split["id"], "version":split["version"]})
        self.assertEqual(set(picked["order_origins"]), {"store", self.other})
        self.assertEqual(self.draft("chief", [picked["id"]], "hall")[2].text, "2 шт.")
        result = self.transfer("chief", picked, "hall")
        self.assertEqual(self.draft("chief", result["order_moves"])[2].text, "2 шт.")

    def test_home_return_mixed_with_outward_delivery(self):
        first = self.take()
        self.transfer("sound", first, self.other)
        item = self.get("chief", "equipment/" + self.item["id"])
        pickup = next(p["pickup"] for p in item["positions"] if "pickup" in p)
        home = self.cmd("chief", "stock.collect", {**pickup, "instance":item["instances"][0]})
        second = self.cmd("store", "equipment.save", {
            "room":self.other, "category":"dean", "inventory":"фз0002", "title":"Свет", "visible":True})
        out = self.cmd("chief", "stock.take", {"item":second["id"], "version":second["version"],
                                                "instance":second["instances"][0]})
        self.assertEqual(self.draft("chief", [home["id"], out["id"]], "store")[1].text, "фз0002")
        result = self.cmd("chief", "stock.deliver", {"room":"store",
            "loans":[{"id":b["id"], "version":b["version"]} for b in (home, out)]})
        self.assertEqual(result["count"], 2)
        self.assertEqual(len(result["order_moves"]), 1)
        self.assertEqual(self.draft("chief", result["order_moves"])[1].text, "фз0002")

    def test_mixed_bag_includes_only_marked_items(self):
        b = self.take()
        self.cmd("sound", "stock.take", {"item":self.mic["id"], "version":self.mic["version"]})
        rows = [b for b in self.get("sound","bookings") if b.get("carried")]
        result = self.cmd("sound", "stock.deliver", {"room":self.other,
            "loans":[{"id":loan["id"], "version":loan["version"]} for loan in rows]})
        self.assertEqual(result["count"], 2)
        self.assertEqual(len(result["order_moves"]), 1)
        self.assertEqual(self.draft("sound", result["order_moves"])[1].text, "фз0001")
