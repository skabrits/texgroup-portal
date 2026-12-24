import os
from unittest.mock import patch

from portal import agent_tools, iam, workspace
from portal.access import from_row
from portal.config import TaskTemplate, cfg, data_dir
from portal.db import transaction
from tests.test_portal import PortalFixture


class WorkspaceTests(PortalFixture):
    def post(self, role, path, data, status=200):
        response = self.browsers[role].post("/api/v1/" + path, json=data)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_internal_directions_and_revocation(self):
        chief = self.get("chief", "me")
        support = chief["internal_directions"][0]
        self.assertEqual(support["name"], "Техподдержка")
        self.assertNotIn(support["id"], self.get("sound", "me")["task_directions"])
        self.assertNotIn(support["id"], chief["config"]["directions"])
        self.post("sound", "task-directions", dict(support, groups=["group-0"]), 403)
        self.cmd("sound", "task.save", dict(title="Сбой", directions=[support["id"]]), 403)
        updated = self.post("chief", "task-directions", dict(support, groups=["group-0"]))
        self.post("chief", "task-directions", support, 409)
        custom = self.post("chief", "task-directions", {"name":"Мониторинг", "groups":["trusted"]})
        self.post("chief", "task-directions", {"name":"мониторинг","groups":[]}, 409)
        self.assertIn(custom["id"], self.get("sound", "me")["task_directions"])
        self.assertNotIn(custom["id"], self.get("rookie", "me")["task_directions"])
        task = self.cmd("sound", "task.save", dict(title="Сбой", directions=[support["id"], "sound"]))
        path = "tasks/" + task["id"]
        self.assertFalse(self.get("rookie",path)["can_move"])
        self.assertTrue(self.get("sound",path)["can_move"])
        self.post("chief","task-directions",dict(updated,groups=[]))
        for role in ("sound","rookie"):
            self.assertEqual(self.browsers[role].get("/api/v1/"+path).status_code,404)
        self.assertTrue(self.get("chief",path)["can_move"])

    def test_template_cannot_publish_restricted_titles(self):
        project = self.apply_request()["id"]
        self.approve(self.get("chief", "requests/" + project))
        template = TaskTemplate(key="copy", trigger="task.save", title="Копия · {title}", directions=["sound"])
        cfg().task_templates.append(template)
        self.cmd("chief", "task.save", dict(title="Внутренняя", project=project, directions=["internal-support"]))
        self.cmd("chief", "task.save", dict(title="Закрытая", project=project, directions=["sound"],
                                             visibility="groups", visibility_groups=["group-1"]))
        path = "tasks?project=" + project
        self.assertEqual(sum(t["title"].startswith("Копия") for t in self.get("chief", path)), 2)
        self.assertFalse(any(t["title"].startswith("Копия") for t in self.get("sound", path)))

    def test_group_scope_everywhere(self):
        self.cmd("sound", "task.save", dict(title="Пустая", visibility="groups",visibility_groups=[]),422)
        self.cmd("sound", "task.save", dict(title="Лишняя", visibility="groups",visibility_groups=["fake"]),422)
        task = self.cmd("sound", "task.save", dict(title="Невидимый вопрос",directions=["sound"],
                        visibility="groups",visibility_groups=["group-1"]))
        key = task["id"]
        self.assertTrue(self.get("sound","tasks/"+key)["can_move"])
        self.assertTrue(self.get("chief","tasks/"+key)["can_move"])
        attached = self.browsers["sound"].post("/api/v1/files",params={"kind":"tasks","id":key},
                  files={"file":("info.txt",b"internal","text/plain")}).json()
        rookie = self.browsers["rookie"]
        for path in ("tasks/"+key,"records/"+key+"/audit","files/"+attached["id"]+"/download"):
            self.assertEqual(rookie.get("/api/v1/"+path).status_code,404)
        for path in ("tasks","files","changes?after=0&limit=100"):
            data = self.get("rookie",path)
            self.assertNotIn(key, str(data))
            self.assertNotIn(attached["id"], str(data))
        with patch.dict(os.environ, PORTAL_AGENT="1"), transaction() as s:
            who = from_row(s.one("SELECT * FROM principals WHERE id=?", (self.people["rookie"],)))
            self.assertEqual(agent_tools.lookup(s,who,"tasks","Невидимый")["count"], 0)
        task = self.cmd("sound", "task.save", dict(id=key,version=1,assignees=[self.people["rookie"]]))
        self.assertEqual(self.get("rookie","tasks/"+key)["visibility"], "groups")
        self.assertEqual(rookie.get("/api/v1/files/"+attached["id"]+"/download").content, b"internal")
        task = self.cmd("sound", "task.save", dict(id=key,version=task["version"],visibility_groups=["group-0"],assignees=[]))
        self.assertEqual(self.get("rookie","tasks/"+key)["audience_names"], ["Звуковая группа"])
        self.assertEqual(self.browsers["organizer"].get("/api/v1/tasks/"+key).status_code,404)
        self.cmd("sound","task.save",dict(id=key,version=task["version"],status="doing"))
        self.assertEqual(self.get("rookie","tasks/"+key)["visibility_groups"],["group-0"])

    def upload(self, role="chief", raw=b"test", status=200, **params):
        response = self.browsers[role].post("/api/v1/drive/upload",params=params,content=raw,
                        headers={"Content-Type":"application/octet-stream"})
        self.assertEqual(response.status_code,status,response.text)
        return response.json()

    def item(self, key, role="chief"):
        return next(row for row in self.get(role,"drive")["items"] if row["id"] == key)

    def change(self, row, action, role="chief", status=200, **extra):
        return self.post(role,"drive/change",dict(id=row.get("id"),version=row.get("version"),
                         action=action,**extra),status)

    def test_drive_nested_folders_versions_and_links(self):
        root = self.change({},"folder",name="Команда")["id"]
        child = self.change({},"folder",name="Монтаж",parent=root)["id"]
        key = self.upload(name="Схема.html",parent=child,raw=b"<script>test</script>")["id"]
        path = "/api/v1/drive/"+key+"/download/1"
        reader = self.browsers["rookie"]
        self.assertEqual(reader.get(path).status_code,404)
        self.assertEqual(self.get("rookie","drive")["items"],[])
        self.change(self.item(root),"share",readers=["group-0"],editors=["trusted"])
        self.assertFalse(self.item(key,"rookie")["write"])
        self.assertTrue(self.item(key,"sound")["write"])
        result = reader.get(path)
        self.assertEqual(result.content,b"<script>test</script>")
        self.assertIn("attachment",result.headers["content-disposition"])
        self.assertEqual(result.headers["x-content-type-options"],"nosniff")
        self.assertEqual(result.headers["content-type"],"application/octet-stream")
        self.change(self.item(child),"share",readers=["trusted"],editors=[],status=403)
        self.upload("rookie",item=key,version=2,status=403)
        self.upload("sound",item=key,version=2,raw=b"v2")
        self.upload("sound",item=key,version=2,status=409)
        self.assertEqual(len(self.get("sound","drive?item="+key)["history"]),2)
        self.change(self.item(key),"revert",revision=1)
        self.assertEqual(reader.get(path[:-1]+"3").content,result.content)
        self.change(self.item(key),"rename",name="Другая схема.html")
        self.assertEqual(reader.get(path).content,result.content)
        self.change(self.item(key),"move",role="sound",parent="",status=403)
        self.change(self.item(root),"move",parent=child,status=422)
        self.change(self.item(root),"trash")
        self.assertEqual(reader.get(path).status_code,404)
        self.assertNotIn(key,str(self.get("rookie","drive")))
        self.change(self.item(root),"restore")
        self.assertEqual(reader.get(path).status_code,200)
        self.change(self.item(root),"share",readers=[],editors=[])
        self.assertEqual(reader.get(path).status_code,404)
        self.assertEqual(self.browsers["sound"].get(path).status_code,404)
        self.assertEqual(len(list((data_dir()/"drive").iterdir())),2)

    def test_drive_permissions_size_and_paths(self):
        self.upload("organizer",name="a",status=403)
        self.upload(name="../etc",status=422)
        self.upload(name="bad\r\nname",status=422)
        self.upload(name="safe.txt")
        self.upload(name="safe.txt",status=409)
        self.assertEqual(self.get("sound","drive")["items"],[])
        with patch.dict(os.environ, DRIVE_MAX_MB="1"):
            self.upload(name="big",raw=b"x"*(1024*1024+1),status=413)
        self.assertEqual(len(list((data_dir()/"drive").iterdir())),1)
        self.assertEqual(self.browsers["chief"].get("/api/v1/drive",headers={"Authorization":"Bearer fake"}).status_code,401)

    def test_membership_marker_requires_published_group_and_live_identity(self):
        group = {"roles":["tg-team"]}
        policy = {"groups":{"only":group}}
        marker = iam.GROUP_ID+"only"
        self.assertNotIn(marker,iam.human_grants({"desired":policy,"published":{"groups":{}}},["only"]))
        grants = iam.human_grants({"desired":policy,"published":policy},["only"])
        self.assertIn(marker,grants)
        from portal.access import Actor
        user = Actor("abc","Member",grants)
        with patch("portal.workspace.demo", return_value=False), patch("portal.iam.managed",return_value=True):
            self.assertEqual(workspace.member_ids(None,user),{"only"})
            user.groups.remove(marker)
            self.assertEqual(workspace.member_ids(None,user),set())
        limited = {"groups":{"only":dict(group,operations=["drive.read"])}}
        user.groups = iam.human_grants({"desired":limited, "published":limited},["only"])
        self.assertEqual(workspace.drive_permissions(user), ["drive.read"])
