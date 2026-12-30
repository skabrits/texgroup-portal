import asyncio
import copy
import hashlib
import json
import os
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

import httpx

from portal import assistant, apps_seed, iam
from portal.db import transaction, pack, uid, Problem
from tests.test_portal import PortalFixture


class Applications(PortalFixture):
    def ask_stream(self):
        result = self.browsers["organizer"].post(
            "/api/v1/help/ask", headers={"Accept": "application/x-ndjson"},
            json={"question": "Как добавить члена техгруппы?"})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.headers["X-Accel-Buffering"], "no")
        return [json.loads(line) for line in result.iter_lines()]

    def test_stream_shows_search_before_generated_text(self):
        client = httpx.AsyncClient

        class ModelStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield (pack({"message": {"thinking": "internal", "content": "Откройте "}}) + "\n").encode()
                await asyncio.sleep(.1)
                yield (pack({"message": {"content": "Центр доступа."}, "done": True}) + "\n").encode()

        def model(request):
            payload = json.loads(request.content)
            self.assertTrue(payload["stream"])
            self.assertFalse(payload["think"])
            self.assertIn("Пригласить", payload["messages"][1]["content"])
            self.assertNotIn("[2]", payload["messages"][1]["content"])
            return httpx.Response(200, stream=ModelStream())

        def make_client(**kwargs):
            return client(transport=httpx.MockTransport(model), **kwargs)

        with patch.dict(os.environ, LOCAL_ASSISTANT="1"), patch.object(assistant, "PROGRESS_PERIOD", .01), \
                patch.object(httpx, "AsyncClient", make_client):
            events = self.ask_stream()
        self.assertEqual(events[0]["sources"][0]["id"], "team-invite")
        self.assertTrue(all(x["space"] == "guide" for x in events[0]["sources"]))
        self.assertNotIn("answer", events[0])
        self.assertIn({"state": "generating", "answer": "Откройте"}, events)
        self.assertEqual(events[-1], {"state": "model", "answer": "Откройте Центр доступа."})
        self.assertNotIn("internal", str(events))

    def test_stream_limits_and_rechecks_sources(self):
        async def edit(question, sources, output):
            with transaction() as s:
                s.run("UPDATE wiki_pages SET version=version+1 WHERE id=?", (sources[0]["id"],))
            output.append("outdated")
            return "model"

        with patch.dict(os.environ, LOCAL_ASSISTANT="1"):
            with assistant.BUSY:
                events = self.ask_stream()
                self.assertEqual(events[0]["state"], "busy")
                self.assertIn("sources", events[0])
            with patch.object(assistant, "generate", side_effect=TimeoutError):
                self.assertEqual(self.ask_stream()[-1], {"state": "timeout"})
            with patch.object(assistant, "generate", edit):
                events = self.ask_stream()
                self.assertEqual(events[-1]["state"], "changed")
                self.assertNotIn("outdated", str(events))

    def test_disconnect_cancels_ollama_and_releases_slot(self):
        async def check():
            cancelled = asyncio.Event()

            async def generate(*args):
                try:
                    await asyncio.sleep(60)
                finally:
                    cancelled.set()

            with patch.object(assistant, "generate", generate):
                response = assistant.stream_answer(None, "user", "question", [])
                await anext(response)
                await asyncio.sleep(0)
                await response.aclose()
                self.assertTrue(cancelled.is_set())
                self.assertTrue(assistant.BUSY.acquire(blocking=False))
                assistant.BUSY.release()

        asyncio.run(check())

    def test_entry_ticket_and_grant(self):
        client = self.browsers["chief"]
        key = "g" * 48
        headers = {"X-Gateway-Key": key}
        verifier = "c" * 48
        url = "/auth/apps/fusion?state=" + hashlib.sha256(verifier.encode()).hexdigest()
        with patch.dict(os.environ, FUSION_URL="https://f.duckdns.org", FUSION_GATEWAY_KEY=key,
                        BAMBUDDY_URL="https://bb.texgroup.duckdns.org", BAMBUDDY_GATEWAY_KEY=key):
            self.assertEqual(client.get(url).status_code, 403)
            with transaction() as s:
                s.run("UPDATE principals SET groups_json=? WHERE id=?",
                      (pack(["portal:app:fusion", iam.MEMBER]), self.people["chief"]))
            self.assertIn("Autodesk Fusion", str(self.get("chief", "me")["services"]))
            response = client.get(url)
            self.assertEqual(response.status_code, 303, response.text)
            callback = urlsplit(response.headers["location"])
            self.assertEqual(callback.netloc, "f.duckdns.org")
            code = parse_qs(callback.query)["code"][0]
            endpoint = "/internal/apps/fusion/exchange"
            data = {"verifier":verifier, "code":code}
            self.assertEqual(client.post(endpoint, json=data).status_code, 403)
            bad = client.post(endpoint, json={**data, "verifier":"q"*48}, headers=headers)
            self.assertEqual(bad.status_code, 403)
            grant = client.post(endpoint, json=data, headers=headers).json()["grant"]
            self.assertEqual(client.post(endpoint, json=data, headers=headers).status_code, 403)
            def check(name):
                return client.post("/internal/apps/" + name + "/check", json={"grant":grant}, headers=headers)
            self.assertEqual(check("fusion").status_code, 200)
            self.assertEqual(check("bambuddy").status_code, 401)
            with transaction() as s:
                s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack([iam.MEMBER]), self.people["chief"]))
            self.assertEqual(check("fusion").status_code, 403)
            client.post("/auth/logout")
            self.assertEqual(check("fusion").status_code, 401)

    def test_seed_union_drift_and_undo(self):
        groups = {"a": {"name":"Pioneers", "roles":[], "collections":["stay"]},
                  "b": {"name":"3D printing Guru", "roles":["existing"], "operations":[]},
                  "c": {"name":"Members", "roles":[]}}
        observed = {"groups": {"a":{"vw":apps_seed.PIONEERS}, "b":{"vw":apps_seed.PRINTING}, "c":{"vw":"other"}}}
        with transaction() as s, patch.object(iam, "managed", return_value=True):
            s.run("DELETE FROM iam_state")
            iam.initialize(s, uid(), {"groups":groups}, observed)
            plan = apps_seed.edit(s, "plan", {})
            self.assertEqual(plan["after"], {"a": [], "b":["fusion","bambuddy"], "c":["fusion"]})
            renamed = iam.load(s)
            for state in ("desired", "published"):
                renamed[state]["groups"]["a"]["name"] = "Новички"
                renamed[state]["groups"]["b"]["name"] = "Мастерская"
                renamed[state]["groups"]["c"]["name"] = "3D printing Guru"
            self.assertEqual(apps_seed.plan(renamed)["after"], plan["after"])
            renamed["observed"]["groups"]["c"]["vw"] = apps_seed.PRINTING
            with self.assertRaises(Problem):
                apps_seed.plan(renamed)
            apps_seed.edit(s, "apply", plan)
            state = iam.load(s)
            self.assertEqual(state["desired"]["groups"]["a"], groups["a"])
            self.assertEqual(state["desired"]["groups"]["b"]["operations"], [])
            self.assertNotIn("portal:app:fusion", iam.human_grants(state, ["a", "c"]))
            state["published"] = copy.deepcopy(state["desired"])
            self.assertIn("portal:app:fusion", iam.human_grants(state, ["a", "c"]))
            self.assertNotIn("portal:app:bambuddy", iam.human_grants(state, ["a", "c"]))
            with self.assertRaises(Problem):
                apps_seed.edit(s, "apply", plan)
            apps_seed.edit(s, "undo", plan)
            self.assertEqual(iam.load(s)["desired"]["groups"], groups)

    def test_ask_filters_dev_and_fails_back(self):
        client = self.browsers["organizer"]
        ask = "/api/v1/help/ask"
        with transaction() as s:
            s.run("UPDATE wiki_pages SET body=? WHERE space='dev'", ("xyzzhidden",))
        with patch.dict(os.environ, LOCAL_ASSISTANT="1"), patch.object(assistant, "summarize") as model:
            result = client.post(ask, json={"question":"xyzzhidden", "topic":"dev"}).json()
            self.assertEqual(result["state"], "empty")
            model.assert_not_called()
            model.side_effect = httpx.ConnectError("offline")
            result = client.post(ask, json={"question":"Как зайти в Fusion?"}).json()
            self.assertEqual(result["state"], "fallback")
            self.assertEqual(result["sources"][0]["id"], "services")
            self.assertNotIn("xyzzhidden", str(model.call_args))
            model.side_effect = None
            model.return_value = "Шаги в инструкции"
            result = client.post(ask, json={"question":"Как назначить исполнителя задачи?"}).json()
            self.assertEqual(result["state"], "model")
            self.assertIn("tasks", [item["id"] for item in result["sources"]])
        def edit(*_):
            with transaction() as s:
                s.run("UPDATE wiki_pages SET version=version+1 WHERE id='services'")
            return "outdated"
        with patch.dict(os.environ, LOCAL_ASSISTANT="1"), patch.object(assistant, "summarize", edit):
            self.assertEqual(client.post(ask, json={"question":"Fusion"}).status_code, 409)
