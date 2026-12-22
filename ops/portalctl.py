#!/usr/bin/env python3
"""Back up, test-restore, update or roll back the Compose deployment."""

import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT_FILES = ("db.dump", "files.tar.gz", "portal.yaml", "images.tar")
ROLE_SQL = """
SELECT format('SELECT %L || chr(9) || count(*)::text FROM %I.%I',
              tablename, schemaname, tablename)
FROM pg_catalog.pg_tables WHERE schemaname = 'public' ORDER BY tablename
\\gexec
"""
OPS_ENV = ("PORTAL_IMAGE", "POSTGRES_IMAGE", "PORTAL_CONFIG_HOST",
           "PORTAL_PG_VOLUME", "PORTAL_FILES_VOLUME", "PORTAL_DB", "PORTAL_DB_USER")


USE_SUDO = False


def run(args, **kwargs):
    if USE_SUDO and args[0] == "docker":
        # Only pass the explicit image, database and volume overrides. In particular,
        # the disposable restore must never resolve to the live database volume.
        overrides = kwargs.get("env", {})
        values = [f"{key}={overrides[key]}" for key in OPS_ENV if key in overrides]
        args = ["sudo", *values, *args]
    return subprocess.run([str(x) for x in args], check=True, **kwargs)


def output(args, **kwargs):
    return run(args, stdout=subprocess.PIPE, **kwargs).stdout.decode().strip()


class Stack:
    def __init__(self, env_file, overlays=(), project=None, settings=None):
        self.env_file = Path(env_file).resolve()
        self.overlays = list(overlays)
        self.project = project
        self.settings = dict(settings or {})

    def command(self, *args):
        cmd = ["docker", "compose", "--project-directory", ROOT, "--env-file", self.env_file]
        if self.project:
            cmd += ["-p", self.project]
        for path in [ROOT / "compose.yaml", *self.overlays]:
            cmd += ["-f", path]
        return [*cmd, *args]

    def do(self, *args, **kwargs):
        return run(self.command(*args), env={**os.environ, **self.settings}, **kwargs)

    def out(self, *args, **kwargs):
        return output(self.command(*args), env={**os.environ, **self.settings}, **kwargs)

    def configuration(self):
        # Optional env_file may contain integration credentials. Parse in memory only.
        return json.loads(self.out("config", "--format", "json"))

    def with_settings(self, **settings):
        return Stack(self.env_file, self.overlays, self.project, {**self.settings, **settings})

    def db(self, sql):
        return self.out("exec", "-T", "db", "sh", "-ec",
                        'exec psql -XAtq -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                        input=sql.encode())

    def counts(self):
        rows = self.db(ROLE_SQL)
        result = {row.split("\t")[0]: int(row.split("\t")[1]) for row in rows.splitlines()}
        if not result.get("schema_migrations"):
            raise ValueError("База не содержит применённых миграций портала.")
        return result

    def running_writers(self):
        names = self.out("ps", "--status", "running", "--services").splitlines()
        return [s for s in ("iam", "worker", "web") if s in names]


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def image_for(stack, service):
    container = stack.out("ps", "-q", service)
    if not container:
        raise ValueError(f"Для резервирования нужен работающий сервис {service}.")
    identifier = output(["docker", "inspect", "--format", "{{.Image}}", container])
    if not re.fullmatch(r"sha256:[a-f0-9]{64}", identifier):
        raise ValueError("Не удалось определить образ работающего контейнера.")
    tag = f"texgroup-recovery-{service}:{identifier[7:27]}"
    run(["docker", "image", "tag", identifier, tag])
    return {"id": identifier, "tag": tag}


def file_tool(volume, image, action, **kwargs):
    mount = f"type=volume,src={volume},dst=/data" + ("" if action == "unpack" else ",readonly")
    return run(["docker", "run", "--pull=never", "--interactive", "--rm", "--network", "none",
                "--cap-drop=ALL", "--security-opt=no-new-privileges", "--read-only",
                "--user", "10001:10001", "--mount", mount,
                image, "python", "/app/ops/filesnapshot.py", action], **kwargs)


def backup(stack, destination, *, hold=False):
    destination = destination.resolve()
    if destination.exists():
        raise ValueError("Укажите новый каталог снимка.")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stage = Path(tempfile.mkdtemp(prefix=".partial-", dir=destination.parent))
    writers = []
    restart = True
    try:
        config = stack.configuration()
        web = image_for(stack, "web")
        pg = image_for(stack, "db")
        with (stage / "images.tar").open("xb") as images:
            run(["docker", "image", "save", web["tag"], pg["tag"]], stdout=images)
        with (stage / "portal.yaml").open("wb") as target:
            stack.do("exec", "-T", "web", "cat", "/app/config/portal.yaml", stdout=target)
        cid = stack.out("ps", "-q", "web")
        mounts = json.loads(output(["docker", "inspect", "--format", "{{json .Mounts}}", cid]))
        volume = next((m.get("Name") for m in mounts if m["Destination"] == "/data"), None)
        if not volume:
            raise ValueError("Том /data должен быть именованным Docker volume.")
        db_env = config["services"]["db"]["environment"]
        writers = stack.running_writers()
        if "web" not in writers:
            raise ValueError("Веб-процесс остановлен до создания снимка.")
        stack.do("stop", "--timeout", "300" if "iam" in writers else "45", *writers)
        with (stage / "db.dump").open("wb") as target:
            stack.do("exec", "-T", "db", "sh", "-ec",
                     'exec pg_dump --format=custom --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
                     stdout=target)
        counts = stack.counts()
        with (stage / "files.tar.gz").open("wb") as target:
            file_tool(volume, web["tag"], "pack", stdout=target)
        index = json.loads(file_tool(volume, web["tag"], "index", stdout=subprocess.PIPE).stdout)
        if not hold:
            stack.do("start", *reversed(writers))
            writers = []
        manifest = {"format": 1, "snapshot": str(uuid.uuid4()),
                    "created": datetime.now(timezone.utc).isoformat(),
                    "portal_image": web, "pg_image": pg,
                    "database": db_env["POSTGRES_DB"], "app_role": db_env["PORTAL_DB_USER"],
                    "postgres_version": stack.db("SHOW server_version;"),
                    "table_counts": counts, "files": index,
                    "sha256": {name: digest(stage / name) for name in SNAPSHOT_FILES}}
        (stage / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        if destination.exists():
            raise ValueError("Каталог назначения уже существует.")
        stage.rename(destination)
        restart = False
        print(f"Снимок {destination}", flush=True)
        return writers
    finally:
        if restart and writers:
            stack.do("start", *reversed(writers))
        if stage.exists():
            shutil.rmtree(stage)


def checked_manifest(path):
    manifest = json.loads((path / "manifest.json").read_text())
    if manifest.get("format") != 1 or set(manifest.get("sha256", {})) != set(SNAPSHOT_FILES):
        raise ValueError("Неизвестный или неполный формат снимка.")
    for name in SNAPSHOT_FILES:
        if digest(path / name) != manifest["sha256"][name]:
            raise ValueError(f"Контрольная сумма не совпала: {name}")
    for key in ("portal_image", "pg_image"):
        tag = manifest[key]["tag"]
        if not re.fullmatch(r"(?:texgroup|techgroup)-recovery-(web|db):[a-f0-9]{20}", tag):
            raise ValueError("Неизвестный идентификатор образа.")
    return manifest


def persist_settings(env_file, values):
    if set(values) - set(OPS_ENV):
        raise ValueError("Неизвестный параметр переключения.")
    for key, value in values.items():
        if "\n" in value or "\r" in value or "'" in value:
            raise ValueError(f"Недопустимое значение {key}.")
    old = env_file.read_text().splitlines()
    new = [line for line in old if line.strip().partition("=")[0] not in values]
    new += [f"{k}='{v}'" for k, v in values.items()]
    with tempfile.NamedTemporaryFile(mode="w", dir=env_file.parent, delete=False) as tmp:
        name = tmp.name
        tmp.write("\n".join(new) + "\n")
        tmp.flush()
        os.fsync(tmp.fileno())
    try:
        os.chmod(name, 0o600)
        os.replace(name, env_file)
    finally:
        Path(name).unlink(missing_ok=True)


def wait_web(stack):
    stack.do("up", "-d", "--no-build", "--no-deps", "--force-recreate",
             "--wait", "--wait-timeout", "120", "web")


def restore(stack, path, *, switch=False, resume_worker=False):
    path = path.resolve()
    manifest = checked_manifest(path)
    run(["docker", "image", "load", "--input", path / "images.tar"], stdout=subprocess.DEVNULL)
    for image in (manifest["portal_image"], manifest["pg_image"]):
        found = output(["docker", "image", "inspect", "--format", "{{.Id}}", image["tag"]])
        if found != image["id"]:
            raise ValueError("Архив указывает другой образ.")
    target = stack.configuration()["name"]
    name = "tgrestore-" + secrets.token_hex(8)
    volumes = {"pg-data": name + "-pg", "portal-data": name + "-files"}
    settings = {"PORTAL_PG_VOLUME": volumes["pg-data"], "PORTAL_FILES_VOLUME": volumes["portal-data"],
                "POSTGRES_IMAGE": manifest["pg_image"]["tag"], "PORTAL_IMAGE": manifest["portal_image"]["tag"],
                "PORTAL_DB": manifest["database"], "PORTAL_DB_USER": manifest["app_role"]}
    shadow = Stack(stack.env_file, [ROOT / "ops/restore.compose.yaml"], name, settings)
    allocated = []
    shadow_started = keep = False
    try:
        existing = set(output(["docker", "volume", "ls", "-q"]).splitlines())
        if any(v in existing for v in volumes.values()):
            raise ValueError("Имена тестовых томов уже заняты.")
        for logical, physical in volumes.items():
            run(["docker", "volume", "create", "--label", f"com.docker.compose.project={target}",
                 "--label", f"com.docker.compose.volume={logical}", physical], stdout=subprocess.DEVNULL)
            allocated.append(physical)
        shadow_started = True
        shadow.do("up", "-d", "--wait", "--wait-timeout", "140", "db")
        with (path / "db.dump").open("rb") as source:
            shadow.do("exec", "-T", "db", "sh", "-ec",
                      'exec pg_restore --exit-on-error --single-transaction --no-owner --no-acl '
                      '--role "$PORTAL_DB_USER" -U "$POSTGRES_USER" -d "$POSTGRES_DB"', stdin=source)
        if shadow.counts() != manifest["table_counts"]:
            raise ValueError("Число записей восстановленных таблиц отличается от снимка.")
        image = manifest["portal_image"]["tag"]
        with (path / "files.tar.gz").open("rb") as source:
            file_tool(volumes["portal-data"], image, "unpack", stdin=source)
        restored = json.loads(file_tool(volumes["portal-data"], image, "index", stdout=subprocess.PIPE).stdout)
        if restored != manifest["files"]:
            raise ValueError("Пути или содержимое вложений отличаются от снимка.")
        print(f"Восстановление проверено. Таблиц {len(manifest['table_counts'])}, файлов {restored['files']}.",
              flush=True)
        shadow.do("down")
        shadow_started = False
        if switch:
            config_dir = ROOT / "runtime" / name
            config_dir.mkdir(parents=True, mode=0o700)
            config_file = config_dir / "portal.yaml"
            shutil.copy2(path / "portal.yaml", config_file)
            config_file.chmod(0o444)
            settings["PORTAL_CONFIG_HOST"] = str(config_file)
            if "iam" in stack.configuration()["services"]:
                stack.do("stop", "--timeout", "300", "iam")
            stack.do("stop", "--timeout", "45", "worker", "web", "db")
            # After selection, preserve both the old and recovered volumes even if startup fails.
            keep = True
            persist_settings(stack.env_file, settings)
            live = stack.with_settings(**settings)
            live.do("up", "-d", "--wait", "--wait-timeout", "140", "db")
            wait_web(live)
            print("Веб-портал переключён на восстановленные тома. Предыдущие тома сохранены.")
            if resume_worker:
                live.do("up", "-d", "--no-deps", "--no-build", "--force-recreate", "worker")
            else:
                print("Фоновая доставка приостановлена. После сверки очереди запустите worker через compose up -d.")
    finally:
        if shadow_started:
            shadow.do("down")
        if not keep and allocated:
            run(["docker", "volume", "rm", *allocated], stdout=subprocess.DEVNULL)


def update(stack, path, image):
    current = stack.configuration()["services"]["web"]["image"]
    if image == current or not re.fullmatch(r"[A-Za-z0-9][a-z0-9_./:-]*:[A-Za-z0-9_.-]+", image):
        raise ValueError("Укажите новое полное имя образа с отдельным тегом версии.")
    candidate = stack.with_settings(PORTAL_IMAGE=image)
    candidate.do("pull", "web")
    candidate.do("run", "--rm", "--no-deps", "-T", "migrate", "python", "-m", "portal.cli", "check")
    writers = backup(stack, path, hold=True)
    try:
        candidate.do("run", "--rm", "--no-deps", "-T", "migrate")
        wait_web(candidate)
        if "worker" in writers:
            candidate.do("up", "-d", "--no-deps", "--no-build", "--force-recreate", "worker")
        if "iam" in writers:
            candidate.do("start", "iam")
        persist_settings(stack.env_file, {"PORTAL_IMAGE": image})
    except BaseException:
        candidate.do("stop", "--timeout", "45", "worker", "web")
        print(f"Обновление прервано. Для возврата используйте rollback со снимком {path}.", file=sys.stderr)
        raise
    print(f"Установлен {image}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--overlay", type=Path, action="append", default=[])
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("backup", "verify", "update", "rollback"):
        command = sub.add_parser(name)
        command.add_argument("snapshot", type=Path)
        if name == "update":
            command.add_argument("--image", required=True)
        if name == "rollback":
            command.add_argument("--resume-worker", action="store_true")
    args = parser.parse_args()
    if not args.env_file.is_file():
        parser.error(f"Файл настроек отсутствует: {args.env_file}")
    if any(key in os.environ for key in OPS_ENV):
        parser.error("Настройки образов, томов, роли и config задаются в выбранном --env-file. Снимите export этих переменных перед обслуживанием.")
    state = args.env_file.resolve().parent / "runtime"
    state.mkdir(exist_ok=True, mode=0o700)
    settings = args.env_file.read_text().splitlines()
    if any(line.startswith("IAM_UID_GID=") and line.partition("=")[2].strip() for line in settings):
        overlay = ROOT / "compose.iam.yaml"
        if overlay not in [p.resolve() for p in args.overlay]:
            args.overlay.append(overlay)
    global USE_SUDO
    USE_SUDO = bool(subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode)
    stack = Stack(args.env_file, args.overlay)
    with (state / (args.env_file.name + ".operations.lock")).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.error("Для этой установки уже идёт операция обслуживания.")
        if args.action == "backup":
            backup(stack, args.snapshot)
        elif args.action == "update":
            update(stack, args.snapshot, args.image)
        else:
            restore(stack, args.snapshot, switch=args.action == "rollback",
                    resume_worker=getattr(args, "resume_worker", False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError, KeyError) as error:
        raise SystemExit(str(error)) from None
