#!/usr/bin/env python3
"""Check public DNS/TLS, routing, both OIDC endpoints, and the app host in Vaultwarden config."""
import argparse
import json
import socket
import sys
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, build_opener, Request

AUTH = "https://a.texgroup.duckdns.org"
VAULT = "https://v.texgroup.duckdns.org"
PORTAL = "https://texgroup.duckdns.org"


class ExactHost(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Проверьте неожиданный редирект с " + req.full_url)


def read(url):
    request = Request(url, headers={"Accept": "application/json"})
    with build_opener(ExactHost).open(request, timeout=10) as response:
        return json.loads(response.read(1024 * 1024))


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def discovery(host, slug):
    issuer = host + "/application/o/" + slug + "/"
    config = read(issuer + ".well-known/openid-configuration")
    check(config["issuer"] == issuer, "Проверьте issuer у " + slug)
    for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        parsed = urlparse(config[field])
        check(parsed.scheme == "https" and parsed.netloc == urlparse(host).netloc, "Проверьте " + field)
    check(read(config["jwks_uri"])["keys"], "Проверьте ключ подписи " + slug)
    print("OK OIDC", issuer)


def main():
    args = argparse.ArgumentParser()
    args.add_argument("--live", action="store_true", help="also require the portal and the new Vaultwarden DOMAIN")
    opts = args.parse_args()
    for value in (AUTH, VAULT, PORTAL):
        host = urlparse(value).hostname
        ips = {row[4][0] for row in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        print("DNS", host, ", ".join(sorted(ips)))
    discovery(AUTH, "texgroup")
    discovery(AUTH, "vaultwarden")
    if not opts.live:
        discovery("https://a.skabrits.duckdns.org", "vaultwarden")
    config = read(VAULT + "/api/config")
    env = config["environment"]
    current = (env.get("vault") or env["api"].removesuffix("/api")).rstrip("/")
    print("OK Vaultwarden", config.get("version"), "DOMAIN", current)
    if opts.live:
        check(current == VAULT, "Проверьте DOMAIN и переопределения в настройках Vaultwarden.")
        check(read(PORTAL + "/healthz")["status"] == "ok", "Проверьте маршрут портала и PostgreSQL.")
        print("OK", PORTAL + "/healthz")


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        sys.exit(f"СТОП. HTTP {exc.code} {exc.url}")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        sys.exit(f"СТОП. {exc}")
