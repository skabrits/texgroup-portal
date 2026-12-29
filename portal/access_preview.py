"""Preview a single group's contribution using the same grants and Actor as a web session."""
from pydantic import BaseModel, ConfigDict, Field

from . import agent_tools, iam, permissions as p, registry, wiki, workspace
from .access import Actor
from .config import cfg
from .db import require


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    roles: list[str] = Field(max_length=500)
    operations: list[str] | None = None
    resources: list[str] | None = None


def evaluate(s, actor, selection):
    require(iam.is_admin(actor), "Требуется администратор доступа", 403)
    apps = registry.catalog(s)
    titles = iam.roles(apps)
    roles = set(iam.selection(selection.roles, titles))
    registry.validate_assignment(roles, apps)
    allowed = p.available(roles)
    if selection.resources is not None:
        allowed = p.actions_for_resources(roles, iam.selection(selection.resources, p.resources(roles)))
    if selection.operations is not None:
        allowed = set(iam.selection(selection.operations, allowed))
    policy = {"groups":{"preview":selection.model_dump()}}
    grants = p.grants({"desired":policy,"published":policy},["preview"])
    member = Actor("preview", "Предпросмотр", grants)
    effective = member.actions() | set(workspace.drive_permissions(member))
    if member.key_manager:
        effective.add("room.keys")
    for space, rights in wiki.spaces(member).items():
        for op in ("edit","create"):
            if rights[op]:
                effective.add("wiki."+space+"."+op)
    caps = agent_tools.capabilities(member)
    effective.update(op for op in p.AGENT_OPERATIONS if caps.get(op.split(".")[1]))
    inherited = {}
    conditions = {}
    auth = cfg().auth
    chief = auth.chief_group

    def covers(source, *targets):
        if source in roles:
            for target in targets:
                if source != target and target in titles:
                    inherited.setdefault(target,[]).append(source)

    covers(chief, auth.team_group, auth.stock_group, auth.finance_group, p.KEY_MANAGER, p.ROSTER_READER,
           auth.organiser_group, p.GUIDE_EDITOR, p.DEV_EDITOR, p.DEV_READER)
    covers(auth.integrations_group, p.DEV_READER)
    covers(p.DEV_EDITOR, p.DEV_READER)
    if auth.trusted_group in roles and not member.team:
        conditions[auth.trusted_group] = "Нужен участник команды или глава"
    if p.KEY_MANAGER in roles or member.chief:
        if not member.key_manager:
            conditions[p.KEY_MANAGER] = "Нужны раздел «Помещения» и действие «Ключи помещений»"
    directions = []
    for key, direction in cfg().directions.items():
        base, lead = direction.members, direction.leads
        reply, decide = direction.replies, direction.decisions
        if {base,lead,reply,decide} == {chief}:
            continue
        covers(chief, base, reply, decide)
        covers(lead, base)
        if not member.team:
            for role in (base,lead):
                if role in roles:
                    conditions[role] = "Нужен участник команды или глава"
        active = key in member.directions()
        def enabled(op, permission):
            return op in effective and key in member.directions(permission,op)
        replies = enabled("message.reply","replies")
        decisions = any(enabled(op,"decisions") for op in p.DECISIONS)
        export = enabled("calendar.export","decisions")
        for role, works in ((reply,replies),(decide,decisions or export)):
            if role == chief or works or role not in roles | inherited.keys():
                continue
            missing = []
            if not member.team:
                missing.append("команда")
            if auth.trusted_group not in roles:
                missing.append("доверие")
            if not member.chief and not roles.intersection({base,lead}):
                missing.append("участие или руководство")
            conditions[role] = "Нужно · " + ", ".join(missing) if missing else "Ограничено разделами или действиями"
        if member.chief or roles.intersection({base,lead,reply,decide}):
            directions.append({"title":direction.name, "read":active and member.allows_kind("requests"),
                               "reply":replies,"decide":decisions,"export":export})
    for slug, app in apps.items():
        login = registry.role(slug)
        if login in roles and not app["enabled"]:
            conditions[login] = "Приложение отключено"
    return {"inherited":inherited, "conditions":conditions, "directions":directions,
            "effective":sorted(effective), "pending":sorted(allowed - effective)}
