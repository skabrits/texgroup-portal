#!/usr/bin/env python3
"""Apply a domain-only Compose overlay to the existing Vaultwarden service."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from init import atomic_write

HERE = Path(__file__).resolve().parent
VAULT = Path("/home/texgroup/vault")
OVERRIDE = "compose.override.yaml"
OLD_DOMAIN = "https://v.skabrits.duckdns.org"
NEW_DOMAIN = "https://v.texgroup.duckdns.org"
OLD_ISSUER = "https://a.skabrits.duckdns.org/application/o/vaultwarden/"
NEW_ISSUER = "https://a.texgroup.duckdns.org/application/o/vaultwarden/"
EXPECTED = {"original": (OLD_DOMAIN, OLD_ISSUER), "domain": (NEW_DOMAIN, OLD_ISSUER),
            "issuer": (NEW_DOMAIN, NEW_ISSUER)}
DOCKER = ["docker"]


def check(ok, message):
    if not ok:
        raise SystemExit("СТОП. " + message)


def docker(*args):
    result = subprocess.run([*DOCKER, *args], cwd=VAULT, text=True, stdout=subprocess.PIPE, check=True)
    return result.stdout.strip()


def current_overlay():
    path = VAULT / OVERRIDE
    check(not path.is_symlink(), "Проверьте ссылку compose.override.yaml.")
    if not path.exists():
        return "original"
    for stage in ("domain", "issuer"):
        if path.read_bytes() == (HERE / f"vault-{stage}.compose.yaml").read_bytes():
            return stage
    raise SystemExit("СТОП. В проекте есть собственный compose.override.yaml. Сверьте настройки вручную.")


def configuration(stage):
    args = ["compose", "-f", "compose.yaml"]
    if stage != "original":
        args += ["-f", str(HERE / f"vault-{stage}.compose.yaml")]
    config = json.loads(docker(*args, "config", "--format", "json"))
    env = config["services"]["vaultwarden"]["environment"]
    check((env["DOMAIN"], env["SSO_AUTHORITY"]) == EXPECTED[stage],
          "Сверьте DOMAIN и SSO_AUTHORITY с исходными адресами.")
    for key in ("SSO_ONLY", "SSO_ENABLED", "SSO_SIGNUPS_MATCH_EMAIL"):
        check(str(env[key]).lower() == "true", f"Сверьте {key} с исходной конфигурацией.")
    check(str(env["SSO_SIGNUPS_ALLOWED"]).lower() == "false", "Проверьте ограничения на регистрацию.")
    return config


def install(stage):
    if stage == "original":
        (VAULT / OVERRIDE).unlink(missing_ok=True)
    else:
        atomic_write(VAULT / OVERRIDE, (HERE / f"vault-{stage}.compose.yaml").read_text(), 0o600)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=["status", *EXPECTED])
    selected = parser.parse_args().stage
    check(shutil.which("docker"), "Нужен Docker Compose.")
    check((VAULT / "compose.yaml").is_file(), "Проверьте /home/texgroup/vault.")
    check(not any((VAULT / n).exists() for n in ("compose.override.yml", "docker-compose.override.yml",
                                                   "docker-compose.override.yaml")),
          "В каталоге уже есть дополнительный файл Compose.")
    check(not os.environ.get("COMPOSE_FILE"), "Проверьте COMPOSE_FILE.")
    if subprocess.run(["docker", "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        DOCKER.insert(0, "sudo")
    os.umask(0o077)
    with (VAULT / ".texgroup-domain.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        stage = current_overlay()
        expected = configuration(stage)
        default = json.loads(docker("compose", "config", "--format", "json"))
        check(default == expected, "Фактический набор файлов Compose отличается от ожидаемого.")
        print(f"Текущий этап {stage}  DOMAIN={EXPECTED[stage][0]}  SSO_AUTHORITY={EXPECTED[stage][1]}", flush=True)
        if selected == "status":
            return
        check(not (selected == "issuer" and stage == "original"), "Сначала переключите DOMAIN и проверьте вход.")
        target = configuration(selected)
        fields = expected["services"]["vaultwarden"]["environment"]
        fields.update(DOMAIN=EXPECTED[selected][0], SSO_AUTHORITY=EXPECTED[selected][1])
        check(expected == target, "В плане обнаружены другие изменения Compose.")
        image = target["services"]["vaultwarden"]["image"]
        running = docker("inspect", "--format", "{{.Image}}", "vaultwarden")
        local = docker("image", "inspect", "--format", "{{.Id}}", image)
        check(running == local, "Локальная версия образа отличается от работающей. Сверьте тег.")
        check(docker("compose", "ps", "-q", "vaultwarden") == docker("inspect", "--format", "{{.Id}}", "vaultwarden"),
              "Проверьте проект и имя контейнера Vaultwarden.")
        install(selected)
        try:
            check(json.loads(docker("compose", "config", "--format", "json")) == target,
                  "Итоговая конфигурация отличается от плана.")
            docker("compose", "up", "-d", "--no-deps", "--pull", "never", "--no-build",
                   "--wait", "--wait-timeout", "180", "vaultwarden")
        except BaseException:
            install(stage)
            print(f"Восстановлен файл этапа {stage}. Запускаю прежнюю конфигурацию.", file=sys.stderr)
            docker("compose", "up", "-d", "--no-deps", "--pull", "never", "--no-build",
                   "--wait", "--wait-timeout", "180", "vaultwarden")
            raise
        print(f"OK {selected}  DOMAIN={EXPECTED[selected][0]}  SSO_AUTHORITY={EXPECTED[selected][1]}")
        print("Проверьте фактический DOMAIN через /api/config и выполните вход в приватном окне.")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(f"СТОП. Docker завершился с кодом {exc.returncode}.")
    except (OSError, KeyError, ValueError) as exc:
        sys.exit(f"СТОП. {exc}")
