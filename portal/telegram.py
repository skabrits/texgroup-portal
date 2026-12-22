import json
from .access import readable, from_row
from .commands import execute
from .config import base_url, cfg, demo, enabled
from .db import require, pack, uid, epoch, Problem
from .identity import telegram_actor, fresh_person, challenge, take


def routes_for(a):
    if not a.human:
        return set()
    tg=cfg().telegram
    result={str(chat) for d,chat in tg.routes.items() if d in a.directions()}
    if not all(a.group_allows(k) for k in ("requests","messages","files")):
        result.clear()
    if a.team and a.group_allows("requests") and tg.queue_chat: result.add(str(tg.queue_chat))
    if tg.finance_chat and a.finance and all(a.group_allows(kind) for kind in ("purchases", "compensations", "files")):
        result.add(str(tg.finance_chat))
    return result


def chat_title(chat):
    config = cfg()
    if chat == str(config.telegram.queue_chat):
        return "Очередь заявок"
    if chat == str(config.telegram.finance_chat):
        return "Закупки и компенсации"
    return " · ".join(config.directions[d].name for d, value in config.telegram.routes.items()
                      if str(value) == chat)


def chat_options(actor):
    if not (enabled("TELEGRAM_ENABLED") or demo()) or actor.channel not in ("web", "mini"):
        return []
    if not actor.telegram_id or not actor.human:
        return []
    return [{"id": chat, "title": chat_title(chat)} for chat in sorted(routes_for(actor))]


def invitations(s, actor, tgid, update):
    chats = sorted(routes_for(actor))
    for chat in chats:
        s.enqueue("member.invite", f"invite:{update}:{chat}", actor.id, {"chat": chat, "tgid": tgid})
    return len(chats)


def managed_chats():
    tg=cfg().telegram
    return {str(chat) for chat in (*tg.routes.values(), tg.queue_chat, tg.finance_chat) if chat}


def revoke_membership(s,tgid,person):
    for chat in managed_chats():
        s.enqueue("member.remove","kick:"+uid(),person,{"chat":chat,"tgid":str(tgid)})


def response(s,target,chat,text,buttons=None,tag="reply"):
    data={"chat_id":chat,"text":text[:3900]}
    if buttons: data["reply_markup"]={"inline_keyboard":buttons}
    s.enqueue("tg.raw",tag+":"+uid(),target,{"method":"sendMessage","args":data})


def dm_menu(s,a,chat,section=""):
    require(str(chat)==a.telegram_id,"Откройте личный чат бота",403)
    url=base_url()+("/?section="+section if section else "/")
    if demo() and not url.startswith("https:"):
        response(s,a.id,chat,"Демонстрационный портал: "+url)
    else: response(s,a.id,chat,"Личный кабинет техгруппы",[[{"text":"Открыть портал","web_app":{"url":url}}]])


def process(s,update):
    update_id=update.get("update_id")
    require(type(update_id) is int,"Нет номера обновления")
    key=str(update_id)
    if s.one("SELECT result FROM receipts WHERE domain='telegram' AND reference=?",(key,)):
        return {"duplicate":True}
    # Denials are consumed, without running any part of the denied business transaction.
    s.run("SAVEPOINT incoming_telegram")
    try:
        result=dispatch(s,update)
        s.run("RELEASE SAVEPOINT incoming_telegram")
    except Problem as exc:
        s.run("ROLLBACK TO SAVEPOINT incoming_telegram")
        s.run("RELEASE SAVEPOINT incoming_telegram")
        if exc.status>=500: raise
        result={"accepted":False,"reason":exc.message}
        msg = update.get("message") or {}
        chat = msg.get("chat", {})
        if chat.get("type") == "private" and chat.get("id") == msg.get("from", {}).get("id"):
            response(s, "", str(chat["id"]), exc.message)
        callback=update.get("callback_query")
        if callback:
            s.enqueue("tg.raw","ack:"+key,"",{"method":"answerCallbackQuery","args":{
                "callback_query_id":callback["id"],"text":exc.message[:150],"show_alert":True}})
    s.run("INSERT INTO receipts VALUES('telegram',?,?)",(key,pack(result)))
    return result


def dispatch(s,u):
    tg=cfg().telegram
    membership = u.get("chat_member") or u.get("chat_join_request")
    if membership and str(membership["chat"]["id"]) not in managed_chats():
        return {"ignored": True, "accepted": False}
    if req:=u.get("chat_join_request"):
        tgid=str(req["from"]["id"]); chat=str(req["chat"]["id"])
        try: allowed=chat in routes_for(telegram_actor(s,tgid))
        except Problem as exc:
            if exc.status>=500: raise
            allowed=False
        s.enqueue("member.join","join:"+str(u["update_id"]),"",{"chat":chat,"tgid":tgid,"allow":allowed})
        return {"accepted":allowed}
    if event:=u.get("chat_member"):
        member=event["new_chat_member"]; tgid=str(member["user"]["id"]); chat=str(event["chat"]["id"])
        if member["status"]=="member":
            try: allowed=chat in routes_for(telegram_actor(s,tgid))
            except Problem as exc:
                if exc.status>=500: raise
                allowed=False
            if not allowed: s.enqueue("member.remove","unexpected:"+str(u["update_id"]),"",{"chat":chat,"tgid":tgid})
        return {"accepted":True}
    cb=u.get("callback_query")
    msg=(cb or {}).get("message") or u.get("message",{})
    if not msg: return {"ignored":True}
    user=(cb or msg).get("from") or {}
    tgid=str(user.get("id",""))
    chat=str(msg["chat"]["id"])
    private=msg["chat"].get("type")=="private" and chat==tgid
    text=msg.get("text") or msg.get("caption") or ""
    if cb and cb.get("data","").startswith("link|"):
        require(private,"Подтвердите в личном чате",403)
        token=cb["data"].split("|",1)[1]
        info=take(s,"tg-confirm",token)
        require(info["tgid"]==tgid,"Несовпадение владельца",403)
        row=fresh_person(s,info["person"],True)
        linked = from_row(row)
        linked.operation("telegram.link")
        require(not row["telegram_id"] or row["telegram_id"]==tgid,"Сначала отвяжите прежний аккаунт",409)
        old=s.one("SELECT id FROM principals WHERE telegram_id=?",(tgid,))
        require(not old or old["id"]==row["id"],"Telegram уже привязан",409)
        s.run("UPDATE principals SET telegram_id=? WHERE id=?",(tgid,row["id"]))
        s.audit(row["id"],"telegram.confirm",row["id"])
        s.enqueue("tg.raw", "ack:"+str(u["update_id"]), row["id"], {
            "method":"answerCallbackQuery", "args":{"callback_query_id":cb["id"], "text":"Telegram привязан"}
        })
        text = "Telegram привязан. Здесь будут уведомления и сообщения по мероприятиям."
        if routes_for(linked):
            text += " Ссылки на группы есть в профиле и по команде /join."
        response(s, row["id"], chat, text)
        invitations(s, linked, tgid, u["update_id"])
        return {"accepted":True}
    if private and text.startswith("/start "):
        parts = text.split(maxsplit=1)
        require(len(parts) == 2, "Используйте ссылку из профиля портала")
        info=take(s,"telegram",parts[1])
        row=fresh_person(s,info["person"],True)
        token=challenge(s,"tg-confirm",{"person":row["id"],"tgid":tgid},180)
        response(s,row["id"],chat,"Привязать профиль "+row["name"]+"?",[[{"text":"Подтвердить","callback_data":"link|"+token}]])
        return {"accepted":True}
    if private and text.strip() in ("/start", "/join") and not s.one(
        "SELECT id FROM principals WHERE telegram_id=?", (tgid,)
    ):
        response(s, "", chat, "Войдите в TeXgroup в браузере. В профиле выберите «Привязать Telegram» "
                 "и подтвердите привязку здесь.\n" + base_url() + "/")
        return {"accepted": True, "linked": False}
    if not cb and not (text or msg.get("photo") or msg.get("document")):
        return {"ignored": True}
    if not cb and not text.startswith("/") and not msg.get("reply_to_message") and not private:
        return {"ignored":True}
    a=telegram_actor(s,tgid)
    if cb:
        parts=cb.get("data","").split("|")
        require(len(parts)==3 and parts[0] in {"approve","revise","reject","clarify"},"Неизвестная кнопка")
        require(private or chat==str(tg.queue_chat) and int(msg.get("message_thread_id",0))==tg.queue_thread,"Неверный маршрут кнопки",403)
        require(parts[2].isascii() and parts[2].isdigit(),"Некорректная версия")
        if parts[0]!="approve":
            r=readable(s,a,parts[1],"requests")
            a.operation("request.decide")
            require(a.trusted and set(r["directions"])<=a.directions("decisions", "request."+parts[0]) and r["version"]==int(parts[2]),"Нет прав или устарела версия",403)
            s.enqueue("tg.raw", "ack:"+str(u["update_id"]), a.id, {
                "method":"answerCallbackQuery", "args":{"callback_query_id":cb["id"], "text":"Укажите причину в личном чате"}
            })
            response(s,a.id,tgid,"Укажите причину в команде /"+parts[0]+" "+parts[1]+" "+parts[2]+" текст")
            return {"accepted":True}
        row=execute(s,a,"request.decide",{"id":parts[1],"version":int(parts[2]),"decision":"approve"})
        s.enqueue("tg.raw","ack:"+str(u["update_id"]),row["id"],{"method":"answerCallbackQuery","args":{"callback_query_id":cb["id"],"text":"Утверждено"}})
        return {"accepted":True}
    command,*args=text.strip().split(maxsplit=3) if text.strip() else [""]
    command=command.split("@")[0]
    if command in {"/approve","/revise","/reject","/clarify"}:
        require(private or chat==str(tg.queue_chat),"Неверный маршрут команды",403)
        require(len(args)>=2 and args[1].isascii() and args[1].isdigit(),"Укажите ID заявки и версию")
        row=execute(s,a,"request.decide",{"id":args[0],"version":int(args[1]),"decision":command[1:],"reason":args[2] if len(args)>2 else ""})
        return {"accepted":True}
    if command=="/join" and private:
        count = invitations(s, a, tgid, u["update_id"])
        if not count:
            response(s, a.id, chat, "Для вашего профиля включена личная переписка с ботом. Вступать в группы не требуется.")
        return {"accepted": True, "chats": count}
    if command=="/queue" and private:
        require(a.team,"Нет доступа к очереди",403)
        s.enqueue("dm.queue","dmqueue:"+str(u["update_id"]),a.id,{"chat":chat})
        return {"accepted":True}
    if command=="/reply":
        require(private and len(args)==3,"В личном чате: /reply ID направление текст")
        execute(s,a,"message.reply",{"id":args[0],"direction":args[1],"text":args[2]})
        return {"accepted":True}
    reply=msg.get("reply_to_message") or {}
    mapping=s.one("SELECT * FROM bot_messages WHERE chat=? AND message=?",(chat,str(reply.get("message_id",""))))
    thread = msg.get("message_thread_id")
    if private and thread and not text.startswith("/") and (text.strip() or msg.get("document") or msg.get("photo")):
        current = s.one("""SELECT project AS target, direction FROM telegram_private_topics
                           WHERE chat=? AND thread=? AND person=?""", (chat, str(thread), a.id))
        if current:
            require(not mapping or (mapping["target"], mapping["direction"]) ==
                    (current["target"], current["direction"]), "Сообщение из другой темы", 403)
            mapping = current
    if mapping and mapping["direction"]:
        r=s.get(mapping["target"],"requests")
        d=mapping["direction"]
        if not private:
            require(chat == str(tg.routes.get(d)) and chat in routes_for(a), "Доступ к чату изменился", 403)
            path=s.one("SELECT * FROM topic_map WHERE chat=? AND thread=?",(chat,str(msg.get("message_thread_id",0))))
            require(path and path["project"]==r["id"] and path["direction"]==d,"Переписка привязана к другой теме",403)
        file=msg.get("document") or (msg.get("photo") or [{}])[-1]
        require(text.strip() or file.get("file_id"), "Нужен текст, документ или фотография")
        row=execute(s,a,"message.send",{"id":r["id"],"direction":d,"text":text or ("Вложение" if file else "")})
        if file.get("file_id"):
            s.enqueue("tg.download","tgfile:"+str(u["update_id"]),row["id"],{"file":file["file_id"],
                "filename":file.get("file_name","photo.jpg"),"actor":a.id,"tgid":tgid})
        return {"accepted":True}
    sections={"/catalog":"equipment","/book":"bookings","/issue":"bookings","/return":"bookings","/consent":"bookings","/calendar":"calendar",
        "/request":"requests","/requests":"requests","/tasks":"tasks","/purchase":"purchases","/receipt":"purchases","/compensation":"compensations","/messages":"messages","/docs":"documents"}
    if private: dm_menu(s,a,chat,sections.get(command,""))
    return {"accepted":True}
