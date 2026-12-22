#!/usr/bin/env python3
"""Run as texgroup from the unpacked portal. Only Docker commands may use sudo."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import uuid

from init import atomic_write

ROOT = Path(__file__).resolve().parents[1]
ENV = ROOT / ".env"
ORG = "cc7d4376-f550-48db-82f7-3a29f23ce2d0"
OLD = "vault-vw-iam-autosync"
DOCKER = ["docker"]
COMPOSE = ["compose", "--env-file", ".env", "-f", "compose.yaml", "-f", "compose.iam.yaml"]


def check(condition, reason):
    if not condition:
        raise SystemExit("СТОП. " + reason)


def docker(*args, output=False):
    proc = subprocess.run(DOCKER + list(args), cwd=ROOT, check=True, text=True,
                          stdout=subprocess.PIPE if output else None)
    return proc.stdout.strip() if output else None


def compose(*args, **kwargs):
    return docker(*COMPOSE, *args, **kwargs)


def log(message):
    print("→ " + message, flush=True)


def setting(key, value):
    lines = ENV.read_text().splitlines()
    check(sum(line.startswith(key + "=") for line in lines) == 1, f"Нужна одна строка {key}= в .env")
    lines = [key + "=" + value if line.startswith(key + "=") else line for line in lines]
    atomic_write(ENV, "\n".join(lines) + "\n", 0o600)


def settings():
    return dict(line.split("=", 1) for line in ENV.read_text().splitlines()
                if "=" in line and not line.lstrip().startswith("#"))


def old_worker():
    ids = docker("ps", "-aq", "--filter", "name=^/" + OLD + "$", output=True).splitlines()
    if not ids:
        return ""
    check(len(ids) == 1, "Проверьте имя прежнего контейнера.")
    label = docker("inspect", "--format", '{{index .Config.Labels "org.texgroup.vw-iam.autosync"}}',
                   ids[0], output=True)
    check(label == ORG, "Неизвестный владелец старого контейнера.")
    return ids[0] if docker("inspect", "--format", "{{.State.Running}}", ids[0], output=True) == "true" else ""


def iam_running():
    return "iam" in compose("ps", "--status", "running", "--services", output=True).splitlines()


def preflight():
    env = settings()
    check(env["APP_MODE"] == "production" and env["PORTAL_IAM"] == "1", "Проверьте APP_MODE и PORTAL_IAM.")
    check(env["COMPOSE_PROJECT_NAME"] != "vault", "Используйте отдельный проект Compose.")
    check(not set(env).intersection(os.environ), "Удалите из окружения переопределения переменных .env.")
    state = Path(env["IAM_STATE_PATH"])
    check(state.is_absolute() and state.is_dir() and not state.is_symlink(), "Проверьте IAM_STATE_PATH.")
    owner = state.stat()
    check(owner.st_uid == os.geteuid() and stat.S_IMODE(owner.st_mode) == 0o700,
          f"Запустите от владельца UID {owner.st_uid}. Каталогу {state} нужен режим 700.")
    for name in ("credentials.json", "mapping.json", "oauth-install.json"):
        path = state / name
        check(path.is_file() and not path.is_symlink() and path.stat().st_uid == owner.st_uid
              and stat.S_IMODE(path.stat().st_mode) == 0o600, f"Проверьте владельца и режим 600 у {path}.")
    setting("IAM_UID_GID", f"{owner.st_uid}:{owner.st_gid}")
    for service in ("authentik-server", "vaultwarden"):
        nets = docker("inspect", "--format", "{{json .NetworkSettings.Networks}}", service, output=True)
        check(env["VAULT_NETWORK"] in json.loads(nets), f"Сеть VAULT_NETWORK отсутствует у {service}.")
    compose("config", "--quiet")
    config = json.loads(compose("config", "--format", "json", output=True))
    for name, spec in config["services"].items():
        check("build" not in spec and spec["image"].startswith("skabrits/"), f"Проверьте образ {name}.")
    return state


def run_iam(*args):
    compose("run", "--rm", "--pull", "never", "--no-deps", "-T", "iam", *args)


def deploy_web():
    compose("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "180", "web", "worker")


def plan():
    log("Проверка образов из skabrits и отдельной базы портала")
    compose("pull", "db", "web", "iam")
    compose("run", "--rm", "--no-deps", "--pull", "never", "-T", "migrate",
            "python", "-m", "portal.cli", "check")
    compose("up", "-d", "--no-build", "--pull", "never", "--wait", "db")
    compose("run", "--rm", "--pull", "never", "--no-deps", "-T", "migrate")
    log("Сверка Vaultwarden, Authentik и постоянных приглашений")
    run_iam("plan")
    log("Проверьте числа и выберите свой UUID из списка. Затем выполните")
    print("python3 ops/deploy.py activate PLAN ADMIN_UUID")


def activate(state, key, admin):
    check(re.fullmatch("[0-9a-f]{16}", key), "Ожидается ID плана.")
    admin = str(uuid.UUID(admin))
    plan_path = state / f"portal-plan-{key}.json"
    check(plan_path.is_file(), "Выполните plan.")
    preview = json.loads(plan_path.read_text())
    account = next((v for v in preview["observed"]["people"].values() if v["uuid"] == admin and v["active"]), None)
    check(account, "Выберите свою действующую учётную запись из плана.")
    check(not settings()["IAM_ADMIN_UUID"] or settings()["IAM_ADMIN_UUID"] == admin,
          "В .env уже указан другой администратор.")
    check(not iam_running(), "Обработчик уже запущен. Проверьте status.")
    log("Проверка OIDC и доступа портала к профилю администратора")
    compose("run", "--rm", "--pull", "never", "-T", "--no-deps", "migrate", "python", "-m",
            "portal.iam_check", admin, str(account["pk"]))
    setting("IAM_ADMIN_UUID", admin)
    deploy_web()
    old = old_worker()
    try:
        if old:
            log("Остановка прежнего обработчика")
            docker("stop", "-t", "300", old)
        check(not old_worker(), "Продолжает работать прежний обработчик.")
        backup = ROOT / "runtime" / ("before-iam-" + key)
        if not backup.exists():
            log("Снимок реестра, планов и журнала в " + str(backup))
            tmp = backup.with_name(backup.name + "-" + uuid.uuid4().hex)
            with (state / "operation.lock").open("a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                shutil.copytree(state, tmp, symlinks=True)
                tmp.rename(backup)
        log("Повторная проверка плана и импорт")
        run_iam("enable", key)
    except BaseException:
        if old and not (state / "portal-mapping.json").exists():
            log("Возврат прежнего обработчика до передачи управления")
            docker("start", old)
        raise
    start_iam()


def start_iam():
    check(not old_worker(), "Работает прежняя синхронизация. Проверьте владельца изменений.")
    if not iam_running():
        log("Первая синхронизация и проверка результата")
        run_iam("sync")
    compose("up", "-d", "--no-build", "--pull", "never", "--no-deps", "--wait",
            "--wait-timeout", "240", "iam")
    log(settings()["PUBLIC_URL"] + "/#/iam")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("plan", "status", "pause", "up"):
        commands.add_parser(name)
    activate_parser = commands.add_parser("activate")
    activate_parser.add_argument("plan")
    activate_parser.add_argument("admin")
    args = parser.parse_args()
    os.umask(0o077)
    check(sys.version_info >= (3, 10), "Нужен Python 3.10+ на хосте.")
    check(shutil.which("docker"), "Установите Docker с Compose v2.24+.")
    if subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        DOCKER.insert(0, "sudo")
    version = docker("compose", "version", "--short", output=True)
    match = re.match(r"v?(\d+)\.(\d+)", version)
    check(match and tuple(map(int, match.groups())) >= (2, 24), "Нужен Docker Compose v2.24+.")
    check(ENV.exists(), "Сначала выполните python3 ops/init.py и задайте два секрета.")
    if args.action == "status":
        compose("ps", "-a")
        compose("logs", "--tail", "12", "iam")
        log("Прежний обработчик " + ("работает" if old_worker() else "остановлен"))
        return
    if args.action == "pause":
        compose("stop", "-t", "300", "iam")
        return
    with (ROOT / "runtime" / ".env.operations.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = preflight()
        if args.action == "plan":
            check(not iam_running(), "Импорт уже выполнен. Используйте status.")
            plan()
        elif args.action == "activate":
            activate(state, args.plan, args.admin)
        else:
            check((state / "portal-mapping.json").is_file(), "Выполните plan и activate.")
            check(not old_worker(), "Работает прежний обработчик.")
            deploy_web()
            start_iam()


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as err:
        sys.exit(f"СТОП. Docker завершился с кодом {err.returncode}. Проверьте последнюю операцию выше.")
    except BlockingIOError:
        sys.exit("СТОП. Другая операция ещё выполняется. Повторите после её завершения.")
    except (OSError, ValueError, KeyError) as err:
        sys.exit(f"СТОП. {err}")
