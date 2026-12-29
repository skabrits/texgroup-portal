"""Regression coverage for local retrieval, network boundaries and reviewed operations."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from fastapi import HTTPException
import httpx

from tests import test_agent_runtime
from portal import bambu_agent, lab, reader, web_search, registry, personal_apps
from portal.db import pack, transaction
from runner import protocol, supervisor


class Boundaries(unittest.IsolatedAsyncioTestCase):
    def test_large_catalog_and_schema_stay_out_of_planner(self):
        from portal import api_selection, agent_api
        options = {f"GET /stations/{i}":{"summary":"Выбор площадки"} for i in range(100)}
        options["GET /stations/main"] = {"summary":"Выбор площадки с мониторингом"}
        match = api_selection.shortlist(None, options, "Выбор площадки с мониторингом")
        self.assertEqual(len(match.options),8)
        self.assertEqual(match.options[0][0], "GET /stations/main")
        self.assertFalse(api_selection.shortlist(None, options, "покупки").options)
        schema = {"type":"object", "properties":{f"name{i}":{"type":"string"} for i in range(500)},
                  "required":["name499"]}
        contract = agent_api.compact_contract({"действие":"POST /stations","чтение":False,
                                               "параметры":{},"обязательны":[],"body JSON":schema})
        self.assertLessEqual(len(pack(contract)),4500)
        self.assertTrue(contract["body JSON"]["name499"]["обязательно"])

    def test_engine_diagnostic_does_not_log_error_details(self):
        payload = {"results":[{"engines":["a","b"]}],
                   "unresponsive_engines":[["c","CAPTCHA on proxy.example"],["d","HTTP 429"],["e","timeout"]]}
        self.assertEqual(web_search.engine_health(payload, ("a","b","c","d","e","f")), {
            "a":"есть ссылки", "b":"есть ссылки", "c":"CAPTCHA", "d":"лимит", "e":"таймаут", "f":"нет ссылок"})

    async def test_proxy_count_never_changes_search_limit(self):
        now=[1.]
        gate=web_search.SearchGate()
        with patch.object(web_search,"time") as clock, patch.object(web_search,"request_results",return_value=[{"url":"u"}]) as send:
            clock.monotonic.side_effect=lambda:now[0]
            for i in range(4):
                hits=await gate.run(str(i),"me")
                hits[0]["_text"]="secret"
                now[0]+=6
            with self.assertRaises(web_search.CoolingDown):
                await gate.run("different","me")
            self.assertNotIn("_text",(await gate.run("2","other"))[0])
            self.assertEqual(send.await_count,4)
            for i in range(4,8):
                await gate.run(str(i),"other")
                now[0]+=6
            with self.assertRaises(web_search.CoolingDown):
                await gate.run("test","third")
            now[0]+=61
            reply=httpx.Response(429,headers={"Retry-After":"300"},request=httpx.Request("POST",web_search.BASE))
            send.side_effect=httpx.HTTPStatusError("pause",request=reply.request,response=reply)
            with self.assertRaises(web_search.CoolingDown):
                await gate.run("try","me")
            now[0]+=200
            with self.assertRaises(web_search.CoolingDown):
                await gate.run("again","third")
            self.assertEqual(send.await_count,9)

    async def test_revalidate_dns_redirect_and_robots(self):
        reader.ROBOTS.clear()
        reader.PAUSED.clear()
        for url in ("http://127.0.0.1/","http://[::1]/","file:///etc/passwd","https://user@x.org",
                    "https://texgroup.duckdns.org","https://example.org:8000"):
            with self.assertRaises(reader.Rejected):
                reader.destination(url)
        with patch.object(reader.socket,"getaddrinfo",return_value=[(0,0,0,"",("10.0.0.2",443))]):
            with self.assertRaises(reader.Rejected):
                reader.fetch("https://unit.test")
        with patch.object(reader,"fetch",side_effect=[("text/plain","User-agent: *\nDisallow: /blocked")]) as get:
            with self.assertRaises(reader.Rejected):
                reader.read_page("https://unit.test/blocked/doc")
            self.assertEqual(get.call_count,1)
        with patch.object(reader,"fetch",side_effect=[("text/plain",""),("redirect","http://localhost/")]), \
                patch.object(reader.time,"sleep") as wait:
            with self.assertRaises(reader.Rejected):
                reader.read_page("https://second.test")
            wait.assert_called_once_with(2)
        with patch.object(reader,"fetch",return_value=("text/plain","User-agent: *\nCrawl-delay: 40")) as get:
            with self.assertRaises(reader.Rejected):
                reader.read_page("https://slower.test")
            self.assertEqual(get.call_count,1)
            self.assertGreater(reader.PAUSED["slower.test"],reader.time.monotonic()+35)
        tree=reader.VisibleText()
        tree.feed("<h1>Header</h1><script>secret</script><form>field</form><p>OK</p>")
        self.assertEqual(tree.text(),"Header\nOK")

    async def test_bambuddy_owner_and_output_filter(self):
        def fake(req):
            if req.url.path.endswith("/auth/me"):
                return httpx.Response(200,json={"id":12,"username":"owner"})
            return httpx.Response(200,json=[{"id":8,"name":"Lab","access_code":"SECRET","ip":"private"}])
        with httpx.Client(transport=httpx.MockTransport(fake)) as c:
            job={"uuid":"id","resource":"printers"}
            for owner in (0,13):
                with self.assertRaises(HTTPException):
                    bambu_agent.serve(c,job,{"id":owner})
            result=bambu_agent.serve(c,job,{"id":12})
            self.assertEqual(result,{"rows":[{"id":8,"name":"Lab"}]})
            with self.assertRaises(HTTPException):
                bambu_agent.serve(c,dict(job,resource="cancel",job=8),{"id":12})

    async def test_lab_contract(self):
        with patch.dict(os.environ, {}, clear=True):
            cmd=supervisor.container_args("image",None,"owner")
        self.assertNotIn("--mount",cmd)
        for option in ("--network=none","--read-only","--cap-drop=ALL","--security-opt=no-new-privileges",
                       "--memory=1024m","--memory-swap=1024m","--user=65532:65532","--cpus=1"):
            self.assertIn(option,cmd)
        # Only fixed test calculations are run through the image entry point.
        sheet=lab.prepare({"code":"result=[[header[0].upper()]] + [[v.upper() for v in r] for r in data]"},
                          [{"rows":[["a"],["b"]]}],None)
        text=lab.prepare({"code":"result = len(text.split()) / 3\nprint(round(result, 2))", "source":"text"},
                         [],None,"два слова")
        printed=lab.prepare({"code":"print([['a', 'b'], ['x', 9]])"},[],None)
        grouped=lab.prepare({"columns":pack(["Зал","Размах"]),"code":"result=[['A', 10], ['Б', 26]]"},[],None)
        scalar=lab.prepare({"columns":pack(["Время, с","Название"]),
                            "source":"file:1","code":"import statistics\nresult=statistics.median(float(r[0]) for r in data)"},
                           [{"rows":[["Время, с","Название"],["229","A"],["145","B"],["244","C"]]}],None)

        def run_payload(config):
            packet=protocol.make_payload("agentlab",lab.PROGRAM,config,None)
            run=subprocess.run([sys.executable,"-IB","runner/entry.py"],input=protocol.json_bytes(packet),
                               capture_output=True,timeout=5,check=True)
            return protocol.validate_batch(json.loads(run.stdout))

        for config, expected in [(sheet,("",[["A"],["B"]])), (text,("0.67",None)),
                                 (scalar,("229.0",None)),
                                 (grouped,("",[["Зал","Размах"],["A","10"],["Б","26"]])),
                                 (printed,("",[["a","b"],["x","9"]]))]:
            with self.subTest(config=config):
                with patch.object(lab.client,"run",return_value=run_payload(config)):
                    self.assertEqual(lab.execute(config),expected)

        # A sort that included the header must not silently turn a data row into column names.
        misplaced={"text":"", "rows":[["A",10.0],["Зал","Размах"]]}
        with patch.object(lab.client,"run",return_value={"records":[{"data":misplaced}]}):
            with self.assertRaisesRegex(lab.Problem,"Первая строка CSV"):
                lab.execute(printed)

        fake=dict(sheet,code="data = [['example']]\nresult = len(data)")
        batch=run_payload(fake)
        self.assertIn("не прочитала источник",batch["records"][0]["data"]["error"])
        mixed=dict(grouped,code="result=['Зал', 'Размах', ['A', 10]]")
        self.assertIn("смешаны",run_payload(mixed)["records"][0]["data"]["error"])


class Dialog(unittest.TestCase):
    def setUp(self):
        self.case=test_agent_runtime.AgentRuntime("test_tool_csv_numbered_and_followup")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.enable_llama(32768)
        flag=patch.dict(os.environ,PORTAL_WEB_SEARCH="1",PORTAL_WEB_READER="1",PORTAL_AGENT_LAB="1",
                        PORTAL_AGENT_APPS="1",PORTAL_AGENT_COMMANDS="1")
        flag.start()
        self.addCleanup(flag.stop)
        self.client=self.case.browsers["chief"]

    def ask(self, question, **kw):
        return self.case.ask(question,mode="chat",**kw)

    def test_isolated_readers_and_followup(self):
        self.case.chat_steps("Обзор 1","Обзор 2","Итог [1]","Ещё один факт","Итог [2]")
        hits=web_search.results({"results":[{"title":x,"url":f"https://{x}.example.org/"} for x in ("aa","bb")]})
        with patch.object(web_search,"search",return_value=hits), patch("portal.research.page",
                side_effect=[("TEXT-A",False),("TEXT-B",False)]) as read:
            first=self.ask("Загугли масса пульта",file=("file.txt",b"PRIVATE"))
            self.assertEqual(first["answer"],"Итог [1]")
            self.assertEqual([r["status"] for r in first["team"]],["Готово","Готово"])
            self.assertNotIn("TEXT-A",pack(first))
            self.assertNotIn("PRIVATE",pack(self.case.outgoing))
            prompts=[v["messages"][-1]["content"] for v in self.case.outgoing]
            self.assertIn("TEXT-A",prompts[0])
            self.assertNotIn("TEXT-A",prompts[1])
            self.assertIn("Обзор 1",prompts[2])
            self.assertNotIn("TEXT-B",prompts[2])
            again=self.ask("Размер",dialog=first["dialog"],web_page=2,web_url=hits[1]["url"])
            self.assertEqual(again["answer"],"Итог [2]")
            self.assertNotIn("coverage",again["web_sources"][0])
            self.assertEqual(read.await_count,2)
            self.assertNotIn("TEXT-A",str(self.case.outgoing[3]))

    def test_drive_acl_content_and_revocation(self):
        for role,raw in [("chief",b"needle-public"),("rookie",b"needle-private")]:
            response=self.case.browsers[role].post("/api/v1/drive/upload",params={"name":role+".txt"},
                content=raw,headers={"Content-Type":"application/octet-stream"})
            self.assertEqual(response.status_code,200,response.text)
            if role=="chief":
                key=response.json()["id"]
        self.case.chat_steps(("materials",{"query":"needle"}),("answer",{}),"Сводка")
        first=self.ask("Найди needle")
        self.assertEqual(first["materials"][0]["title"],"chief.txt")
        self.assertIn("needle-public",str(self.case.outgoing[-1]))
        self.assertNotIn("needle-private",str(self.case.outgoing))
        with transaction() as s:
            s.run("UPDATE drive_entries SET removed=1 WHERE id=?",(key,))
        self.assertEqual(self.ask("Продолжи",dialog=first["dialog"])["state"],"changed")
        self.assertEqual(len(self.case.outgoing),3)

    def test_python_then_downloadable_csv(self):
        self.case.chat_steps(pack({"tool":"python","task":"Подготовь таблицу","next":"explain"}),
                             pack({"source":"file:1","columns":["Название"],"code":"result=[[r[0]] for r in data]"}),"Готово")
        batch={"records":[{"data":{"text":"Найдено","rows":[["Свет"]]}}]}
        with patch.object(lab.client,"run",return_value=batch) as run:
            result=self.ask("Составь таблицу",file=("t.csv",b"title,qty\nfixture,3\n"))
            self.assertEqual(run.call_args.args[2]["rows"][1],["fixture","3"])
            self.assertEqual(result["artifact"]["rows"],[["Название"],["Свет"]])
            self.assertIn("Найдено",str(self.case.outgoing[-1]))
            self.assertEqual(result["team"][0]["title"], "Программист Python")
            self.assertNotIn("inventory",str(self.case.outgoing[1]["response_format"]))
            self.assertNotIn("fixture",pack(self.case.outgoing[1]["messages"]))

    def test_python_worker_repair_and_reuse(self):
        self.case.chat_steps(
            pack({"tool":"python","task":"Найди максимум","next":"continue"}),
            pack({"source":"file:1","code":"result = max(float(row[1]) for row in rows)"}),
            pack({"source":"file:1","code":"result = [header, max(data, key=lambda r:float(r[1]))]"}),
            pack({"tool":"python","task":"Удвой число из t1","next":"finish"}),
            pack({"source":"t1","code":"result = 2*int(data[0][1])"}))
        with patch.object(lab,"execute",side_effect=[lab.Problem(422,"ValueError: qty"),
                          ("",[["name","qty"],["A","7"]]), ("14",None)]) as run:
            reply=self.ask("Найди максимум и удвой его",file=("a.csv",b"name,qty\nA,7\nB,3"))
        self.assertEqual(reply["answer"],"14")
        self.assertEqual(len(self.case.outgoing),5)
        self.assertEqual(run.call_count,3)
        self.assertEqual(run.call_args.args[0]["rows"], [["name","qty"],["A","7"]])
        self.assertIn("ValueError: qty",pack(self.case.outgoing[2]))
        self.assertIn("max(float",pack(self.case.outgoing[2]))
        self.assertEqual([c["status"] for c in reply["calculations"]], ["Прервано","Готово","Готово"])

    def test_failed_program_does_not_become_a_completed_step(self):
        self.case.chat_steps(pack({"tool":"python","task":"Сверь строки","next":"finish"}),
                             *(pack({"source":"file:1","code":f"result = data[{i}]"}) for i in (5,6,7)))
        with patch.object(lab,"execute",side_effect=lab.Problem(422,"Ошибка Python · IndexError")) as run:
            reply=self.ask("Сверь строки",file=("input.csv",b"name,qty\nA,7\nB,3"))
        self.assertEqual(run.call_count,lab.MAX_ATTEMPTS)
        self.assertEqual(reply["state"],"partial")
        self.assertIn("IndexError",reply["answer"])
        self.assertTrue(reply["dialog"])
        self.assertNotIn("artifact",reply)

    def test_repeated_calculation_returns_verified_number(self):
        request=pack({"tool":"python","task":"Сколько строк","next":"continue"})
        self.case.chat_steps(request,pack({"source":"file:1","code":"result=len(data)"}),request)
        with patch.object(lab,"execute",return_value=("2",None)) as run:
            reply=self.ask("Сколько строк?",file=("input.csv",b"name,qty\nA,7\nB,3"))
        self.assertEqual(run.call_count,1)
        self.assertEqual(reply["answer"],"2")

    def test_analyst_passes_calculation_to_programmer(self):
        self.case.chat_steps(pack({"tool":"python","task":"Посчитай разброс","next":"finish"}),
                             pack({"source":"file:1","columns":[],"code":"result=5"}))
        with patch.object(lab,"execute",return_value=("5",None)) as run:
            reply=self.ask("Поручи аналитику посчитать разброс", file=("a.csv",b"name,qty\nA,7\nB,2"))
        self.assertEqual(run.call_count,1)
        self.assertEqual(len(self.case.outgoing),2)
        self.assertEqual(reply["team"][1]["parent"],1)
        self.assertEqual(reply["team"][0]["title"],"Аналитик таблиц")
        self.assertEqual(reply["answer"],"5")

    def test_programmer_uses_saved_table_in_next_message(self):
        self.case.chat_steps(pack({"source":"text","code":"result=[['Слов'],[len(text.split())]]"}),
                             pack({"source":"t1","code":"result=int(data[0][0])*3"}))
        rows=[["Слов"],["2"]]
        with patch.object(lab,"execute",side_effect=[("",rows),("6",None)]) as run:
            first=self.ask("Поручи программисту вернуть число слов в CSV",file=("d.txt","два слова".encode()))
            again=self.ask("Поручи программисту утроить число из t1",dialog=first["dialog"])
        self.assertEqual(first["artifact"]["rows"],rows)
        self.assertEqual(run.call_args_list[0].args[0]["text"],"два слова")
        self.assertEqual(run.call_args_list[1].args[0]["rows"],rows)
        self.assertNotIn("text",run.call_args_list[1].args[0])
        self.assertEqual(again["answer"],"6")

    def test_analyst_without_lab(self):
        self.case.chat_steps(("table",{"sum":"B","next":"finish"}),("report",{},"9"),("answer",{}),"9")
        with patch.dict(os.environ, PORTAL_AGENT_LAB="0"),patch.object(lab,"execute") as run:
            self.ask("Поручи аналитику посчитать сумму",file=("a.csv",b"name,qty\nA,7\nB,2"))
        run.assert_not_called()
        for request in self.case.outgoing:
            self.assertNotIn('"python"',pack(request.get("response_format",{})))

    def test_analyst_interprets_number_without_repeating_calculation(self):
        self.case.chat_steps(pack({"tool":"python","task":"Посчитай разброс","next":"continue"}),
                             pack({"source":"file:1","code":"result=5"}),
                             ("report",{},"Разница составляет 5."))
        with patch.object(lab,"execute",return_value=("5",None)) as run:
            reply=self.ask("Поручи аналитику посчитать разброс",file=("a.csv",b"name,qty\nA,7\nB,2"))
        self.assertEqual(run.call_count,1)
        self.assertEqual(len(self.case.outgoing),3)
        self.assertEqual(reply["answer"],"Разница составляет 5.")
        self.assertNotIn('"python"',pack(self.case.outgoing[-1]["response_format"]))

    def test_api_delegation_isolated_selection_and_dialog_grant(self):
        self.case.chat_steps(
            ("delegate", {"role":"api","task":"buildings"}),
            ("report", {}, "1 | Чтение списка зданий, параметры не нужны."),
            ("command", {"action":"GET /buildings"}),
            ("command", {"action":"POST /buildings","title":"Павильон"}),
            ("answer",{}), "Другой диалог")
        result = self.ask("Проверь здания и добавь Павильон", file=("sample.txt", b"PRIVATE-FILE"))
        self.assertEqual(result["state"], "proposal", result)
        self.assertEqual(result["team"][0]["title"], "Подбор операции OpenAPI")
        lead, selector, resumed = [pack(v) for v in self.case.outgoing[:3]]
        self.assertNotIn("/buildings", lead)
        self.assertIn("GET /buildings", selector)
        self.assertIn("POST /buildings", selector)
        self.assertNotIn("PRIVATE-FILE", selector)
        self.assertNotIn("Павильон", selector)
        self.assertIn("GET /buildings", resumed)
        self.assertIn("параметры не нужны", resumed)
        self.assertNotIn("POST /buildings", resumed)
        root = "/api/v1/agent/"
        def ticket(title):
            spec = {**result["spec"], "data":{"title":title}}
            return self.client.post(root+"preview", json=spec).json()["token"]
        decision = {"decision":"approve", "dialog":result["dialog"]}
        receipt = self.client.post(root+"decision", json={**decision, "token":ticket("Корпус А"),
                                                         "allow":{"scope":"dialog"}})
        permit = receipt.json()["allowance"]["permit"]
        next_dialog = self.ask("Дай справку по разделам")["dialog"]
        followup = {**decision,"permit":permit,"token":ticket("Корпус Б")}
        self.assertEqual(self.client.post(root+"decision",json={**followup,"dialog":next_dialog}).status_code,403)
        self.assertEqual(self.client.post(root+"decision",json=followup).status_code,200)
        followup["token"] = ticket("Корпус В")
        self.client.post(root+"forget",json={"dialog":result["dialog"]}).raise_for_status()
        self.assertEqual(self.client.post(root+"decision",json=followup).status_code,409)

    def test_api_selector_rejects_bad_index_and_unsupported_choice(self):
        self.case.chat_steps(("schema",{"query":"buildings"}),
                             ("report",{}, "999 | POST /invented"),
                             ("report",{}, "0 | Уточните, нужно ли создавать здание."))
        result = self.ask("Как быть с корпусом?")
        self.assertEqual(result["state"],"clarify")
        self.assertEqual(result["team"][0]["calls"],2)
        self.assertNotIn("spec",result)
        self.assertNotIn("invented",pack(result))

    def test_openapi_reads_and_proposes_a_new_route(self):
        from fastapi import Request
        from portal import identity
        from portal.main import app

        calls = []
        def custom(request: Request, item: str, rank: int):
            with transaction() as s:
                actor = identity.actor(s, request, True)
                calls.append((actor.id, item, rank))
                return {"rank": rank, "secret_key":"never-publish", "item":item}

        original = app.openapi_schema
        routes = list(app.router.routes)
        self.addCleanup(setattr, app, "openapi_schema", original)
        self.addCleanup(setattr, app.router, "routes", routes)
        app.add_api_route("/api/v1/experimental/by-name/{item}",custom,methods=["GET"])
        app.openapi_schema = None
        name = "GET /experimental/by-name/{item}"
        self.case.chat_steps(("schema",{"query":"experimental"}), ("report",{}, "1 | Для чтения нужны item и rank."),
            ("command",{"action":name,"path.item":"lamp","query.rank":"7"}),
            ("command",{"action":"POST /buildings","body":pack({"title":"Павильон"})}))
        result = self.ask("Проверь лампу и добавь корпус")
        self.assertEqual(result["state"],"proposal",result)
        self.assertNotIn(name,pack(self.case.outgoing[0]))
        self.assertIn(name,pack(self.case.outgoing[1]))
        self.assertIn("item и rank",pack(self.case.outgoing[2]))
        self.assertIn("query.rank",pack(self.case.outgoing[2]))
        self.assertIn("lamp",pack(self.case.outgoing[-1]))
        self.assertNotIn("never-publish",pack(self.case.outgoing))
        self.assertEqual(calls[0],(self.case.get("chief","me")["id"],"lamp",7))
        root = "/api/v1/agent/"
        preview = self.client.post(root+"preview",json=result["spec"])
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertNotIn("Павильон",pack(self.case.get("chief","buildings")))
        data = {"token":preview.json()["token"],"decision":"approve"}
        self.assertEqual(preview.json()["auto_scope"], "buildings:new")
        self.assertEqual(self.client.post(root+"decision",json={**data,"permit":"a"*40}).status_code,409)
        response = self.client.post(root+"decision",json=data)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["operation"],"POST /buildings")
        self.assertIn("Павильон",pack(self.case.get("chief","buildings")))
        self.assertEqual(self.client.post(root+"decision",json=data).status_code,403)

    def test_recover_unknown_sections_and_use_iam_via_openapi(self):
        root = "/api/v1/agent/"
        self.case.get("chief","iam")
        self.case.chat_steps(("lookup",{"section":"iam"}), ("report",{}, "1 | Нужны коды ролей."),
            ("command",{"action":"GET /iam"}),
            ("command",{"action":"POST /iam/commands","body":pack({"action":"groups.create",
                        "data":{"entries":[{"name":"Постановщики","roles":["tg-sound"]}]}})}))
        result = self.ask("Создай группу для сцены")
        self.assertEqual(result["state"],"proposal",result)
        self.assertIn("GET /iam",pack(self.case.outgoing[1]))
        self.assertIn("tg-sound",pack(self.case.outgoing[3]))
        self.assertNotIn("@example.",pack(self.case.outgoing[3]))
        spec = result["spec"]
        self.assertEqual(self.case.browsers["rookie"].post(root+"preview",json=spec).status_code,403)
        preview = self.client.post(root+"preview",json=spec).json()
        response = self.client.post(root+"decision",json={"decision":"approve","token":preview["token"]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["state"],"queued")
        self.assertIn("Постановщики",pack(self.case.get("chief","iam")["groups"]))

    def test_empty_schema_arguments_use_goal_and_typed_rows(self):
        from portal.agent_commands import group_entries
        initial = self.case.get("chief", "iam")
        entries = [{"name":"Студия", "roles":["tg-light"]}, {"name":"Архив", "roles":[]}]
        self.case.chat_steps(("schema", {}), ("report", {}, "1 | Есть коды прав направлений."),
                             ("report", {"item.1":"Студия | участие в свете","item.2":"Архив | без ролей"}),
                             pack({"tool":"command", "rows":entries}))
        response = self.ask("Создай группы для направлений. Студия с правом участия в свете и Архив без ролей.")
        self.assertEqual(response["state"], "proposal", response)
        self.assertEqual(group_entries(response["spec"]["data"]), entries)
        first, reviewer, outline, last = [json.loads(req["messages"][1]["content"])["материалы портала"]
                                 for req in self.case.outgoing]
        self.assertNotIn("варианты", first)
        self.assertEqual(reviewer["варианты"]["1"][0], "iam.group.create")
        self.assertEqual(set(reviewer["API"]), {"report"})
        self.assertEqual(set(outline["API"]), {"report"})
        self.assertNotIn("tg-light", pack(outline))
        self.assertNotIn("roles.1", pack(last))
        self.assertNotIn("варианты", last)
        self.assertEqual(initial["groups"], self.case.get("chief","iam")["groups"])
        self.assertEqual(self.case.browsers["rookie"].post("/api/v1/agent/preview",json=response["spec"]).status_code,403)

    def test_named_search_respects_tied_titles_and_quoted_target(self):
        self.case.chat_steps(("show", {}), ("comment", {"record":"1","text":"Готов"}))
        result = self.ask("Покажи оборудование Shure из каталога.")
        self.assertEqual(result["section"], "equipment")
        self.assertEqual(result["rows"][0]["id"], self.case.mic["id"])
        self.assertNotIn("найдено в инструкциях", pack(self.case.outgoing[0]))
        task = self.case.cmd("chief","task.save",{"title":"Собрать стойки"})
        reply = self.ask("Прокомментируй задачу «Собрать стойки» словом «Готов».")
        self.assertEqual(reply["spec"]["id"], task["id"])
        self.assertEqual(reply["spec"]["text"], "Готов")

    def test_repeated_aggregation_uses_the_ready_file(self):
        self.case.chat_steps(("table", {"columns":"A,B,C","group":"A","sum":"B"}),
                             ("table", {"columns":"A,B","sum":"B","group":"A"}), pack({"layout":"table","order":[]}))
        result = self.ask("Посчитай сумму по залам", file=("list.csv", "Зал;Число;Код\nА;2;к\nА;4;д".encode()))
        self.assertEqual(result["state"], "model")
        self.assertEqual(result["artifact"]["rows"][1], ["А","2","6"])
        self.assertIn("А — 6", result["answer"])
        self.assertFalse(result["intermediate"])
        self.assertEqual(result["generations"], 3)

    def test_unknown_navigation_is_repairable(self):
        self.case.chat_steps(("navigate",{"page":"iam.groups"}), ("schema",{"action":"iam.group.create"}),
                             ("command",{"action":"iam.group.create","name":"Звуковики","roles":"tg-sound"}))
        self.assertEqual(self.ask("Поручаю создать группу")["state"],"proposal")

    def test_openapi_included_routes_and_nonwriting_preview(self):
        self.case.chat_steps(("command",{"action":"GET /drive"}),
            ("command",{"action":"GET /forms/bio/team"}),
            ("command",{"action":"GET /room-keys"}),
            ("command",{"action":"POST /iam/effective","body":pack({"roles":["tg-chief"]})}),
            ("answer",{}),"Роли проверены")
        result=self.ask("Проверь доступ команды")
        self.assertEqual(result["state"],"model",result)
        last=pack(self.case.outgoing[-1])
        for value in ("GET /drive","GET /forms/bio/team","GET /room-keys","tg-stock","inherited"):
            self.assertIn(value,last)
        self.assertNotIn("portal_session",last)

    def test_openapi_rechecks_the_iam_revision_and_current_permissions(self):
        root = "/api/v1/agent/"
        self.case.get("chief","iam")
        command = {"tool":"command","action":"POST /iam/commands","bindings":{},"data":{
            "body":pack({"action":"groups.create","data":{"entries":[{"name":"Первая","roles":[]}]}})}}
        preview = self.client.post(root+"preview",json=command).json()
        before = self.case.get("chief","iam")
        self.client.post("/api/v1/iam/commands",json={"key":"b"*20,"revision":before["revision"],
                         "action":"group","data":{"name":"Вторая","roles":[],"collections":[]}}).raise_for_status()
        decision = {"decision":"approve","token":preview["token"]}
        self.assertEqual(self.client.post(root+"decision",json=decision).status_code,409)
        self.assertNotIn("Первая",pack(self.case.get("chief","iam")["groups"]))
        preview = self.client.post(root+"preview",json=command).json()
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(["tg-team"]),self.case.people["chief"]))
        decision["token"]=preview["token"]
        self.assertEqual(self.client.post(root+"decision",json=decision).status_code,403)

    def test_openapi_rechecks_read_result_before_dialog_continuation(self):
        self.case.chat_steps(("command",{"action":"GET /buildings"}),("answer",{}),"Список")
        result=self.ask("Какие здания есть?")
        self.client.post("/api/v1/buildings", json={"title":"Новый корпус"}).raise_for_status()
        self.assertEqual(self.ask("Уточни",dialog=result["dialog"])["state"],"changed")

    def test_openapi_rejects_protected_paths_and_fields(self):
        root = "/api/v1/agent/preview"
        for action, fields in [
            ("POST /agent/decision",{}), ("POST /commands/token.create",{}), ("POST /forms/vault",{}),
            ("POST /iam/commands",{"body":pack({"action":"service.key","data":{}})}),
            ("POST /buildings",{"body":pack({"title":"Тест","password":"blocked"})}),
            ("POST /buildings",{"title":"Тест","header.authorization":"blocked"}),
            ("POST https://example.org",{}), ("GET /{kind}/{ident}",{"kind":"forms","ident":"vault"}),
            ("POST /onboarding/{action}",{"path.action":"../other"})]:
            result=self.client.post(root,json={"tool":"command","action":action,"data":fields,"bindings":{}})
            self.assertIn(result.status_code,(403,422),(action,result.text))

    def test_command_only_after_manual_review(self):
        self.case.chat_steps(("schema",{"action":"task.save"}),
                             ("command",{"action":"task.save","title":"Тест ручного подтверждения"}))
        result=self.ask("Подготовь задачу")
        initial=len(self.case.get("chief","tasks"))
        root="/api/v1/agent/"
        review=self.client.post(root+"preview",json=result["spec"])
        self.assertEqual(review.status_code,200,review.text)
        self.assertEqual(len(self.case.get("chief","tasks")),initial)
        data={"decision":"approve","token":review.json()["token"]}
        self.assertEqual(self.client.post(root+"decision",json=data).status_code,200)
        self.assertEqual(self.client.post(root+"decision",json=data).status_code,403)
        self.assertEqual(len(self.case.get("chief","tasks")),initial+1)
        blocked=self.client.post(root+"preview",json={**result["spec"],"action":"token.create"})
        self.assertEqual(blocked.status_code,403)

    def test_wiki_match_resolves_repeated_question_before_clarification(self):
        question = "где посмотреть био участников и отредактировать категории био"
        self.case.chat_steps(("ask", {}, "Где хранятся биографические данные участников портала "
                              "и какие категории биографических записей доступны для редактирования?"))
        result = self.ask(question)
        self.assertEqual(result["state"], "search", result)
        self.assertIn("Анкеты команды", result["answer"])
        self.assertIn("Категории личных данных", result["answer"])
        self.assertIn("администратор доступа", result["answer"])
        self.assertEqual(result["page"], "profile")
        self.assertIn("Открыть анкету", result["sources"][0]["text"])
        self.assertEqual(len(self.case.outgoing), 1)
        self.assertIn("найдено в инструкциях", pack(self.case.outgoing[0]))
        self.assertNotIn("Открыть анкету", pack(self.case.outgoing[0]))

    def test_wiki_match_is_available_for_answer_and_checked_on_next_turn(self):
        self.case.chat_steps(("answer", {}), "См. инструкцию [1]")
        result = self.ask("Где категории Bio участников?")
        hit = result["sources"][0]
        self.assertIn("Личные поля участников", pack(self.case.outgoing[-1]))
        with transaction() as s:
            s.run("UPDATE wiki_pages SET version=version+1 WHERE id=?", (hit["id"],))
        self.assertEqual(self.ask("А подробнее?", dialog=result["dialog"])["state"], "changed")
        self.assertEqual(len(self.case.outgoing), 2)

    def test_confirmation_keeps_the_subject_without_authorizing_any_action(self):
        self.case.chat_steps(("ask", {"option.1":"Да","option.2":"Нет"}, "Показать категории био участников?"),
                             ("ask", {"option.1":"Создать задачу"}, "Что именно нужно выполнить?"))
        before = self.case.get("chief", "iam")["revision"]
        first = self.ask("Где найти категории био участников?")
        self.assertEqual(first["state"], "clarify")
        second = self.ask("Да", dialog=first["dialog"])
        self.assertEqual(second["state"], "search")
        self.assertIn("Категории личных данных", second["answer"])
        self.assertNotIn("options", second)
        self.assertEqual(self.case.get("chief", "iam")["revision"], before)

    def test_custom_wiki_passage_and_real_choice(self):
        with transaction() as s:
            s.run("UPDATE wiki_pages SET body=?,version=version+1 WHERE id='planning'",
                  ("## Проверка светомера\nДля калибровки светомера откройте футляр и сверяйтесь с карточкой датчика.",))
        self.case.chat_steps(("ask",{"option.1":"А","option.2":"Б"},"Какой светомер выбрать для калибровки?"),
                             ("guide", {"query":"светомер"}), "Откройте футляр [1]")
        question = "Как выполнить проверку калибровки светомера?"
        first = self.ask(question)
        self.assertEqual(first["options"], ["А","Б"])
        second = self.ask(question)
        self.assertEqual(second["sources"][0]["id"], "planning")
        self.assertIn("карточкой датчика", pack(self.case.outgoing[-1]))
        self.assertNotIn("карточкой датчика", pack(self.case.outgoing[-2]))

    def test_arbitrary_group_roles_and_correction_via_schema(self):
        self.case.chat_steps(("schema", {"action":"iam.group.create"}),
                             ("command", {"action":"iam.group.create","name":"Медиа","roles":"unknown"}),
                             ("command", {"action":"iam.group.create","name":"Медиа","roles":"tg-light,tg-stream"}))
        result = self.ask("Группа Медиа для света и трансляций")
        self.assertEqual(result["state"], "proposal", result)
        self.assertIn("Неизвестная роль", pack(self.case.outgoing[-1]))
        self.assertNotIn("Неизвестная роль", pack(self.case.outgoing[1]))
        self.assertIn("tg-stream", pack(self.case.outgoing[1]))
        self.assertNotIn("@example.", pack(self.case.outgoing[1]))
        data = result["spec"]["data"]
        self.assertEqual(data, {"name":"Медиа","roles":"tg-light,tg-stream"})
        preview = self.client.post("/api/v1/agent/preview",json=result["spec"]).json()
        self.assertEqual(preview["units"], 1)
        self.assertIn("Свет · участие", preview["lines"][0])
        self.assertIn("Трансляция · участие", preview["lines"][0])

    def test_group_command_uses_new_application_without_leaking_its_key(self):
        from tests.test_app_registry import RegistryTests
        app = RegistryTests.app
        revision = self.case.get("chief","iam")["revision"]
        added = self.client.post("/api/v1/iam/commands", json={
            "key":"b" * 24, "revision":revision, "action":"application.save", "data":app})
        self.assertEqual(added.status_code, 202, added.text)
        action = "iam.group.create"
        roles = [RegistryTests.login, RegistryTests.export, "tg-stock"]
        self.case.chat_steps(("schema", {"action":action}),
                             ("command", {"action":action, "name":"Учёт", "roles":pack(roles)}))
        result = self.ask("Новая группа Учёт для склада с доступом к экспорту отчётов")
        self.assertEqual(result["state"], "proposal", result)
        self.assertIn(RegistryTests.export, pack(self.case.outgoing[-1]))
        self.assertNotIn(added.json()["gateway_key"], pack(self.case.outgoing))
        preview = self.client.post("/api/v1/agent/preview",json=result["spec"]).json()
        self.assertIn("Отчёты · Экспорт", preview["lines"][0])
        spec = {**result["spec"], "data":{"name":"Учёт","roles":RegistryTests.export}}
        self.assertEqual(self.client.post("/api/v1/agent/preview", json=spec).status_code, 422)

    def test_explicit_group_command_in_dialog(self):
        args = {"action":"iam.group.create"}
        for index,(code,name) in enumerate((("sound","Звук"),("light","Свет"),
                                            ("cameras","Камеры"),("stream","Трансляция"))):
            role = "tg-" + code
            args[f"name.{index*2+1}"] = name
            args[f"roles.{index*2+1}"] = role
            args[f"name.{index*2+2}"] = name + " old"
            args[f"roles.{index*2+2}"] = ",".join([role,role+"-lead",role+"-reply",role+"-decide"])
        self.case.chat_steps(("schema", {"action": "iam.group.create"}), ("command", args),
                             ("answer", {}), "Группы переданы в IAM.")
        before = self.case.get("chief", "iam")
        result = self.ask("Создай для каждого направления группу участия и группу old со всеми правами направления")
        self.assertEqual(result["state"], "proposal", result)
        self.assertNotIn("iam.group.create", pack(self.case.outgoing[0]))
        self.assertIn("iam.group.create", pack(self.case.outgoing[1]))
        self.assertIn("Трансляция", pack(self.case.outgoing[1]))
        root = "/api/v1/agent/"
        spec = result["spec"]
        self.assertEqual(self.case.browsers["rookie"].post(root + "preview", json=spec).status_code, 403)
        self.assertEqual(self.client.post(root + "preview", json={**spec, "data": {
            "directions":"all", "people":"admin"}}).status_code, 422)
        preview = self.client.post(root + "preview", json=spec).json()
        self.assertEqual(preview["units"], 8)
        self.assertIn("Звук old — Звук · участие", pack(preview["lines"]))
        self.assertEqual(self.case.get("chief", "iam")["revision"], before["revision"])
        decision = {"decision":"approve", "dialog":result["dialog"], "token":preview["token"]}
        for extra in ({"allow":{"scope":"dialog","invitations":True}}, {"permit":"a" * 40}):
            self.assertEqual(self.client.post(root + "decision", json={**decision, **extra}).status_code, 403)
        receipt = self.client.post(root + "decision", json=decision)
        self.assertEqual(receipt.json(), {"state":"queued","revision":before["revision"]+1,"group_count":8})
        self.assertEqual(self.client.post(root + "decision", json=decision).status_code, 403)
        after = self.case.get("chief", "iam")
        self.assertEqual(before["people"], after["people"])
        groups = {v["name"]:v for k,v in after["groups"].items() if k not in before["groups"]}
        self.assertEqual(groups["Звук"]["roles"], ["tg-sound"])
        self.assertEqual(groups["Звук"]["operations"], [])
        self.assertCountEqual(groups["Звук old"]["roles"], ["tg-sound","tg-sound-decide","tg-sound-lead","tg-sound-reply"])
        self.assertTrue(all(not g["collections"] and not g.get("delegation") for g in groups.values()))
        again = self.client.post(root + "preview", json=spec).json()
        self.assertEqual(again["units"], 0)
        self.assertNotIn("token", again)
        self.ask("Какой статус?", dialog=result["dialog"])
        self.assertIn("queued", pack(self.case.outgoing[-1]))
        self.assertNotIn(preview["token"], pack(self.case.outgoing))

    def test_new_source_table_uses_normal_import_tools(self):
        response=self.client.post("/api/v1/drive/upload",params={"name":"Кабели.csv"},
            content="Кабели;Число\nКабель;3".encode(),
            headers={"Content-Type":"application/octet-stream"})
        self.assertEqual(response.status_code,200,response.text)
        self.case.chat_steps(("materials",{"query":"Кабели"}),("openfile",{"file":"f1"}),
                             ("table",{"columns":"A,B","first":"2"}),("answer",{}),"Три кабеля")
        result=self.ask("Открой Кабели и сделай выборку")
        self.assertTrue(result["has_file"])
        self.assertEqual(result["opened_file"],"Кабели.csv")
        self.assertIn("inventory",str(self.case.outgoing[2]["response_format"]))
        self.assertEqual(result["artifact"]["rows"][1],["Кабель","3"])

    def test_personal_access_and_once_only_cancel(self):
        token="fake-personal-api-key"
        with transaction() as s:
            principal=self.case.people["chief"]
            row=s.one("SELECT groups_json FROM principals WHERE id=?",(principal,))
            groups=json.loads(row["groups_json"])+[registry.role("bambuddy")]
            s.run("UPDATE principals SET groups_json=?,iam_uuid=? WHERE id=?",(pack(groups),"id-mock",principal))
        with patch.dict(os.environ,PORTAL_PERSONAL_BB="1",BAMBUDDY_URL="https://bb.example.org"), \
                patch.object(personal_apps,"remote") as call:
            api="/api/v1/agent/apps"
            call.return_value={"id":5,"username":"owner"}
            response=self.client.post(api+"/key",json={"key":token})
            self.assertEqual(response.status_code,200,response.text)
            self.assertNotIn(token,response.text)
            self.assertTrue(self.client.get(api).json()["connected"])
            self.assertFalse(self.case.browsers["rookie"].get(api).json()["connected"])
            self.case.chat_steps(("apps",{"app":"bambuddy","resource":"cancel","job":"8"}))
            call.return_value={"rows":[{"id":8,"status":"pending","name":"sample"}]}
            result=self.ask("Отмени задание номер 8 в Bambuddy")
            self.assertEqual(result["state"],"external_review")
            self.assertEqual(call.call_args.args[-1],"queue")
            self.assertNotIn(token,str(self.case.outgoing))
            data={"token":result["cancel_job"]["token"],"confirm":True}
            self.assertEqual(self.client.post(api+"/decision",json=data).status_code,200)
            self.assertEqual(call.call_args.args[-1],"cancel")
            self.assertEqual(self.client.post(api+"/decision",json=data).status_code,403)
            self.assertEqual(call.call_count,3)
            self.assertEqual(self.client.post(api+"/key",json={"key":""}).status_code,200)

    def test_checked_record_binding(self):
        item=self.case.cmd("chief","task.save",{"title":"Заявка на свет","description":"Подготовить пульт"})
        self.case.chat_steps(("lookup",{"section":"tasks","query":"Заявка на свет"}),
                             ("schema",{"action":"task.save"}),("answer",{}),"Нашёл задачу")
        self.ask("Найди задачу")
        self.assertIn("@1",str(self.case.outgoing[-1]))
        self.assertNotIn(item["id"],str(self.case.outgoing))
