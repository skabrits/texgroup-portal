"""Verify the portal's own read-only credential before stopping the old writer."""
import sys
from urllib.parse import urlsplit

import httpx

from .config import check_runtime, secret
from .db import Problem
from .identity import issuer, metadata


def check(admin, pk):
    check_runtime()
    metadata()
    host = urlsplit(issuer()).netloc
    reply = httpx.get(f"https://{host}/api/v3/core/users/{int(pk)}/", params={"include_groups": "true"},
                      headers={"Authorization": "Bearer " + secret("AUTHENTIK_API_TOKEN")}, timeout=10)
    reply.raise_for_status()
    user = reply.json()
    if (user.get("uuid") != admin or user.get("pk") != int(pk) or not user.get("is_active")
            or user.get("type") not in ("internal", "external")
            or not isinstance(user.get("groups"), list) or not isinstance(user.get("groups_obj"), list)):
        raise SystemExit("СТОП. Проверьте UUID, состояние учётки и чтение групп.")
    print("OK OIDC discovery, доступ к профилю и группам")


if __name__ == "__main__":
    try:
        check(*sys.argv[1:])
    except httpx.HTTPStatusError as exc:
        sys.exit(f"СТОП. Чтение Authentik вернуло HTTP {exc.response.status_code}. Проверьте токен портала.")
    except (httpx.HTTPError, ValueError, Problem) as exc:
        sys.exit(f"СТОП. Проверьте issuer, сеть и доступ портала к Authentik. {type(exc).__name__}")
