#!/usr/bin/env python3
"""Create missing deployment settings. Never rotate an existing secret on startup."""

import argparse
import getpass
import os
from pathlib import Path
import secrets
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EDITABLE = ("oidc_client_secret", "authentik_api_token", "bot_token", "telegram_webhook_secret")


def atomic_write(path: Path, value: str, mode: int) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".new-", delete=False) as tmp:
        name = tmp.name
        try:
            tmp.write(value.encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            os.fchmod(tmp.fileno(), mode)
        except BaseException:
            os.unlink(name)
            raise
    try:
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def init(demo: bool, edit: str | None) -> None:
    env = ROOT / (".env.demo" if demo else ".env")
    default_dir = ROOT / ("runtime/demo-secrets" if demo else "secrets")
    settings = (ROOT / ".env.example").read_text()
    if demo:
        values = {
            "COMPOSE_PROJECT_NAME": "texgroup-demo",
            "APP_MODE": "demo",
            "PUBLIC_URL": "http://127.0.0.1:8090",
            "PORTAL_PORT": "8090",
            "BIND_IP": "127.0.0.1",
            "PORTAL_IAM": "0",
            "SECRETS_DIR": "./runtime/demo-secrets",
            "OIDC_ISSUER": "https://identity.invalid/application/o/texgroup/",
            "INTEGRATION_ENV_FILE": "./runtime/demo-integrations.env",
        }
        settings = "\n".join(
            f"{k}={values[k]}" if (k := line.partition("=")[0]) in values else line
            for line in settings.splitlines()
        ) + "\n"
    if not env.exists():
        with env.open("x") as target:
            os.fchmod(target.fileno(), 0o600)
            target.write(settings)
    entries = {}
    for line in env.read_text().splitlines():
        key, eq, value = line.strip().partition("=")
        if eq and not key.startswith("#"):
            entries[key] = value.strip().strip("\"'")
    actual_dir = Path(os.environ.get("SECRETS_DIR") or entries.get("SECRETS_DIR") or default_dir)
    secret_dir = ROOT / actual_dir
    secret_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if secret_dir.stat().st_mode & 0o077:
        raise SystemExit(f"Для секретов нужен отдельный каталог с режимом 0700: {secret_dir}")
    for name in ("postgres_admin_password", "portal_db_password", "app_secret", *EDITABLE):
        path = secret_dir / name
        if path.exists():
            continue
        generated = name in {"postgres_admin_password", "portal_db_password", "app_secret", "telegram_webhook_secret"}
        value = secrets.token_hex(32) + "\n" if generated else ""
        # The parent directory is private. Compose file-secret bind mounts keep host file modes.
        with path.open("x") as secret:
            os.fchmod(secret.fileno(), 0o444)
            secret.write(value)
    integrations = ROOT / entries.get("INTEGRATION_ENV_FILE", "./runtime/integrations.env")
    integrations.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not integrations.exists():
        with integrations.open("x") as out:
            os.fchmod(out.fileno(), 0o600)
    if edit:
        if not os.isatty(0):
            raise SystemExit("Для ввода секрета нужен терминал.")
        value = getpass.getpass(f"{edit}: ")
        if not value or "\n" in value or "\r" in value:
            raise SystemExit("Введите непустое значение в одну строку.")
        atomic_write(secret_dir / edit, value + "\n", 0o444)
    print(f"Настройки подготовлены в {env.name}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", action="store_true", help="use a separate loopback-only demo")
    parser.add_argument("--set-secret", choices=EDITABLE, help="read one external credential from terminal")
    args = parser.parse_args()
    init(args.demo, args.set_secret)
