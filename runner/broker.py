"""Trusted source-specific egress. The adapter never chooses an upstream socket."""
import base64
import http.client
import ipaddress
import json
import os
import socket
import sqlite3
import ssl
import stat
import struct
import time
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from .protocol import RunnerError, bounded_file

MAX_FETCH = 4 * 1024 * 1024
MAX_INPUT = 384 * 1024
METHODS = {"GET", "HEAD", "REPORT", "PROPFIND"}
HEADERS = {"accept", "content-type", "depth"}


def approved_public(ip):
    addr = ipaddress.ip_address(ip)
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return addr.is_global and not (addr.is_multicast or addr.is_unspecified or addr.is_loopback or addr.is_link_local)


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, address, context, timeout):
        super().__init__(host, port, timeout=timeout, context=context)
        self.address = address

    def connect(self):
        raw = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
        except BaseException:
            raw.close()
            raise


def parse_endpoint(url):
    if not isinstance(url, str) or len(url) > 4096 or any(ord(c) <= 32 or ord(c) >= 127 for c in url):
        raise RunnerError("Недопустимый адрес")
    if "\\" in url or "#" in url:
        raise RunnerError("Недопустимый адрес")
    try:
        part = urlsplit(url)
        host = part.hostname
        port = part.port
    except ValueError:
        raise RunnerError("Недопустимый адрес") from None
    if part.scheme not in {"https", "source"} or not host or part.username is not None or part.password is not None:
        raise RunnerError("Недопустимый адрес")
    return (part.scheme, host, port or (443 if part.scheme == "https" else None), part.path or "/"), part


def matching_route(policy, method, url):
    key, target = parse_endpoint(url)
    if method not in METHODS:
        raise RunnerError("Метод не разрешён для чтения")
    for route in policy.get("routes", []):
        if parse_endpoint(route["url"])[0] != key or method not in route.get("methods", ["GET"]):
            continue
        parts = parse_qsl(target.query, keep_blank_values=True, strict_parsing=True, max_num_fields=32)
        accepted = set(route.get("query", []))
        if any(k not in accepted or len(v) > 2048 for k, v in parts) or len(parts) != len({k for k, _ in parts}):
            raise RunnerError("Параметры запроса не разрешены")
        return route, target, dict(parts)
    raise RunnerError("Маршрут не включён для данного источника")


def fetch_https(route, method, target, params, headers, body, deadline):
    host, port = target.hostname, target.port or 443
    addresses = route.get("connect_ips")
    if not addresses:
        candidates = [a[4][0] for a in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)]
        addresses = [ip for ip in dict.fromkeys(candidates) if approved_public(ip)]
    if not addresses:
        raise RunnerError("Недоступен разрешённый адрес")
    context = ssl.create_default_context(cafile=route.get("ca_file"))
    path = target.path or "/"
    if params:
        path += "?" + urlencode(params)
    if route.get("authorization_file"):
        secret = bounded_file(route["authorization_file"], 8192).decode().strip()
        if not secret or "\r" in secret or "\n" in secret:
            raise RunnerError("Недействительна настройка источника")
        headers["authorization"] = secret
    last = None
    for address in addresses[:4]:
        ip = ipaddress.ip_address(address)
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            raise RunnerError("Недопустимый сетевой адрес в настройке")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        conn = PinnedHTTPS(host, port, str(ip), context, min(remaining, 5))
        try:
            conn.request(method, path, body=body or None, headers=headers)
            response = conn.getresponse()
            if not 200 <= response.status < 300:
                raise RunnerError("Источник отклонил запрос")
            data = response.read(MAX_FETCH + 1)
            if len(data) > MAX_FETCH:
                raise RunnerError("Превышен размер ответа источника")
            return data
        except (OSError, http.client.HTTPException) as exc:
            last = exc
        finally:
            conn.close()
    raise RunnerError("Источник недоступен") from last


def encode_rows(cursor):
    output = bytearray(b"[")
    for i in range(1001):
        row = cursor.fetchone()
        if row is None:
            output += b"]"
            return bytes(output)
        if i == 1000:
            raise RunnerError("Настройте постраничный запрос источника")
        if i:
            output += b","
        output += json.dumps(dict(row), ensure_ascii=False, default=str, allow_nan=False).encode()
        if len(output) >= MAX_FETCH:
            raise RunnerError("Превышен размер выборки источника")
    raise RunnerError("Превышено число строк")


def query_rows(route, params):
    query = bounded_file(route["query_file"], 65536).decode()
    args = {"cursor": params.get("cursor")}
    if route["driver"] == "sqlite":
        uri = "file:" + quote(str(Path(route["sqlite_file"]).resolve()), safe="/") + "?mode=ro"
        with sqlite3.connect(uri, uri=True, timeout=3) as db:
            db.row_factory = sqlite3.Row
            db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_FETCH)
            deadline = time.monotonic() + 4
            db.set_progress_handler(lambda: int(time.monotonic() >= deadline), 5000)
            db.execute("PRAGMA query_only=ON")
            return encode_rows(db.execute(query, args))
    if route["driver"] == "postgresql":
        import psycopg
        from psycopg.rows import dict_row

        dsn = bounded_file(route["dsn_file"], 16384).decode().strip()
        with psycopg.connect(dsn, connect_timeout=4, row_factory=dict_row) as db:
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout = '4s'")
            with db.cursor(name="adapter_export") as cur:
                cur.execute(query, args)
                return encode_rows(cur)
    raise RunnerError("Неизвестный драйвер")


def export_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_FETCH:
            raise RunnerError("Недопустимый опубликованный файл")
        content = stream.read(MAX_FETCH + 1)
        if len(content) > MAX_FETCH:
            raise RunnerError("Превышен размер файла")
        return content


def source_fetch(policy, request, deadline):
    if not isinstance(request, dict):
        raise RunnerError("Недопустимый запрос к источнику")
    method = request["method"]
    route, target, params = matching_route(policy, method, request["url"])
    headers = request.get("headers") or {}
    if not isinstance(headers, dict) or len(headers) > len(HEADERS):
        raise RunnerError("Недопустимые заголовки запроса")
    outgoing = {}
    for name, value in headers.items():
        key = name.lower()
        if key not in HEADERS or not isinstance(value, str) or not value.isascii() or any(ord(c) < 32 or ord(c) >= 127 for c in value):
            raise RunnerError("Недопустимый заголовок запроса")
        if len(value) > 512 or (key == "depth" and value not in {"0", "1"}):
            raise RunnerError("Недопустимое значение заголовка запроса")
        outgoing[key] = value
    body = base64.b64decode(request.get("body") or "", validate=True)
    if len(body) > 256 * 1024 or (body and method in {"GET", "HEAD"}):
        raise RunnerError("Недопустимое тело запроса")
    if target.scheme == "https":
        return fetch_https(route, method, target, params, outgoing, body, deadline)
    if method != "GET":
        raise RunnerError("Файл или представление базы доступны только на чтение")
    if "file" in route:
        return export_file(route["file"])
    return query_rows(route, params)


def receive_exact(connection, count):
    result = bytearray()
    while len(result) < count:
        block = connection.recv(min(count - len(result), 65536))
        if not block:
            raise RunnerError("Соединение завершилось досрочно")
        result.extend(block)
    return bytes(result)


def handle_call(conn, policy, deadline, budget):
    conn.settimeout(min(5, max(0.01, deadline - time.monotonic())))
    try:
        length = struct.unpack("!I", receive_exact(conn, 4))[0]
        if length > MAX_INPUT:
            raise RunnerError("Превышен размер запроса")
        req = json.loads(receive_exact(conn, length))
        data = source_fetch(policy, req, deadline)
        if len(data) > budget:
            raise RunnerError("Превышен общий размер ответов")
        conn.sendall(struct.pack("!BI", 0, len(data)) + data)
        return len(data)
    except Exception:
        # Remote bodies, local paths, headers and exceptions never cross the boundary.
        try:
            conn.sendall(struct.pack("!BI", 1, 0))
        except OSError:
            pass
        return 0


def serve_socket(sock, policy, deadline):
    budget = 12 * 1024 * 1024
    calls = 0
    while calls < 48 and budget > 0 and time.monotonic() < deadline:
        sock.settimeout(min(1, max(0.01, deadline - time.monotonic())))
        try:
            conn, _ = sock.accept()
        except TimeoutError:
            continue
        calls += 1
        with conn:
            budget -= handle_call(conn, policy, deadline, budget)
