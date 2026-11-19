"""Entrypoint inside a disposable container. All its outputs are untrusted."""
import base64
import contextlib
import json
import os
import socket
import struct
import sys

LIMIT = 4 * 1024 * 1024
SOCKET_PATH = "/run/adapter-broker.sock"


def receive(sock, count):
    output = bytearray()
    while len(output) < count:
        data = sock.recv(min(65536, count - len(output)))
        if not data:
            raise OSError("Неполный ответ посредника")
        output.extend(data)
    return bytes(output)


def exchange(conn, method, url, *, headers=None, body=None):
    if isinstance(body, str):
        body = body.encode("utf-8")
    request = {"method": method, "url": url, "headers": headers or {},
               "body": base64.b64encode(body or b"").decode()}
    packet = json.dumps(request, allow_nan=False).encode()
    if len(packet) > 384 * 1024:
        raise ValueError("Слишком большой запрос")
    conn.sendall(struct.pack("!I", len(packet)) + packet)
    error, length = struct.unpack("!BI", receive(conn, 5))
    if error or length > LIMIT:
        raise OSError("Посредник отклонил запрос к источнику")
    return receive(conn, length)


def fetch(method, url, *, headers=None, body=None):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(10)
        conn.connect(SOCKET_PATH)
        return exchange(conn, method, url, headers=headers, body=body)


def main():
    packet = sys.stdin.buffer.read(1024 * 1024 + 1)
    if len(packet) > 1024 * 1024:
        raise ValueError
    data = json.loads(packet)
    if data["protocol"] != 1:
        raise ValueError
    namespace = {"__name__": "source_adapter", "__file__": "<adapter>"}
    code = base64.b64decode(data["code"], validate=True).decode("utf-8")
    with open(os.devnull, "w") as null, contextlib.redirect_stdout(null), contextlib.redirect_stderr(null):
        exec(compile(code, "<adapter>", "exec"), namespace)
        if namespace.get("API_VERSION", 1) != 1:
            raise ValueError
        batch = namespace["pull"](data["config"], data["cursor"], fetch)
    encoded = json.dumps(batch, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()
    if len(encoded) > LIMIT:
        raise ValueError
    sys.stdout.buffer.write(encoded)


if __name__ == "__main__":
    try:
        main()
    except BaseException:
        raise SystemExit(65) from None
