"""Finish an IAM removal under the reconciler's single-writer lock."""
import json
import re

import managed_oauth as oauth
import migrate as m
import provision as p
from portal import account_removal as removal, iam
from portal.db import Problem, pack, require, transaction


def external(auth, vault, target, sources, detached):
    email = target["person"]["email"]
    ak, mid = target["uuid"], target["mid"]
    users = m.authentik_users(auth)
    members = m.vault_members(vault, oauth.ORG)
    user, member = users.get(ak), members.get(mid)
    require(p.lookup(users, email) == (ak if user else None)
            and p.lookup(members, email) == (mid if member else None),
            "Адрес связан с другой учётной записью.", 409)
    require(detached or (member and (not ak or user)), "Изменились внешние идентификаторы.", 409)
    if user:
        require(user["pk"] == target["pk"] and user.get("groups") == [] and not user.get("roles")
                and user.get("is_superuser") is False and user.get("date_joined") == target["joined"]
                and ak != iam.bootstrap(), "Участник защищён или его права в Authentik изменились.", 409)
        me = auth.get("/api/v3/core/users/me/")
        actor = me.get("user") or me
        require(actor.get("pk") and actor["pk"] != user["pk"], "Служебная учётная запись IAM.", 409)
        links = auth.pages(p.CONNECTIONS + "?user=" + str(user["pk"]))
        require(len([r for r in links if r["user"] == user["pk"]]) == 1
                and p.connection(auth, user, sources[target["person"]["source"]]) == target["connection"],
                "Изменилась связь с провайдером входа.", 409)
    if member:
        vid = m.ident(member["userId"]) if member.get("userId") else None
        require(member.get("type") == 2 and type(member.get("status")) is int and member["status"] == 0
                and not member.get("collections") and not member.get("accessAll")
                and not m.member_groups(member) and vid == target["vault_user"],
                "В Vaultwarden появились права, подтверждение или другая привязка.", 409)
    return bool(user), bool(member)


def process(auth, vault, job):
    target = json.loads(job["target"])
    key, ak, mid = target["key"], target["uuid"], target["mid"]
    mapping = m.read_file("portal-mapping.json")
    portal = mapping["portal"]
    require(target["installation"] == portal["installation"] and mapping["org"] == oauth.ORG
            and not mapping["bridge"].get("inviting"), "Проверьте установку и синхронизацию IAM.", 409)
    gate, saved = p.gate(auth, False)
    require(gate["policy"] == mapping["bridge"]["policy"]
            and p.policy_data(mapping, saved["sources"]).strip() == saved["expression"].strip(),
            "Правила входа изменились.", 409)
    detached = key not in portal["people"]
    if not detached:
        link = mapping["pairs"].get(ak) if ak else mapping["pending"].get(mid)
        require(link and link.get("email") == target["person"]["email"] and link.get("enabled") is False
                and link.get("source") == target["person"]["source"] and portal["people"][key] == mid
                and (not ak or link.get("id") == mid and link.get("connection") and mid not in mapping["pending"]),
                "Не подтверждена отозванная привязка IAM.", 409)
        target.update(connection=link.get("connection"), vault_user=link.get("user_id"))
        if ak:
            del mapping["pairs"][ak]
        else:
            del mapping["pending"][mid]
        del portal["people"][key]
        require(p.policy_data(mapping, saved["sources"]).strip() == saved["expression"].strip(),
                "Удаление затрагивает действующие правила входа.", 409)
    else:
        require(job["phase"] == "detaching" and ak not in mapping["pairs"] and mid not in mapping["pending"]
                and mid not in portal["people"].values(), "Нужна проверка журнала удаления.", 409)
    has_user, has_member = external(auth, vault, target, saved["sources"], detached)
    if not detached:
        with transaction() as s:
            state = iam.load(s)
            removal.verify(s, state, target)
            seen = state["observed"]["people"].get(key, {})
            require(seen.get("uuid") == ak and seen.get("pk") == target["pk"] and seen.get("mid") == mid
                    and portal["revision"] == state["revision"], "Изменилась привязка участника.", 409)
            if job["phase"] == "waiting":
                require(removal.recent(target["joined"]), "Срок удаления истёк.", 409)
                require(iam.ADMIN not in iam.human_grants(state, target["person"]["groups"]),
                        "Администратор доступа защищён.", 409)
            del state["observed"]["people"][key]
            s.run("UPDATE iam_state SET observed=? WHERE id=1", (pack(state["observed"]),))
            s.run("UPDATE iam_removals SET phase='detaching',target=? WHERE person=?", (pack(target), key))
        # Both identifiers are durable before the first external mutation. A lost response
        # can be recovered by comparing both directories with these same identifiers.
        p.save(mapping)
    if has_user:
        path = "/api/v3/core/users/" + str(target["pk"]) + "/"
        exact = auth.get(path + "?include_groups=true")
        require(m.ident(exact["uuid"]) == ak and m.email(exact) == target["person"]["email"]
                and exact.get("is_superuser") is False and exact.get("groups") == [] and not exact.get("roles"),
                "Изменился профиль Authentik.", 409)
        auth.call("DELETE", path, allow_empty=True)
        has_user, has_member = external(auth, vault, target, saved["sources"], True)
        require(not has_user, "Authentik пока не подтвердил удаление.", 409)
    if has_member:
        vault.call("DELETE", p.ROOT + "/users/" + mid, allow_empty=True)
    require(external(auth, vault, target, saved["sources"], True) == (False, False),
            "Ожидание подтверждения внешних каталогов.", 409)
    with transaction() as s:
        state = iam.load(s)
        blobs = removal.verify(s, state, target)
        removal.finish(s, state, target, blobs, job)


def process_next(auth, vault):
    with transaction(False) as s:
        state = iam.load(s)
        if state["completed"] != state["revision"] or state["failure"]:
            return
        jobs = s.rows("""SELECT * FROM iam_removals WHERE phase IN ('waiting','detaching')
                         ORDER BY phase,person""")
    for job in jobs:
        try:
            process(auth, vault, job)
            # Successful completion advances the revision, so reconcile once more before the next job.
            return
        except Exception as exc:
            record_failure(job, exc)


def record_failure(job, exc):
    # Fail isolated from ordinary grant synchronisation. Never log directory payloads.
    message = str(exc) if isinstance(exc, (Problem, m.Stop)) else type(exc).__name__
    message = re.sub(r"[\w.+%-]+@[\w.-]+", "[email]", message)[:280]
    with transaction() as s:
        current = s.one("SELECT phase FROM iam_removals WHERE person=?", (job["person"],))
        if current and current["phase"] in ("waiting", "detaching"):
            phase = current["phase"]
            if phase == "waiting" and isinstance(exc, Problem):
                phase = "blocked"
            s.run("UPDATE iam_removals SET error=?,phase=? WHERE person=?", (message, phase, job["person"]))
    m.log("REMOVAL " + message)
