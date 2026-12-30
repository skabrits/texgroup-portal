"""Deletion plans for recent, independent accounts. All writes use the portal transaction lock."""
from datetime import datetime
import json
import re

from . import iam
from .config import data_dir
from .db import digest, epoch, pack, require, transaction

DAYS = 7


def recent(stamp):
    try:
        date = datetime.fromisoformat(stamp)
        return bool(date.tzinfo) and 0 <= epoch() - int(date.timestamp()) < DAYS * 86400
    except (TypeError, ValueError, OverflowError):
        return False


def invitation_date(s, email):
    for entry in s.rows("SELECT stamp,detail FROM iam_events WHERE action='invite' ORDER BY revision DESC"):
        if str(json.loads(entry["detail"]).get("email", "")).strip().casefold() == email.casefold():
            return entry["stamp"]
    return ""


def local_account(s, target):
    if not target["uuid"]:
        return None
    users = s.rows("SELECT * FROM principals WHERE iam_uuid=? OR auth_pk=?",
                   (target["uuid"], str(target["pk"])))
    require(len(users) <= 1, "Несколько профилей с этими идентификаторами.", 409)
    if not users:
        return None
    local = users[0]
    require(local["iam_uuid"] == target["uuid"] and local["auth_pk"] == str(target["pk"])
            and local["account_type"] in ("internal", "external") and local["issuer"] == target["issuer"],
            "Не совпадает привязка к профилю портала.", 409)
    return local


def related(blocked, label, rows):
    # Administrators see object references even for records they may not have permission to open.
    if rows:
        ids = ", ".join(row["ref"] for row in rows[:4])
        suffix = " и ещё " + str(len(rows)-4) if len(rows) > 4 else ""
        blocked.append(f"{label} · {ids}{suffix}")


def inspect_data(s, target):
    """Collect counts and a revision fingerprint without exposing file names, Bio or signature."""
    blocked = []
    report = dict(files=0, folders=0, versions=0, bytes=0, bio=False, signature=False, tokens=0)
    ref = target.get("participant_ref")
    if ref:
        for table, column, label in (("records", "data_json", "Записи портала"),
                                     ("history", "data_json", "История записей"),
                                     ("word_drafts", "body", "Документы")):
            related(blocked, label, s.rows(f"SELECT id AS ref FROM {table} WHERE {column} LIKE ?", ("%"+ref+"%",)))
    elif target["uuid"]:
        ref = iam.member_ref(target["issuer"], target["installation"], target["key"], target["uuid"], target["pk"])
    if ref:
        related(blocked, "Ключи помещений", s.rows("SELECT id AS ref FROM room_key_grants WHERE iam_ref=?", (ref,)))
    local = local_account(s, target)
    require((local and local["id"]) == target["local"], "Изменилась привязка профиля.", 409)
    pending = None
    if target.get("bio_ref"):
        pending = s.one("SELECT revision FROM pending_bios WHERE account=?", (target["bio_ref"],))
        report["bio"] = bool(pending)
    if not local:
        return blocked, report, digest(pack(pending)) if target.get("bio_ref") else "", []
    user = local["id"]
    references = [
        ("Записи портала", "records", "kind || ' · ' || id", "owner=? OR data_json LIKE ?"),
        ("История записей", "history", "target", "actor=? OR data_json LIKE ?"),
        ("Документы", "word_drafts", "id", "author=? OR body LIKE ?"),
        ("Подписи и согласования", "word_consents", "draft", "account=?"),
        ("Шаблоны", "word_templates", "id", "creator=?"),
        ("Правки вики", "wiki_pages", "id", "editor=?"),
        ("Допуски к ключам", "room_key_grants", "id", "person=? OR updated_by=?"),
        ("Переписка в Telegram", "telegram_private_topics", "project", "person=?"),
        ("Заказы печати", "qr_orders", "id", "owner=?"),
        ("Сервисная учётная запись", "service_accounts", "principal", "principal=?"),
        ("Управление доступом", "iam_events", "id", "actor=?"),
        ("Связанные уведомления", "outbox", "id", "target=? OR body LIKE ?"),
    ]
    for label, table, column, where in references:
        args = (user,)
        if " OR " in where:
            args += ("%" + user + "%" if "LIKE" in where else user,)
        related(blocked, label, s.rows(f"SELECT DISTINCT {column} AS ref FROM {table} WHERE {where}", args))
    entries = s.rows("SELECT id,kind,parent,readers,editors,version FROM drive_entries WHERE owner=? ORDER BY id",
                     (user,))
    own = {row["id"] for row in entries}
    shared = [{"ref": e["id"]} for e in entries if json.loads(e["readers"]) or json.loads(e["editors"])
              or e["parent"] and e["parent"] not in own]
    related(blocked, "Общие файлы или папки на Диске", shared)
    related(blocked, "Папки с чужими файлами", s.rows(
        """SELECT DISTINCT p.id AS ref FROM drive_entries c JOIN drive_entries p ON p.id=c.parent
           WHERE p.owner=? AND c.owner<>?""", (user, user)))
    versions = s.rows("""SELECT v.*,e.owner FROM drive_versions v JOIN drive_entries e ON v.entry=e.id
                         WHERE v.author=? OR e.owner=? ORDER BY v.entry,v.revision""", (user, user))
    related(blocked, "Совместные версии файлов", [{"ref": v["entry"]} for v in versions
                                                 if v["author"] != user or v["owner"] != user])
    blobs = sorted({v["blob"] for v in versions})
    if any(not re.fullmatch(r"file-[a-zA-Z0-9_-]+", name) for name in blobs):
        blocked.append("Неизвестный формат файла на Диске")
    if own:
        for table, column, label in (("wiki_pages", "body", "вики"), ("records", "data_json", "записи"),
                                     ("word_drafts", "body", "документы"), ("history", "data_json", "история"),
                                     ("word_templates", "source", "шаблоны")):
            related(blocked, "Ссылки на Диск · " + label, s.rows(
                f"""SELECT DISTINCT t.id AS ref FROM {table} t JOIN drive_entries e
                    ON t.{column} LIKE ? || e.id || ? WHERE e.owner=?""", ("%", "%", user)))
        if s.one("""SELECT 1 FROM drive_versions a JOIN drive_versions b ON a.blob=b.blob
                    JOIN drive_entries x ON a.entry=x.id JOIN drive_entries y ON b.entry=y.id
                    WHERE x.owner=? AND y.owner<>? LIMIT 1""", (user, user)):
            blocked.append("Общий объект хранения на Диске")
    bio = s.one("SELECT revision FROM personal_bios WHERE account=?", (user,))
    vault = s.one("SELECT revision FROM personal_vaults WHERE account=?", (user,))
    tokens = [row["id"] for row in s.rows("SELECT id FROM tokens WHERE owner=? ORDER BY id", (user,))]
    files = sum(e["kind"] == "file" for e in entries)
    report.update(files=files, folders=len(entries)-files, versions=len(versions),
                  bytes=sum(v["bytes"] for v in versions), bio=bool(bio or pending), signature=bool(vault), tokens=len(tokens))
    mark = [entries, versions, bio, vault, tokens, local["telegram_id"]]
    if pending:
        mark.append(pending)
    return blocked, report, digest(pack(mark)), blobs


def preview(s, actor, key, issuer):
    state = iam.admin_state(s, actor)
    require(state and state["completed"] == state["revision"] and not state["failure"],
            "Дождитесь успешной сверки IAM.", 409)
    person = state["desired"]["people"].get(key)
    account = state["observed"]["people"].get(key)
    require(person and person == state["published"]["people"].get(key), "Обновите список участников.", 409)
    require(account and account.get("mid") and "joined" in account, "Нужна сверка с обновлённым сервисом IAM.", 409)
    require(not s.one("SELECT 1 FROM iam_removals WHERE person=? AND phase<>'blocked'", (key,)),
            "Удаление уже в работе.", 409)
    ak = account["uuid"]
    stamp = account["joined"] if ak else invitation_date(s, person["email"])
    target = dict(installation=state["installation"], key=key, uuid=ak, pk=account["pk"], mid=account["mid"],
                  issuer=issuer, joined=stamp, person={**person, "enabled": False})
    target["local"] = (local_account(s, target) or {}).get("id")
    binding = s.one("SELECT * FROM iam_invite_bindings WHERE installation=? AND member=?", (state["installation"], key))
    ref = iam.participant_ref(issuer, state["installation"], key, ak, account["pk"], binding)
    target["participant_ref"] = ref
    target["bio_ref"] = ref
    blocked, counts, mark, _ = inspect_data(s, target)
    if not stamp:
        blocked.append("Отсутствует подтверждённая дата создания.")
    elif not recent(stamp):
        blocked.append(f"Удаление доступно в течение первых {DAYS} суток.")
    if ak and person.get("source") not in iam.PROVIDERS:
        blocked.append("Отсутствует проверенная привязка провайдера входа.")
    if target["local"] == actor.id:
        blocked.append("Это ваша учётная запись")
    if (ak and ak == iam.bootstrap() or account.get("protected")
            or iam.ADMIN in iam.human_grants(state, person["groups"])):
        blocked.append("Администратор или защищённая учётная запись")
    if account["status"] != 0 or account["role"] != 2 or account["direct"] or account["all"]:
        blocked.append("Принятое приглашение, особая роль или отдельные права Vaultwarden")
    target["mark"] = mark
    plan = digest(pack([actor.id, state["revision"], target]))
    return dict(blockers=blocked, counts=counts, created=stamp, days=DAYS, plan=plan), target


def confirm(s, actor, key, issuer, plan, email):
    require(iam.is_admin(actor), "Требуется администратор доступа", 403)
    job = s.one("SELECT actor,plan,phase FROM iam_removals WHERE person=?", (key,))
    if job and job["plan"] == plan and job["actor"] == actor.id and job["phase"] != "blocked":
        return {"phase": job["phase"]}
    result, target = preview(s, actor, key, issuer)
    require(not result["blockers"], "Удаление заблокировано. Повторите проверку.", 409)
    require(plan == result["plan"], "Состав данных изменился. Повторите проверку.", 409)
    require(email.strip().casefold() == target["person"]["email"].casefold(), "Введите адрес удаляемой учётной записи.")
    state = iam.load(s)
    revision = state["revision"] + 1
    state["desired"]["people"][key] = target["person"]
    s.run("UPDATE iam_state SET desired=?,revision=? WHERE id=1", (pack(state["desired"]), revision))
    s.run("DELETE FROM iam_removals WHERE person=? AND phase='blocked'", (key,))
    s.run("INSERT INTO iam_removals(person,actor,plan,phase,target) VALUES(?,?,?,'waiting',?)",
          (key, actor.id, plan, pack(target)))
    if target["local"]:
        s.run("UPDATE principals SET checked=0,active=0 WHERE id=?", (target["local"],))
        clear_sessions(s, target["local"])
    iam.event(s, actor.id, "removal.request", "Подтверждено удаление участника", revision, {"id": key})
    return {"phase": "waiting", "local": target["local"]}


def clear_sessions(s, user):
    sessions = [row["digest"] for row in s.rows("SELECT digest FROM sessions WHERE principal=?", (user,))]
    for value in [user, *sessions]:
        s.run("DELETE FROM challenges WHERE payload LIKE ?", ("%" + value + "%",))
    s.run("DELETE FROM sessions WHERE principal=?", (user,))


def verify(s, state, target):
    key = target["key"]
    require(state["installation"] == target["installation"] and state["revision"] == state["completed"]
            and not state["failure"] and state["desired"]["people"].get(key) == target["person"]
            and state["published"]["people"].get(key) == target["person"],
            "Состав IAM изменился, нужна повторная сверка.", 409)
    blocked, _, mark, blobs = inspect_data(s, target)
    require(not blocked and mark == target["mark"], "Участие или данные профиля изменились.", 409)
    return blobs


def finish(s, state, target, blobs, job):
    key, user = target["key"], target["local"]
    if target.get("participant_ref"):
        s.run("DELETE FROM iam_invite_bindings WHERE installation=? AND member=?", (target["installation"], key))
        if user:
            s.run("DELETE FROM participant_accounts WHERE account=?", (user,))
    if target.get("bio_ref"):
        s.run("DELETE FROM pending_bios WHERE account=?", (target["bio_ref"],))
    if user:
        clear_sessions(s, user)
        s.run("DELETE FROM agent_dialogs WHERE owner=?", (user,))
        s.run("DELETE FROM drive_versions WHERE entry IN (SELECT id FROM drive_entries WHERE owner=?)", (user,))
        s.run("DELETE FROM drive_entries WHERE owner=?", (user,))
        for table in ("personal_bios", "personal_vaults", "onboarding"):
            s.run("DELETE FROM " + table + " WHERE account=?", (user,))
        s.run("DELETE FROM receipts WHERE domain='api' AND reference LIKE ?", (user + ":%",))
        s.run("DELETE FROM tokens WHERE owner=?", (user,))
        s.run("DELETE FROM principals WHERE id=? AND iam_uuid=?", (user, target["uuid"]))
    for area in ("desired", "published", "observed"):
        state[area]["people"].pop(key, None)
    revision = state["revision"] + 1
    s.run("UPDATE iam_state SET desired=?,published=?,observed=?,revision=? WHERE id=1",
          (pack(state["desired"]), pack(state["published"]), pack(state["observed"]), revision))
    for row in s.rows("SELECT detail,id FROM iam_events WHERE action='invite'"):
        detail = json.loads(row["detail"])
        if str(detail.get("email", "")).strip().casefold() == target["person"]["email"].casefold():
            detail.pop("email")
            detail.pop("name", None)
            s.run("UPDATE iam_events SET detail=? WHERE id=?", (pack(detail), row["id"]))
    s.run("UPDATE iam_removals SET phase='files',target=?,error='' WHERE person=?", (pack(blobs), key))
    iam.event(s, job["actor"], "removal.accounts", "Связки IAM и профиль удалены", revision, {"id": key})


def purge_files():
    """All file names originate in the version table. Retry after an interrupted unlink."""
    with transaction(False) as s:
        jobs = s.rows("SELECT person FROM iam_removals WHERE phase='files'")
    for job in jobs:
        with transaction() as s:
            row = s.one("SELECT * FROM iam_removals WHERE person=? AND phase='files'", (job["person"],))
            if not row:
                continue
            directory = data_dir() / "drive"
            try:
                for name in json.loads(row["target"]):
                    if (not re.fullmatch(r"file-[a-zA-Z0-9_-]+", name) or directory.is_symlink()
                            or s.one("SELECT 1 FROM drive_versions WHERE blob=?", (name,))):
                        raise ValueError("unsafe drive reference")
                    (directory / name).unlink(missing_ok=True)
            except (OSError, ValueError):
                s.run("UPDATE iam_removals SET error=? WHERE person=?",
                      ("Не удалось очистить Диск. Следующая попытка автоматически.", job["person"]))
                continue
            s.run("DELETE FROM iam_removals WHERE person=?", (job["person"],))
            state = iam.load(s)
            iam.event(s, row["actor"], "removal.done", "Удаление завершено, файлы очищены", state["revision"])
