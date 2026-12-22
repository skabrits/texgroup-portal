#!/usr/bin/env python3
"""Test the built images and PostgreSQL restore in a disposable private Compose project."""
import argparse
import os
from pathlib import Path
import secrets
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
SEED = """from portal import cli, db, iam
db.migrate()
db.migrate()
cli.seed()
with db.transaction() as s:
    iam.demo_state(s)
"""
CHECK = """SELECT
    (SELECT count(*) FROM schema_migrations),
    (SELECT count(*) FROM principals),
    (SELECT count(*) FROM records),
    (SELECT count(*) FROM iam_state),
    (SELECT count(*) FROM service_accounts),
    (SELECT md5(desired) FROM iam_state WHERE id=1),
    (SELECT count(DISTINCT space) FROM wiki_pages),
    (SELECT count(*) FROM wiki_pages)"""


def run(*args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, **kwargs)


def verify(pull):
    images = {}
    for line in (ROOT / ".env.example").read_text().splitlines():
        key, _, value = line.partition("=")
        if key in ("PORTAL_IMAGE", "POSTGRES_IMAGE", "IAM_IMAGE"):
            images[key] = value
    project = "tg-verify-" + secrets.token_hex(6)
    docker = ["docker"]
    if subprocess.run(["docker","info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        docker.insert(0, "sudo")
    compose = [*docker, "compose", "--env-file", ".env.example", "-p", project, "-f", "compose.test.yaml"]

    def stack(*args, **kwargs):
        return run(*compose, *args, env={**os.environ, **images}, **kwargs)

    def database(*args, **kwargs):
        return stack("exec", "-T", "db", *args, **kwargs)

    def counts(name):
        data = database("psql", "-XAtq", "-U", "acceptance", "-d", name,
                        "-v", "ON_ERROR_STOP=1", "-c", CHECK, stdout=subprocess.PIPE).stdout.strip()
        fields = data.split(b"|")
        if (len(fields) != 8 or min(map(int, fields[:4])) <= 0 or not fields[5]
                or fields[6] != b"2" or int(fields[7]) < 2):
            raise ValueError("Incomplete demo fixture")
        return data

    print("CHECK", project, flush=True)
    stack("config", "--quiet")
    for image in images.values():
        if pull:
            run(*docker, "pull", image)
        run(*docker, "image", "inspect", image, stdout=subprocess.DEVNULL)
    run(*docker, "run", "--rm", "--pull", "never", "--network", "none", images["IAM_IMAGE"], "--help")
    try:
        stack("up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "120", "db")
        job = ("run", "--no-deps", "--rm", "--pull", "never", "-T")
        stack(*job, "acceptance")
        stack(*job, "-e", "APP_MODE=demo", "-e", "DATABASE_URL=postgresql://acceptance@db/acceptance",
              "acceptance", "python", "-c", SEED)
        baseline = counts("acceptance")
        dump = database("pg_dump", "-Fc", "-U", "acceptance", "acceptance", stdout=subprocess.PIPE).stdout
        database("createdb", "-U", "acceptance", "restored")
        database("pg_restore", "--exit-on-error", "--single-transaction", "-U", "acceptance", "-d", "restored", input=dump)
        if counts("restored") != baseline:
            raise ValueError("Restored fixture differs from the original")
        print("OK PostgreSQL migrations, IAM state and restore", flush=True)
    finally:
        stack("down", "--timeout", "15")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pull", action="store_true", help="pull the release tags before testing")
    try:
        verify(parser.parse_args().pull)
    except (KeyError, OSError, subprocess.CalledProcessError, ValueError) as exc:
        sys.exit(f"STOP {exc}")
