"""Mail.ru recovery. Scope broken links in IAM, repair before Authentik's source matcher."""
from collections import Counter, defaultdict
import re

import managed_oauth as oauth
import migrate as m
import provision as p
from portal import iam
from portal.db import transaction


def reconcile(auth, mapping, wanted, users, source):
    """Pin an existing account and connection. Never enroll or match an account by email here."""
    by_user = defaultdict(list)
    identifiers = Counter()
    for row in auth.pages(p.CONNECTIONS):
        if m.ident(row["source"]) == source:
            by_user[row["user"]].append(row)
            identifiers[row.get("identifier")] += 1
    people = {mid: wanted["people"].get(key) for key, mid in mapping["portal"]["people"].items()}
    previous = mapping.get("mail_restore", {})
    pending = {}
    restored = []
    for uid, pair in mapping["pairs"].items():
        person = people.get(pair["id"])
        user = users[uid]
        rows = by_user[user["pk"]]
        if (not person or not person["enabled"] or not pair.get("enabled", True)
                or uid == iam.bootstrap() or user.get("is_active") is not True
                or user.get("is_superuser") is not False or user["type"] not in ("external", "internal")
                or person["email"] != pair["email"] or m.email(user) != pair["email"]
                or any(item.get("source") not in (None, "", "Mail.ru") for item in (person, pair))
                or len(rows) != 1 or type(rows[0].get("pk")) is not int):
            continue
        row = rows[0]
        identifier = row.get("identifier")
        target = {"source": source, "user": user["pk"], "uuid": uid, "link": row["pk"]}
        prior = previous.get(uid, {})
        legacy = pair.get("mail_repair", {})
        if legacy and (legacy.get("link") != row["pk"] or legacy.get("source") != source):
            continue
        if oauth.missing_identifier(identifier):
            # If a good historical ID was recorded, only that exact identity may repair the link.
            pinned = pair.get("connection")
            if pinned == m.plan_id([source, identifier]):
                pinned = None
            target["pin"] = legacy.get("next") or pinned or ""
            if not prior or prior == target:
                pending[uid] = target
            continue
        fingerprint = m.plan_id([source, identifier])
        if not (legacy or prior) or not re.fullmatch(r"[1-9][0-9]{0,31}", str(identifier)):
            continue
        if (identifiers[identifier] != 1 or legacy.get("next", fingerprint) != fingerprint
                or prior and (any(prior.get(k) != v for k, v in target.items())
                              or prior.get("pin") not in ("", fingerprint))):
            continue
        pair["connection"] = fingerprint
        pair.pop("mail_repair", None)
        restored.append(uid)
    if previous != pending or restored:
        mapping["mail_restore"] = pending
        if restored:
            # A failed policy publication will be retried. Record the verified change
            # before retiring its old link and deduplicate a retry after a failed save.
            with transaction() as db:
                for uid in restored:
                    key = "mail-repair-" + m.plan_id([uid, mapping["pairs"][uid]["connection"]])
                    if not db.one("SELECT id FROM iam_events WHERE id=?", (key,)):
                        iam.event(db, "system", "mail-repair", "Восстановлена привязка Mail.ru",
                                  mapping["portal"]["revision"], {"uuid":uid}, key=key)
        p.save(mapping)


# Installed as a wrapper around the existing Mail.ru user mapping. The source matcher
# runs after property mappings and before the enrollment/authentication flow policy.
HOOK = r'''
def tg_restore(profile):
    import hashlib
    import json
    import re
    from django.db import connection, transaction
    from authentik.core.models import User, UserSourceConnection
    from authentik.policies.expression.models import ExpressionPolicy
    from authentik.sources.oauth.models import OAuthSource, UserOAuthSourceConnection

    def candidate(policy, address):
        prefix = "mail_restore = "
        line = next((v for v in policy.expression.splitlines() if v.startswith(prefix)), "")
        return json.loads(line[len(prefix):]).get(address) if line else None

    if (str(source.pk) != tg_source or source.user_matching_mode != "identifier"
            or source.provider_type != "openidconnect" or not source.enabled
            or not isinstance(profile, dict) or not isinstance(info, dict) or not token.get("access_token")
            or client.source.pk != source.pk or client.request.user.is_authenticated
            or client.request.path_info != "/source/oauth/callback/" + source.slug + "/"):
        return
    address = profile.get("email")
    if not isinstance(address, str) or not address.isascii():
        return
    address = address.strip().lower()
    policies = ExpressionPolicy.objects.filter(pk=tg_policy)
    target = candidate(policies.get(), address)
    if not target or target["source"] != tg_source:
        return
    remote = str(info.get("sub") or info.get("id"))
    def matches(data, *, original=False):
        email = data.get("email") if isinstance(data, dict) else None
        same_email = isinstance(email, str) and email.isascii() and email.strip().lower() == address
        return (isinstance(data, dict) and not data.get("error")
                and data.get("email_verified", True) is True
                and str(data.get("sub") or data.get("id")) == remote
                and str(data.get("id", remote)) == remote
                and (same_email or original and email in (None, "")))

    if not re.fullmatch(r"[1-9][0-9]{0,31}", remote) or not matches(info, original=True):
        return
    pin = target["pin"]
    if pin:
        encoded = json.dumps([tg_source, remote], indent=2) + "\n"
        if hashlib.sha256(encoded.encode()).hexdigest()[:16] != pin:
            return
    # Verify the active grant with the provider before taking database locks.
    response = client.do_request("GET", "https://oauth.mail.ru/userinfo", token=token,
                                 timeout=6, allow_redirects=False)
    if response.status_code != 200 or not matches(response.json()):
        return
    with transaction.atomic():
        # The DB only enforces unique (user, source). Serialize the remote ID check and CAS.
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL lock_timeout = '3s'")
            table = connection.ops.quote_name(UserSourceConnection._meta.db_table)
            cursor.execute("LOCK TABLE " + table + " IN SHARE ROW EXCLUSIVE MODE")
        if candidate(policies.select_for_update().get(), address) != target:
            return
        current = OAuthSource.objects.select_for_update().get(pk=tg_source)
        if (not current.enabled or current.provider_type != "openidconnect"
                or current.user_matching_mode != "identifier" or current.slug != source.slug):
            return
        owner = User.objects.select_for_update().get(email__iexact=address)
        if (not owner.is_active or owner.is_superuser or owner.type not in ("internal", "external")
                or owner.pk != target["user"] or str(owner.uuid) != target["uuid"]):
            return
        links = UserSourceConnection.objects.filter(source_id=current.pk)
        link = UserOAuthSourceConnection.objects.get(pk=target["link"], user_id=owner.pk, source_id=current.pk)
        if str(link.identifier or "").strip().lower() not in ("", "null", "none", "undefined"):
            return
        if links.filter(identifier=remote).exists():
            return
        if links.filter(pk=link.pk, user_id=owner.pk, identifier=link.identifier).update(identifier=remote) != 1:
            raise ValueError("stale")
        if list(links.filter(identifier=remote).values_list("pk", flat=True)) != [link.pk]:
            raise ValueError("conflict")

tg_result = tg_profile()
try:
    tg_restore(tg_result)
except Exception:
    # A provider or storage error must neither authorize the user nor break other sign-ins.
    ak_logger.warning("tg-mailru-recovery-failed")
return tg_result
'''
