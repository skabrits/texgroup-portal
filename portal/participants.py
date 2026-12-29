"""Resolve IAM identities separately from their portal roles."""
from collections import Counter
from dataclasses import dataclass
import json

from . import iam, identity
from .access import Actor, from_row
from .config import demo
from .db import pack


@dataclass(frozen=True)
class Participant:
    name: str
    actor: Actor | None
    iam_ref: str | None = None
    member_id: str | None = None

    @property
    def account(self):
        return self.actor.id if self.actor else None

    @property
    def id(self):
        return self.account or self.iam_ref


def directory(s, *, state=None):
    """Active people for administrative pickers, including those without a portal login."""
    if not iam.managed():
        people = {}
        issuer = "local-demo" if demo() else identity.issuer()
        for row in s.rows("SELECT * FROM principals WHERE active=1 ORDER BY name,id"):
            person = from_row(row)
            if person.human and row["issuer"] == issuer:
                people[person.id] = Participant(person.name, person)
        return people

    if state is None:
        state = iam.load(s)
    if not state:
        return {}
    issuer = identity.issuer()
    local = s.rows("SELECT * FROM principals WHERE issuer=?", (issuer,))
    by_uuid = {row["iam_uuid"]: row for row in local if row["iam_uuid"]}
    by_pk = {row["auth_pk"]: row for row in local if row["iam_uuid"]}
    people = {}
    for key, account in state["observed"]["people"].items():
        want = state["desired"]["people"].get(key)
        done = state["published"]["people"].get(key)
        if not (want and done and want["enabled"] and done["enabled"] and want["email"] == done["email"]):
            continue
        uuid, pk = account.get("uuid"), account.get("pk")
        if not uuid or not pk or not account.get("active") or account.get("type", "internal") not in {"internal", "external"}:
            continue
        # IAM checks human account type when it pairs and publishes the directory.
        # A reused PK or a different UUID must not inherit an existing identity.
        row = by_uuid.get(uuid)
        if (row and row["auth_pk"] != str(pk)) or (not row and str(pk) in by_pk):
            continue
        ref = iam.member_ref(issuer, state["installation"], key, uuid, pk)
        name = (account.get("name") or "").strip()
        if row is None:
            people[ref] = Participant(name or "Участник IAM · " + ref[-6:], None, ref, key)
            continue
        person = from_row(row)
        if not row["active"] or not person.human:
            continue
        memberships = {group for group in set(want["groups"]).intersection(done["groups"])
                       if iam.GROUP_ID + group in person.groups}
        person.groups = iam.human_grants(state, memberships)
        people[person.id] = Participant(name or person.name, person, ref, key)
    return people


def claim_bio(s, account):
    """Move a prefilled Bio only after checking the new portal binding against IAM."""
    if not s.one("SELECT 1 FROM pending_bios LIMIT 1"):
        return
    person = directory(s).get(account)
    if not person or not person.iam_ref:
        return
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


def labels(people):
    names = Counter(p.name.casefold() for p in people.values())
    result = {}
    for p in sorted(people.values(), key=lambda p: (p.name.casefold(), p.id)):
        label = p.name
        if names[p.name.casefold()] > 1:
            label += " · ID " + p.id[-6:]
        result[p.id] = label
    return result
