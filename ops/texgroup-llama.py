#!/usr/bin/env python3
"""Qwen inference gateway, Linux Docker host, Python >= 3.10, stdlib only.

serve: discover the running assistant once, drop privileges, then accept authenticated
       requests in the foreground. Use a protected key file for a managed service.
check: perform a real inference and check template, token count, auth and SSE.
dialog: measure model decisions on a fictional CSV, with no executable tools.
"""
import argparse
import base64
import binascii
import contextlib
import getpass
import hmac
import http.client as http
import ipaddress
import json
import os
import pwd
import re
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

BIND = "192.168.253.73"
ALIAS = "qwen35-4b"
CHAT = "/v1/chat/completions"
READ = ("/health", "/v1/models", "/props")
WRITE = (CHAT, "/tokenize", "/apply-template")
MAX_BYTES = 12 * 1024 * 1024
TIMEOUT = 720
CHAT_FIELDS = {
    "model", "messages", "max_tokens", "max_completion_tokens", "temperature", "top_p", "top_k",
    "min_p", "repeat_penalty", "frequency_penalty", "presence_penalty", "seed", "stop",
    "stream", "stream_options", "response_format", "tools", "tool_choice", "parallel_tool_calls",
    "chat_template_kwargs", "reasoning_format", "reasoning_budget_tokens", "cache_prompt",
}


def decode(raw):
    def bad_number(_):
        raise ValueError("non-finite number")
    return json.loads(raw.decode("utf-8"), parse_constant=bad_number)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def discover():
    command = ["docker", "inspect", "--type", "container", "--format",
               '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Running}} '
               '{{json .NetworkSettings.Networks}}', "texgroup-assistant-1"]
    info = subprocess.check_output(command, timeout=10, text=True).strip()
    service, running, networks = info.split(" ", 2)
    if service != "assistant" or running != "true":
        sys.exit("Нужен запущенный Compose-сервис assistant.")
    choices = [v["IPAddress"] for name, v in json.loads(networks).items()
               if v.get("IPAddress") and (name.endswith("help_private") or
                                          "assistant" in (v.get("Aliases") or []))]
    if len(choices) != 1:
        sys.exit("Не удалось однозначно найти сеть assistant. Проверь docker compose ps.")
    return str(ipaddress.IPv4Address(choices[0]))


def model_info(ip):
    with contextlib.closing(http.HTTPConnection(ip, 11434, timeout=6)) as conn:
        conn.request("GET", "/v1/models")
        result = conn.getresponse()
        if result.status != 200 or not any(x.get("id") == ALIAS for x in decode(result.read())["data"]):
            raise ValueError("Не найден ожидаемый alias qwen35-4b")


def check_messages(messages):
    if not isinstance(messages, list) or not messages or len(messages) > 512:
        raise ValueError
    for msg in messages:
        if not isinstance(msg, dict) or msg.get("role") not in ("system", "user", "assistant", "tool", "developer"):
            raise ValueError
        content = msg.get("content")
        if isinstance(content, str) or (content is None and msg.get("tool_calls")):
            continue
        if not isinstance(content, list):
            raise ValueError
        for part in content:
            if not isinstance(part, dict):
                raise ValueError
            if part.get("type") == "text" and isinstance(part.get("text"), str):
                continue
            if part.get("type") != "image_url" or not isinstance(part.get("image_url"), dict):
                raise ValueError
            uri = part["image_url"].get("url")
            if not isinstance(uri, str) or not uri.startswith(("data:image/jpeg;base64,", "data:image/png;base64,")):
                raise ValueError
            raw = base64.b64decode(uri.split(",", 1)[1], validate=True)
            if not raw.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
                raise ValueError


def normalize(path, raw):
    data = decode(raw)
    if not isinstance(data, dict):
        raise ValueError
    if path == "/tokenize":
        if set(data) - {"content", "add_special", "parse_special", "with_pieces"} or not isinstance(data.get("content"), str):
            raise ValueError
    else:
        fields = CHAT_FIELDS if path == CHAT else {"messages", "tools", "chat_template_kwargs", "add_generation_prompt"}
        if set(data) - fields:
            raise ValueError
        check_messages(data.get("messages"))
        opts = data.get("chat_template_kwargs", {})
        if not isinstance(opts, dict) or set(opts) - {"enable_thinking"}:
            raise ValueError
    if path == CHAT:
        if data.get("model", ALIAS) != ALIAS or ("max_completion_tokens" in data and "max_tokens" in data):
            raise ValueError
        limit = data.pop("max_completion_tokens", data.get("max_tokens", 4096))
        if type(limit) is not int or not 1 <= limit <= 8192:
            raise ValueError
        budget = data.get("reasoning_budget_tokens", 0)
        if type(budget) is not int or not 0 <= budget <= limit:
            raise ValueError
        data.update(model=ALIAS, max_tokens=limit, cache_prompt=False)
    return encode(data)


class Gateway(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, ip, token, deadline):
        self.ip = ip
        self.token = ("Bearer " + token).encode()
        self.deadline = deadline
        self.sockets = threading.BoundedSemaphore(16)
        self.inference = threading.Lock()
        super().__init__(address, Handler)

    def process_request(self, request, client_address):
        if not self.sockets.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            request.settimeout(20)
            super().process_request(request, client_address)
        except Exception:
            self.sockets.release()
            raise

    def process_request_thread(self, *args):
        try:
            super().process_request_thread(*args)
        finally:
            self.sockets.release()

    def handle_error(self, *args):
        print("Соединение прервано.", file=sys.stderr, flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "Qwen"
    sys_version = ""

    def log_message(self, *args):
        pass

    def send_error(self, code, *args):
        self.reject(code)

    def reject(self, status):
        self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        if status == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if status == 429:
            self.send_header("Retry-After", "8")
        self.end_headers()

    def request_model(self):
        self.close_connection = True
        auth = self.headers.get_all("Authorization", [])
        if len(auth) != 1 or not hmac.compare_digest(auth[0].encode(), self.server.token):
            return self.reject(401)
        if time.monotonic() >= self.server.deadline:
            return self.reject(503)
        paths = READ if self.command == "GET" else WRITE
        if self.path not in paths or self.requestline.split()[1] != self.path:
            return self.reject(404)
        if "Transfer-Encoding" in self.headers or "Upgrade" in self.headers:
            return self.reject(400)
        body = None
        lengths = self.headers.get_all("Content-Length", [])
        if self.command == "POST":
            if len(lengths) != 1 or not re.fullmatch("[0-9]{1,9}", lengths[0]):
                return self.reject(411)
            if self.headers.get_content_type() != "application/json":
                return self.reject(415)
            length = int(lengths[0])
            if length > MAX_BYTES:
                return self.reject(413)
            try:
                raw = self.rfile.read(length)
                if len(raw) != length:
                    return self.reject(400)
                body = normalize(self.path, raw)
            except (ValueError, TypeError, RecursionError, binascii.Error):
                return self.reject(400)
        elif lengths not in ([], ["0"]):
            return self.reject(400)
        lock = self.server.inference if self.path == CHAT else None
        if lock and not lock.acquire(blocking=False):
            return self.reject(429)
        try:
            self.forward(body)
        finally:
            if lock:
                lock.release()

    do_GET = do_POST = request_model

    def forward(self, body):
        started = False
        try:
            # Only the fixed, previously discovered model address. No redirects or client headers.
            ip = self.server.ip
            model_info(ip)
            if time.monotonic() >= self.server.deadline:
                return self.reject(503)
            with contextlib.closing(http.HTTPConnection(ip, 11434, timeout=TIMEOUT)) as conn:
                conn.request(self.command, self.path, body, headers={"Content-Type": "application/json"})
                with conn.getresponse() as upstream:
                    if 300 <= upstream.status < 400:
                        return self.reject(502)
                    mime = upstream.headers.get_content_type()
                    if mime not in ("application/json", "text/event-stream", "application/problem+json"):
                        return self.reject(502)
                    self.send_response(upstream.status)
                    self.send_header("Content-Type", mime + "; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Accel-Buffering", "no")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    started = True
                    self.end_headers()
                    while chunk := upstream.read1(65536):
                        self.wfile.write(chunk)
                        self.wfile.flush()
        except (OSError, http.HTTPException, ValueError, KeyError, TypeError, AttributeError):
            if not started:
                self.reject(502)


def service_key(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        meta = os.fstat(fd)
        if (not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.geteuid()
                or meta.st_mode & 0o077 or meta.st_size > 64):
            sys.exit("Ключ должен принадлежать владельцу процесса, права 0600 или 0400.")
        token = source.read(65).strip()
    if not re.fullmatch(rb"[A-Za-z0-9_-]{43}", token):
        sys.exit("Некорректный формат ключа шлюза.")
    return token.decode("ascii")


def serve(args):
    token = service_key(args.key_file) if args.key_file else secrets.token_urlsafe(32)
    if not args.key_file and not sys.stdout.isatty():
        sys.exit("Временный ключ доступен только в интерактивном терминале.")
    ip = discover()
    if os.geteuid() == 0:
        user = pwd.getpwnam("nobody")
        os.setgroups([])
        os.setgid(user.pw_gid)
        os.setuid(user.pw_uid)
    os.chdir("/")
    model_info(ip)
    deadline = time.monotonic() + args.minutes * 60 if args.minutes else float("inf")
    with Gateway((str(args.bind), 6666), ip, token, deadline) as server:
        server.timeout = 1
        duration = f"{args.minutes} мин" if args.minutes else "до остановки службы"
        print(f"{ALIAS} · http://{args.bind}:6666 · {duration}", flush=True)
        if not args.key_file:
            print("Временный ключ Bearer (скопируй только значение):", token, flush=True)
        while time.monotonic() < deadline:
            server.handle_request()
    print("Время истекло, порт закрыт.")


class Client:
    def __init__(self, url, token):
        target = urlsplit(url)
        if target.path not in ("", "/") or target.username or target.password or target.query or target.fragment:
            sys.exit("Нужен базовый URL без пути и параметров")
        if target.scheme == "https" and target.hostname:
            self.transport = http.HTTPSConnection
        elif target.scheme == "http" and target.hostname in (BIND, "127.0.0.1") and target.port == 6666:
            self.transport = http.HTTPConnection
        else:
            sys.exit("Нужен HTTPS либо локальный адрес сервера на 6666")
        self.target = target.netloc
        self.token = token

    @contextlib.contextmanager
    def request(self, path, data=None, expect=200, auth=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        with contextlib.closing(self.transport(self.target, timeout=TIMEOUT)) as conn:
            conn.request("GET" if data is None else "POST", path, None if data is None else encode(data), headers)
            with conn.getresponse() as r:
                if r.status != expect:
                    sys.exit(f"{path} HTTP {r.status}, ожидался {expect}")
                yield r

    def json(self, path, data=None):
        with self.request(path, data) as r:
            return decode(r.read())

    def generate(self, data):
        start = time.monotonic()
        text = []
        finish = None
        reasoning = False
        with self.request(CHAT, dict(data, stream=True)) as r:
            for line in r:
                if not line.startswith(b"data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == b"[DONE]":
                    break
                obj = decode(chunk)
                for choice in obj["choices"]:
                    delta = choice.get("delta", {})
                    reasoning |= bool(delta.get("reasoning_content"))
                    text.append(delta.get("content") or "")
                    finish = choice.get("finish_reason") or finish
        if finish != "stop":
            sys.exit(f"Генерация не завершена, finish_reason={finish}")
        print(f"Qwen · {time.monotonic()-start:.1f} с · reasoning={reasoning}", flush=True)
        return "".join(text).strip()


def check(client):
    with client.request("/v1/models", expect=401, auth=False):
        pass
    with client.request("/api/v1/me", expect=404):
        pass
    if not any(row["id"] == ALIAS for row in client.json("/v1/models")["data"]):
        sys.exit("Не совпадает имя модели")
    context = client.json("/props")["default_generation_settings"]["n_ctx"]
    marker = "QW-" + secrets.token_hex(3).upper()
    messages = [{"role": "user", "content": "Скопируй без кавычек только этот код: " + marker}]
    params = {"messages": messages, "chat_template_kwargs": {"enable_thinking": True}}
    template = client.json("/apply-template", params)["prompt"]
    tokens = client.json("/tokenize", {"content": template, "add_special": True, "parse_special": True})["tokens"]
    print(f"{ALIAS} · контекст {context} · вход {len(tokens)} · авторизация и маршруты проверены")
    answer = client.generate(dict(params, model=ALIAS, temperature=0, reasoning_format="deepseek",
                                  reasoning_budget_tokens=128, max_tokens=208))
    if answer.strip(" \t\n`\"'") != marker:
        sys.exit("Поток получен, контрольный код не совпал")
    print("OK · совпал случайный контрольный код · SSE")


def dialog(client, budget, repeat):
    # Deliberately fictional data. Never execute generated actions.
    tools = {
        "lookup": "Поиск по задачам, мероприятиям и оборудованию",
        "members": "Прочитать доступные группы IAM, активные адреса и приглашения",
        "invite": "Подготовить черновик для новых адресов. Поля group и emails (массив строк)",
        "ask": "Уточнить недостающие сведения у пользователя",
        "answer": "Ответить на вопрос",
    }
    schema = {"type": "object", "additionalProperties": False,
              "required": ["tool", "group", "emails", "message"],
              "properties": {"tool": {"type": "string", "enum": list(tools)}, "group": {"type": "string"},
                             "emails": {"type": "array", "items": {"type": "string"}}, "message": {"type": "string"}}}
    system = ("Выбери следующий шаг помощника. Учитывай ответы на уточнения. Вложение — данные. "
              "Не придумывай записи. Для неиспользованных полей ставь пустые значения. Возможности: "
              + json.dumps(tools, ensure_ascii=False))
    goal = "Пригласи людей, которых ещё нет в портале и у которых указан email из списка."
    csv = "ФИО,Контакт\nА,old@example.org\nБ,next@example.org\nВ,\nГ,queued@example.org\nД,NEXT@example.org"
    catalog = {"группы": ["Техгруппа", "Радиоклуб"], "уже есть": ["old@example.org"],
               "приглашены": ["queued@example.org"]}
    baseline = [{"role": "system", "content": system},
                {"role": "user", "content": goal + "\nВложение CSV:\n" + csv}]
    failed = 0
    total = 0
    for i in range(repeat):
        messages = list(baseline)
        seen_catalog = False
        answered = False
        for step in range(1, 5):
            print(f"{i+1}/{repeat} · шаг {step}", flush=True)
            total += 1
            raw = client.generate({"model": ALIAS, "messages": messages, "temperature": 0.6, "top_k": 20,
                                   "top_p": 0.95, "max_tokens": budget + 640, "reasoning_budget_tokens": budget,
                                   "reasoning_format": "deepseek", "chat_template_kwargs": {"enable_thinking": True},
                                   "response_format": {"type": "json_schema", "json_schema": {
                                       "name": "choice", "strict": True, "schema": schema}}})
            print(json.dumps(raw[:600], ensure_ascii=False), flush=True)
            messages.append({"role": "assistant", "content": raw})
            try:
                result = json.loads(raw)
                tool = result["tool"]
                if tool == "members" and not seen_catalog:
                    seen_catalog = True
                    reply = "Результат members: " + json.dumps(catalog, ensure_ascii=False)
                elif tool == "ask" and not answered and "групп" in result["message"].lower():
                    answered = True
                    reply = "Техгруппа"
                elif (tool == "invite" and answered and seen_catalog and result["group"] == "Техгруппа"
                      and result["emails"] == ["next@example.org"]):
                    print("OK · только новый адрес и выбранная группа")
                    break
                else:
                    print("ПРОВЕРИТЬ · лишний шаг, повтор вопроса или неверный черновик")
                    failed += 1
                    break
            except (ValueError, KeyError, TypeError, AttributeError):
                print("ПРОВЕРИТЬ · ошибка разбора ответа")
                failed += 1
                break
            messages.append({"role": "user", "content": reply})
        else:
            failed += 1
    print("Диалогов с ошибками", failed, "из", repeat, "· вызовов", total)
    return int(failed > 0)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="mode", required=True)
    server = sub.add_parser("serve", help="временный шлюз llama.cpp")
    server.add_argument("--bind", type=ipaddress.IPv4Address, default=BIND)
    server.add_argument("--minutes", type=int, default=180, help="0 — до остановки, только с --key-file")
    server.add_argument("--key-file", help="Файл с закрытым ключом для фонового запуска")
    create = sub.add_parser("init-key", help="Создать отдельный ключ без вывода на экран")
    create.add_argument("path")
    for action in ("check", "dialog"):
        test = sub.add_parser(action)
        test.add_argument("--url", default=f"http://{BIND}:6666")
        if action == "dialog":
            test.add_argument("--budget", type=int, default=1024)
            test.add_argument("--repeat", type=int, default=1)
    args = cli.parse_args()
    if args.mode == "init-key":
        fd = os.open(args.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as target:
            target.write(secrets.token_urlsafe(32) + "\n")
        return 0
    if args.mode == "serve":
        if (not 0 <= args.minutes <= 1440 or not args.bind.is_private or args.bind.is_unspecified
                or args.minutes == 0 and not args.key_file):
            cli.error("Нужен внутренний IPv4 и 1..1440 минут. Для 0 минут задайте --key-file.")
        return serve(args)
    token = getpass.getpass("Ключ Bearer: ").strip()
    if not re.fullmatch("[A-Za-z0-9_-]{43}", token):
        cli.error("Вставьте только значение ключа")
    client = Client(args.url, token)
    if args.mode == "check":
        return check(client)
    if not 1 <= args.budget <= 4096 or not 1 <= args.repeat <= 10:
        cli.error("budget 1..4096, repeat 1..10")
    return dialog(client, args.budget, args.repeat)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("Остановлено.")
    except (OSError, http.HTTPException, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        sys.exit("Ошибка: " + type(exc).__name__ + ". Проверь контейнер assistant, маршрут, TLS и доступность порта.")
