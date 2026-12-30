import base64
import hashlib
import hmac
import json
import os
import re
import secrets
from urllib.parse import urlencode, urlsplit, parse_qsl, unquote
import httpx
import jwt
from . import iam
from .access import from_row
from .config import cfg, secret, demo, base_url
from .db import uid, epoch, pack, digest, Problem, require


def credential_digest(purpose,value):
    raw=secret("APP_SECRET", "demo-local-only-seed-keep-in-test" if demo() else "")
    require(len(raw)>=32,"Не настроен APP_SECRET",503)
    return hmac.new(raw.encode(),purpose.encode()+b"\x00"+value.encode(),hashlib.sha256).hexdigest()


def issuer():
    return os.environ.get("OIDC_ISSUER","").rstrip("/")+"/"


def metadata():
    i=issuer()
    require(i.startswith("https://"),"Не настроен OIDC issuer",503)
    try:
        doc=httpx.get(i+".well-known/openid-configuration",timeout=6).raise_for_status().json()
        require(doc["issuer"]==i,"Несовпадение issuer",503)
        for field in ("authorization_endpoint","token_endpoint","jwks_uri"):
            dest=urlsplit(doc[field])
            require(dest.scheme=="https" and dest.netloc==urlsplit(i).netloc,"Недопустимый endpoint OIDC",503)
        return doc
    except (httpx.HTTPError, KeyError, ValueError):
        raise Problem(503,"Discovery OIDC временно недоступен") from None


def challenge(s,kind,payload,ttl):
    value=secrets.token_urlsafe(30)
    s.run("DELETE FROM challenges WHERE expires<?",(epoch(),))
    s.run("INSERT INTO challenges VALUES(?,?,?,?)",(credential_digest(kind,value),kind,pack(payload),epoch()+ttl))
    return value


def take(s,kind,value):
    key=credential_digest(kind,value)
    row=s.one("SELECT * FROM challenges WHERE digest=? AND kind=? AND expires>?",(key,kind,epoch()))
    require(row,"Ссылка недействительна или истекла",403)
    s.run("DELETE FROM challenges WHERE digest=?",(key,))
    return json.loads(row["payload"])


def equipment_route(equipment, room=""):
    if room:
        from urllib.parse import quote
        require(not equipment and re.fullmatch(r"[\w .-]+", room) and room not in {".",".."},
                "Некорректный код помещения")
        return "/#/rooms/" + quote(room, safe="")
    if not equipment:
        return "/"
    require(re.fullmatch(r"[0-9a-f]{20}(/[0-9a-f]{20})?", equipment), "Некорректный код оборудования")
    return "/#/equipment/" + equipment


def login_destination(equipment="", room="", page=""):
    if not page:
        return equipment_route(equipment, room)
    require(not equipment and not room and re.fullmatch(r"(?:board|timeline|roster|profile/start|(?:guide|dev|tour|tasks|drive|support|room-keys)(?:/[a-z0-9-]{1,80})?)", page),
            "Некорректный адрес страницы")
    return "/#/" + page


def switch_url(destination, *, denied=False):
    """Carry only local portal destinations. Never pass an OIDC or gateway token."""
    params = {"denied": "1"} if denied else {}
    if destination.startswith("/#/equipment/"):
        params["equipment"] = destination.removeprefix("/#/equipment/")
    elif destination.startswith("/#/rooms/"):
        params["room"] = unquote(destination.removeprefix("/#/rooms/"))
    elif destination.startswith("/#/"):
        params["page"] = destination.removeprefix("/#/")
    return "/auth/switch" + ("?" + urlencode(params) if params else "")


def authentik_origin():
    endpoint = urlsplit(issuer())
    require(endpoint.scheme == "https" and endpoint.hostname and endpoint.username is None
            and "\\" not in endpoint.netloc, "Проверьте OIDC_ISSUER", 503)
    return "https://" + endpoint.netloc


def login_url(s, equipment="", room="", page="", *, app_return=None, signature_reset=None):
    destination = login_destination(equipment, room, page)
    if app_return:
        app, state_hash = app_return
        from .registry import enabled_app
        enabled_app(s, app)
        require(re.fullmatch("[a-f0-9]{64}", state_hash),
                "Неверный адрес сервиса")
        destination = f"/auth/apps/{app}?state={state_hash}"
    meta=metadata()
    nonce=secrets.token_urlsafe(30)
    verifier=secrets.token_urlsafe(64)
    flow = {"nonce":nonce, "verifier":verifier, "destination":destination}
    if signature_reset:
        flow["signature_reset"] = signature_reset
    state=challenge(s,"oidc",flow,300)
    params=dict(client_id=os.environ["OIDC_CLIENT_ID"],response_type="code",scope="openid profile email portal_groups",
        redirect_uri=base_url()+"/auth/callback",state=state,nonce=nonce,code_challenge_method="S256",
        code_challenge=base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="))
    if signature_reset:
        params["prompt"] = "login"
    return meta["authorization_endpoint"]+"?"+urlencode(params),state


def consume_login(s, state, cookie):
    require(cookie and cookie.isascii() and state.isascii() and hmac.compare_digest(state, cookie),
            "Вход начат в другом браузере", 403)
    return take(s, "oidc", state)


def end_browser_session(s, request):
    value = request.cookies.get("portal_session")
    if value:
        s.run("DELETE FROM sessions WHERE digest=? AND channel='web'",
              (credential_digest("session", value),))


def callback(s,code,state,cookie,*,with_destination=False):
    info = consume_login(s, state, cookie)
    return finish_login(s, code, info, with_destination=with_destination)


class InvalidLogin(Problem):
    """The identity provider response could not be verified."""


def finish_login(s, code, info, *, with_destination=False):
    m=metadata()
    client=os.environ["OIDC_CLIENT_ID"]
    try:
        reply=httpx.post(m["token_endpoint"],auth=(client,secret("OIDC_CLIENT_SECRET")),data={
            "grant_type":"authorization_code","redirect_uri":base_url()+"/auth/callback","code":code,
            "code_verifier":info["verifier"]},timeout=8).raise_for_status().json()
        raw=reply["id_token"]
        header=jwt.get_unverified_header(raw)
        require(header.get("alg")=="RS256","Ожидается подпись RS256",403)
        keys=httpx.get(m["jwks_uri"],timeout=5).raise_for_status().json()
        selected=next(k for k in keys["keys"] if k.get("kid")==header.get("kid") and k.get("kty")=="RSA")
        claims=jwt.decode(raw,jwt.PyJWK.from_dict(selected).key,algorithms=["RS256"],issuer=issuer(),audience=client,
            options={"require":["exp","iat","sub","iss","aud","nonce"]})
        multi=isinstance(claims["aud"],list) and len(claims["aud"])>1
        require(claims["nonce"]==info["nonce"] and claims.get("azp",None if multi else client)==client,"Неверный получатель OIDC",403)
        groups=claims[cfg().auth.groups_claim]
        require(isinstance(groups,list) and all(isinstance(g,str) for g in groups),"Некорректный claim групп",403)
        pk=str(claims["ak_pk"])
        require(pk.isdigit(),"Некорректный claim ak_pk",403)
    except httpx.RequestError:
        raise Problem(503, "Сервис входа временно недоступен") from None
    except (httpx.HTTPStatusError, jwt.PyJWTError, ValueError, TypeError, KeyError, StopIteration, Problem):
        raise InvalidLogin(403, "Проверка OIDC не пройдена") from None
    person=upsert(s,claims["iss"],claims["sub"],pk,claims.get("name",str(claims["sub"])),groups)
    fresh_person(s,person["id"],True,allow_pending=True)
    if reset := info.get("signature_reset"):
        require(person["id"] == reset["account"], "Для сброса выберите свою учётную запись", 403)
        value = session(s, person["id"], binding=reset_binding(reset["revision"]))
        return (value, "/#/documents/wf-profile-reset") if with_destination else value
    value = session(s,person["id"])
    return (value, info.get("destination", "/")) if with_destination else value


def upsert(s,iss,sub,pk,name,groups,account_type="internal"):
    row=s.one("SELECT * FROM principals WHERE issuer=? AND subject=?",(iss,sub))
    person=row["id"] if row else uid()
    s.run("""INSERT INTO principals(id,issuer,subject,auth_pk,name,groups_json,account_type,checked) VALUES(?,?,?,?,?,?,?,?)
             ON CONFLICT(issuer,subject) DO UPDATE SET auth_pk=excluded.auth_pk,name=excluded.name,groups_json=excluded.groups_json""",
        (person,iss,sub,pk,name,pack(groups),account_type,epoch()))
    return s.one("SELECT * FROM principals WHERE id=?",(person,))


def fresh_person(s,person,force=False,*,allow_pending=False,service=False):
    row=s.one("SELECT * FROM principals WHERE id=?",(person,))
    require(row,"Учётная запись недоступна",401)
    if row["issuer"]=="portal-service":
        require(service, "Сервису требуется API-ключ", 403)
        from .machines import active
        return active(s, row)
    if row["issuer"]=="local-demo":
        require(demo() and row["active"],"Доступ отозван",403)
        return row
    require(row["issuer"]==issuer(),"Неизвестный источник учётной записи",403)
    managed = iam.managed()
    if force or (managed and not row["iam_uuid"]) or epoch()-row["checked"]>=cfg().auth.membership_ttl:
        host=urlsplit(issuer())
        url=f"{host.scheme}://{host.netloc}/api/v3/core/users/{row['auth_pk']}/"
        try:
            reply=httpx.get(url,params={"include_groups":"true"},headers={"Authorization":"Bearer "+secret("AUTHENTIK_API_TOKEN")},timeout=4)
            if reply.status_code==404: raise Problem(403,"Учётная запись отозвана")
            user=reply.raise_for_status().json()
            groups=[v["name"] for v in user["groups_obj"]]
            require(str(user["pk"])==row["auth_pk"] and all(isinstance(v,str) for v in groups),"Некорректный ответ каталога",503)
            require(isinstance(user["is_active"],bool),"Некорректный статус учётной записи",503)
            current_type=str(user["type"])
            require(current_type in {"internal","external","service_account","internal_service_account"},"Неизвестный тип пользователя",403)
            if managed:
                groups = iam.effective(s, user)
                require(not row["iam_uuid"] or row["iam_uuid"] == user["uuid"], "Сменилась учётная запись", 403)
        except (httpx.HTTPError,KeyError,ValueError,TypeError):
            raise Problem(503,"Не удалось подтвердить актуальные права") from None
        s.run("UPDATE principals SET groups_json=?,active=?,checked=?,account_type=?,iam_uuid=? WHERE id=?",
              (pack(groups),int(user["is_active"]),epoch(),current_type,user.get("uuid",""),person))
        if managed and iam.MEMBER in groups and user["is_active"] and not s.one(
                "SELECT 1 FROM participant_accounts WHERE account=?", (person,)):
            from .participants import claim
            claim(s, person)
        row=s.one("SELECT * FROM principals WHERE id=?",(person,))
    require(row["active"],"Доступ отозван",403)
    if managed:
        # Delivery jobs and Telegram also use this function without going through
        # actor(). Ownership of an old record alone cannot keep delivery enabled.
        grants = set(json.loads(row["groups_json"]))
        if iam.WAITING in grants:
            require(allow_pending, "Ожидается привязка учётной записи", 403)
        else:
            require(iam.MEMBER in grants or iam.ADMIN in grants, "Доступ к порталу отозван", 403)
    return row


def reset_binding(revision):
    return f"signature-reset:{revision}:{epoch()+300}"


def session(s,person,channel="web",binding=""):
    token=secrets.token_urlsafe(40)
    s.run("INSERT INTO sessions VALUES(?,?,?,?,?)",(credential_digest("session",token),person,epoch()+43200,channel,binding))
    return token


def job_actor(s, body, op):
    token_id = body.get("token_id")
    row = fresh_person(s, body["actor"], True, service=bool(token_id))
    scope = None
    if token_id:
        token = s.one("SELECT scopes FROM tokens WHERE owner=? AND id=?", (row["id"], token_id))
        require(token, "Ключ задания отозван", 403)
        scope = json.loads(token["scopes"])
    who = from_row(row, "worker", scope)
    who.operation(op)
    return who


def actor(s,request,force=False):
    auth=request.headers.get("authorization","")
    if auth:
        token=auth.removeprefix("Bearer ")
        require(token!=auth,"Используйте Bearer",401)
        entry=s.one("SELECT * FROM tokens WHERE digest=?",(credential_digest("api",token),))
        require(entry,"Недействительный ключ API",401)
        a=from_row(fresh_person(s,entry["owner"],force,service=True),"api",{**json.loads(entry["scopes"]),"token_id":entry["id"]})
    else:
        mini_value=request.headers.get("x-mini-session","")
        key_value=mini_value or request.cookies.get("portal_session","")
        entry=s.one("SELECT * FROM sessions WHERE digest=? AND expires>?",(credential_digest("session",key_value),epoch()))
        require(entry,"Войдите в портал",401)
        require(not mini_value or entry["channel"]=="mini","Некорректный тип сессии",401)
        expected = request.headers.get("x-portal-actor")
        if expected:
            require(expected == entry["principal"], "Аккаунт сменился в другой вкладке", 409)
        row=fresh_person(s,entry["principal"],force)
        if entry["channel"]=="mini":
            require(row["telegram_id"] and row["telegram_id"]==entry["binding"],"Привязка отозвана",403)
        a=from_row(row,entry["channel"])
    require_access(a)
    return a


def require_access(a):
    require(a.organizer or a.stock or a.key_manager or a.roster_reader or a.finance or a.integrations or iam.is_admin(a)
            or ((iam.managed() or demo()) and iam.MEMBER in a.groups), "Нет доступа к порталу",403)


def telegram_actor(s,tgid,force=True):
    row=s.one("SELECT id FROM principals WHERE telegram_id=?",(str(tgid),))
    require(row,"Сначала привяжите Telegram в портале",403)
    return from_row(fresh_person(s,row["id"],force),"telegram")


def mini_user(s,data):
    parts=parse_qsl(data,keep_blank_values=True,max_num_fields=32)
    values=dict(parts)
    require(len(values)==len(parts),"Повтор полей initData",403)
    supplied=values.pop("hash","")
    token=secret("BOT_TOKEN")
    require(token,"Telegram не настроен",503)
    signing=hmac.digest(b"WebAppData",token.encode(),"sha256")
    check="\n".join(f"{k}={v}" for k,v in sorted(values.items()))
    try:
        age=epoch()-int(values["auth_date"])
        person=json.loads(values["user"])["id"]
        require(0<=age<=300 and hmac.compare_digest(supplied,hmac.new(signing,check.encode(),"sha256").hexdigest()),
                "Недействительные данные Mini App",403)
    except (ValueError,KeyError,TypeError):
        raise Problem(403,"Некорректные данные Mini App") from None
    a=telegram_actor(s,person)
    return session(s,a.id,"mini",str(person))
