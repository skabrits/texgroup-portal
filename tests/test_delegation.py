"""Multi-turn chat through the real web, agent and SQL paths with scripted inference."""
import json
import os
import unittest
from unittest.mock import patch

from portal.db import pack
from tests import test_agent_runtime

GOAL = "Добавь людей в группы согласно данным в табличке. Добавь доступы к ключам согласно данным в табличке. Это поручение."
def mapping(groups="D", rooms="A", dates=None, **area):
    return pack({"tool":"batch","operations":[
        {"action":"POST /iam/commands","columns":{"id":"B","groups":groups}, **area},
        {"action":"POST /room-keys/grant","columns":{"people":"B","rooms":rooms, **(dates or {})}, **area},
    ]})


MAP = mapping()
def goals(*items):
    return pack({"tool":"batch","goals":list(items)})


BATCH = goals("Добавить людей в группы IAM", "Выдать допуски к ключам помещений")


class Work(unittest.TestCase):
    def setUp(self):
        self.case = test_agent_runtime.AgentRuntime("test_tool_csv_numbered_and_followup")
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.enable_llama(32768)
        self.enterContext(patch.dict(os.environ, PORTAL_AGENT_COMMANDS="1"))
        self.client = self.case.browsers["chief"]

    def ask(self, prompt, csv="", **kw):
        file = ("team.csv", csv.encode()) if csv else None
        return self.case.ask(prompt, file, mode="chat", **kw)

    def post(self, name, data, status=200):
        r = self.client.post("/api/v1/agent/"+name, json=data)
        self.assertEqual(r.status_code, status, r.text[:250])
        return r.json()

    def test_missing_action_and_followup(self):
        self.case.get("chief","iam")
        self.case.chat_steps(("schema",{"query":"Показать список групп IAM и коллекций"}),
                             ("report",{}, "1 | Группы IAM и коллекции из справочника"),
                             pack({"tool":"command","fields":{"select":"groups"}}),
                             ("ask",{"option.1":"Первая"},"Какая группа нужна?"),
                             ("answer",{}), "Звуковая группа.", ("answer",{}),"Видеогруппа.")
        draft = self.ask("Уточни список групп IAM")
        self.assertEqual(draft["state"], "clarify")
        self.assertIn("Получены данные · GET /iam", draft["steps"])
        self.assertIn("GET /iam", draft["team"][0]["summary"])
        variants = self.case.outgoing[2]["response_format"]["json_schema"]["schema"]["anyOf"]
        command = next(v for v in variants if v["properties"]["tool"].get("const") == "command")
        self.assertEqual(set(command["properties"]["fields"]["properties"]), {"select","page_offset"})
        self.assertEqual(self.ask("Первая", dialog=draft["dialog"])["state"],"model")
        self.assertEqual(self.ask("А вторая?", dialog=draft["dialog"])["state"],"model")
        for req in self.case.outgoing[-4:]:
            self.assertIn("Видеогруппа", pack(req["messages"]))
            self.assertNotIn("rookie@example.org", pack(req["messages"]))

    def test_passage_discovery_and_proposal(self):
        question = "Создай помещение «Переход» в здании «ФФ». Это проход, складом его не отмечай."
        self.case.chat_steps(("schema", {"query":question}), ("report", {}, "0 | Уточните детали"),
                             ("room", {"title":"Переход", "building":"ФФ", "passage":"true"}))
        self.ask(question)
        choice = json.loads(self.case.outgoing[1]["messages"][1]["content"])["материалы портала"]
        self.assertEqual(choice["варианты"]["1"][0], "POST /commands/room.save")
        draft = self.ask(question)
        spec = draft["spec"]
        self.assertTrue(spec["passage"])
        self.post("preview", {**spec, "warehouse":True}, 422)
        preview = self.post("preview", spec)
        self.assertIn("Проходное помещение", preview["lines"])
        result = self.post("decision", {"token":preview["token"], "decision":"approve", "dialog":draft["dialog"]})
        self.assertEqual(result["state"], "done")
        room = next(r for r in self.case.get("chief", "rooms") if r["id"] == result["results"][0]["id"])
        self.assertTrue(room["passage"])
        self.assertFalse(room["warehouse"] or room["visible"])

    def test_two_person_assignment_and_separate_approval(self):
        before = self.case.get("chief","iam")
        r1 = self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        r2 = self.case.cmd("chief","room.save",{"title":"Е-205","building":"ФФ"})
        self.case.chat_steps(BATCH, MAP, BATCH, MAP)
        csv = ("Куда;Адрес почты;Комментарий;Коллектив\n102;rookie@example.org;раз;Видеогруппа\n"
               "205;sound@example.org;два;Организаторы\n102;rookie@example.org;дубль;Видеогруппа")
        draft = self.ask(GOAL,csv)
        self.assertEqual(draft["state"], "proposal",draft)
        self.assertEqual(draft["spec"]["relation"],"groups")
        self.assertEqual(draft["additional"][0]["spec"]["relation"],"rooms")
        lead = json.loads(self.case.outgoing[0]["messages"][1]["content"])["материалы портала"]
        hints = " ".join(lead["действия по строкам"])
        self.assertIn("группы IAM", hints)
        self.assertIn("ключам помещений", hints)
        self.assertNotIn("операции таблицы", lead)
        people = self.case.people
        tickets = []
        for card in [draft, *draft["additional"]]:
            spec = card["spec"]
            self.assertEqual(self.case.browsers["rookie"].post("/api/v1/agent/preview",json=spec).status_code,403)
            plan = self.post("preview",spec)
            self.assertFalse(plan["auto_scope"])
            self.assertEqual(len(plan["lines"]),2)
            decision = {"decision":"approve","token":plan["token"],"dialog":draft["dialog"]}
            self.post("decision",{**decision,"allow":{"scope":"dialog"}},403)
            tickets.append(decision)
        self.assertEqual(before["revision"], self.case.get("chief","iam")["revision"])
        self.assertFalse(self.case.get("chief","room-keys")["grants"])
        self.assertEqual(self.post("decision",tickets[0])["link_count"],2)
        self.post("decision",tickets[0],403)
        self.assertFalse(self.case.get("chief","room-keys")["grants"])
        self.assertEqual(self.post("decision",tickets[1])["link_count"],2)
        members = self.case.get("chief","iam")["people"]
        self.assertEqual(set(members[people["sound"]]["groups"]), {"trusted","group-0","group-2"})
        self.assertEqual(set(members[people["rookie"]]["groups"]), {"group-0","group-1"})
        self.assertEqual({(g["person"],g["room"]) for g in self.case.get("chief","room-keys")["grants"]},
                         {(people["rookie"],r1["id"]), (people["sound"],r2["id"])})
        replay = self.ask(GOAL,dialog=draft["dialog"])
        self.assertEqual(replay["state"], "review",replay)
        self.assertNotIn("spec", replay)

    def test_mixed_columns_return_to_worker_before_asking_for_values(self):
        self.case.get("chief","iam")
        self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        self.case.cmd("chief","room.save",{"title":"Д-102","building":"НИИФ"})
        self.case.chat_steps(BATCH, mapping("C,D"), MAP)
        reply = self.ask(GOAL, "Зал;Связь;Примечание;Кому\n102;rookie@example.org;смена;Видеогруппа")
        self.assertEqual(reply["state"],"clarify",reply)
        self.assertIn("Е-102 · ФФ",reply["options"])
        self.assertNotIn("смена",reply["answer"])
        self.assertEqual(len(self.case.outgoing),3)
        material = json.loads(self.case.outgoing[2]["messages"][1]["content"])["материалы портала"]
        info = material["операции таблицы"]
        self.assertEqual(info["POST /iam/commands"]["совпадения по примерам"], {"id":["B"],"groups":["D"]})
        self.assertEqual(info["POST /room-keys/grant"]["совпадения по примерам"], {"people":["B"],"rooms":["A"]})
        self.assertNotIn("sound@example.org",pack(material))
        corrected = self.ask("Е-102 · ФФ",dialog=reply["dialog"])
        self.assertEqual(corrected["state"], "proposal",corrected)
        self.assertEqual(len(self.case.outgoing),3)

    def test_wrong_registry_column_can_be_rebound_without_replanning(self):
        self.case.get("chief","iam")
        self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        self.case.chat_steps(BATCH, mapping("C"), MAP)
        first = self.ask(GOAL, "Куда;Связь;Организатор;Группа\n102;rookie@example.org;вторая смена;Видеогруппа")
        self.assertEqual(first["state"], "clarify")
        draft = self.ask("Для групп бери D, а не C",dialog=first["dialog"])
        self.assertEqual(draft["state"], "proposal",draft)
        self.assertEqual(len(self.case.outgoing),3)
        self.assertEqual(draft["spec"]["entries"][0]["target"], "group-1")
        self.assertEqual(draft["additional"][0]["spec"]["relation"], "rooms")

    def test_dialog_persists_quotes_drive_references_and_choices(self):
        from portal import agent_tables
        from portal.db import transaction
        from fastapi.testclient import TestClient
        from portal.main import app
        self.case.get("chief", "iam")
        self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        csv = ("Зал;Связь;Лишнее;Подразделение\n102;rookie@example.org;;Монтаж\n"
               "102;unknown@example.org;;Режиссура\n102;suond@example.org;;Режиссура")
        path = "/api/v1/agent/"
        def upload():
            response = self.client.post(path+"attachments",files={"file":("demo.csv",csv.encode())})
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()
        saved = upload()
        self.assertEqual(upload(), saved)
        ref = {k:saved[k] for k in ("id","version")}
        visible = self.case.get("chief","drive")["items"]
        self.assertEqual(sum(item["name"] == "demo.csv" for item in visible), 1)
        self.assertNotIn(saved["id"], pack(self.case.get("rookie","drive")))
        self.case.chat_steps(BATCH, MAP, pack({"intent":"resolve","matches":[
            {"source":"s1","target":"v1"}, {"source":"s2","target":"v1"}]}))
        parser = self.enterContext(patch.object(agent_tables,"read",wraps=agent_tables.read))
        first = self.ask(GOAL,attachment=ref)
        self.assertEqual(first["unresolved"], ["Монтаж","Режиссура"])
        thread = first["dialog"]
        link = path+"dialogs/"+thread
        second = self.ask("Для монтажа и режиссуры подходит Видеогруппа",dialog=thread,dialog_revision=1)
        self.assertEqual(len(second["resolved"]),2)
        self.assertEqual(second["unresolved"],["unknown@example.org","suond@example.org"])
        with TestClient(app,follow_redirects=False) as new:
            self.assertEqual(new.get("/auth/demo/chief").status_code,303)
            listing = new.get(path+"dialogs").json()["dialogs"]
            self.assertEqual([r["id"] for r in listing],[thread])
            state = new.get(link).json()
            self.assertEqual(state["dialog_revision"],2)
            self.assertIn("unknown@",state["pending"])
            self.assertNotIn("content",state)
            self.assertEqual(state["drive_file"]["id"],saved["id"])
            self.assertEqual(len(state["messages"]),2)
        self.assertEqual(self.case.browsers["rookie"].get(link).status_code,409)
        stale = self.client.post(path+"ask",data={"query":pack({"mode":"chat","question":"Пропустить",
                                      "dialog":thread,"dialog_revision":1})})
        self.assertEqual(stale.status_code,409)
        third = self.ask("Пропустить",dialog=thread,dialog_revision=2)
        self.assertIn("suond@",third["answer"])
        draft = self.ask("Звук sound@example.org · Mail.ru",dialog=thread,dialog_revision=3)
        self.assertEqual(draft["state"],"proposal",draft)
        restored = self.client.get(link).json()
        self.assertEqual(len(restored["reviews"]),2)
        for card in restored["reviews"]:
            self.assertEqual(len(card["spec"]["entries"]),2)
            self.assertFalse(self.post("preview",card["spec"])["auto_scope"])
        self.assertEqual(parser.await_count,1)
        self.assertEqual(len(self.case.outgoing),3)
        self.assertFalse(self.case.get("chief","room-keys")["grants"])
        with transaction() as s:
            s.run("UPDATE drive_entries SET version=version+1 WHERE id=?", (ref["id"],))
        refreshed = self.client.get(link).json()
        self.assertFalse(refreshed["has_file"])
        self.assertFalse(refreshed["reviews"])
        self.assertEqual(refreshed["messages"][0]["question"],GOAL)
        self.post("forget",{"dialog":thread})
        self.assertFalse(self.client.get(path+"dialogs").json()["dialogs"])
        self.assertEqual(self.client.get(link).status_code,409)
        self.assertIn(ref["id"],pack(self.case.get("chief","drive")))

    def test_comment_on_earlier_response_after_another_topic(self):
        self.case.chat_steps(("answer",{}),"Монтаж · **синяя** линия.\nЭфир · синяя линия.",("answer",{}),"Новая тема.",
                             ("answer",{}),"Она синяя.")
        first = self.ask("Какую линию выбрали?")
        handle = first["dialog"]
        self.ask("Следующая тема",dialog=handle)
        quote = {"quote":"синяя линия","quote_occurrence":1,"reply_to":first["message_id"],"dialog":handle}
        reply = self.ask("А какого она цвета?",**quote)
        self.assertEqual(reply["message_id"],3)
        for req in self.case.outgoing[-2:]:
            context = json.loads(req["messages"][-1]["content"])["материалы портала"]
            self.assertEqual(context["цитата ответа"]["фрагмент"],"синяя линия")
            self.assertEqual(context["цитата ответа"]["сообщение"],1)
            self.assertEqual(context["цитата ответа"]["строка ответа"],"Эфир · синяя линия.")
        saved = self.client.get("/api/v1/agent/dialogs/"+handle).json()["messages"]
        self.assertEqual(saved[2]["quote"]["сообщение"],1)
        response = self.client.post("/api/v1/agent/ask",data={"query":pack({
            **quote,"question":"Объясни","mode":"chat","quote":"вымышленный фрагмент"})})
        self.assertEqual(response.status_code,422)

    def test_pause_question_resume_and_apply_choice_to_several_rows(self):
        self.case.get("chief","iam")
        self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        self.case.chat_steps(BATCH,MAP,("answer",{}),"Я сверяю строки.")
        first = self.ask(GOAL,"Зал;Связь;Прочее;Роль\n102;rookie@example.org;;Цех\n"
                            "102;no1@example.org;;Цех\n102;no2@example.org;;Цех")
        thread = first["dialog"]
        other = self.ask("А что сейчас происходит?",dialog=thread)
        self.assertEqual(other["paused"]["question"],first["answer"])
        step = self.ask("Видеогруппа",resume=True,dialog=thread)
        self.assertEqual(len(step["unresolved"]),2)
        draft = self.ask("Пропустить",dialog=thread,dialog_revision=step["dialog_revision"],apply_to=[0,1])
        self.assertEqual(draft["state"],"proposal",draft)
        self.assertEqual(len(draft["spec"]["entries"]),1)
        self.assertEqual(len(self.case.outgoing),4)

    def test_ambiguous_links_followup_and_stale_approval(self):
        self.case.get("chief","iam")
        self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        self.case.cmd("chief","room.save",{"title":"Д-102","building":"НИИФ"})
        self.case.chat_steps(BATCH, MAP)
        first = self.ask(GOAL, "Зал;Связь;Лишнее;Подразделение\n102;rookie@example.org;;Видео")
        self.assertEqual(first["state"],"clarify",first)
        self.assertNotIn("spec",first)
        second = self.ask("Видеогруппа",dialog=first["dialog"])
        self.assertEqual(second["state"],"clarify",second)
        self.assertIn("Е-102 · ФФ",second["options"])
        ready = self.ask("Е-102 · ФФ",dialog=first["dialog"])
        self.assertEqual(ready["state"],"proposal",ready)
        self.assertEqual(len(self.case.outgoing),2)
        ticket = self.post("preview",ready["spec"])
        other = self.post("preview",ready["spec"])
        self.post("decision",{"decision":"approve","token":other["token"]})
        self.post("decision",{"decision":"approve","token":ticket["token"]},409)

    def test_nested_team_then_more_than_two_jobs(self):
        self.case.chat_steps(
            ("delegate",{"role.1":"analyst","task.1":"Посчитай итоги","role.2":"research","task.2":"Правила выдачи"}),
            ("table",{"group":"A","sum":"B"}),
            ("delegate",{"role":"review","task":"Проверь итог независимо"}),
            ("report",{},"Две единицы."), ("report",{},"Проверено две."),
            ("guide",{"query":"выдача оборудования"}), ("report",{},"По инструкции."),
            ("answer",{}), "Итог.")
        result = self.ask("Сверь итоги и правила выдачи.", "Зал;Количество\nКлуб;2")
        self.assertEqual(result["state"],"model",result)
        self.assertEqual(result["generations"],9)
        self.assertEqual(len(result["team"]),3)
        self.assertEqual(result["team"][1]["parent"],1)
        self.assertIn("Две единицы.",pack(self.case.outgoing[4]))
        self.assertNotIn("Клуб",pack(self.case.outgoing[5]))

    def test_depth_and_cycles_are_bounded(self):
        self.case.chat_steps(
            ("delegate",{"role":"review","task":"Сверь цифры"}),
            ("delegate",{"role":"review","task":"СВЕРЬ цифры!"}),
            ("delegate",{"role":"review","task":"Сверь заголовки"}),
            ("delegate",{"role":"review","task":"Сверь единицы"}),
            ("report",{},"Штуки."), ("report",{},"Заголовок корректен."),
            ("report",{},"Итого две."), ("answer",{}), "Две.")
        result = self.ask("Независимо проверь итог.", "Зал;Штуки\nКлуб;2")
        self.assertEqual(result["state"], "model", result)
        self.assertEqual([w.get("parent") for w in result["team"]], [None,1,2])
        deepest = json.loads(self.case.outgoing[4]["messages"][1]["content"])
        self.assertNotIn("delegate",deepest["материалы портала"]["API"])

    def test_matrix_filter_and_terms(self):
        self.case.get("chief","iam")
        room = self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        self.case.chat_steps(BATCH, mapping("A,C", "D", {"ends":"E"}, filter="F", equals="сейчас"))
        draft = self.ask(GOAL + " Только со статусом сейчас.",
                         "Видеогруппа;Email;Организаторы;102;До;Статус\n"
                         "+;rookie@example.org;нет;да;31.12.2032;сейчас\n"
                         "да;sound@example.org;+;да;01.01.2033;потом")
        self.assertEqual(draft["state"], "proposal", draft)
        self.assertEqual([e["target"] for e in draft["spec"]["entries"]], ["group-1"])
        keys = draft["additional"][0]["spec"]["entries"]
        self.assertEqual([(k["person"],k["target"],k["ends"]) for k in keys],
                         [(self.case.people["rookie"],room["id"],"2032-12-31")])

    def test_plan_uses_receipt_before_advancing(self):
        self.case.chat_steps(("plan",{"step.1":"Добавь корпус А","step.2":"Создай задачу для корпуса А"}),
                             ("schema",{"action":"POST /buildings"}),
                             ("command",{"title":"Корпус А"}), ("create",{"title.1":"Для корпуса А"}))
        draft = self.ask("Добавь корпус А, затем создай задачу для него.")
        self.assertEqual(draft["state"],"proposal",draft)
        preview = self.post("preview",draft["spec"])
        result = self.post("decision",{"token":preview["token"],"decision":"approve","dialog":draft["dialog"]})
        self.assertEqual(result["next_step"],"Создай задачу для корпуса А")
        next_step = self.ask("Продолжай",dialog=draft["dialog"])
        self.assertEqual(next_step["spec"]["tool"],"create")
        prompt = json.loads(self.case.outgoing[-1]["messages"][1]["content"])
        self.assertEqual(prompt["текущий запрос"],result["next_step"])

    def test_plan_waits_for_both_reviews(self):
        self.case.get("chief","iam")
        self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        self.case.chat_steps(("plan",{"step.1":GOAL,"step.2":"Создай задачу по проверке"}), BATCH, MAP)
        draft = self.ask("Сделай назначения из файла, потом создай задачу по проверке.",
                         "Куда;Кто;Смена;Команда\nЕ-102;rookie@example.org;раз;Видеогруппа")
        self.assertEqual(draft["state"],"proposal",draft)
        for i, card in enumerate((draft["additional"][0], draft)):
            preview = self.post("preview",card["spec"])
            decision = self.post("decision",{"token":preview["token"],"decision":"approve","dialog":draft["dialog"]})
            self.assertEqual(decision.get("next_step"), "Создай задачу по проверке" if i else None)

    def add_route(self, method, path, handler, summary):
        from portal.main import app
        self.addCleanup(setattr, app, "openapi_schema", app.openapi_schema)
        self.addCleanup(setattr, app.router, "routes", list(app.router.routes))
        app.add_api_route("/api/v1" + path, handler, methods=[method], summary=summary)
        app.openapi_schema = None
        return method+" "+path

    def test_openapi_model_receives_typed_fields_and_repairs_wrong_type(self):
        from fastapi import Request
        from pydantic import BaseModel

        class Entry(BaseModel):
            amount: int
            express: bool

        def order(request: Request, code: str, data: Entry):
            raise AssertionError("preview only")

        action = self.add_route("POST", "/orders/{code}", order, "Оформить заказ")
        def args(n):
            return pack({"tool":"command", "fields":{"path.code":"B37","body":{"amount":n,"express":False}}})

        self.case.chat_steps(("schema",{"action":action}),args(True),args(5))
        draft = self.ask("Оформи обычный заказ B37 на 5 экземпляров")
        self.assertEqual(draft["state"], "proposal", draft)
        self.assertEqual(len(self.case.outgoing), 3)
        self.assertEqual(draft["spec"]["action"],action)
        self.assertEqual(draft["spec"]["data"]["path.code"],"B37")
        self.assertEqual(json.loads(draft["spec"]["data"]["body"]), {"amount":5,"express":False})
        self.assertFalse(self.post("preview",draft["spec"]).get("auto_scope"))

    def test_new_typed_route_from_sheet_with_second_row_rollback(self):
        from fastapi import Request
        from pydantic import BaseModel
        from portal import identity, transfers
        from portal.db import transaction, require

        class Flags(BaseModel):
            ready: bool
            numbers: list[int]

        class Entry(BaseModel):
            title: str
            settings: Flags

        calls = []

        def custom(request: Request, zone: str, rank: int, entry: Entry):
            with transaction() as store:
                actor = identity.actor(store, request, True)
                transfers.register(store, actor, entry.title)
                calls.append((actor.id, zone, rank, entry.model_dump()))
                require(rank > 0, "Проверьте порядок.")
                return {"accepted":True}

        action = self.add_route("POST", "/exhibits/{zone}", custom, "Зарегистрировать экспонаты выставки")
        columns = {"title":"A","path.zone":"B","query.rank":"C","settings.ready":"D","settings.numbers":"E"}
        def recipe(**kw):
            return pack({"tool":"batch","operations":[{"action":action, "columns":columns, **kw}]})

        self.case.chat_steps(goals("Зарегистрировать экспонаты выставки"), recipe(), goals("Зарегистрировать экспонаты выставки"), recipe(filter="D",equals="да"))
        draft = self.ask("Зарегистрируй экспонаты выставки по таблице.",
                         "Заголовок;Код;Порядок;Готов;Список\nСцена А;001;7;да;1,3\nСцена Б;002;0;нет;8")
        self.assertEqual(draft["state"], "proposal",draft)
        self.assertNotIn(action,pack(self.case.outgoing[0]))
        self.assertIn("Зарегистрировать экспонаты выставки",pack(self.case.outgoing[0]["messages"]))
        self.assertIn(action,pack(self.case.outgoing[1]["response_format"]))
        self.assertNotIn("portal_session",pack(self.case.outgoing))
        review = self.post("preview",draft["spec"])
        self.assertEqual(review["units"],2)
        self.assertFalse(review["auto_scope"])
        self.assertFalse(calls)
        self.post("decision",{"token":review["token"],"decision":"approve","allow":{"scope":"dialog"}},403)
        error = self.post("decision",{"token":review["token"],"decision":"approve"},422)
        self.assertIn("Строка 3",error["detail"])
        self.assertNotIn("Сцена А",pack(self.case.get("chief","buildings")))
        self.assertEqual(calls[0],(self.case.get("chief","me")["id"], "001", 7,
                                   {"title":"Сцена А","settings":{"ready":True,"numbers":[1,3]}}))
        corrected = self.ask("Зарегистрируй экспонаты выставки только со статусом да.",dialog=draft["dialog"])
        self.assertEqual(corrected["state"],"proposal",corrected)
        ticket = self.post("preview",corrected["spec"])["token"]
        self.assertEqual(self.post("decision",{"token":ticket,"decision":"approve"})["row_count"],1)
        self.post("decision",{"token":ticket,"decision":"approve"},403)
        self.assertIn("Сцена А",pack(self.case.get("chief","buildings")))

    def test_sheet_get_is_filtered_and_rechecked(self):
        from fastapi import Request
        from portal import identity
        from portal.db import transaction
        returned = [1]

        def status(request: Request, code: str):
            with transaction() as store:
                identity.actor(store,request)
            return {"code":code, "n":returned[0], "secret_key":"must-not-appear"}

        action = self.add_route("GET", "/reports/by-code/{code}", status, "Проверить сертификаты")
        self.case.chat_steps(goals("Проверить сертификаты"), pack({"tool":"batch","operations":[{"action":action,"columns":{"path.code":"A"}}]}))
        result = self.ask("Проверь сертификаты по таблице.", "Код;Примечание\nА001;а\nА002;б")
        self.assertEqual(result["state"],"review",result)
        self.assertEqual([json.loads(v[2])["code"] for v in result["artifact"]["rows"][1:]],["А001","А002"])
        self.assertNotIn("must-not-appear",pack(result))
        returned[0] = 2
        self.assertEqual(self.ask("Сколько их?",dialog=result["dialog"])["state"],"changed")

    def test_batch_validation_repair_and_scope(self):
        action = "POST /buildings"
        def step(col):
            return pack({"tool":"batch","operations":[{"action":action,"columns":{"title":col}}]})
        self.case.chat_steps(goals("Добавить здания"), step("Z"), step("B"))
        draft = self.ask("Добавь здания из таблицы.", "Код;Здание\n001;Литер А\n002;Литер Б")
        self.assertEqual(draft["state"],"proposal",draft)
        self.assertEqual(len(self.case.outgoing),3)
        info = self.post("preview", draft["spec"])
        self.assertEqual(info["auto_scope"],"buildings:new")
        self.assertEqual(info["units"],2)
        self.assertIn("Литер Б",pack(info))
        self.post("preview",{**draft["spec"], "action":"POST /agent/decision"},403)
        self.assertEqual(self.case.browsers["rookie"].post("/api/v1/agent/preview",json=draft["spec"]).status_code,403)

    def test_repeated_mapping_applies_to_all_rows_once(self):
        operation = {"action":"POST /buildings","columns":{"title":"A"}}
        self.case.chat_steps(goals("Создать или изменить здание, корпус"),
                             pack({"tool":"batch","operations":[operation,operation]}))
        draft = self.ask("Добавь здания по таблице. Возьми название из каждой строки.",
                         "Название\nПервое\nВторое")
        self.assertEqual(draft["state"], "proposal", draft)
        self.assertFalse(draft.get("additional"))
        self.assertEqual([row["number"] for row in draft["spec"]["rows"]], [2,3])
        self.assertEqual(draft["generations"], 2)
        schema = self.case.outgoing[0]["response_format"]["json_schema"]["schema"]
        goals_schema = next(v["properties"]["goals"] for v in schema["anyOf"] if "goals" in v["properties"])
        self.assertIn("Создать или изменить здание, корпус", goals_schema["items"]["enum"])

    def test_explicit_analyst_runs_and_returns_csv(self):
        self.case.chat_steps(pack({"tool":"table","fields":{"group":"A","sum":"B"}}),("report",{},"Всего 6"),
                             pack({"layout":"table","order":[]}))
        result = self.ask("Поручи отдельному субагенту-аналитику создать CSV по комнатам.",
                          "Кабинет;Кол-во\n102;2\n205;3\n102;1")
        self.assertEqual(result["state"],"model",result)
        self.assertEqual(result["team"][0]["title"],"Аналитик таблиц")
        self.assertEqual(result["team"][0]["calls"],2)
        self.assertEqual(result["generations"],3)
        worker = self.case.outgoing[0]
        self.assertEqual(json.loads(worker["messages"][1]["content"])["текущий запрос"],"создать CSV по комнатам.")
        branches = worker["response_format"]["json_schema"]["schema"]["anyOf"]
        table = next(b for b in branches if b["properties"]["tool"].get("const") == "table")
        args = table["properties"]["fields"]
        self.assertEqual(args["properties"]["sum"]["enum"],["","A","B"])
        self.assertEqual(set(args["required"]),{"rows","filter","equals","group","sum","next"})
        self.assertEqual(result["artifact"]["rows"][1:],[["102","2","3"],["205","1","3"]])
        self.assertEqual(result["answer"].splitlines()[1:], ["- 102 — 3", "- 205 — 3"])

    def test_two_other_actions_and_no_half_draft(self):
        rooms = {"action":"POST /commands/room.save","columns":{"title":"B","building":"A","warehouse":"C"}}
        folders = {"action":"POST /drive/change","columns":{"action":"=folder","name":"B"}}
        self.case.chat_steps(goals("Добавить помещения", "Создать папки на Диске"),
                             pack({"tool":"batch","operations":[rooms]}),
                             pack({"tool":"batch","operations":[rooms,folders]}))
        draft = self.ask("Добавь помещения и создай для каждого папку на Диске.",
                         "Корпус;Название;Склад\nА;Библиотека;нет\nБ;Архив;да")
        self.assertEqual(draft["state"],"proposal",draft)
        self.assertEqual(len(self.case.outgoing),3)
        self.assertEqual(len(draft["additional"]),1)
        for card,scope in zip((draft,draft["additional"][0]),("room.save:new","drive.folder:new")):
            info = self.post("preview",card["spec"])
            self.assertEqual(info["auto_scope"],scope)
            self.assertEqual(info["units"],2)
            result = self.post("decision",{"token":info["token"],"decision":"approve","dialog":draft["dialog"]})
            self.assertEqual(result["row_count"],2)
        self.assertIn("Библиотека",pack(self.case.get("chief","drive")))
        self.assertTrue(any(r["title"] == "Архив" and r["warehouse"] for r in self.case.get("chief","rooms")))

    def test_repeated_analyst_projection_returns_one_file(self):
        self.case.chat_steps(("table",{"group":"A","sum":"B"}),
                             ("table",{"group":"A","sum":"B","first":"2","columns":"A,B"}),
                             ("report",{},"Три экземпляра."),pack({"layout":"total","order":[]}))
        reply = self.ask("Поручи аналитику посчитать по комнатам.", "Куда;Штук\n101;1\n101;2")
        self.assertEqual(reply["artifact"]["rows"][1:],[["101","2","3"]])
        self.assertEqual(reply["answer"],"3")
        self.assertFalse(reply.get("intermediate"))
        report = json.loads(self.case.outgoing[2]["messages"][1]["content"])
        self.assertEqual(list(report["материалы портала"]["API"]),["report"])
        result = report["материалы портала"]["рабочий CSV"]
        self.assertEqual(result["исходных строк после отбора"],2)
        self.assertEqual(result["строк в результате"],1)
        self.assertEqual(result["столбец суммы"],"Штук")
        self.assertEqual(result["сумма значений"],"3")

    def test_final_aggregation_uses_selected_rows_and_keeps_file_for_followup(self):
        self.case.chat_steps(pack({"tool":"table","fields":{
            "rows":"all","filter":"C", "equals":"да", "group":"A","sum":"B","next":"finish"}}),
            pack({"layout":"values","order":["1"]}),
            ("table", {"group":"A","sum":"B"}), ("answer",{}), pack({"layout":"values","order":[]}))
        reply = self.ask("Сумма по комнатам для готового оборудования", "Зал;Количество;Готово\n1;3;да\n1;10;нет")
        self.assertEqual(reply["generations"], 2)
        self.assertEqual(reply["answer"],"3")
        self.assertEqual(reply["artifact"]["rows"][1:], [["1","1","3"]])
        self.assertEqual(reply["artifact"]["totals"]["отбор"], {"столбец":"Готово","равно":"да"})
        data = json.loads(self.case.outgoing[1]["messages"][1]["content"])["материалы портала"]
        self.assertNotIn("фрагменты",data)
        self.assertIn("рабочий CSV",data)
        again = self.ask("Теперь по всем из исходного файла", dialog=reply["dialog"])
        self.assertEqual(again["artifact"]["rows"][1:], [["1","2","13"]])
        self.assertEqual(again["answer"],"13")

    def test_numeric_display_binds_the_order_to_actual_groups(self):
        data = "Регион;Вклад\nСевер;6\nЮг;4\nСевер;5"
        step = pack({"tool":"table","fields":{"group":"A","sum":"B","next":"finish"}})
        self.case.chat_steps(step, pack({"layout":"values","order":["Юг","Север"]}),
                            step, pack({"layout":"values","order":["Юг","Юг"]}),
                            step, pack({"layout":"explain","order":[]}), "Причины в файле не указаны.")
        self.assertEqual(self.ask("Вклад Юга и Севера через пробел",data)["answer"],"4 11")
        self.assertEqual(self.ask("Сравни вклады по регионам",data)["answer"].splitlines()[1:],
                         ["- Север — 11", "- Юг — 4"])
        self.assertIn("Причины",self.ask("Объясни разницу вкладов",data)["answer"])

    def test_filter_collapsing_groups_returns_to_planner_before_publication(self):
        data = "Вид;Количество;Выдано\nЧехол;2;нет\nКейс;6;да\nЧехол;5;да"
        def step(column, value):
            return pack({"tool":"table","fields":{"group":"A","sum":"B","filter":column,
                                                  "equals":value,"next":"finish"}})
        self.case.chat_steps(step("A","Кейс"), step("C","да"), pack({"layout":"values","order":["Чехол","Кейс"]}))
        reply = self.ask("Сложи выданное (да) отдельно по группам Чехол и Кейс",data)
        self.assertEqual(reply["answer"], "5 6")
        self.assertEqual(reply["artifact"]["rows"][1:],[["Кейс","1","6"],["Чехол","1","5"]])
        self.assertFalse(reply["intermediate"])
        first = json.loads(self.case.outgoing[0]["messages"][-1]["content"])["материалы портала"]
        self.assertEqual(first["значения ячеек из запроса по столбцам"],{"A":["Чехол","Кейс"],"C":["да"]})

    def test_generic_record_choice_keeps_sheet(self):
        obj = self.case.cmd("chief","room.save",{"title":"Тестовый зал","building":"ФФ"})
        action = "POST /commands/room.save"
        recipe = {"action":action,"columns":{"id":"A@rooms","title":"B","warehouse":"=true"}}
        self.case.chat_steps(goals("Изменить помещения"),pack({"tool":"batch","operations":[recipe]}))
        draft = self.ask("Переименуй помещения и пометь их как склад.",
                         "Раньше;Теперь\nТестовый;Новый склад")
        self.assertEqual(draft["state"],"clarify",draft)
        self.assertIn("Тестовый зал",pack(draft["options"]))
        result = self.ask("Тестовый зал",dialog=draft["dialog"])
        self.assertEqual(result["state"],"proposal",result)
        self.assertEqual(len(self.case.outgoing),2)
        body = json.loads(result["spec"]["rows"][0]["args"]["body"])
        self.assertEqual(body["id"],obj["id"])
        self.assertEqual(body["title"],"Новый склад")
        self.assertTrue(body["warehouse"])

    def test_new_sheet_does_not_reuse_clarifications(self):
        self.case.get("chief","iam")
        self.case.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        self.case.cmd("chief","room.save",{"title":"Д-102","building":"НИИФ"})
        self.case.chat_steps(BATCH, MAP, goals("Добавить здания"),
            pack({"tool":"batch","operations":[{"action":"POST /buildings","columns":{"title":"A"}}]}))
        first = self.ask(GOAL, "Помещение;Связь;Лишнее;Группа\n102;rookie@example.org;;Видеогруппа")
        self.assertEqual(first["state"],"clarify")
        fresh = self.ask("Добавь здания","Корпус;Код\nЗелёный;01", dialog=first["dialog"])
        self.assertEqual(fresh["state"],"proposal",fresh)
        self.assertEqual(fresh["spec"]["action"],"POST /buildings")
        self.assertNotIn("rookie@example.org",pack(self.case.outgoing[-1]))

    def test_mapper_followup_returns_to_the_same_worker(self):
        operation = {"action":"POST /buildings","columns":{"title":"B"}}
        self.case.chat_steps(goals("Добавить здания"),
                             ("ask",{"option.1":"B","option.2":"C"},"Из какого столбца взять здание?"),
                             pack({"tool":"batch","operations":[operation]}))
        draft = self.ask("Добавь здания по таблице.",
                         "Код;Первый корпус;Второй корпус\nA;Запад;Восток")
        self.assertEqual(draft["state"],"clarify",draft)
        result = self.ask("B",dialog=draft["dialog"])
        self.assertEqual(result["state"],"proposal",result)
        self.assertEqual(len(self.case.outgoing),3)
        self.assertIn("Запад",pack(result["spec"]))
        self.assertNotIn("Восток",pack(result["spec"]))

    def test_worker_question_and_constant_on_access_route(self):
        self.case.get("chief","iam")
        self.case.chat_steps(goals("Добавить участников в группу IAM"),
                             ("ask",{"option.1":"A","option.2":"B"},"Какой адрес использовать?"),
                             pack({"tool":"batch","operations":[{"action":"POST /iam/commands",
                                   "columns":{"id":"B","groups":"=Видеогруппа"}}]}))
        draft = self.ask("Добавь участников из файла в группу Видеогруппа.",
                         "Почта;Почта 2\nsound@example.org;rookie@example.org")
        self.assertEqual(draft["state"],"clarify",draft)
        reply = self.ask("B",dialog=draft["dialog"])
        self.assertEqual(reply["state"],"proposal",reply)
        self.assertEqual(reply["spec"]["entries"][0]["person"],self.case.people["rookie"])
