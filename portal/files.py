import hashlib
import io
import re
from pathlib import Path
from PIL import Image, UnidentifiedImageError
from .access import readable, present
from .config import cfg
from .db import require, Problem, uid
from .fields import short


def check_type(filename,data):
    suffix=Path(filename).suffix.lower()
    if data.startswith(b"%PDF-") and suffix==".pdf" and b"%%EOF" in data[-2048:]: return "application/pdf"
    if suffix in {".jpg",".jpeg",".png",".webp"}:
        try:
            with Image.open(io.BytesIO(data)) as image:
                require(image.width*image.height<=24000000,"Слишком большое изображение")
                fmt=image.format
                image.verify()
            allowed={".jpg":"JPEG",".jpeg":"JPEG",".png":"PNG",".webp":"WEBP"}
            require(fmt==allowed[suffix],"Формат и расширение не совпадают")
            return {"JPEG":"image/jpeg","PNG":"image/png","WEBP":"image/webp"}[fmt]
        except (OSError,ValueError,Image.DecompressionBombError): raise Problem(422,"Нечитаемое изображение") from None
    if suffix==".txt":
        try: data.decode("utf-8")
        except UnicodeError: raise Problem(422,"Текст нужен в UTF-8") from None
        require(b"\x00" not in data,"Некорректный текстовый файл")
        return "text/plain; charset=utf-8"
    raise Problem(422,"Допустимы PDF, JPEG, PNG, WebP и TXT")


def upload(s,a,kind,ident,filename,data):
    from adapters import attachments
    parent=readable(s,a,ident,kind)
    require(a.allows_kind("files"),"Ключу недоступны вложения",403)
    if kind in {"tasks","documents","requests"}:
        from .links import active
        active(s,parent["project"])
        require(parent.get("current",True),"Документ заменён новой версией",409)
    if kind=="requests":
        a.operation("request.edit")
        require(parent["owner"]==a.id and parent["status"] in {"draft","revision","submitted"},"Версия заявки закрыта",403)
    elif kind=="purchases":
        a.operation("purchase.save")
        if parent.get("compensation"):
            package = s.get(parent["compensation"], "compensations")
            require(package["status"] == "draft", "Пакет уже передан на отправку", 409)
    elif kind=="messages":
        require(parent["owner"]==a.id,"Выберите собственное сообщение",403)
        a.operation("message.reply" if parent["as_team"] else "message.send")
        if parent["as_team"]: require(parent["direction"] in a.directions("replies"),"Право ответа отозвано",403)
        root=s.get(parent["project"],"requests")
        ev=s.get(root.get("event",""),"events",False)
        require(not ev or ev["status"]=="confirmed","Обсуждение закрыто",409)
    elif kind=="tasks":
        from .workspace import can_edit_task
        require(can_edit_task(s, a, parent), "Нет права изменять задачу", 403)
    elif kind=="documents": a.action("document.save")
    else: raise Problem(422,"К этой сущности нельзя прикрепить файл")
    require(0<len(data)<=cfg().max_upload_mb*1024**2,"Превышен размер вложения",413)
    filename=short(Path(filename or "file").name,180)
    require(filename and not re.search(r"[\x00-\x1f\x7f]",filename),"Неверное имя файла")
    mime=check_type(filename,data)
    if kind=="purchases": require(mime=="application/pdf" or mime.startswith("image/"),"Для чека нужен PDF или изображение")
    key=hashlib.sha256(data).hexdigest()
    attachments.put(key,data)
    row=s.put("files",dict(parent=ident,parent_kind=kind,storage_key=key,size=len(data),mime=mime),
        owner=a.id,project=parent["project"],directions=parent["directions"],title=filename)
    s.audit(a.id,"file.upload",row["id"],{"parent":ident})
    if kind == "purchases" and parent.get("compensation"):
        s.update(package, files=[*package["files"], row["id"]])
    if kind=="messages":
        updated=s.update(parent,files=[*parent.get("files",[]),row["id"]])
        if (parent["as_team"] and cfg().notifications.messages_to_organizer) or (not parent["as_team"] and cfg().notifications.direction_topics):
            s.enqueue("notice.file" if parent["as_team"] else "topic.file","attachment:"+row["id"],row["id"],{"message":ident})
    elif kind=="requests":
        updated=s.update(parent,files=[*parent.get("files",[]),row["id"]])
        s.snapshot(updated,a.id)
        if updated["status"]=="submitted":
            from .events import announce
            announce(s,updated)
    return present(s,a,row)
