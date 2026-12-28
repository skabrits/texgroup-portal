"""The same policy template and read-back checks used by the deployed OAuth installer."""

import json
import re
from urllib.parse import urlsplit

import migrate as m

ORG = "cc7d4376-f550-48db-82f7-3a29f23ce2d0"
NAME = "vw-texgroup-oauth-invited"
EXPR = "/api/v3/policies/expression/"
BIND = "/api/v3/policies/bindings/"
FLOW = "/api/v3/flows/instances/"
JOURNAL = "oauth-install.json"
FLOWS = {"enrollment_flow": "default-source-enrollment",
         "authentication_flow": "default-source-authentication"}

require = m.check


def missing_identifier(value):
    return str(value or "").strip().casefold() in ("", "none", "null", "undefined")


# The policy runs on the server, before the source's Prompt/User Write or User Login.
# JSON constants are generated only from validated UUIDs and email strings.
def expression(sources, invites, accounts, recovery=None):
    trusted = {s["slug"]: s["id"] for s in sources.values()}
    return (
        "# TeXgroup OAuth. Permanent invitations by email and source slug.\n"
        "invited = " + json.dumps(invites, sort_keys=True, indent=4) + "\n"
        "members = " + json.dumps(accounts, sort_keys=True, indent=4) + "\n"
        "sources = " + json.dumps(trusted, sort_keys=True, indent=4) + "\n"
        "mail_restore = " + json.dumps(recovery or {}, sort_keys=True) + "\n"
        "mail_source = " + json.dumps(sources.get("Mail.ru", {}).get("slug", "")) + "\n"
    ) + """
from authentik.core.models import User

def denied(reason):
    ak_logger.warning("tg-oauth-deny-" + reason)
    hints = {
        "mail-identifier": "Почта не вернула идентификатор пользователя. Передайте код администратору.",
        "missing-email": "Сервис входа не передал почту. Проверьте разрешение на передачу адреса.",
        "profile-mismatch": "Адрес и привязка учётной записи расходятся. Передайте код администратору.",
        "other-provider": "Выберите сервис входа из приглашения.",
        "email-taken": "Адрес уже привязан. Обратитесь к администратору.",
        "unlisted-account": "У выбранного аккаунта нет действующего допуска.",
        "other-identity": "Адрес уже связан с другой идентичностью. Обратитесь к администратору.",
        "mail-repair": "Автоматическое восстановление Mail.ru пока не завершилось. Начните вход заново.",
        "mail-proof": "Для восстановления требуется подтверждённый профиль Mail.ru. Обратитесь к администратору.",
        "mail-conflict": "В Mail.ru обнаружено расхождение привязок. Нужна проверка администратора.",
    }
    hint = hints.get(reason, "Проверьте адрес из приглашения, включая домен.")
    if source and source.slug == mail_source and reason not in ("other-identity", "mail-conflict", "mail-proof"):
        hint += " Для смены ящика выберите его в Почте Mail.ru и начните вход заново через «Сменить аккаунт» в портале."
    ak_message(hint + " Код проверки: " + reason)
    return False

source = request.context.get("source")
if not ak_is_sso_flow or not source:
    return denied("no-source")
source_id = str(source.pk)
if source.slug not in sources:
    # A renamed managed source fails closed. Other providers keep their own rules.
    if source_id in sources.values():
        return denied("source-renamed")
    return True
if sources[source.slug] != source_id:
    return denied("source-changed")

if source.slug == mail_source:
    # Authentik computes the OIDC connection identifier before property mappings.
    # A second email lookup cannot turn a missing raw identifier into a valid link.
    info = request.context.get("oauth_userinfo")
    identifier = (info.get("sub") or info.get("id")) if isinstance(info, dict) else None
    if (not isinstance(identifier, (str, int)) or isinstance(identifier, bool)
            or str(identifier).strip().lower() in ("", "none", "null", "undefined") or info.get("error")):
        return denied("mail-identifier")
    if info.get("email_verified", True) is not True:
        return denied("mail-proof")

profile = request.context.get("prompt_data") or {}
raw = profile.get("email")
user = request.context.get("pending_user")
if user and user.pk:
    if not user.is_active or not user.email:
        return denied("inactive")
    expected = members.get(str(user.uuid))
    if expected:
        if user.email.lower() != expected:
            return denied("identity-changed")
        if raw is None or (isinstance(raw, str) and raw.isascii() and raw.strip().lower() == expected):
            return True
        return denied("profile-mismatch")

if not isinstance(raw, str) or not raw.strip():
    return denied("missing-email")
if not raw.isascii() or "@" not in raw:
    return denied("invalid-email")
address = raw.strip().lower()
if user and user.pk and user.email.lower() != address:
    return denied("profile-mismatch")
if address in members.values():
    if source.slug == mail_source and address in mail_restore and not (user and user.pk):
        return denied("mail-repair")
    return denied("other-identity")
if address not in invited:
    return denied("unlisted-account" if user and user.pk else "no-invite")
if invited[address] != source.slug:
    return denied("other-provider")
same = User.objects.filter(email__iexact=address)
if user and user.pk:
    same = same.exclude(pk=user.pk)
if same.exists():
    return denied("email-taken")
return True
"""


def source_info(auth):
    found = {}
    for row in auth.pages("/api/v3/sources/oauth/"):
        if row.get("enabled") is not True:
            continue
        if row["provider_type"] == "google":
            name = "Google"
        elif row["provider_type"] == "openidconnect":
            endpoints = [urlsplit(row.get(k) or "") for k in ("authorization_url", "profile_url")]
            if not any(e.scheme == "https" and e.hostname == "oauth.mail.ru" for e in endpoints):
                continue
            name = "Mail.ru"
        else:
            continue
        require(name not in found, f"Несколько активных источников {name}.")
        require(row.get("user_matching_mode") == "identifier", f"У {name} изменился режим сопоставления.")
        require(re.fullmatch(r"[-a-zA-Z0-9_]+", row["slug"]), "Проверь slug OAuth-источника.")
        found[name] = {
            "id": m.ident(row["pk"]), "slug": row["slug"],
            "mappings": sorted(m.ident(k) for k in row.get("user_property_mappings") or []),
            **{field: m.ident(row[field]) for field in FLOWS},
        }
    require(len(found) == 2, "Нужны активные Google и Mail.ru (oauth.mail.ru).")
    require(len({s["id"] for s in found.values()}) == len({s["slug"] for s in found.values()}) == 2,
            "Проверь идентификаторы источников.")
    return found


def flow_info(auth, slug):
    flow = auth.get(FLOW + slug + "/")
    # Authentik filters on PolicyBindingModel but serializes the concrete Flow's PK.
    flow_id = m.ident(flow["pk"])
    model_id = m.ident(flow.get("policybindingmodel_ptr_id") or flow_id)
    bindings = auth.pages(BIND + "?target=" + model_id)
    require({m.ident(b["policy"]) for b in bindings if b.get("policy")} == {m.ident(p) for p in flow["policies"]},
            f"Неполный список политик {slug}. Проверь права API.")
    rows = []
    for item in bindings:
        actual = m.ident(item["target"])
        require(actual in (flow_id, model_id),
                f"{slug}: чужая привязка {m.ident(item['pk'])}. "
                f"target={actual}, flow={flow_id}, model={model_id}.")
        row = {k: item.get(k) for k in ("user", "order", "enabled", "negate", "failure_result", "expiring", "timeout")}
        row.update({k: m.ident(item[k]) if item.get(k) else None for k in ("pk", "group", "policy")})
        rows.append(row)
    return {"id": flow_id, "target": model_id, "mode": flow["policy_engine_mode"],
            "stages": sorted(m.ident(s) for s in flow["stages"]),
            "bindings": sorted(rows, key=lambda b: b["pk"])}, flow


def get_policy(auth):
    rows = [r for r in auth.pages(EXPR + "?name=" + NAME) if r["name"] == NAME]
    require(len(rows) <= 1, "Совпали названия политик. Проверь Customization → Policies.")
    return rows[0] if rows else None


def binding_data(policy_id, flow_id):
    return {"target": flow_id, "policy": policy_id, "order": 21000, "enabled": True,
            "negate": False, "failure_result": False, "timeout": 30}


def compare_flow(auth, slug, base, policy_id, binding_id=None):
    current, _ = flow_info(auth, slug)
    own = [b for b in current["bindings"] if policy_id and b["policy"] == policy_id]
    require(len(own) <= 1, f"Дубли привязки {slug}.")
    if own:
        row = own[0]
        expected = binding_data(policy_id, base["id"])
        require(all(row[k] == expected[k] for k in expected if k != "target")
                and row["expiring"] is False and not row["group"] and not row["user"]
                and (not binding_id or binding_id == row["pk"]), f"Привязка {slug} изменилась.")
        current["bindings"].remove(row)
    mode = current["mode"]
    current["mode"] = base["mode"]
    require(current == base and mode in (base["mode"], "all"),
            f"Другой администратор изменил {slug}. Проверь привязки вручную.")
    return mode, own[0]["pk"] if own else None


def read_plan(key):
    require(re.fullmatch("[a-f0-9]{16}", key), "Ожидается 16-значный ID плана.")
    plan = m.read_file(f"oauth-plan-{key}.json")
    require(m.plan_id(plan) == key and plan["org"] == ORG, "Повреждён локальный план.")
    return plan


def verify(auth, plan, state):
    require(source_info(auth) == plan["sources"], "Изменились OAuth-источники или их потоки.")
    current = get_policy(auth)
    require(current and m.ident(current["pk"]) == state["policy"], "Политика отсутствует или заменена.")
    for slug, base in plan["flows"].items():
        mode, link = compare_flow(auth, slug, base, state["policy"], state["links"][slug])
        require(mode == "all" and link, f"Не действует обязательная проверка в {slug}.")
        m.log(f"ACTIVE {slug} mode=all expiry=never")
    require(current["expression"].strip() == plan["expression"].strip(),
            "Привязки действуют, текст политики изменён вручную. Сверь список в Authentik.")
    m.log(f"ACTIVE policy={NAME} id={state['policy']} OAUTH_VERSION={state['plan']}")
