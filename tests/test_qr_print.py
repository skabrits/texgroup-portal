import json
import os
import re
import struct
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from portal.db import Problem, migrate, pack, transaction
from portal.qr_bridge import Bambuddy
from portal.qr_models import Plate, Tag, layout, stl
from portal.qr_print import ROOT
from portal.wiki import save_snapshot
from tests.test_portal import PortalFixture


class PrintTests(PortalFixture):
    def setUp(self):
        super().setUp()
        os.environ["BAMBUDDY_URL"] = "https://bb.texgroup.duckdns.org"
        self.client = self.browsers["store"]
        self.item = self.mic["id"]
        self.instance = self.mic["instances"][0]
        self.spec = {"tags": [{"item": self.item, "instance": self.instance, "mount":"eye", "copies":2}]}

    def grant(self, enabled=True):
        with transaction() as s:
            key = self.people["store"]
            groups = json.loads(s.one("SELECT groups_json FROM principals WHERE id=?", (key,))["groups_json"])
            groups = set(groups) | {"portal:app:bambuddy"}
            if enabled:
                groups.add("portal:app:bambuddy:qr-print")
            else:
                groups.discard("portal:app:bambuddy:qr-print")
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(sorted(groups)), key))

    def preview(self):
        response = self.client.post(ROOT + "/preview", json=self.spec)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_read_and_create_permissions_and_aliases(self):
        self.assertEqual(self.browsers["sound"].post(ROOT + "/preview", json=self.spec).status_code,403)
        data = self.preview()
        self.assertNotIn("token", data)
        code = data["labels"][0]["code"]
        self.assertEqual(len(data["models"][0]["rows"]),21)
        self.assertEqual(len(data["bed"]["positions"]),2)
        self.spec["link"] = True
        linked = self.preview()
        self.assertEqual(code,linked["labels"][0]["code"])
        self.assertGreater(len(linked["models"][0]["rows"]),21)
        self.assertEqual(self.client.get("/Q/" + code).headers["location"],
                         "/#/equipment/" + self.item + "/" + self.instance)
        self.assertEqual(self.client.get(ROOT + "/resolve/" + code).json(),
                         {"item":self.item, "instance":self.instance})
        with transaction() as s:
            s.update(s.get(self.item),visible=False)
        self.assertEqual(self.browsers["organizer"].get(ROOT + "/resolve/" + code).status_code,404)
        binary = self.client.post(ROOT + "/stl", json=self.spec)
        self.assertEqual(binary.headers["content-type"],"model/stl")
        self.assertEqual(binary.content[:11], b"TeXgroup QR")
        self.spec["tags"][0]["instance"] = "a"*20
        self.assertEqual(self.client.post(ROOT + "/preview", json=self.spec).status_code,409)

    def test_same_approval_sent_once_even_on_concurrent_replay(self):
        self.grant()
        self.assertTrue(self.get("store","me")["qr_print"])
        profile = {"revision":"test", "printer":"Workshop"}
        calls = []

        def bridge(path, **options):
            if path == "/profile":
                return profile
            calls.append(path)
            self.assertEqual(options["headers"]["X-QR-Profile"],"test")
            return {"status":"slicing","run_id":501,"file_id":73}

        with patch("portal.qr_print.bridge", side_effect=bridge):
            approval = {"token":self.preview()["token"], "autostart":True}
            self.assertEqual(self.client.post(ROOT + "/jobs",json={**approval,"autostart":False}).status_code,422)
            self.assertEqual(self.client.post(ROOT + "/jobs",json={**approval,"printer":1}).status_code,422)
            self.grant(False)
            self.assertEqual(self.client.post(ROOT + "/jobs",json=approval).status_code,403)
            self.grant()
            self.assertFalse(calls)
            with ThreadPoolExecutor(max_workers=2) as pool:
                responses = list(pool.map(lambda _: self.client.post(ROOT + "/jobs", json=approval), range(2)))
            self.assertEqual([200,200], [r.status_code for r in responses])
            again = self.client.post(ROOT + "/jobs",json={**approval,"token":self.preview()["token"]}).json()
            self.assertEqual({r.json()["id"] for r in responses}, {again["id"]})
            self.assertEqual(again["quantity"],2)
            self.assertEqual(again["run_id"],501)
            self.assertEqual(calls, ["/dispatch/" + again["id"]])
            self.assertEqual(len(self.client.get(ROOT + "/jobs").json()),1)

    def test_stale_approval_and_ambiguous_response(self):
        self.grant()
        with patch("portal.qr_print.bridge",return_value={"revision":"a","printer":"A1"}) as remote:
            approval = {"token":self.preview()["token"],"autostart":True}
            self.client.get("/auth/demo/store")
            self.grant()
            self.assertEqual(self.client.post(ROOT + "/jobs",json=approval).status_code,403)
            approval["token"] = self.preview()["token"]
            remote.side_effect = Problem(503, "Сбой связи")
            for _ in range(2):
                self.assertEqual(self.client.post(ROOT + "/jobs",json=approval).json()["status"],"uncertain")
            self.assertEqual(remote.call_count,3)

    def test_solid_mesh_and_fit(self):
        spec = [("tape",None),("eye",None),("clip",2.5),("clip",6.5),("clip",12)]
        tags = [Tag(item=f"{n:020x}",mount=kind,diameter=d) for n,(kind,d) in enumerate(spec)]
        plate = Plate(tags=tags,size="small")
        models,bed = layout(plate,["TG-STEEL22222222222"] * len(tags))
        self.assertAlmostEqual(models[0].width,23.2)
        self.assertLessEqual(max(bed["width"],bed["height"]),222)
        data = stl(models, bed)
        self.assertEqual(len(data), 84+50*struct.unpack_from("<I",data,80)[0])
        edges = Counter()
        for row in struct.iter_unpack("<12fH", data[84:]):
            a,b,c = row[3:6],row[6:9],row[9:12]
            self.assertEqual(len({a,b,c}),3)
            self.assertGreaterEqual(min(a[2],b[2],c[2]),0)
            self.assertLessEqual(max(a[2],b[2],c[2]),1.401)
            edges.update([(a,b),(b,c),(c,a)])
        self.assertTrue(all(count == 1 and edges[b,a] == 1 for (a,b),count in edges.items()))
        with self.assertRaises(ValidationError):
            Plate(tags=[tags[0],tags[0]])
        with self.assertRaises(ValidationError):
            Plate(tags=[tags[0]],link="false")
        with self.assertRaises(Problem):
            layout(Plate(tags=[tags[-1].model_copy(update={"copies":48})],size="large"),
                   ["https://TEXGROUP.DUCKDNS.ORG/Q/TG-STEEL22222222222"])

    def test_bambuddy_slices_probe_then_dispatches_whole_plate_only_once(self):
        recipe = {"name":"QR","printer_preset":{},"process_preset":{},
                  "filament_presets":[{"id":"PLA"}],"bed_type":"Textured PEI Plate"}
        config = {"key":"test","pipeline_id":7,"printer_id":3,"model":"A1","recipe":recipe,"run_detail":True}
        pipeline = {**recipe,"id":7,"target_kind":"specific_printer","target_printer_id":3}
        posts = []

        def reply(req):
            self.assertEqual(req.headers["x-api-key"], "test")
            self.assertEqual(req.url.host,"127.0.0.1")
            route = req.url.path.removeprefix("/api/v1")
            if req.method == "POST":
                posts.append(route)
                if route == "/library/files/":
                    self.assertIn(b'name="file"',req.content)
                    self.assertIn(b"TeXgroup QR",req.content)
                    filename = re.search(br'filename="([^"]+)"',req.content)[1].decode()
                    content = req.content.split(b"\r\n\r\n",1)[1].rsplit(b"\r\n--",1)[0]
                    return httpx.Response(200, json={"id":9, "filename":filename, "file_size":len(content),
                                                     "file_type":"stl", "duplicate_of":None})
                if route.endswith("/run"):
                    self.assertEqual(json.loads(req.content),{"source_library_file_id":9,"copies":1,"force":False})
            results = {
                "/printers/":[{"id":3,"name":"Room 102","model":"A1"}],
                "/slicer-pipelines/":{"pipelines":[pipeline]},
                "/library/files/9/slice":{"job_id":10},
                "/slice-jobs/10":{"status":"completed","result":{"library_file_id":11}},
                "/slicer-pipelines/7/run":{"pipeline_id":7,"id":12,"source_library_file_id":9,"copies":1,"status":"queued"},
                "/pipeline-runs/12":{"pipeline_id":7,"id":12,"status":"completed"}
            }
            return httpx.Response(202 if req.method == "POST" else 200,json=results[route])

        with httpx.Client(transport=httpx.MockTransport(reply)) as client:
            service = Bambuddy(config, client)
            self.assertEqual(service.verify_slice(),{"source":9,"job":10,"sliced":11})
            self.assertEqual(posts,["/library/files/","/library/files/9/slice"])
            content = self.client.post(ROOT + "/stl",json=self.spec).content
            revision = service.profile()["revision"]
            self.assertEqual(service.dispatch("a"*24,content,revision)["run_id"],12)
            self.assertEqual(service.progress(12)["status"],"completed")
            pipeline["target_printer_id"] = 4
            self.assertEqual(service.dispatch("b"*24,content,revision)["status"],"failed")
            self.assertEqual(posts[2:],["/library/files/","/slicer-pipelines/7/run"])

    def test_new_guide_replaces_only_pristine_second_revision(self):
        with transaction() as s:
            for page in ("start","qr-print"):
                s.run("UPDATE wiki_pages SET body='v2',version=2 WHERE id=?", (page,))
                save_snapshot(s,s.one("SELECT * FROM wiki_pages WHERE id=?", (page,)))
            s.run("UPDATE wiki_pages SET body='Изменено локально' WHERE id='qr-print'")
        migrate()
        migrate()
        with transaction() as s:
            update = s.one("SELECT body,version FROM wiki_pages WHERE id='start'")
            self.assertEqual(update["version"],3)
            self.assertIn("#/guide/recent-features",update["body"])
            self.assertEqual(s.one("SELECT body FROM wiki_pages WHERE id='qr-print'")["body"],"Изменено локально")
