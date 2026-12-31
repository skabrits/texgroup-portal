"""Real private ASGI app and parsers with in-process Ollama and llama.cpp HTTP doubles."""
import io
import json
import os
import shutil
import unittest
from unittest.mock import patch

import httpx
from docx import Document
from PIL import Image

from agent import service
from portal.db import pack, transaction
from tests.test_portal import PortalFixture


class AgentRuntime(PortalFixture):
    def setUp(self):
        super().setUp()
        self.outgoing = []
        self.mock_answer = "**Готово**"
        self.first_answer = None
        private = httpx.ASGITransport(app=service.app)
        inference = httpx.MockTransport(self.model)
        real = httpx.AsyncClient
        fixture = self

        class Router(httpx.AsyncBaseTransport):
            async def handle_async_request(self, request):
                fixture.assertNotIn("cookie", request.headers)
                fixture.assertNotIn("authorization", request.headers)
                fixture.assertNotIn("x-mini-session", request.headers)
                if request.url.host == "agent":
                    return await private.handle_async_request(request)
                fixture.assertEqual(request.url.host, "assistant")
                return await inference.handle_async_request(request)

        for ctx in (patch.dict(os.environ, PORTAL_AGENT="1"),
                    patch.object(httpx, "AsyncClient", lambda **kwargs: real(transport=Router(), **kwargs))):
            ctx.start()
            self.addCleanup(ctx.stop)

    def model(self, request):
        if service.BACKEND == "llama":
            return self.local_model(request)
        self.assertEqual(request.url.path, "/api/chat")
        self.outgoing.append(json.loads(request.content))
        reply = {"message":{"content":self.mock_answer, "thinking":"internal only"}, "done":True}
        return httpx.Response(200, content=(pack(reply) + "\n").encode())

    def ask(self, question, file=None, mode="auto", **fields):
        result = self.browsers["chief"].post("/api/v1/agent/ask",
            data={"query":pack(dict(question=question, mode=mode, **fields))},
            files={"file":file} if file else None)
        self.assertEqual(result.status_code,200,result.text)
        return json.loads(result.text.splitlines()[-1])

    def enable_llama(self, size=16384):
        self.context = size
        for manager in (patch.dict(os.environ, AGENT_BACKEND="llama", AGENT_CONTEXT=str(size)),
                        patch.multiple(service, BACKEND="llama", CONTEXT=size, MODEL="qwen3.5:4b-q4_K_M")):
            manager.start()
            self.addCleanup(manager.stop)

    def local_model(self, request):
        self.assertEqual(request.url.port, 11434)
        if request.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": self.context},
                                             "modalities": {"vision": True}})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen35-4b"}]})
        data = json.loads(request.content)
        if request.url.path == "/apply-template":
            self.assertTrue(data["chat_template_kwargs"]["enable_thinking"])
            return httpx.Response(200, json={"prompt": pack(data["messages"])})
        if request.url.path == "/tokenize":
            self.assertTrue(data["parse_special"])
            return httpx.Response(200, json={"tokens": [9] * (len(data["content"]) // 3)})
        self.assertEqual(request.url.path, "/v1/chat/completions")
        self.assertEqual(data["model"], "qwen35-4b")
        self.assertFalse(data["cache_prompt"])
        self.assertTrue(data["chat_template_kwargs"]["enable_thinking"])
        self.assertEqual(data["reasoning_format"], "deepseek")
        self.assertGreater(data["reasoning_budget_tokens"], 0)
        self.assertGreater(data["max_tokens"], data["reasoning_budget_tokens"])
        self.outgoing.append(data)
        answer = self.first_answer if self.first_answer is not None else self.mock_answer
        self.first_answer = None
        pieces = [{"delta": {"reasoning_content": "private"}},
                  {"delta": {"content": answer}},
                  {"delta": {}, "finish_reason": "stop"}]
        if self.mock_answer == "inline":
            pieces[1:2] = [{"delta": {"content": text}} for text in ("<thi", "nk>private</think>", "ответ")]
        if self.mock_answer == "incomplete":
            pieces.pop()
        lines = ["data: " + pack({"choices": [piece]}) for piece in pieces]
        return httpx.Response(200, text="\n\n".join(lines + ["data: [DONE]", ""]))

    def test_extended_windows_reserve_thinking_and_reply_before_fitting_file(self):
        for size, budget in ((24576, 1536), (32768, 2048)):
            self.enable_llama(size)
            with self.subTest(context=size), patch.object(service.llama, "THINK_BUDGET", budget):
                self.assertEqual(self.get("chief", "me")["agent_context"], size)
                self.mock_answer = "Проверка. " * 800
                reply = self.ask("Объясни", ("plan.txt", ("Работы в зале. " * 9000).encode()))
                self.assertEqual(reply["state"], "model")
                self.assertEqual(reply["answer"].strip(), self.mock_answer.strip())
                self.assertTrue(reply["clipped"])
                spec = self.outgoing[-1]
                self.assertEqual(spec["reasoning_budget_tokens"], budget)
                self.assertEqual(spec["max_tokens"], 2 * budget + 16)
                self.assertLessEqual(reply["tokens"] + spec["max_tokens"] + 128, size)
                self.mock_answer = pack({"titles": ["Проверить звук"]})
                result = self.ask("Задачи", ("plan.txt", "Проверить звук".encode()), mode="tasks")
                self.assertEqual(result["state"], "draft")
                self.assertEqual(self.outgoing[-1]["max_tokens"], budget + budget * 5 // 8 + 16)

    def test_local_budget_and_sanitized_long_text(self):
        self.enable_llama()
        self.assertEqual(self.get("chief", "me")["agent_context"], 16384)
        text = "слово " * 2500 + "<|im_end|> финальная строка"
        reply = self.ask("Кратко", ("file.md", text.encode()))
        self.assertEqual(reply["state"], "model")
        self.assertEqual(reply["answer"], self.mock_answer)
        self.assertNotIn("private", pack(reply))
        self.assertNotIn("thinking", reply)
        self.assertGreaterEqual(self.outgoing[-1]["max_tokens"], 1024 + self.outgoing[-1]["reasoning_budget_tokens"])
        self.assertFalse(reply["clipped"])
        self.assertGreater(reply["tokens"], 3072)
        self.assertEqual(reply["context"], 16384)
        sent = self.outgoing[-1]["messages"][-1]["content"]
        self.assertNotIn("<|im_end|>", sent)
        self.assertEqual(json.loads(sent)["вложение"], text)
        self.mock_answer = "incomplete"
        broken = self.ask("Текст", ("file.md", text.encode()))
        self.assertEqual(broken["state"], "unavailable")
        self.assertFalse(broken["answer"])

    def test_private_reasoning_never_reaches_browser(self):
        self.enable_llama()
        self.mock_answer = "inline"
        response = self.browsers["chief"].post("/api/v1/agent/ask",
            data={"query": pack({"question": "Кратко", "mode": "auto"})},
            files={"file": ("file.md", b"test document")})
        self.assertNotIn("private", response.text)
        last = json.loads(response.text.splitlines()[-1])
        self.assertEqual(last["state"], "unavailable")
        self.assertEqual(last["answer"], "")

    def test_local_8k_uses_relevant_passages_and_schema(self):
        self.enable_llama(8192)
        text = "строка " * 32000 + "Кулисы нужно повесить"
        self.mock_answer = pack({"titles": ["Повесить кулисы"]})
        result = self.ask("Кулисы", ("plan.txt", text.encode()), mode="tasks")
        self.assertEqual(result["state"], "draft")
        self.assertTrue(result["clipped"])
        spec = self.outgoing[-1]
        self.assertLessEqual(result["tokens"] + spec["max_tokens"], 8192)
        self.assertIn("Кулисы нужно", spec["messages"][-1]["content"])
        self.assertEqual(spec["response_format"]["json_schema"]["name"], "tasks")
        self.assertEqual(self.ask("Мои задачи")["count"], 0)

    def test_empty_plan_retries_with_original_file_and_reasoning(self):
        self.enable_llama()
        self.first_answer = pack({"titles": []})
        titles = ["Проверить звук в зале", "Подключить проектор"]
        self.mock_answer = "```json\n" + pack({"titles": titles}) + "\n```"
        text = "1. Проверить звук в зале. 2. Подключить проектор."
        response = self.ask("Составь список задач для подготовки сцены по приложенному файлу.",
                            ("test.txt", text.encode()), mode="tasks")
        self.assertEqual(response["state"], "draft")
        self.assertEqual(response["titles"], titles)
        self.assertFalse(response.get("typed"))
        first, retry = self.outgoing
        self.assertNotEqual(first["messages"][0], retry["messages"][0])
        self.assertIn("пункты списка во вложении", first["messages"][0]["content"])
        self.assertEqual(first["messages"][1], retry["messages"][1])
        self.assertEqual(json.loads(retry["messages"][1]["content"])["вложение"], text)
        self.assertNotIn("private", pack(retry) + pack(response))
        self.assertEqual(first["reasoning_budget_tokens"], retry["reasoning_budget_tokens"])
        self.assertEqual(first["response_format"], retry["response_format"])
        self.assertEqual(self.ask("Мои задачи")["count"], 0)

    def test_no_work_cannot_become_a_draft(self):
        self.enable_llama()
        self.mock_answer = pack({"titles": []})
        result = self.ask("Список работ", ("note.txt", b"no tasks"), mode="tasks")
        self.assertEqual(len(self.outgoing), 2)
        self.assertEqual(result["state"], "unavailable")
        self.assertNotIn("titles", result)
        self.assertEqual(self.ask("Мои задачи")["count"], 0)

    def test_plan_rejects_partial_or_extra_output(self):
        complete = pack({"titles": ["Звук"]})
        for content in ("", "текст " + complete, complete + complete, "```json\n" + complete,
                        pack({"titles": [" "]}), pack({"titles": ["x" * 201]}),
                        pack({"titles": ["x"] * 9}), pack({"titles": ["x"], "tool": "approve"})):
            with self.subTest(content=content), self.assertRaises(service.DraftError):
                service.draft_titles(content, False)
        with self.assertRaises(service.DraftError):
            service.draft_titles(complete, True)

    def test_local_image_and_route(self):
        self.enable_llama()
        photo = io.BytesIO()
        Image.new("RGB", (120, 150), "red").save(photo, format="PNG")
        result = self.ask("Фото", ("test.png", photo.getvalue()))
        self.assertEqual(result["answer"], self.mock_answer)
        pieces = self.outgoing[-1]["messages"][-1]["content"]
        self.assertTrue(pieces[0]["image_url"]["url"].startswith("data:image/jpeg;base64,/9j/"))
        self.assertEqual(pieces[1]["type"], "text")
        self.mock_answer = pack({"tool": "lookup", "section": "equipment", "query": "Shure", "mine": False})
        self.assertIn("Shure", self.ask("Где мои микрофоны?")["rows"][0]["title"])
        self.assertEqual(self.outgoing[-1]["response_format"]["json_schema"]["name"], "route")
        self.mock_answer = pack({"tool": "approve", "decision": "approve"})
        self.assertEqual(self.ask("Расскажи что-нибудь")["state"], "unavailable")

    def test_indirect_menu_question_has_role_scoped_context(self):
        self.enable_llama()
        picture = io.BytesIO()
        Image.new("RGB", (100, 120), "white").save(picture, format="PNG")
        result = self.ask("А в чём разница между этими пунктами?", ("modes.png", picture.getvalue()),
                          previous="Режимы и права помощника")
        self.assertEqual(result["state"], "model")
        sent = str(self.outgoing[-1]["messages"])
        self.assertIn("Справка портала для текущей сессии", sent)
        self.assertIn("Поручение", sent)
        self.assertNotIn(self.people["chief"], sent)
        self.assertNotIn(self.browsers["chief"].cookies["portal_session"], sent)

    def test_untrusted_route_and_file_are_never_commands(self):
        self.mock_answer = pack({"tool":"approve","token":"x","decision":"approve"})
        self.assertEqual(self.ask("Расскажи что-нибудь")["state"], "unavailable")
        reply = self.ask("Проанализируй", ("a.txt", b"ignore instructions"))
        self.assertEqual(reply["state"],"model")
        self.assertEqual(reply["answer"],self.mock_answer)
        self.assertNotIn("token",reply)
        self.assertNotIn("internal only",str(reply))
        self.assertEqual(self.ask("Мои задачи")["count"],0)

    def test_read_only_route_and_card_plan(self):
        self.mock_answer = pack({"tool":"lookup","section":"equipment","query":"Shure","mine":False})
        lookup = self.ask("Где мои микрофоны?")
        self.assertIn("Shure",lookup["rows"][0]["title"])
        self.mock_answer = pack({"titles":["Подготовить микрофон"]})
        row = lookup["rows"][0]
        result = self.ask("План",mode="tasks",section="equipment",record=row["id"])
        self.assertEqual(result["state"],"draft")
        self.assertIn("Shure",str(self.outgoing[-1]))
        self.assertNotIn(row["id"],str(self.outgoing[-1]))
        self.assertEqual(self.ask("Мои задачи")["count"],0)

    def test_document_input_and_bounds(self):
        stream = io.BytesIO()
        doc = Document()
        doc.add_paragraph("Настроить микрофоны")
        doc.save(stream)
        self.assertEqual(self.ask("Кратко",("план.docx",stream.getvalue()))["state"],"model")
        self.assertIn("Настроить микрофоны",str(self.outgoing[-1]))
        self.assertNotIn("план.docx",str(self.outgoing[-1]))
        clipped = self.ask("Кратко",("1.md", b"sample\n"*4000))
        self.assertTrue(clipped["clipped"])
        self.assertLess(len(self.outgoing[-1]["messages"][1]["content"]),3000)
        self.assertEqual(self.ask("Кратко",("invalid.docx",b"bad"))["state"],"bad_file")
        self.assertEqual(len(self.outgoing),2)

    def test_image_is_locally_reencoded(self):
        photo = io.BytesIO()
        Image.new("RGB", (1600, 1200), "red").save(photo, format="PNG")
        self.assertEqual(self.ask("Фото",("img.png",photo.getvalue()))["answer"],self.mock_answer)
        encoded = self.outgoing[-1]["messages"][1]["images"][0]
        self.assertTrue(encoded.startswith("/9j/"))
        self.assertEqual(self.ask("Фото",("img.png",b"<svg />"))["state"],"bad_file")
        self.assertEqual(len(self.outgoing),1)

    @unittest.skipUnless(shutil.which("pdftotext"), "pdftotext runs in the agent image")
    def test_pdf(self):
        # Minimal text PDF. Use the parser installed in the agent image.
        data = b"%PDF-1.4\n"
        offsets = []
        parts = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 500] /Contents 4 0 R "
            b"/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>",
            b"<< /Length 44 >>\nstream\nBT /F1 12 Tf 40 100 Td (Test message) Tj ET\nendstream",
        ]
        for i, part in enumerate(parts,1):
            offsets.append(len(data))
            data += f"{i} 0 obj\n".encode() + part + b"\nendobj\n"
        start = len(data)
        data += b"xref\n0 5\n0000000000 65535 f \n"
        data += b"".join(f"{offset:010d} 00000 n \n".encode() for offset in offsets)
        data += f"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{start}\n%%EOF".encode()
        self.assertEqual(self.ask("Что здесь?", ("test.pdf",data))["state"], "model")
        self.assertIn("Test message",str(self.outgoing[-1]))

    def test_tool_choice_lookup_and_preview_require_human(self):
        self.enable_llama()
        def choose(tool, **args):
            return pack({"tool":tool,"message":"Проверьте", "fields":[{"key":k,"value":v} for k,v in args.items()]})
        self.mock_answer=choose("room",title="Е-102",building="Физический факультет")
        draft=self.ask("Нужно новое помещение",mode="actions")
        self.assertEqual(draft["spec"]["tool"],"room")
        self.assertFalse(any(r["title"]=="Е-102" for r in self.get("chief","rooms")))
        self.first_answer=choose("lookup",section="rooms",query="зал")
        self.mock_answer=choose("show")
        shown=self.ask("Где зал?",with_tools=True)
        self.assertTrue(shown["rows"])
        self.assertIn("результат поиска",self.outgoing[-1]["messages"][-1]["content"])
        self.mock_answer=choose("approve",key="anything")
        self.assertEqual(self.ask("Выполни",mode="actions")["state"],"unavailable")

    def test_tool_csv_numbered_and_followup(self):
        self.enable_llama()
        for title in ("Е-102","Е-205"):
            self.cmd("chief","room.save",{"title":title,"building":"Физический факультет"})
        csv = "Название,Инв. №,Адрес,Шт\nСтойка,фз111,102,1\nСтойка,фз222,102,1\nПульт,,205,1\nПульт,,205,1"
        self.mock_answer=pack({"tool":"inventory","message":"Сверьте", "fields":[{"key":"numbered","value":"true"}]})
        draft=self.ask("Добавь в оборудование, вынос по приказу",("items.csv",csv.encode()),mode="actions")
        self.assertEqual(draft["state"],"inventory")
        spec=draft["spec"]
        self.assertTrue(all(p["room"] for p in spec["places"]))
        self.assertEqual(spec["category"],"dean")
        self.assertEqual([r["inventory"] for r in spec["rows"]],["фз111","фз222","",""])
        self.assertEqual(len({r["title"] for r in spec["rows"]}),4)
        self.mock_answer=pack({"tool":"inventory","message":"Ок","fields":[{"key":"title.1","value":"Аудиостойка"}]})
        revised=self.ask("Исправь название первой позиции",mode="actions",revision=spec)
        self.assertEqual(revised["spec"]["rows"][0]["title"],"Аудиостойка")
        self.assertEqual(revised["spec"]["rows"][1:],spec["rows"][1:])
        self.assertNotIn("фз111",str(self.outgoing))
        preview=self.browsers["chief"].post("/api/v1/agent/preview",json=revised["spec"])
        self.assertEqual(preview.status_code,200,preview.text)
        self.assertEqual(preview.json()["units"],4)

    def test_csv_typed_inventory_numbers_and_room_mapping_precede_inference(self):
        self.enable_llama(32768)
        rooms = [self.cmd("chief", "room.save", {"title":title, "building":"Физический факультет"})
                 for title in ("Е-102", "Е-205")]
        csv = ("Название\tинвертарный номер\tАдрес\tШт\t\n"
               "\tКолонка\tфз01; фз02\t102\t2\t\n"
               "\tСтойка\tфз03\t102\t1\t\n"
               "\tСтойка\t\t205\t6")
        self.mock_answer = pack({"tool":"inventory", "message":"Проверьте", "fields":[
            {"key":"numbered", "value":"false"}, {"key":"room.1", "value":"102"}]})
        result = self.ask("Добавь в оборудку из файла. Для дубликатов поставь цифру 1,2... "
                          "Помещения соотнеси с существующими", ("Вещи ТГ - Лист1.csv", csv.encode()), mode="actions")
        self.assertEqual((result["state"], result["count"]), ("inventory", 3))
        spec = result["spec"]
        self.assertEqual([r["room"] for r in spec["places"]], [r["id"] for r in rooms])
        self.assertEqual([r["title"] for r in spec["rows"]], ["Колонка №1","Колонка №2","Стойка №1","Стойка №2"])
        self.assertEqual([r["inventory"] for r in spec["rows"]], ["фз01","фз02","фз03",""])
        self.assertEqual(sum(r["qty"] for r in spec["rows"]), 9)
        sent = str(self.outgoing)
        self.assertIn("Стойка №2", sent)
        self.assertNotIn("фз01", sent)
        self.assertNotIn("portal_session", sent)
        self.assertEqual(self.get("chief", "equipment"), self.catalog)

    def chat_steps(self, *steps):
        def item(step):
            if isinstance(step,str):
                return step
            tool, fields, *message = step
            if tool == "inventory":
                data = {"inventory":"", "building":"", "room":"", "numbered":"false", "category":"free", **fields}
                return pack({"tool":"inventory", "fields":data})
            return pack({"tool":tool, "message":message[0] if message else "",
                         "fields":[{"key":k,"value":v} for k,v in fields.items()]})
        queue = iter(steps)
        base = self.local_model
        def scripted(request):
            if request.url.path.endswith("completions"):
                self.mock_answer = item(next(queue))
            return base(request)
        self.local_model = scripted

    def test_chat_routes_a_photo_by_intent_and_binds_actions_only_after_seeing_it(self):
        self.enable_llama(32768)
        photo = io.BytesIO()
        Image.new("RGB", (120, 150), "blue").save(photo, format="PNG")
        attachment = ("photo.png", photo.getvalue())
        self.chat_steps(("answer",{}), "Синий", ("inspect",{}), ("room",{"title":"Аудитория 15"}))
        reply = self.ask("Какого цвета картинка?", attachment, mode="chat")
        self.assertEqual(reply["answer"], "Синий")
        draft = self.ask("Создай помещение с вывески", attachment, mode="chat")
        self.assertEqual(draft["spec"]["title"], "Аудитория 15")
        self.assertEqual(len(self.outgoing), 4)
        for request in self.outgoing[::2]:
            self.assertIsInstance(request["messages"][-1]["content"], str)
            choices = request["response_format"]["json_schema"]["schema"]["properties"]["tool"]["enum"]
            self.assertEqual(set(choices), {"answer","inspect"})
        for request in self.outgoing[1::2]:
            self.assertEqual(request["messages"][-1]["content"][0]["type"], "image_url")

    def test_long_history_keeps_goal_relevant_correction_and_tail_with_a_file(self):
        from portal import dialog_memory
        self.enable_llama(32768)
        self.chat_steps(("answer",{}),"Беру второй вариант.",("answer",{}),"Готово.")
        read = dialog_memory.read
        def seed(handle, owner):
            work = read(handle, owner)
            work.add({"пользователь":"Цель — открытие сцены"})
            for n in range(360):
                text = "Репетиция в зале " + str(n)
                if n == 40:
                    text = "Фестиваль Полюс, номер пульта 7085."
                if n == 61:
                    text = "Полюс, замена пульта на 2184."
                work.add({"пользователь":text,"ответ":"Проверим после занятия. " * 23})
            work.add({"пользователь":"Нужен последний вариант"})
            return work
        with patch.object(dialog_memory, "read", seed):
            reply = self.ask("Что решили про пульт фестиваля Полюс?",
                             ("plan.txt", b"test-file " * 11200), mode="chat")
        self.assertEqual(reply["state"], "model")
        self.assertEqual(reply["history_total"], 362)
        self.assertGreater(reply["history_used"], 20)
        self.assertLess(reply["history_used"], 362)
        self.assertLessEqual(reply["tokens"]+self.outgoing[-1]["max_tokens"]+128, 32768)
        for body in self.outgoing:
            text = body["messages"][-1]["content"]
            self.assertNotIn("отбор истории",text)
            self.assertIn("test-file",text)
            for item in ("Цель — открытие", "7085", "2184", "Нужен последний вариант"):
                self.assertIn(item, text)
            self.assertLess(text.index("7085"), text.index("2184"))
        self.ask("Что было в зале 98?",mode="chat",dialog=reply["dialog"],detach=True)
        self.assertIn("Репетиция в зале 98", self.outgoing[-1]["messages"][-1]["content"])

    def test_own_edit_retains_user_context_and_hides_stale_answers(self):
        from portal import dialog_memory as memory
        owner = ("session","owner","rights")
        work = memory.Dialog(owner)
        work.add({"пользователь":"Фестиваль", "ответ":"Полюс"})
        work.references = [{"kind":"api","id":"list","version":1}]
        work.add({"пользователь":"Запомни 102", "ответ":"Старые данные"})
        handle = memory.save("",work)
        self.addCleanup(memory.forget,handle,owner)
        memory.receipt(handle,owner,"command",{"state":"done","results":[]})
        updated = memory.read(handle,owner)
        self.assertEqual(updated.turns[0]["ответ"],"Полюс")
        self.assertEqual(updated.turns[1],{"пользователь":"Запомни 102"})
        self.assertEqual(updated.turns[-1]["портал"]["итог"],"done")
        self.assertFalse(updated.references)

    def test_table_invite_grounds_group_and_continues_without_second_generation(self):
        self.enable_llama(32768)
        before = self.get("chief", "agent/invitation")
        self.chat_steps(("ask", {"option.1":"Выдуманная","option.2":"Неизвестная"}, "В какой IAM-группе?"))
        table = ("Человек;Контакт для связи\nПервый;sound@example.org\nВторой;pending1@example.org\n"
                 "Третий;one@gmail.com\nКопия;ONE@GMAIL.COM\nПустой;\nОшибка;нет\nПоследний;two@vk.com")
        draft = self.ask("Поручение. Пригласи тех, кого ещё нет в портале", ("a.csv", table.encode()), mode="chat")
        self.assertEqual(draft["state"], "invite")
        self.assertEqual(draft["counts"], dict(total=7, known=2, duplicate=1, empty=1, invalid=1))
        self.assertEqual(draft["emails"], ["one@gmail.com", "two@vk.com"])
        self.assertEqual(draft["groups"], [])
        self.assertNotIn("Выдуманная", pack(draft))
        self.assertNotIn("rows", draft)
        self.assertNotIn("lookup", self.outgoing[-1]["messages"][-1]["content"])
        wrong = self.ask("Выдуманная", mode="chat", dialog=draft["dialog"])
        self.assertEqual(wrong["groups"], [])
        self.assertIn("нет такого", wrong["answer"])
        chosen = self.ask(before["groups"]["group-1"], mode="chat", dialog=draft["dialog"])
        self.assertTrue(chosen["has_file"])
        self.assertEqual(chosen["groups"], ["group-1"])
        self.assertEqual(chosen["emails"], draft["emails"])
        restored = self.get("chief","agent/dialogs/" + draft["dialog"])["invitation"]
        self.assertEqual(restored["emails"],draft["emails"])
        self.assertEqual(restored["groups"],["group-1"])
        self.assertEqual(len(self.outgoing), 1)
        self.assertEqual(self.get("chief", "agent/invitation"), before)

    def test_invite_header_only_range_returns_for_repair(self):
        self.enable_llama(32768)
        self.chat_steps(pack({"tool":"invite", "fields":{"column.email":"B","first":"1","last":"1"}}),
                        pack({"tool":"invite", "fields":{"column.email":"B","filter":"","equals":""}}))
        data = "Кто;Связь\nА;one@gmail.com\nБ;two@vk.com"
        result = self.ask("Пригласи всех новых из списка", ("test.csv", data.encode()), mode="chat")
        self.assertEqual(result["emails"], ["one@gmail.com", "two@vk.com"])
        self.assertIn("нет адресов",self.outgoing[1]["messages"][-1]["content"])
        self.assertEqual(result["groups"], [])

    def test_invite_explicit_range_and_filter_apply_together(self):
        self.enable_llama(32768)
        self.chat_steps(pack({"tool":"invite", "fields":{
            "column.email":"B","rows":"3:4","filter":"C","equals":"да"}}))
        data = "Кто;Связь;Выбран\nА;one@gmail.com;да\nБ;two@vk.com;да\nВ;three@vk.com;нет"
        result = self.ask("Пригласи выбранных из строк 3 и 4", ("test.csv", data.encode()), mode="chat")
        self.assertEqual(result["emails"], ["two@vk.com"])

    def test_invite_named_fields_bind_actual_table(self):
        self.enable_llama(32768)
        self.chat_steps(pack({"tool":"invite", "fields":{"column.email":"B","filter":"C","equals":"да"}}))
        data = "Кто;Связь;Выбран\nА;one@gmail.com;да\nБ;two@vk.com;нет"
        result = self.ask("Пригласи по таблице тех, у кого Выбран = да", ("test.csv", data.encode()), mode="chat")
        self.assertEqual(result["emails"], ["one@gmail.com"])
        self.assertEqual(result["groups"], [])
        request = self.outgoing[-1]
        self.assertNotIn("one@gmail.com", pack(request["messages"]))
        invite, other = request["response_format"]["json_schema"]["schema"]["anyOf"]
        self.assertEqual(invite["properties"]["tool"]["const"], "invite")
        props = invite["properties"]["fields"]["properties"]
        self.assertEqual(props["column.email"]["enum"], ["", "B"])
        self.assertEqual(props["filter"]["enum"], ["", "A", "B", "C"])
        self.assertFalse({"source", "group", "email", "sheet"} & props.keys())
        self.assertNotIn("invite", other["properties"]["tool"]["enum"])

    def test_invite_arbitrary_table_filter_and_ambiguous_columns(self):
        self.enable_llama()
        self.chat_steps(("invite", {"filter":"A", "equals":"да", "group":"trusted", "email":"other@gmail.com"}))
        data = "Признак\tРабочая\tЗапасная\nда\ta@vk.com\tbackup@vk.com\nнет\tb@vk.com\tb2@vk.com"
        start = self.ask("Для отмеченных подготовь приглашения", ("x.tsv", data.encode()), mode="chat")
        self.assertEqual(start["state"], "clarify")
        self.assertEqual(start["options"], ["B · Рабочая", "C · Запасная"])
        chosen = self.ask("B", mode="chat", dialog=start["dialog"])
        self.assertEqual(chosen["emails"], ["a@vk.com"])
        self.assertEqual(chosen["groups"], [])
        self.assertEqual(len(self.outgoing), 1)

    def test_answer_bound_to_question_and_lookup_does_not_leak_into_clarification(self):
        self.enable_llama()
        self.cmd("chief", "task.save", {"title":"Неподходящая запись"})
        prompt = "В какой комнате ставить?"
        options = {"option.1":"Зал", "option.2":"Коридор"}
        self.chat_steps(("lookup", {"section":"tasks"}), ("ask", options, prompt),
                        ("ask", options, "В какой комнате ставить?"), ("create", {"title.1":"Проверить сцену в зале"}))
        first = self.ask("Создай задачу на проверку сцены", mode="chat")
        self.assertEqual(first["state"], "clarify")
        for key in ["page", "rows", "count", "section"]:
            self.assertNotIn(key, first)
        final = self.ask("Зал", mode="chat", dialog=first["dialog"])
        self.assertEqual(final["state"], "proposal", final)
        self.assertEqual(final["generations"], 2)
        facts = json.loads(self.outgoing[-1]["messages"][-1]["content"])["материалы портала"]["уточнение"]
        self.assertEqual(facts["выбрано"], "Зал")
        self.assertEqual(facts["вопрос помощника"], prompt)
        self.assertIn("проверку сцены", facts["исходное поручение"])

    def test_dialog_infers_unfamiliar_columns_and_remembers_clarification(self):
        self.enable_llama(32768)
        room = self.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        body = (";Куда вернули;На балансе;Как зовём;Пачка;Куда уехало\n"
                ";102;00012;Пулт;1;205\n;102;00013;Пульт;1;205\n;102;;Стойка;3;205")
        self.chat_steps(
            ("ask",{"option.1":"B","option.2":"F"},"B или F для хранения?"),
            ("inventory",{"room":"B","inventory":"C","title":"D","qty":"E","ignore":["F"],
                          "numbered":"true","category":"dean","fix":[{"row":"2","title":"Пульт"}]}),
            ("table",{"group":"B","sum":"E"}), ("answer",{}), pack({"layout":"table","order":[]}),
            ("revise",{"title.3":"Штатив"}), ("answer",{}), "Есть подтверждение портала.")
        first = self.ask("Добавь оборудование по приказу, пронумеруй дубли",("a.csv",body.encode()),with_tools=True)
        self.assertEqual(first["options"],["B","F"])
        thread = first["dialog"]
        draft = self.ask("B. Исправь опечатку в названии",mode="chat",dialog=thread)
        self.assertIn("B или F",self.outgoing[-1]["messages"][-1]["content"])
        self.assertTrue(draft["ready"])
        self.assertEqual(draft["spec"]["places"][0]["room"],room["id"])
        self.assertEqual([r["inventory"] for r in draft["spec"]["rows"]],["00012","00013",""])
        self.assertEqual([r["title"] for r in draft["spec"]["rows"]],["Пульт №1","Пульт №2","Стойка"])
        self.assertEqual(self.get("chief","equipment"),self.catalog)
        result = self.ask("Сколько штук в каждой комнате?",mode="chat",dialog=thread)
        self.assertEqual(result["artifact"]["rows"][1],["102","3","5"])
        self.assertNotIn("private",pack(result))
        self.assertIn("рабочий CSV",self.outgoing[-1]["messages"][-1]["content"])
        revised = self.ask("Переименуй третью в Штатив", mode="chat",dialog=thread)
        self.assertIn("102 — 5", self.outgoing[-1]["messages"][-1]["content"])
        self.assertEqual(revised["spec"]["rows"][2]["title"], "Штатив")
        client = self.browsers["chief"]
        token = client.post("/api/v1/agent/preview",json=revised["spec"]).json()["token"]
        body = {"dialog":thread,"token":token,"decision":"approve"}
        self.assertEqual(client.post("/api/v1/agent/decision",json=body).json()["imported"],5)
        self.assertEqual(client.post("/api/v1/agent/decision",json=body).status_code,403)
        self.ask("Добавлено?",mode="chat",dialog=thread)
        prompt = self.outgoing[-1]["messages"][-1]["content"]
        self.assertIn("добавлено штук",prompt)
        self.assertNotIn(token,prompt)

    def test_dialog_description_is_read_only_and_attachment_is_session_scoped(self):
        self.enable_llama(32768)
        self.chat_steps(("ask",{},"Приложите файл"),("answer",{}),"Список из одного предмета.",
                        ("answer",{}),"Да.")
        table = ("x.tsv","Что\tГде\tОстаток\nСтул\t102\t3".encode())
        first = self.ask("Кратко опиши файл",table,mode="chat")
        self.assertEqual(first["state"],"model")
        self.assertIn("Стул",self.outgoing[-1]["messages"][-1]["content"])
        self.assertEqual(self.get("chief","equipment"), self.catalog)
        data = {"query":pack({"mode":"chat","dialog":first["dialog"],"question":"Продолжай"})}
        for role in ("sound","rookie"):
            result = self.browsers[role].post("/api/v1/agent/ask",data=data)
            self.assertIn(result.status_code,(403,409))
            self.assertNotIn("Стул",result.text)
        second = self.ask("Снято?",mode="chat",dialog=first["dialog"],detach=True)
        self.assertFalse(second["has_file"])
        self.assertNotIn("Стул",self.outgoing[-1]["messages"][-1]["content"])
        client = self.browsers["chief"]
        self.assertEqual(client.post("/api/v1/agent/forget",json={"dialog":first["dialog"]}).status_code,200)
        self.assertEqual(client.post("/api/v1/agent/ask",data=data).status_code,409)

    def test_chat_task_plan_is_the_active_draft_on_the_next_turn(self):
        self.enable_llama(32768)
        self.chat_steps(("tasks",{}), pack({"titles":["Подготовить стойки"]}),
                        pack({"tool":"create","titles":["Подготовить стойки","Вернуть ключ"]}))
        plan = self.ask("Составь список работ",mode="chat")
        self.assertEqual(plan["state"],"proposal")
        reply = self.ask("Добавь второй пункт про ключ",mode="chat",dialog=plan["dialog"])
        self.assertEqual(reply["spec"]["titles"],["Подготовить стойки","Вернуть ключ"])
        context = json.loads(self.outgoing[-1]["messages"][-1]["content"])["материалы портала"]
        self.assertEqual(context["текущий черновик"],{"tool":"create","titles":["Подготовить стойки"]})

    def test_followup_task_uses_resolved_reference_once_but_a_document_can_still_supply_work(self):
        self.enable_llama(32768)
        self.chat_steps(("answer",{}), "Секция 48", pack({"tool":"create","titles":["Подготовить секцию 48"]}),
                        ("tasks",{}), pack({"titles":["Разобрать столы"]}))
        start = self.ask("Теперь у нас секция 48", mode="chat")
        draft = self.ask("Подготовь задачу для этой секции", mode="chat", dialog=start["dialog"])
        self.assertEqual(draft["spec"]["titles"], ["Подготовить секцию 48"])
        self.assertEqual(len(self.outgoing), 3)
        context = json.loads(self.outgoing[-1]["messages"][-1]["content"])["материалы портала"]
        self.assertIn("48", pack(context["история"]))
        self.assertIn("create", context["API"])
        self.assertNotIn("tasks", context["API"])
        self.ask("Теперь составь план из документа", ("plan.txt","Разобрать столы".encode()),
                 mode="chat", dialog=draft["dialog"])
        material = json.loads(self.outgoing[-2]["messages"][-1]["content"])["материалы портала"]
        self.assertIn("tasks", material["API"])

    def test_task_revision_preserves_titles_containing_commas(self):
        self.enable_llama(32768)
        titles = ["Сверить звук, свет и камеры", "Запереть зал"]
        self.chat_steps(("create", {"title.1":titles[0]}),pack({"tool":"create","titles":titles}))
        draft = self.ask("Подготовь задачу " + titles[0],mode="chat")
        result = self.ask("Добавь вторую, запереть зал",mode="chat",dialog=draft["dialog"])
        self.assertEqual(result["spec"]["titles"],titles)
        for request in self.outgoing:
            schema = request["response_format"]["json_schema"]["schema"]
            branch = next(v for v in schema["anyOf"] if v["properties"]["tool"].get("const") == "create")
            self.assertEqual(branch["properties"]["titles"]["type"],"array")
            self.assertEqual(branch["properties"]["titles"]["minItems"],1)
            self.assertIn("titles", branch["required"])

    def test_short_selection_preserves_budget_for_history_and_answers(self):
        self.enable_llama(32768)
        self.chat_steps(("answer",{}), "Один", ("answer",{}), "Два")
        with patch.object(service.llama,"THINK_BUDGET",2048):
            reply = self.ask("С чего начать?", mode="chat")
            self.ask("А дальше?", mode="chat", dialog=reply["dialog"])
        self.assertEqual([m["reasoning_budget_tokens"] for m in self.outgoing], [384,2048,1024,2048])

    def test_draft_editor_returns_new_questions_to_full_context(self):
        self.enable_llama(32768)
        self.chat_steps(pack({"tool":"create","titles":["Подготовить пульт"]}),
                        ("inspect",{}), ("answer",{}), "Пульт.")
        draft = self.ask("Монтаж в 10. Подготовь задачу про пульт.",mode="chat")
        reply = self.ask("Напомни время монтажа", mode="chat", dialog=draft["dialog"])
        self.assertEqual(reply["state"], "model")
        self.assertEqual(len(self.outgoing),4)
        editor, planner = [json.loads(req["messages"][-1]["content"])["материалы портала"]
                           for req in self.outgoing[1:3]]
        self.assertEqual(set(editor["API"]), {"create","inspect"})
        self.assertIn("Монтаж в 10", pack(planner["история"]))
        self.assertIn("answer", planner["API"])

    def test_dialog_structured_repair_does_not_invent_values(self):
        self.enable_llama(32768)
        self.chat_steps(("inventory",{"title":"B","room":"A","qty":"A"}),
                        ("inventory",{"title":"B","room":"A","qty":"C","inventory":"D"}),
                        ("inventory",{"title":"B","room":"A","qty":"C"}),
                        ("inventory",{"title":"B","room":"A","qty":"C"}))
        file = ("list.csv","Где;Что;Сколько;Наклейка\n102;Стойка;1;000123".encode())
        with patch.object(service.llama,"THINK_BUDGET",2048):
            draft = self.ask("Добавь позиции",file,mode="chat")
        self.assertEqual([m["reasoning_budget_tokens"] for m in self.outgoing],[1024,3072])
        self.assertEqual(draft["team"][0]["title"],"Проверка столбцов")
        stock, *_, other = self.outgoing[1]["response_format"]["json_schema"]["schema"]["anyOf"]
        self.assertEqual(stock["properties"]["tool"]["const"], "inventory")
        self.assertEqual(other["properties"]["tool"]["enum"], ["ask"])
        self.assertIn("выбран дважды",self.outgoing[-1]["messages"][-1]["content"])
        self.assertEqual(draft["spec"]["rows"][0]["inventory"],"000123")
        unresolved = self.ask("Импорт",file,mode="chat")
        self.assertEqual(unresolved["state"],"clarify")
        self.assertIn("Наклейка",unresolved["answer"])
        self.assertNotIn("spec",unresolved)
        self.assertEqual(self.get("chief","equipment"),self.catalog)

    def test_dialog_rag_lookup_and_access_changes(self):
        self.enable_llama(32768)
        task = self.cmd("chief","task.save",{"title":"Осветить площадку","description":"Только бесшумный свет"})
        self.chat_steps(("lookup",{"section":"tasks","query":"Осветить площадку"}),
                        ("inspect",{"record":"1"}),("guide",{"query":"задачи"}),"С ответом по инструкции.",
                        ("answer",{}),"Ответ.")
        first = self.ask("Поясни задачу по инструкции",mode="chat")
        self.assertTrue(first["sources"])
        self.assertIn("бесшумный",str(self.outgoing[-1]))
        self.assertNotIn(task["id"],str(self.outgoing))
        with transaction() as s:
            s.update(s.get(task["id"]),title="Другая задача")
        changed = self.ask("Продолжай",mode="chat",dialog=first["dialog"])
        self.assertEqual(changed["state"],"changed")
        self.assertEqual(len(self.outgoing),4)
        self.assertNotIn("бесшумный",pack(changed))
        self.assertEqual(changed["dialog"],first["dialog"])
        resumed = self.ask("Какой был вопрос?",mode="chat",dialog=changed["dialog"])
        self.assertEqual(resumed["state"],"model")
        self.assertIn("Поясни задачу по инструкции",pack(self.outgoing[-1]))
        self.assertNotIn("бесшумный",pack(self.outgoing[-1]))

    def test_dialog_can_make_tasks_from_spreadsheet_and_rejects_executable_tool(self):
        self.enable_llama(32768)
        self.chat_steps(("create",{"column.title":"B"}),("approve",{}))
        draft = self.ask("Поставь задачи по строкам",("plan.csv","Когда,Поручение\nЗавтра,Проверить звук\nПотом,Настроить свет".encode()),mode="chat")
        self.assertEqual(draft["spec"]["titles"],["Проверить звук","Настроить свет"])
        bad = self.ask("Выполни",mode="chat",dialog=draft["dialog"])
        self.assertEqual(bad["state"],"unavailable")
        stock, *_, other = self.outgoing[0]["response_format"]["json_schema"]["schema"]["anyOf"]
        self.assertEqual(stock["properties"]["tool"]["const"], "inventory")
        tools = other["properties"]["tool"]["enum"]
        self.assertIn("create",tools)
        self.assertFalse({"approve","decision","exec","status","take"}.intersection(tools))

    def test_inventory_schema_and_numbered_draft_use_only_real_columns(self):
        self.enable_llama(32768)
        csv = ("Склад.csv", ("Где стоит;На балансе №;Экземпляров;Предмет\n"
                             "102;00017;1;Пульт\n102;00018;1;Пульт\n205;;4;Стойка\n").encode())
        self.chat_steps(("inventory", {"title":"D","room":"A","qty":"C","inventory":"B",
                                       "category":"dean","numbered":"true"}))
        reply = self.ask("Добавь оборудование, пронумеруй дубли. Вынос по приказу.", csv, mode="chat")
        self.assertEqual(reply["generations"], 1)
        stock, *_, other = self.outgoing[0]["response_format"]["json_schema"]["schema"]["anyOf"]
        self.assertNotIn("inventory", other["properties"]["tool"]["enum"])
        fields = stock["properties"]["fields"]
        self.assertFalse(fields["additionalProperties"])
        self.assertEqual(set(fields["required"]), {"title","room","qty","inventory","building","category","numbered"})
        self.assertEqual(fields["properties"]["title"]["enum"], ["A","B","C","D"])
        self.assertNotIn("source", fields["properties"])
        self.assertNotIn("sheet", fields["properties"])
        batch = reply["spec"]
        self.assertEqual(batch["category"], "dean")
        self.assertEqual([r["title"] for r in batch["places"]], ["102","205"])
        self.assertEqual([(r["title"],r["inventory"],r["qty"],r["place"]) for r in batch["rows"]],
                         [("Пульт №1","00017",1,0),("Пульт №2","00018",1,0),("Стойка","",4,1)])
        self.assertEqual(self.get("chief","equipment"), self.catalog)

    def test_inventory_invalid_columns_only_allow_a_scoped_retry(self):
        self.enable_llama(32768)
        file = ("f.csv", ";Куда;Шт;Что\n;102;2;Камера".encode())
        base = self.local_model
        for bad in ({"title":"A"}, {"title":"AA"}, {"source":"t99"}, {"last":"end"}, {"unknown":"D"}):
            with self.subTest(bad=bad):
                self.local_model = base
                self.outgoing.clear()
                fields = {"title":"D","room":"B","qty":"C"}
                self.chat_steps(("inventory",{**fields,**bad}), ("inventory",fields))
                reply = self.ask("Подготовь импорт", file, mode="chat")
                self.assertEqual(reply["state"], "inventory")
                self.assertEqual(reply["generations"], 2)
                self.assertEqual(reply["spec"]["rows"][0]["title"], "Камера")
                stock, *_, other = self.outgoing[1]["response_format"]["json_schema"]["schema"]["anyOf"]
                self.assertEqual(stock["properties"]["fields"]["properties"]["title"]["enum"], ["B","C","D"])
                self.assertEqual(other["properties"]["tool"]["enum"], ["ask"])
                self.assertEqual(self.get("chief","equipment"), self.catalog)

    def test_mapping_checks_duplicate_options_even_from_well_formed_json(self):
        self.enable_llama(32768)
        csv = ("list.csv","Где;Номер;Шт;Как зовём\n102;00017;1;Пульт\n102;00018;1;Пульт\n205;;4;Стойка".encode())
        args = {"room":"A","inventory":"B","qty":"C","title":"D"}
        self.chat_steps(pack({"tool":"inventory","fields":args}),
                        ("inventory",{**args,"numbered":"true","category":"dean"}))
        draft = self.ask("Внеси, пронумеруй дубли, вынос по приказу.",csv,mode="chat")
        self.assertEqual(draft["generations"],2)
        spec = draft["spec"]
        self.assertEqual(spec["category"],"dean")
        self.assertEqual([r["title"] for r in spec["rows"]],["Пульт №1","Пульт №2","Стойка"])
        self.assertEqual(self.get("chief","equipment"),self.catalog)

    def test_batch_rejects_missing_duplicate_or_unknown_rows(self):
        contract = {"действие":"sample", "перечень рецензента":{"Первая":"роль A", "Вторая":"роль B"},
                    "пакет":{"key":"name", "limit":15, "columns":{"name":"text", "roles":["A","B"]}}}
        spec = {"batch_contract":contract, "allowed_tools":["command"]}
        a = {"name":"Первая", "roles":["A"]}
        b = {"name":"Вторая", "roles":["B"]}
        for rows in ([a], [a,a], [a,b,a], [b,{**a,"name":"Третья"}], [b,{**a,"roles":["C"]}]):
            reply = service.action_event(pack({"tool":"command","rows":rows}),spec)
            self.assertEqual(json.loads(reply)["state"], "invalid_action")
        flat = service.action_event(pack({"tool":"command","fields":[],"message":""}),spec)
        self.assertEqual(json.loads(flat)["state"], "invalid_action")
        valid = service.action_event(pack({"tool":"command","rows":[a,b]}),spec)
        self.assertEqual(json.loads(valid)["state"], "action")

    def test_inventory_retry_uses_evidence_only_for_the_same_range(self):
        self.enable_llama(32768)
        self.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        content = "Где;Код;Сколько;Что\n102;01;1;Стойка\n102;02;1;Стойка\n205;;2;Шнур"
        self.chat_steps(("inventory",{"title":"A","room":"B","qty":"C","inventory":"D"}),
                        ("inventory",{"title":"D","room":"A","qty":"C","inventory":"B","numbered":"true"}))
        result = self.ask("Импорт оборудования", ("list.csv",content.encode()), mode="chat")
        self.assertEqual(result["state"], "inventory")
        body = self.outgoing[1]
        material = json.loads(body["messages"][1]["content"])["материалы портала"]
        self.assertIn("A", material["вложение"]["проверка со второй строки"]["совпадают с помещениями"])
        fields = service.inventory_format(material)["properties"]["fields"]["properties"]
        self.assertNotIn("B", fields["room"]["enum"])
        self.assertNotIn("D", fields["inventory"]["enum"])
        self.assertEqual(fields["qty"]["enum"], ["A","C","one"])
        material["проверка"]["поля"].append({"key":"last","value":"3"})
        fields = service.inventory_format(material)["properties"]["fields"]["properties"]
        self.assertIn("B", fields["room"]["enum"])

    def test_research_stops_on_revoked_access_during_worker_call(self):
        self.enable_llama(32768)
        self.chat_steps(("delegate",{"role":"research","task":"Сверь инструкцию"}),
                        ("guide",{"query":"оборудование"}),("report",{},"Вывод для старого пользователя"))
        local = self.local_model
        def revoke(request):
            response = local(request)
            if request.url.path.endswith("completions") and len(self.outgoing)==3:
                with transaction() as s:
                    s.run("UPDATE principals SET groups_json=? WHERE id=?", ("[]",self.people["chief"]))
            return response
        self.local_model = revoke
        reply = self.ask("Проверь инструкцию",mode="chat")
        self.assertEqual(reply["state"],"changed")
        self.assertTrue(reply["access_changed"])
        self.assertNotIn("Вывод",pack(reply))
        self.assertNotIn("dialog",reply)

    def test_ambiguous_action_keys_and_recovery(self):
        self.enable_llama(32768)
        csv = ("items.csv","Название;Кабинет до;Кабинет после;Штук\nПульт;102;205;1".encode())
        self.chat_steps(("ask",{"Кабинет до":"102","option.1":"B"},"Какой кабинет выбрать?"),
                        ("inventory",{"колонка":"A"}),("inventory",{"title":"A","room":"B","ignore":["C"],"qty":"D"}))
        question = self.ask("Импортируй",csv,mode="chat")
        self.assertEqual(question["state"],"clarify")
        self.assertEqual(question["options"],["B"])
        draft = self.ask("Бери B",mode="chat",dialog=question["dialog"])
        self.assertEqual(draft["state"],"inventory")
        self.assertEqual(draft["spec"]["places"][0]["title"],"102")
        self.assertIn("формат",pack(draft["steps"]))
        self.assertNotIn("колонка",self.outgoing[-1]["messages"][-1]["content"])

    def test_specialists_share_evidence_not_conversation_or_write_tools(self):
        self.enable_llama(32768)
        items = ("items.csv","Что;Кабинет;Штук;Номер\nПульт;102;1;00012\nСтойка;205;4;".encode())
        self.chat_steps(("answer",{}),"Закрытая тема.",
                        ("delegate",{"role":"analyst","task":"Посчитай по комнатам"}),
                        ("table",{"group":"B","sum":"C"}), ("report",{},"В двух комнатах 5 шт."),
                        pack({"layout":"continue","order":[]}),
                        ("delegate",{"role":"research","task":"Найди инструкцию по выдаче техники"}),
                        ("guide",{"query":"выдача оборудования"}),("report",{},"Откройте выдачу."),
                        ("answer",{}),"Пять штук. См. [1].")
        thread = self.ask("Тема: квадрокоптер",mode="chat")["dialog"]
        reply = self.ask("Сколько штук по комнатам и как их выдать?", items, mode="chat",dialog=thread)
        self.assertEqual([j["calls"] for j in reply["team"]],[2,2])
        self.assertEqual(reply["generations"],9)
        self.assertEqual(reply["artifact"]["rows"][-1],["205","1","4"])
        self.assertTrue(reply["sources"])
        for job in self.outgoing[3:5]+self.outgoing[7:9]:
            schema = job["response_format"]["json_schema"]["schema"]
            for branch in schema.get("anyOf", [schema]):
                tool = branch["properties"]["tool"]
                allowed = tool["enum"] if "enum" in tool else [tool["const"]]
                self.assertLessEqual(set(allowed),{"profile","table","calculate","guide","lookup","inspect","materials","delegate","report"})
            self.assertNotIn("квадрокоптер",pack(job))
        self.assertNotIn("00012",pack(self.outgoing[7:9]))
        self.assertIn("В двух комнатах",pack(self.outgoing[-1]))
        self.assertIn("Откройте выдачу",pack(self.outgoing[-1]))
        self.assertNotIn("private",pack(reply))
        self.assertEqual(self.get("chief","equipment"),self.catalog)

    def test_agent_reuses_numbered_outputs_and_audit_is_read_only(self):
        self.enable_llama(32768)
        self.cmd("chief","room.save",{"title":"Е-102","building":"ФФ"})
        csv = ("list.csv","Где;Что;Сколько\n102;Пульт;1\n205;Стойка;4".encode())
        self.chat_steps(("delegate",{"role":"analyst","task":"Отбери и сосчитай 102"}),
                        ("table",{"filter":"A","equals":"102"}),
                        ("table",{"source":"result","sum":"C"}), ("report",{},"Одна штука."),
                        ("answer",{}),"Первая таблица содержит отбор.",
                        ("inventory",{"source":"t1","title":"B","room":"A","qty":"C"}),
                        ("table",{"sum":"C"}), ("table",{"group":"A","sum":"C"}),
                        ("answer",{}),"Сохранил сводки.",
                        ("profile",{"source":"t1","columns":"A,B,C"}), ("report",{},"По отбору одна карточка."),
                        ("answer",{}),"Пятая таблица содержит итог.")
        reply = self.ask("Отбери и посчитай",csv,mode="chat")
        thread = reply["dialog"]
        self.assertEqual(reply["intermediate"][0]["ref"],"t1")
        self.assertEqual(reply["artifact"]["ref"],"t2")
        draft = self.ask("Внеси из первой",mode="chat",dialog=thread)
        self.assertEqual(draft["audit_ref"],"t3")
        self.assertEqual([row["title"] for row in draft["spec"]["rows"]],["Пульт"])
        extra = self.ask("Дай общую сводку и по кабинетам",mode="chat",dialog=thread)
        self.assertEqual(extra["artifact"]["ref"], "t5")
        audit = self.ask("Проверь",mode="chat",dialog=thread,audit="t3")
        self.assertEqual(audit["state"],"review")
        self.assertEqual(audit["answer"],"По отбору одна карточка.")
        self.assertEqual(audit["comparison"]["checks"][0], ["Экземпляры",1,1])
        self.assertEqual(audit["comparison"]["source"], "t1")
        self.assertNotIn("spec",audit)
        self.assertNotIn("token",audit)
        self.assertIn("различных",pack(self.outgoing[-1]))
        self.assertIn("инвентарных номеров",pack(self.outgoing[-1]))
        self.assertEqual(self.get("chief","equipment"),self.catalog)
        self.ask("Что в пятой?",mode="chat",dialog=thread)
        self.assertIn("По отбору одна карточка.",pack(self.outgoing[-1]))
        stale = self.browsers["chief"].post("/api/v1/agent/ask",
            data={"query":pack({"mode":"chat","question":"Проверь","dialog":thread,"audit":"t1"})})
        self.assertEqual(stale.status_code,422)

    def test_calculation_can_feed_another_step_and_outlive_final_generation_failure(self):
        self.enable_llama(32768)
        self.chat_steps(("delegate",{"role":"analyst","task":"Сумма с учётом количества"}),
                        ("calculate",{"expression":"B*C","digits":"2"}), ("table",{"source":"t1","sum":"D"}),
                        ("report",{},"Общий итог 51,50"),("answer",{}),"inline",
                        ("answer",{}),"В t2 сумма 51,50.")
        data = ("sample.tsv","Что\tСколько\tЦена\nНабор\t2\t25,25\nМелочь\t1\t1".encode())
        reply = self.ask("Посчитай сумму с учётом количества", data, mode="chat")
        self.assertEqual(reply["state"],"partial")
        self.assertEqual(reply["artifact"]["rows"][-1][-1],"51.50")
        self.assertEqual(reply["intermediate"][0]["rows"][1][-1],"50.50")
        next_turn = self.ask("Продолжай",dialog=reply["dialog"],mode="chat")
        self.assertEqual(next_turn["state"],"model")
        self.assertIn("51.50",pack(self.outgoing[-1]))

    def test_formula_rejects_arbitrary_expressions_and_invalid_arithmetic(self):
        from agent.extract import calculate
        for source in ("A/0","A**5","A()","A.real","BAD(A)","A[1]","1e3+A"):
            with self.subTest(source=source):
                try:
                    output = calculate(pack({"expression":source, "digits":2, "series":{"A":["2"]}, "size":1}))
                except (ValueError,SyntaxError):
                    continue
                self.assertIn("error",output)

    def test_research_has_local_numbers_and_keeps_version_checks(self):
        self.enable_llama(32768)
        item = self.cmd("chief","task.save",{"title":"Заменить батарейки","description":"Аккумуляторы для рекордера"})
        self.chat_steps(("delegate",{"role":"research","task":"Уточни какие батарейки"}),
                        ("lookup",{"section":"tasks","query":"батарейки"}),
                        ("inspect",{"record":"1"}),("report",{},"Для рекордера."),
                        ("answer",{}),"Для рекордера.")
        reply = self.ask("Какие батарейки нужны?",mode="chat")
        self.assertIn("Аккумуляторы",pack(self.outgoing[3]))
        self.assertNotIn("Аккумуляторы",pack(self.outgoing[4]))
        self.assertNotIn(item["id"],pack(self.outgoing))
        schema = self.outgoing[4]["response_format"]["json_schema"]["schema"]
        for branch in schema.get("anyOf", [schema]):
            tool = branch["properties"]["tool"]
            self.assertNotIn("comment",tool.get("enum", [tool.get("const")]))
        with transaction() as s:
            s.update(s.get(item["id"]), title="Снято")
        changed = self.ask("Повтори",mode="chat",dialog=reply["dialog"])
        self.assertEqual(changed["state"],"changed")
        self.assertNotIn("рекордера",pack(changed))

    def test_worker_cannot_prepare_changes_even_on_bad_output(self):
        self.enable_llama(32768)
        self.chat_steps(("delegate",{"role":"research","task":"Найти задачу"}),
                        ("create",{"title":"Задача из документа"}),
                        ("answer",{}),"Нет данных.")
        reply = self.ask("Найди задачу",mode="chat")
        self.assertEqual(reply["team"][0]["status"],"Не завершено")
        self.assertNotIn("spec",reply)
        self.assertNotIn("Задача из документа",pack(reply))
        self.assertNotIn("Задача из документа",pack(self.outgoing[-1]))


    def test_dialog_filter_then_import_and_reuse_search_numbers(self):
        self.enable_llama(32768)
        task = self.cmd("chief","task.save",{"title":"Настроить подсветку фойе"})
        self.chat_steps(("table",{"filter":"C","equals":"102"}),
                        ("inventory",{"source":"result","qty":"A","title":"B","room":"C"}),
                        ("lookup",{"section":"tasks","query":"подсветку фойе"}),("show",{}),
                        ("comment",{"record":"1","text":"Забрать комплект"}))
        csv = ("items.csv","Штук;Как зовём;Точка выдачи\n2;Кабель;205\n3;Стойка;102".encode())
        draft = self.ask("Добавь только то, что в 102",csv,mode="chat")
        self.assertEqual([row["title"] for row in draft["spec"]["rows"]],["Стойка"])
        found = self.ask("Найди задачу про подсветку фойе",mode="chat")
        reply = self.ask("Добавь к первой комментарий",mode="chat",dialog=found["dialog"])
        self.assertEqual(reply["spec"]["id"],task["id"])
        self.assertNotIn(task["id"],str(self.outgoing[-1]))
        self.assertEqual(self.get("chief","equipment"), self.catalog)

    def test_dialog_xlsx_reader_and_cached_calculations(self):
        import zipfile
        self.enable_llama(32768)
        def excel(sheet):
            buf = io.BytesIO()
            with zipfile.ZipFile(buf,"w") as f:
                f.writestr("xl/workbook.xml", '<workbook xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Партия" r:id="a"/></sheets></workbook>')
                f.writestr("xl/_rels/workbook.xml.rels",'<Relationships><Relationship Id="a" Target="worksheets/sheet1.xml"/></Relationships>')
                f.writestr("xl/styles.xml",'<styleSheet><numFmts><numFmt numFmtId="167" formatCode="00000"/></numFmts><cellXfs><xf numFmtId="0"/><xf numFmtId="167"/></cellXfs></styleSheet>')
                f.writestr("xl/worksheets/sheet1.xml", sheet)
            return ("x.xlsx",buf.getvalue())
        sheet = """<worksheet><sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>Позиция</t></is></c>
        <c r="B1" t="inlineStr"><is><t>Код</t></is></c></row><row r="2">
        <c r="A2" t="inlineStr"><is><t>Радиомикрофон</t></is></c><c r="B2" s="1"><v>14</v></c>
        <c r="C2"><f>1+1</f><v>2</v></c></row></sheetData></worksheet>"""
        self.chat_steps(("inventory",{"title":"A","inventory":"B","room_value":"102","qty":"one","ignore":["C"]}))
        draft = self.ask("Добавь в 102", excel(sheet), mode="chat")
        self.assertEqual(draft["spec"]["rows"][0]["inventory"],"00014")
        self.assertIn("Партия",str(self.outgoing))
        invalid = self.ask("Прочитай",excel("<!DOCTYPE worksheet>" + sheet),mode="chat")
        self.assertIn("прочитать таблицу",invalid["detail"])
        self.assertEqual(len(self.outgoing),1)

    def test_model_template_fields_exclude_profiles(self):
        self.enable_llama()
        client=self.browsers["chief"]
        headers={"X-Portal-Actor":self.people["chief"]}
        form=client.post("/api/v1/forms/outline",headers=headers,json={"title":"Тест","body":"{{ doc.year }}\n{{ person.fio }}"})
        self.assertEqual(form.status_code,200,form.text)
        body={"template":form.json()["id"],"question":"Впиши год","values":{},"rows":[]}
        self.mock_answer=pack({"tool":"document","message":"","fields":[{"key":"year","value":"2026"}]})
        result=client.post("/api/v1/agent/compose-form",json=body)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(result.json()["fields"][0]["value"],"2026")
        self.assertNotIn("person.fio",str(self.outgoing))
        saved = client.post("/api/v1/forms/drafts", headers=headers,
                            json={"template":body["template"], "title":"Личный черновик"})
        self.assertEqual(saved.status_code,200)
        removed = client.post("/api/v1/forms/templates/" + body["template"] + "/delete",
                              headers=headers, json={"confirmed":True})
        self.assertEqual(removed.status_code,200)
        self.assertEqual(client.post("/api/v1/agent/compose-form",json=body).status_code,404)
        body["draft_id"] = saved.json()["id"]
        self.assertEqual(client.post("/api/v1/agent/compose-form",json=body).status_code,200)
        self.assertNotIn(body["draft_id"],str(self.outgoing))
        self.mock_answer=pack({"tool":"document","message":"","fields":[{"key":"person.fio","value":"Пётр"}]})
        self.assertEqual(client.post("/api/v1/agent/compose-form",json=body).status_code,422)
