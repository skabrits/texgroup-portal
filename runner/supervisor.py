"""Trusted host service. One operator-managed process per source slot."""
import argparse
import base64
import fcntl
import hashlib
import json
import ipaddress
import multiprocessing
import os
from pathlib import Path
import selectors
import socket
import stat
import subprocess
import tempfile
import time

from .broker import METHODS, parse_endpoint, serve_socket
from .protocol import (MAX_BATCH, MAX_JOB, VERSION, RunnerError, bounded_file, canonical_uuid,
                       digest, json_bytes, make_payload, valid_slot, validate_batch, write_once)

WALL_SECONDS = 45
RETENTION_SECONDS = 86400


class JobFailure(Exception):
    def __init__(self, reason):
        self.reason = reason


def policy_for(path, slot):
    value = json.loads(bounded_file(path, 128 * 1024))
    if not isinstance(value, dict) or value.get("slot") != slot or not isinstance(value.get("routes"), list):
        raise RunnerError("Проверьте имя слота и список routes")
    if set(value) != {"slot", "routes"}:
        raise RunnerError("Неизвестные поля политики слота")
    seen = set()
    for route in value["routes"]:
        key, target = parse_endpoint(route["url"])
        methods = route.get("methods", ["GET"])
        if not isinstance(methods, list) or not all(isinstance(m, str) for m in methods):
            raise RunnerError("Ожидается список методов")
        params = route.get("query", [])
        if not isinstance(params, list) or not all(isinstance(k, str) and k for k in params):
            raise RunnerError("Ожидается список разрешённых параметров")
        common = {"url", "methods", "query"}
        allowed = ({"connect_ips", "ca_file", "authorization_file"} if target.scheme == "https"
                   else {"file", "driver", "query_file", "sqlite_file", "dsn_file"})
        if set(route) - (common | allowed):
            raise RunnerError("Неизвестные поля маршрута")
        ips = route.get("connect_ips", [])
        if not isinstance(ips, list):
            raise RunnerError("Ожидается список сетевых адресов")
        for item in ips:
            if not isinstance(item, str):
                raise RunnerError("Требуется числовой сетевой адрес")
            ip = ipaddress.ip_address(item)
            if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
                raise RunnerError("Недопустимый сетевой адрес маршрута")
        if target.query or key in seen or not methods or set(methods) - METHODS:
            raise RunnerError("Повторяющийся либо некорректный маршрут источника")
        seen.add(key)
        if target.scheme == "source":
            driver = route.get("driver")
            if set(methods) != {"GET"} or (("file" in route) == (driver is not None)):
                raise RunnerError("Маршруту source требуется один файл либо драйвер базы")
            if driver is not None and (driver not in {"postgresql", "sqlite"} or "query_file" not in route):
                raise RunnerError("Базе требуется опубликованный SQL-запрос")
            if driver == "sqlite" and "sqlite_file" not in route or driver == "postgresql" and "dsn_file" not in route:
                raise RunnerError("Требуются параметры подключения базы")
        for name in ("file", "query_file", "sqlite_file", "dsn_file", "ca_file", "authorization_file"):
            if name in route and not Path(route[name]).is_absolute():
                raise RunnerError("Файлы политики задаются абсолютными путями")
    return value


def regular_job(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_JOB:
            raise RunnerError("Недопустимый файл задания")
        raw = stream.read(MAX_JOB + 1)
        if len(raw) > MAX_JOB:
            raise RunnerError("Слишком большое задание")
        return json.loads(raw), metadata.st_mtime


def container_args(image, sock_file, owner):
    return [
        "docker", "run", "--rm", "-i", "--pull=never",
        "--name", "texgroup-adapter-" + owner, "--label", "texgroup.runner.owner=" + owner,
        "--init", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--user=65532:65532", "--log-driver=none", "--pids-limit=16", "--cpus=0.5",
        "--memory=128m", "--memory-swap=128m", "--ulimit=cpu=25:26", "--ulimit=nofile=64:64",
        "--ulimit=fsize=4194304:4194304", "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=8m",
        "--mount", f"type=bind,source={sock_file},target=/run/adapter-broker.sock,readonly",
        image
    ]


def clear_owned_container(owner):
    query = subprocess.run(["docker", "ps", "-aq", "--no-trunc",
                            "--filter", "label=texgroup.runner.owner=" + owner],
                           capture_output=True, timeout=8, check=True)
    for item in query.stdout.decode("ascii").split():
        if len(item) == 64 and all(char in "0123456789abcdef" for char in item):
            result = subprocess.run(["docker", "rm", "-f", item], stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=10)
            if result.returncode:
                # A disposable container can disappear between ps and rm.
                if subprocess.run(["docker", "inspect", item], stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=5).returncode == 0:
                    raise JobFailure("execution")


def collect(command, packet, deadline):
    # A regular file for stdin prevents a child that will not read from stalling the supervisor.
    with tempfile.TemporaryFile() as input_stream:
        input_stream.write(packet)
        input_stream.seek(0)
        proc = subprocess.Popen(command, stdin=input_stream, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        buffer = bytearray()
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise JobFailure("timeout")
                    block = os.read(proc.stdout.fileno(), 65536)
                    if not block:
                        break
                    buffer.extend(block)
                    if len(buffer) > MAX_BATCH:
                        raise JobFailure("batch")
            try:
                status = proc.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise JobFailure("timeout") from None
            if status != 0:
                raise JobFailure("execution")
            try:
                return validate_batch(json.loads(buffer))
            except (ValueError, TypeError, RecursionError):
                raise JobFailure("batch") from None
        finally:
            proc.stdout.close()
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def execute(payload, *, image, socket_root, policy, owner):
    deadline = time.monotonic() + WALL_SECONDS
    with tempfile.TemporaryDirectory(dir=socket_root, prefix="job-") as folder:
        path = Path(folder) / "io.sock"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(os.fspath(path))
            os.chmod(path, 0o666)  # Enclosing private dir is 0700; only this inode is mounted.
            listener.listen(2)
            # A stuck DNS lookup, database call or slow stream is killed with this job.
            broker = multiprocessing.get_context("spawn").Process(
                target=serve_socket, args=(listener, policy, deadline), daemon=True)
            broker.start()
            try:
                return collect(container_args(image, path, owner), json_bytes(payload), deadline)
            finally:
                try:
                    clear_owned_container(owner)
                finally:
                    broker.terminate()
                    broker.join(2)
                    if broker.is_alive():
                        broker.kill()
                        broker.join(1)


def process_job(src, dest, slot, execute_job):
    identifier = canonical_uuid(src.stem)
    response = {"protocol": VERSION, "slot": slot, "id": identifier, "digest": "", "status": "error"}
    reason = "input"
    try:
        item, modified = regular_job(src)
        payload = item["payload"]
        expected = digest(payload)
        response["digest"] = expected
        if item.get("id") != identifier or payload.get("slot") != slot or item.get("digest") != expected:
            raise RunnerError("Несовпадение входного задания")
        checked = make_payload(slot, base64.b64decode(payload["code"], validate=True),
                               payload["config"], payload["cursor"])
        if payload != checked:
            raise RunnerError("Неподдерживаемая версия задания")
        if time.time() - modified > 600:
            raise JobFailure("stale")
        reason = "execution"
        batch = validate_batch(execute_job(payload))
        response.update(status="ok", batch=batch)
    except JobFailure as exc:
        response["error"] = exc.reason
    except Exception:
        response["error"] = reason
    write_once(dest, json_bytes(response))


def drain(folder, execute_job):
    now = time.time()
    completed = 0
    for src in sorted((folder / "in").glob("*.json")):
        try:
            canonical_uuid(src.stem)
        except RunnerError:
            continue
        dest = folder / "out" / src.name
        if dest.exists():
            if now - dest.stat().st_mtime > RETENTION_SECONDS:
                src.unlink(missing_ok=True)
                dest.unlink(missing_ok=True)
            continue
        process_job(src, dest, folder.name, execute_job)
        completed += 1
    return completed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--slot", required=True, type=valid_slot)
    parser.add_argument("--spool", type=Path, required=True)
    parser.add_argument("--policy", type=Path, required=True)
    parser.add_argument("--socket-root", type=Path, default=os.getenv("RUNTIME_DIRECTORY", "/run/texgroup-adapters"))
    parser.add_argument("--image", default="skabrits/texgroup-adapter:1.2.0")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    try:
        policy = policy_for(args.policy, args.slot)
        if args.check:
            print("Конфигурация слота корректна")
            return
        folder = args.spool.resolve() / args.slot
        if not all((folder / name).is_dir() and not (folder / name).is_symlink() for name in ("in", "out")) or folder.is_symlink():
            raise RunnerError("Отсутствует подготовленный каталог слота")
        args.socket_root.mkdir(mode=0o700, exist_ok=True, parents=True)
        owner = hashlib.sha256(os.fsencode(folder)).hexdigest()[:24]
        with (folder / "out" / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            clear_owned_container(owner)
            def run_payload(payload):
                return execute(payload, image=args.image, socket_root=args.socket_root, policy=policy, owner=owner)
            while True:
                drain(folder, run_payload)
                if args.once:
                    break
                time.sleep(0.3)
    except KeyboardInterrupt:
        return
    except Exception:
        parser.exit(1, "Не удалось запустить слот. Проверьте политику, права каталога, блокировку и доступность Docker.\n")


if __name__ == "__main__":
    main()
