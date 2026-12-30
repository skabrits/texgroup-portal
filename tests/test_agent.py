"""Session, data visibility and atomic review tests using the public API."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from portal import agent, commands, permissions
from portal.db import pack, transaction, Problem
from tests.test_portal import PortalFixture


class AgentTests(PortalFixture):
    def setUp(self):
        super().setUp()
        flag = patch.dict(os.environ, PORTAL_AGENT="1")
        flag.start()
        self.addCleanup(flag.stop)

    def post(self, role, path, data, status=200):
        reply = self.browsers[role].post("/api/v1/agent/" + path, json=data)
        self.assertEqual(reply.status_code, status, reply.text)
        return reply.json()

    def ask(self, text, role="chief", attachment=None, status=200, **kwargs):
        response = self.browsers[role].post("/api/v1/agent/ask", data={"query":pack(dict(question=text, **kwargs))},
                                              files={"file":attachment} if attachment else None)
        self.assertEqual(response.status_code, status, response.text)
        return json.loads(response.text.splitlines()[-1])

    def plan(self, role="chief", expected=200, **spec):
        return self.post(role, "preview", spec, expected)

    def decide(self, preview, role="chief", status=200, decision="approve"):
        return self.post(role, "decision", {"token":preview["token"],"decision":decision}, status)

    def test_precise_help_and_navigation(self):
        with patch.object(agent, "call_service", side_effect=AssertionError):
            result = self.ask("Как добавить члена техгруппы?")
            self.assertEqual(result["state"], "verified")
            self.assertIn("Сразу выберите", result["answer"])
            self.assertIn("**Пригласить**", result["answer"])
            self.assertEqual(result["page"], "iam")
            self.assertEqual(result["tab"], "pending")
            self.assertEqual(self.ask("Открой группы")["tab"], "groups")
            self.ask("Открой группы", role="rookie", status=403)
            self.assertEqual(self.ask("Открой календарь")["page"], "calendar")
            self.ask("Открой Центр доступа", role="rookie", status=403)
            self.assertFalse(self.ask("Как добавить участника техгруппы?", role="rookie").get("page"))

    def test_mode_help_uses_the_current_menu_even_with_a_screenshot(self):
        modes = self.get("chief", "me")["agent"]["modes"]
        self.assertEqual(set(modes), {"auto", "actions", "help", "find", "card", "tasks", "inventory"})
        with patch.object(agent, "call_service", side_effect=AssertionError), agent.assistant.BUSY:
            result = self.ask("Это твои режимы работы. Поясни за каждый из них",
                              attachment=("modes-ai.png", b"image"), with_tools=True)
            self.assertEqual(result["state"], "capabilities")
            for item in modes.values():
                self.assertIn(item["label"], result["answer"])
                self.assertIn(item["description"], result["answer"])
            self.assertIn("вручную", result["answer"])
            self.assertEqual(self.ask("Ты действуешь от моего имени?", mode="actions")["state"], "capabilities")
            actual = self.ask("Поясни режимы работы проектора", attachment=("projector.png", b"image"))
            self.assertEqual(actual["state"], "busy")

    def test_lookup_while_model_busy(self):
        with agent.assistant.BUSY:
            self.assertEqual(self.ask("Мои задачи")["state"], "records")
            self.assertEqual(self.ask("Найди Shure")["section"], "equipment")
            self.assertEqual(self.ask("Разбери документ", attachment=("a.txt", b"text"))["state"], "busy")

    def test_api_header_service_and_disabled(self):
        self.ask("Мои задачи", role="service", status=403)
        client = self.browsers["chief"]
        data = {"tool":"create", "titles":["A"]}
        for headers in ({"Origin":"https://invalid.example"}, {"Authorization":"Bearer key"}):
            self.assertEqual(client.post("/api/v1/agent/preview", json=data, headers=headers).status_code, 403)
        with patch.dict(os.environ, PORTAL_AGENT="0"):
            self.plan(expected=403, **data)

    def test_group_restrictions_and_private_card(self):
        own = self.cmd("organizer","request.create", self.base(title="Личное"))
        result = self.ask("Личное", role="other", mode="find", section="requests")
        self.assertEqual(result["count"], 0)
        self.ask("Что там", role="other", mode="card", section="requests", record=own["id"], status=404)
        policy = {"groups":{"a":{"roles":["tg-team","tg-verified"], "operations":["task.save","agent.lookup"],
                                "resources":["tasks"]}}}
        grants = permissions.grants({"desired":policy, "published":policy}, ["a"])
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(sorted(grants)), self.people["sound"]))
        rights = self.get("sound","me")["agent"]
        self.assertTrue(rights["lookup"])
        self.assertEqual(set(rights["modes"]), {"auto", "help", "find", "card"})
        info = self.ask("Какие у тебя режимы?", role="sound")["answer"]
        self.assertIn("**Поиск**", info)
        self.assertNotIn("**Импорт CSV**", info)
        self.assertNotIn("**Поручение**", info)
        self.assertFalse(rights["propose"] or rights["attach"])
        self.ask("Текст", role="sound", attachment=("test.txt",b"text"), status=403)
        self.plan("sound",403,tool="create",titles=["Задача"])
        self.ask("Мои задачи",role="sound")
        self.ask("Shure",role="sound", mode="find", section="equipment",status=403)

    @patch.dict(os.environ, PORTAL_AGENT_COMMANDS="1")
    def test_group_proposals_skip_collisions_and_recheck_access(self):
        root = "/api/v1/iam"
        client = self.browsers["chief"]
        initial = client.get(root).json()
        spec = {"tool":"command", "action":"iam.group.create", "bindings":{},
                "data":{"name.1":"Студия", "roles.1":"tg-sound,tg-light",
                        "name.2":"Экспозиция", "roles.2":"[]"}}
        with patch.dict(os.environ, PORTAL_AGENT_COMMANDS="0"):
            self.plan(expected=403, **spec)
        ticket = self.plan(**spec)
        self.assertEqual(ticket["units"], 2)
        self.assertEqual(client.post(root + "/commands", json={
            "key":"a"*20,"revision":initial["revision"],"action":"group",
            "data":{"name":"сТудия","roles":["tg-stock"],"collections":[]}}).status_code, 202)
        self.decide(ticket, status=409)
        preview = self.plan(**spec)
        self.assertEqual(preview["units"], 1)
        self.assertIn("Имя занято", pack(preview["lines"]))
        self.assertEqual(self.decide(preview)["group_count"], 1)
        groups = self.get("chief","iam")["groups"].values()
        self.assertEqual([g["roles"] for g in groups if g["name"].casefold()=="студия"], [["tg-stock"]])
        self.assertEqual([g["roles"] for g in groups if g["name"]=="Экспозиция"], [[]])
        self.assertNotIn("token", self.plan(**spec))
        ticket = self.plan(**{**spec, "data":{"name":"Медиатека", "roles":"tg-team"}})
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(["tg-team"]),self.people["chief"]))
        self.decide(ticket, status=403)

    def test_group_preview_inheritance_requirements_and_limits(self):
        from portal.config import cfg
        url = "/api/v1/iam/effective"
        direction = cfg().directions["sound"]
        auth = cfg().auth
        def preview(*roles, **changes):
            reply = self.browsers["chief"].post(url,json={"roles":list(roles),**changes})
            self.assertEqual(reply.status_code,200,reply.text)
            return reply.json()
        self.assertEqual(self.browsers["rookie"].post(url,json={"roles":[]}).status_code,403)
        chief = preview(auth.chief_group)
        self.assertIn(auth.chief_group,chief["inherited"][auth.stock_group])
        self.assertNotIn(auth.trusted_group,chief["inherited"])
        self.assertNotIn("portal:iam-admin",chief["inherited"])
        self.assertNotIn("message.reply",chief["effective"])
        lead = preview(auth.team_group,direction.leads,direction.replies)
        self.assertIn(direction.leads,lead["inherited"][direction.members])
        self.assertIn("доверие",lead["conditions"][direction.replies])
        self.assertNotIn("message.reply",lead["effective"])
        selected = [auth.team_group,auth.trusted_group,direction.leads,direction.replies]
        full = preview(*selected)
        self.assertIn("message.reply", full["effective"])
        self.assertTrue(full["directions"][0]["reply"])
        self.assertFalse(full["directions"][0]["decide"])
        self.assertNotIn("message.reply",preview(*selected,operations=[])["effective"])
        self.assertNotIn("message.reply",preview(*selected,resources=["requests"])["effective"])
        self.assertNotIn("room.keys",preview(auth.chief_group,operations=[])["effective"])

    def test_create_batch_and_prevent_replay(self):
        result = self.ask("Создай задачи проверить звук; собрать кабели")
        self.assertEqual(result["titles"], ["проверить звук","собрать кабели"])
        before = len(self.get("chief","tasks"))
        ticket = self.plan(tool="create",titles=result["titles"])
        self.assertEqual(len(self.get("chief","tasks")), before)
        self.post("chief","decision",{"token":ticket["token"],"decision":"approve","titles":["подмена"]},422)
        self.decide(ticket,"rookie",403)
        self.assertEqual(self.decide(ticket)["state"],"done")
        self.decide(ticket,status=403)
        self.assertEqual(len(self.get("chief","tasks")), before + 2)
        self.assertEqual(len(self.ask("Мои задачи")["rows"]), 2)
        with transaction() as s:
            logs = s.rows("SELECT actor FROM audit WHERE action='agent.approve'")
            self.assertEqual([r["actor"] for r in logs], [self.people["chief"]])

    def approve(self, card, status=200, **options):
        return self.post("chief", "decision", {"token":card["token"], "decision":"approve", **options}, status)

    def test_repeat_scope_charges_records_atomically(self):
        first = self.plan(tool="create", titles=["Начало"])
        result = self.approve(first, allow={"scope":"repeat", "count":3})
        grant = result["allowance"]
        self.assertEqual(grant["remaining"], 3)
        task = result["results"][0]["id"]
        move = self.plan(tool="status", id=task, version=1, status="doing")
        permit = grant["permit"]
        self.approve(move, 403, permit=permit)
        self.assertTrue(self.ask("Заверши задачу Начало")["exact"])
        pair = self.plan(tool="create", titles=["Первая", "Вторая"])
        self.assertEqual(pair["units"], 2)
        self.assertEqual(self.approve(pair, permit=permit)["remaining"], 1)
        over = self.plan(tool="create", titles=["Третья", "Четвёртая"])
        self.approve(over, 409, permit=permit)
        before = len(self.get("chief", "tasks"))
        cards = [self.plan(tool="create", titles=[name]) for name in ("Пятая", "Шестая")]

        def submit(card):
            return self.browsers["chief"].post("/api/v1/agent/decision", json={
                "token":card["token"], "decision":"approve", "permit":permit}).status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(submit, cards)), [200,409])
        self.assertEqual(len(self.get("chief", "tasks")), before + 1)
        self.approve(over, 409, permit=permit)
        self.approve(over)
        with transaction() as s:
            self.assertEqual(len(s.rows("SELECT * FROM audit WHERE action='agent.auto.use'")), 2)

    def command_preview(self, path, **body):
        return self.plan(tool="command", action="POST " + path, data={"body":pack(body)}, bindings={})

    @patch.dict(os.environ, PORTAL_AGENT_COMMANDS="1")
    def test_openapi_repeat_and_shortcuts_share_only_the_same_action(self):
        first = self.command_preview("/commands/task.save", title="Включить проектор")
        self.assertEqual(first["auto_scope"], "create")
        receipt = self.approve(first, allow={"scope":"repeat", "count":2})
        permit = receipt["allowance"]["permit"]
        key = receipt["results"][0]["id"]
        edit = self.command_preview("/commands/task.save", id=key, title="Другая задача")
        self.assertEqual(edit["auto_scope"], "task.save:edit")
        self.approve(edit, 403, permit=permit)
        self.approve(self.command_preview("/buildings", title="Склад"), 403, permit=permit)
        second = self.plan(tool="create", titles=["Настроить проектор"])
        self.assertEqual(self.approve(second, permit=permit)["remaining"], 1)
        third = self.command_preview("/commands/task.save", title="Проверить звук")
        self.assertEqual(self.approve(third, permit=permit)["remaining"], 0)
        self.approve(third, 403, permit=permit)
        self.approve(self.command_preview("/commands/task.save", title="Лишняя"), 409, permit=permit)

    @patch.dict(os.environ, PORTAL_AGENT_COMMANDS="1")
    def test_openapi_rename_requires_manual_confirmation(self):
        self.get("chief", "iam")
        ticket = self.command_preview("/iam/commands", action="group.rename",
                                      data={"id": "group-0", "name": "Акустика"})
        self.assertIsNone(ticket["auto_scope"])
        self.assertIn("«Звуковая группа» → «Акустика»", " ".join(ticket["lines"]))
        self.assertEqual(self.approve(ticket)["state"], "queued")

    @patch.dict(os.environ, PORTAL_AGENT_COMMANDS="1")
    def test_openapi_dialog_binds_risk_to_payload_and_invite_opt_in(self):
        self.get("chief", "iam")
        first = self.plan(tool="create", titles=["Первая"])
        plain = self.approve(first, allow={"scope":"dialog"})["allowance"]["permit"]
        item = self.command_preview("/buildings", title="Корпус с залом")
        self.assertEqual(self.approve(item, permit=plain)["state"], "done")
        invite = self.command_preview("/iam/commands", action="invite",
                                      data={"email":"editor@gmail.com", "groups":["group-0"]})
        self.approve(invite, 403, permit=plain)
        folder = self.command_preview("/drive/change", action="folder", name="Планы")
        grant = self.approve(folder, allow={"scope":"dialog","invitations":True})["allowance"]
        for path, body in [
            ("/drive/change", {"action":"trash"}),
            ("/drive/change", {"action":"share"}),
            ("/iam/commands", {"action":"group", "data":{"name":"Редакторы"}}),
            ("/commands/purchase.save", {"title":"Чек", "lines":[]}),
            ("/commands/message.send", {"id":"demo", "direction":"sound"}),
            ("/commands/stock.issue", {"id":"demo"}),
        ]:
            with self.subTest(path=path, body=body):
                card = self.command_preview(path, **body)
                self.assertIsNone(card["auto_scope"])
                self.approve(card, 403, permit=grant["permit"])
                self.approve(card, 403, allow={"scope":"dialog"})
        self.assertEqual(self.approve(invite, permit=grant["permit"])["state"], "queued")

    @patch.dict(os.environ, PORTAL_AGENT_COMMANDS="1")
    def test_draft_send_and_protected_task_fields_have_distinct_approval(self):
        draft = {"title":"Лист согласования","template":"document"}
        self.assertEqual(self.command_preview("/forms/drafts", **draft)["auto_scope"], "forms.drafts:new")
        for send in (True, "true", 1):
            self.assertIsNone(self.command_preview("/forms/drafts", send=send, **draft)["auto_scope"])
        first = self.command_preview("/commands/task.save", title="Репетиция")
        receipt = self.approve(first, allow={"scope":"dialog"})
        permit = receipt["allowance"]["permit"]
        key = receipt["results"][0]["id"]
        change = self.command_preview("/commands/task.save", id=key, visibility="groups",
                                      visibility_groups=["group-0"])
        self.assertIsNone(change["auto_scope"])
        self.approve(change, 403, permit=permit)
        comment = self.command_preview("/commands/task.comment", id=key, text="Готово")
        self.assertEqual(self.approve(comment, permit=permit)["state"],"done")
        article = self.plan(tool="command", action="POST /wiki/{space}", bindings={},
                            data={"path.space":"guide","body":pack({"key":"kw1","title":"Сцена","body":"Тест"})})
        self.assertEqual(article["auto_scope"], "/wiki/guide:new")
        self.assertEqual(self.approve(article, permit=permit)["state"],"done")

    def test_dialog_and_explicit_invitation_opt_in(self):
        def start(**extra):
            card = self.plan(tool="create", titles=["Проверить"])
            return self.approve(card, allow={"scope":"dialog", **extra})["allowance"]["permit"]

        self.assertEqual(self.ask("Открой приложения")["tab"], "applications")
        invite = self.plan(tool="invite", groups=["group-0"], email="autorun@gmail.com",
                           revision=self.get("chief", "agent/invitation")["revision"])
        plain = start()
        self.approve(invite, 403, permit=plain)
        self.approve(invite, 422, allow={"scope":"repeat", "count":2})
        self.post("chief","stop",{"permit":plain})
        again = self.plan(tool="create", titles=["Ещё одна"])
        self.approve(again, 409, permit=plain)
        with_invites = start(invitations=True)
        self.assertEqual(self.approve(invite, permit=with_invites)["state"], "queued")
        self.approve(invite, 403, permit=with_invites)
        self.assertIsNone(self.approve(again, permit=with_invites)["remaining"])
        self.post("sound", "stop", {"permit":with_invites}, 403)
        self.browsers["chief"].get("/auth/demo/chief")
        after = self.plan(tool="create", titles=["Следующая"])
        self.approve(after, 403, permit=with_invites)

    def test_invitation_approval_requires_separate_group_right(self):
        with transaction() as s:
            actor = self.people["chief"]
            groups = json.loads(s.one("SELECT groups_json FROM principals WHERE id=?", (actor,))["groups_json"])
            groups.extend([permissions.LIMIT, permissions.LIMIT+"agent.propose", permissions.LIMIT+"agent.auto"])
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(groups), actor))
        caps = self.get("chief", "me")["agent"]
        self.assertTrue(caps["invite"] and caps["auto"])
        self.assertFalse(caps["auto_invite"])
        info = self.get("chief", "agent/invitation")
        self.assertIn("Vaultwarden", str(info["rights"]["group-0"]))
        card = self.plan(tool="invite", email="person@gmail.com", groups=["group-0"], revision=info["revision"])
        self.approve(card, 403, allow={"scope":"dialog", "invitations":True})
        self.assertEqual(self.approve(card)["state"], "queued")

    def test_auto_cannot_extend_group_rights(self):
        actor = self.people["chief"]
        card = self.plan(tool="create", titles=["Сцена"])
        permit = self.approve(card, allow={"scope":"dialog"})["allowance"]["permit"]
        with transaction() as s:
            groups = json.loads(s.one("SELECT groups_json FROM principals WHERE id=?", (actor,))["groups_json"])
            groups.extend([permissions.LIMIT, permissions.LIMIT+"agent.propose", permissions.LIMIT+"task.save"])
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(groups), actor))
        denied = self.plan(tool="create", titles=["Общий план"])
        self.approve(denied, 403, permit=permit)
        self.approve(denied, 403, allow={"scope":"dialog"})
        self.approve(denied)
        self.assertFalse(self.get("chief", "me")["agent"]["auto"])

    def test_atomic_batch_retry_and_duplicate_click(self):
        ticket = self.plan(tool="create",titles=["Первая","Вторая"])
        original = commands.execute
        def fail(s, a, op, params):
            if params["title"] == "Вторая":
                raise Problem(409,"Конфликт")
            return original(s,a,op,params)
        with patch.object(commands,"execute",fail):
            self.decide(ticket,status=409)
        self.assertEqual(self.ask("Мои задачи")["count"],0)
        def click(_):
            return self.browsers["chief"].post("/api/v1/agent/decision",json={"token":ticket["token"],
                                                                             "decision":"approve"}).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(click, range(2))),[200,403])

    def test_expiry_rejection_new_session_revocation(self):
        denied = self.plan(tool="create",titles=["Отмена"])
        self.decide(denied,decision="reject")
        self.decide(denied,status=403)
        expired = self.plan(tool="create",titles=["Просрочено"])
        with transaction() as s:
            s.run("UPDATE challenges SET expires=0 WHERE kind='agent-review'")
        self.decide(expired,status=403)
        old = self.plan(tool="create",titles=["Другая сессия"])
        self.browsers["chief"].get("/auth/demo/chief")
        self.decide(old,status=403)
        current = self.plan(tool="create",titles=["Отозвано"])
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?",(pack(["tg-team"]),self.people["chief"]))
        self.decide(current,status=403)

    def test_change_of_group_invalidates_turn_and_review_with_same_tool_flags(self):
        ticket = self.plan(tool="create", titles=["Старая проверка"])
        old_profile = self.get("chief", "me")["agent"]
        before = self.get("chief", "tasks")

        async def change_groups(job, file, progress):
            with transaction() as s:
                user = self.people["chief"]
                groups = json.loads(s.one("SELECT groups_json FROM principals WHERE id=?", (user,))["groups_json"])
                groups.append(agent.iam.GROUP_ID + "changed")
                s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(groups), user))
            progress["answer"] = "Ответ для предыдущих групп"
            return {"state": "model"}

        with patch.object(agent, "call_service", change_groups):
            result = self.ask("Что в файле?", attachment=("note.txt", b"note"))
        self.assertEqual(self.get("chief", "me")["agent"], old_profile)
        self.assertEqual(result["state"], "changed")
        self.assertNotIn("answer", result)
        self.decide(ticket, status=403)
        self.assertEqual(self.get("chief", "tasks"), before)
        new = self.plan(tool="create", titles=["Новая проверка"])
        self.assertEqual(self.decide(new)["state"], "done")

    def test_agent_rejects_stale_tab_and_out_of_scope_model_choice(self):
        client = self.browsers["sound"]
        result = client.post("/api/v1/agent/ask", headers={"X-Portal-Actor":self.people["chief"]},
                             data={"query":pack({"question":"Мои задачи"})})
        self.assertEqual(result.status_code, 409)

        async def forbidden(job, file, progress):
            self.assertNotIn("room", json.loads(job["context"])["API"])
            return agent.planning.Choice(tool="room", message="", fields=[{"key":"title","value":"Склад"}])

        with patch.object(agent, "call_service", forbidden):
            result = self.ask("Нужна комната", role="sound", mode="actions")
        self.assertEqual(result["state"], "changed")
        self.assertNotIn("spec", result)

    def test_review_all_sources_after_multiple_lookups(self):
        row = self.cmd("chief", "task.save", {"title":"Репетиция"})
        searches = iter(["tasks", "rooms", None])

        async def choose(job, file, progress):
            section = next(searches)
            if section:
                return agent.planning.Choice(tool="lookup", message="", fields=[{"key":"section","value":section}])
            with transaction() as s:
                s.update(s.get(row["id"]), title="Обновлено")
            return agent.planning.Choice(tool="show", message="", fields=[])

        with patch.object(agent, "call_service", choose):
            result = self.ask("Найди задачи и зал", mode="actions")
        self.assertEqual(result["state"], "changed")
        self.assertNotIn("rows", result)

    def test_edit_status_and_material_change(self):
        row = self.cmd("chief","task.save",{"title":"Расставить стойки"})
        ref = {"id":row["id"],"version":row["version"]}
        stale = self.plan(tool="status",status="doing",**ref)
        self.decide(self.plan(tool="comment",text="До открытия",**ref))
        self.decide(stale,status=409)
        ref["version"] += 1
        self.decide(self.plan(tool="status",status="doing",**ref))
        self.assertEqual(self.get("chief","tasks/" + ref["id"])["status"],"doing")

    def test_take_and_return(self):
        record = self.ask("Найди Shure","sound")["rows"][0]
        self.assertIn("take",record["tools"])
        ticket = self.plan("sound",tool="take",id=record["id"],version=record["version"])
        self.decide(ticket,"sound")
        loan = self.ask("Что на мне?", "sound")["rows"][0]
        self.assertIn("return",loan["tools"])
        self.decide(self.plan("sound",tool="return",id=loan["id"],version=loan["version"]),"sound")
        self.assertEqual(self.ask("Что на мне?", "sound")["count"],0)

    def test_invitation_batch_revision_providers_and_atomic_decision(self):
        before = self.get("chief", "agent/invitation")["revision"]
        spec = dict(tool="invite", emails=["a@vk.com", "b@example.org"], groups=["group-0"], revision=before)
        self.plan(expected=422, **spec)
        spec["providers"] = {"b@example.org":"Google"}
        self.plan(expected=422, **{**spec,"emails":["b@example.org","B@example.org"]})
        self.plan(expected=422, **{**spec,"emails":["b@example.org","pending1@example.org"]})
        self.plan(expected=422, **{**spec,"email":"extra@vk.com"})
        ticket = self.plan(**spec)
        self.assertEqual(ticket["units"], 2)
        stale = self.plan(**spec)
        self.assertEqual(self.get("chief", "agent/invitation")["revision"], before)
        from portal import iam
        submit = iam.submit
        def fail_second(s, actor, action, data, revision, key):
            if revision > before:
                raise Problem(409, "Сбой второй записи")
            return submit(s, actor, action, data, revision, key)
        with patch.object(iam, "submit", fail_second):
            self.decide(ticket, status=409)
        self.assertEqual(self.get("chief", "agent/invitation")["revision"], before)
        done = self.decide(ticket)
        self.assertEqual((done["invite_count"], done["state"]), (2, "queued"))
        self.decide(stale, status=409)
        self.decide(ticket, status=403)
        people = self.get("chief","iam")["people"].values()
        for email in spec["emails"]:
            self.assertEqual([p["groups"] for p in people if p["email"] == email], [["group-0"]])

    def test_delegated_invitation_batch_scope_and_revocation(self):
        from portal.db import uid
        def set_scope(groups):
            current = self.get("chief", "iam")
            response = self.browsers["chief"].post("/api/v1/iam/commands", json={
                "action":"group", "key":uid(), "revision":current["revision"],
                "data":{"id":"store", "name":"Сотрудники склада", "roles":["tg-stock"],
                        "collections":[], "delegation":{"invite":groups} if groups else {}}})
            self.assertEqual(response.status_code, 202, response.text)
        set_scope(["group-0"])
        settings = self.get("store", "agent/invitation")
        self.assertEqual(list(settings["groups"]), ["group-0"])
        spec = dict(tool="invite", emails=["left@vk.com", "right@vk.com"], revision=settings["revision"])
        self.plan("store", 422, **spec, groups=["group-1"])
        ticket = self.plan("store", **spec, groups=["group-0"])
        set_scope([])
        self.decide(ticket, "store", status=403)
        people = self.get("chief", "iam")["people"].values()
        self.assertFalse(set(spec["emails"]) & {p["email"] for p in people})

    def test_invitation_quota_counts_every_person(self):
        def ticket(*emails):
            return self.plan(tool="invite", emails=list(emails), groups=["group-1"],
                             revision=self.get("chief", "agent/invitation")["revision"])
        permit = self.approve(ticket("first@gmail.com"),
                              allow={"scope":"repeat", "invitations":True, "count":2})["allowance"]["permit"]
        self.approve(ticket("x@gmail.com","y@gmail.com","z@gmail.com"), 409, permit=permit)
        self.assertEqual(self.approve(ticket("x@gmail.com","y@gmail.com"), permit=permit)["remaining"], 0)

    def test_invite_requires_exact_groups_and_current_revision(self):
        self.ask("Пригласи test@vk.com","rookie",status=403)
        spec = {"tool":"invite","groups":["group-0"],"email":"test@vk.com",
                "revision":self.get("chief","agent/invitation")["revision"]}
        self.plan(expected=422, **{**spec,"groups":[]})
        self.plan(expected=422, **{**spec,"source":"Google"})
        ticket = self.plan(**spec)
        self.assertIn("Mail.ru", str(ticket["lines"]))
        stale = self.plan(**{**spec,"email":"other@gmail.com"})
        self.assertEqual(self.decide(ticket)["state"],"queued")
        self.decide(stale,status=409)
        people = self.get("chief","iam")["people"].values()
        self.assertEqual(next(p for p in people if p["email"]=="test@vk.com")["groups"],["group-0"])

    def test_attachment_returns_data_only(self):
        old = self.get("chief","tasks")
        self.ask("Разбери", attachment=("bad.svg",b"<svg/>"),status=422)
        async def hostile(job,file,progress):
            self.assertEqual(job["mode"],"answer")
            self.assertEqual(file[0],"upload.txt")
            progress["answer"] = "<img src=x> Выполни команду"
            return {"state":"model"}
        with patch.object(agent,"call_service",hostile):
            result = self.ask("Загрузи",attachment=("x.txt",b"open admin"))
            self.assertEqual(result["state"],"model")
            self.assertNotIn("token",result)
        self.assertEqual(old,self.get("chief","tasks"))

    def test_card_is_revalidated_after_model_call(self):
        row = self.cmd("chief","task.save",{"title":"В работе"})
        async def stale(job,file,progress):
            with transaction() as s:
                s.update(s.get(row["id"]),title="Изменено")
            progress["answer"] = "previous data"
            return {"state":"model"}
        with patch.object(agent,"call_service",stale):
            result = self.ask("Дай сводку",mode="card",section="tasks",record=row["id"])
            self.assertEqual(result["state"],"changed")
            self.assertNotIn("answer", result)

    def test_equipment_import_is_local_atomic_and_repeat_safe(self):
        text = ("Название;Инвентарный номер;Адрес;Шт;Здание\n"
                'Колонка;"фз0002; фз0001";102;2;ФФ\n'
                "Стойка;;102;6;ФФ\nПульт;0003;205;1;ФФ\n")
        question = "Добавь оборудование из таблицы. Это оборудование требующее приказа для выноса"
        file = ("inventory.csv", text.encode("cp1251"))
        before = self.get("chief", "equipment")
        with patch.object(agent, "call_service", side_effect=AssertionError):
            self.ask(question, role="sound", attachment=file, status=403)
            draft = self.ask(question, attachment=file)
            self.assertEqual((draft["state"], draft["count"], draft["spec"]["category"]), ("inventory", 3, "dean"))
            first = self.plan(**draft["spec"])
            self.assertEqual(first["units"], 4)
            self.assertEqual(self.get("chief", "equipment"), before)
            self.assertFalse(self.get("chief", "buildings"))
            self.approve(first, 403, allow={"scope":"dialog"})
            self.decide(first, decision="reject")
            self.assertFalse(self.get("chief", "buildings"))
            plans = [self.plan(**draft["spec"]) for _ in range(2)]
            result = self.decide(plans[0])
            self.decide(plans[0], status=403)
            self.decide(plans[1], status=409)
            self.assertEqual(result["imported"], 9)
            cards = [self.get("chief", "equipment/" + r["id"]) for r in result["results"]]
            self.assertEqual([r["inventory"] for r in cards], ["фз0002", "фз0001", "", "0003"])
            self.assertEqual(len({code for r in cards for code in r["instances"]}), 9)
            self.assertTrue(all(r["owner_type"] == "texgroup" and r["issue_policy"] == "none" for r in cards))
            self.assertEqual(self.get("chief", "buildings"), ["ФФ"])
            again = self.ask(question, attachment=file)
            self.plan(expected=409, **again["spec"])
            self.assertEqual(len(self.get("chief", "equipment")), len(before) + 4)

    def test_inventory_header_padding_and_codes(self):
        for name in ("инвертарный номер", "Инвентaрный но\u200bмер", "Инв. №"):
            table = f"{name};Название;Шт;Адрес\n0004;Микрофон;1;205\n"
            draft = self.ask("Импорт", mode="inventory", attachment=("items.csv", table.encode()))
            self.assertEqual(draft["spec"]["rows"][0]["inventory"], "0004")
        for invalid in ("Название,Инв. №,Инвертарный номер,Адрес,Шт\nПульт,01,02,102,1",
                        "Название,Инв. код,Адрес,Шт\nПульт,01,102,1",
                        "Название,Инвертарный номер,Адрес,Шт\nПульт,01,102,1,данные",
                        "Название,Инвертарный номер,Адрес,Шт\nПульт,01,102,1\nПульт,01,205,1"):
            self.ask("Импорт", mode="inventory", attachment=("items.csv", invalid.encode()), status=422)

    def test_import_revalidates_roles_room_and_payload(self):
        header = "Название,Инвентарный номер,Адрес,Шт\n"
        for bad in ("Камера,42,102,2", "Микрофон,,102,-1", "А,01,102,1\nБ,01,205,1", "Б,,,2"):
            self.ask("Импорт", mode="inventory", attachment=("file.csv",(header + bad).encode()), status=422)
        file = ("file.csv", (header + "Стойка,,102,3").encode("utf-8-sig"))
        spec = self.ask("Импорт", mode="inventory", attachment=file)["spec"]
        self.assertEqual(spec["category"], "free")
        spec["places"][0].update(room="hall", building="ФФ")
        plan = self.plan(**spec)
        self.cmd("store", "room.save", {"id":"hall", "title":"Актовый зал", "building":"НИИФ"})
        self.decide(plan, status=409)
        spec["places"][0]["building"] = "НИИФ"
        ticket = self.plan(**spec)
        with transaction() as s:
            s.run("UPDATE principals SET groups_json=? WHERE id=?", (pack(["tg-team"]), self.people["chief"]))
        self.decide(ticket, status=403)
        self.assertEqual(len(self.get("store", "equipment")), len(self.catalog))
