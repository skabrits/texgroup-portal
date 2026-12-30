"""Resolve IAM identities separately from their portal roles."""
from collections import Counter
from dataclasses import dataclass
import json

from . import iam, identity
from .access import Actor, from_row
from .config import demo
from .db import now, pack, require


@dataclass(frozen=True)
class Participant:
    name: str
    actor: Actor | None
    iam_ref: str | None = None
    member_id: str | None = None
    invited: bool = False
    email: str = ""
    planned_groups: frozenset = frozenset()
    named: bool = True
    invitation_name: str | None = None

    @property
    def account(self):
        return self.actor.id if self.actor else None

    @property
    def id(self):
        return self.account or self.iam_ref

    @property
    def eligibility(self):
        # Only for filtering pickers. An invitation cannot act as a logged-in user.
        return self.actor or Actor(self.id, self.name, set(self.planned_groups), channel="planned")


def directory(s, *, state=None):
    """Include enabled invitations immediately, independently of the OAuth login cycle."""
    managed = iam.managed()
    issuer = identity.issuer() if managed or not demo() else "local-demo"
    people = {}
    local = s.rows("SELECT * FROM principals WHERE issuer=?", (issuer,))
    if not managed:
        for row in local:
            person = from_row(row)
            if person.human and row["active"]:
                people[person.id] = Participant(person.name, person)
        if not demo():
            return people
        iam.demo_state(s)
    if state is None:
        state = iam.load(s)
    if not state or (not managed and state["installation"] != "demo"):
        return people
    bindings = {r["member"]: r for r in s.rows("SELECT * FROM iam_invite_bindings WHERE installation=?",
                                               (state["installation"],))}
    by_uuid = {row["iam_uuid"]: row for row in local if row["iam_uuid"]}
    by_pk = {row["auth_pk"]: row for row in local if row["iam_uuid"]}
    for key, want in state["desired"]["people"].items():
        if not want["enabled"]:
            continue
        account = state["observed"]["people"].get(key, {})
        done = state["published"]["people"].get(key)
        if done and done["email"] != want["email"]:
            continue
        uuid, pk = account.get("uuid"), account.get("pk")
        binding = bindings.get(key)
        if binding and (binding["iam_uuid"] != uuid or binding["auth_pk"] != str(pk)):
            continue
        ref = iam.participant_ref(issuer, state["installation"], key, uuid, pk, binding)
        if not uuid:
            if pk or key in people:
                continue
            name = want.get("name", "")
            planned = {"desired":state["desired"], "published":state["desired"]}
            groups = frozenset(iam.human_grants(planned, want["groups"]))
            people[ref] = Participant(name or "Приглашённый " + ref[-6:], None, ref, key, invited=True,
                                      email=want["email"], planned_groups=groups, named=bool(name),
                                      invitation_name=name)
            continue
        if not managed or not done or not done["enabled"] or not pk or not account.get("active"):
            continue
        if account.get("type", "internal") not in {"internal", "external"}:
            continue
        # IAM checks human account type when it pairs and publishes the directory.
        # A reused PK or a different UUID must not inherit an existing identity.
        row = by_uuid.get(uuid)
        if (row and row["auth_pk"] != str(pk)) or (not row and str(pk) in by_pk):
            continue
        name = (account.get("name") or want.get("name") or "").strip()
        invitation_name = want.get("name", "") if binding else None
        common = set(want["groups"]).intersection(done["groups"])
        if row is None or iam.WAITING in json.loads(row["groups_json"]):
            people[ref] = Participant(name or "Участник IAM · " + ref[-6:], None, ref, key,
                                      email=want["email"], planned_groups=frozenset(iam.human_grants(state, common)),
                                      named=bool(name), invitation_name=invitation_name)
            continue
        person = from_row(row)
        if not row["active"] or not person.human:
            continue
        memberships = {group for group in common if iam.GROUP_ID + group in person.groups}
        person.groups = iam.human_grants(state, memberships)
        people[person.id] = Participant(name or person.name, person, ref, key, invitation_name=invitation_name)
    return people


def claim(s, account):
    """Resolve assignments only after live IAM confirmation, including a prior waiting session."""
    person = directory(s).get(account)
    if not person or not person.iam_ref:
        return
    ref = person.iam_ref
    created = s.run("INSERT INTO participant_accounts(ref,account) VALUES(?,?) ON CONFLICT DO NOTHING",
                    (ref, account))
    s.participant_accounts = None
    if not created.rowcount:
        require(s.participant_id(ref) == account, "Приглашение уже связано с другой учётной записью.", 409)
        return
    s.run("""INSERT INTO word_consents(draft,account,decision,envelope,updated)
             SELECT p.draft,?,'pending','',? FROM word_pending p JOIN word_drafts d ON d.id=p.draft
             WHERE p.ref=? AND d.phase='waiting'""", (account, now(), ref))
    s.run("DELETE FROM word_pending WHERE ref=?", (ref,))
    pending = s.one("SELECT revision,fields_json FROM pending_bios WHERE account=?", (person.iam_ref,))
    if not pending:
        return
    # A local profile predating IAM can already have values. Preserve the owner's entries.
    local = s.one("SELECT revision,fields_json FROM personal_bios WHERE account=?", (account,))
    if local:
        values = json.loads(pending["fields_json"]) | json.loads(local["fields_json"])
        revision = max(local["revision"], pending["revision"]) + 1
        s.run("UPDATE personal_bios SET revision=?,fields_json=? WHERE account=?", (revision, pack(values), account))
    else:
        s.run("INSERT INTO personal_bios(account,revision,fields_json) VALUES(?,?,?)",
              (account, pending["revision"], pending["fields_json"]))
    s.run("DELETE FROM pending_bios WHERE account=?", (person.iam_ref,))


def by_reference(people):
    # Forms already open when registration completes can still submit the earlier ID.
    return {p.iam_ref:p for p in people.values() if p.iam_ref} | people


def selectable(s, *, team=False):
    # Assignments may precede the group grant. Opening the object still requires its IAM roles.
    return {key:p for key,p in directory(s).items() if not team or not p.actor or p.actor.team}


def select_ids(s, values, *, previous=()):
    require(isinstance(values, list) and all(isinstance(i, str) for i in values), "Проверьте список участников")
    if not values:
        return []
    choices = by_reference(selectable(s, team=True))
    require(all(i in choices or i in previous for i in values), "Выберите участника техгруппы")
    return list(dict.fromkeys(choices[i].id if i in choices else i for i in values))


def labels(people, viewer=None):
    names = Counter(p.name.casefold() for p in people.values())
    result = {}
    for p in sorted(people.values(), key=lambda p: (p.name.casefold(), p.id)):
        label = p.name
        if names[p.name.casefold()] > 1:
            label += " · ID " + p.id[-6:]
        if p.invited:
            if viewer and (viewer.roster_reader or iam.is_admin(viewer)):
                label = (label + " · " if p.named else "") + p.email
            label += " · приглашение"
        elif not p.actor:
            label += " · до входа"
        result[p.id] = label
    return result


def choices(people, viewer, *, documents=False, team=False):
    result = []
    for key, label in labels(people, viewer).items():
        person = people[key]
        if not person.actor and (team or documents):
            planned = person.eligibility
            if not planned.team:
                label += " · нужна роль участника команды"
            elif documents and not planned.allows_kind("documents"):
                label += " · нужен доступ к документам"
        result.append({"id": key, "name": label})
    return result
