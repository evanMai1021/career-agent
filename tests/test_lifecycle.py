from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
import unittest
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.lifecycle import DEFAULT
from career_agent.workbench.storage import WorkspaceStore


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.clock = datetime(2026,11,24,tzinfo=timezone.utc)

    def browser(self):
        app = create_import_app(port=8142,workspace_enabled=True,workspace_data_dir=self.directory,
                                workspace_chat_mode="fixture",lifecycle_clock=lambda:self.clock)
        return TestClient(app,base_url="http://127.0.0.1:8142",client=("127.0.0.1",1321),
                          headers={"x-careeragent-workspace":"local-workbench"})

    def post(self,c,path,**values):
        response = c.post("/workspace/api/"+path,json=values)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def profile(self,c):
        return self.post(c,"profiles",label="演示档案",operation_id=uuid4().hex,storage_consent=True)["id"]

    def chat(self,c,owner):
        return self.post(c,"free-chat/new",profile_id=owner,operation_id=uuid4().hex)["id"]

    def task(self,c,scope):
        result = self.post(c,"free-chat/local",**scope,operation_id=uuid4().hex,command="创建任务：示例学习")
        return self.post(c,"free-chat/local-confirm",**scope,preview_id=result["id"],confirmed=True)["receipt"]["action_id"]

    def apply(self,c,owner,kind,key,action):
        preview = self.post(c,"retention/preview",profile_id=owner,action=action,items=[{"kind":kind,"item_id":key}])
        return self.post(c,"retention/confirm",profile_id=owner,preview_id=preview["preview_id"],confirmed=True)

    def test_90_180_and_30_day_boundaries_with_pin_and_pending_protection(self):
        with self.browser() as c:
            owner = self.profile(c)
            scope = {"profile_id":owner,"conversation_id":self.chat(c,owner)}
            old_chat,pinned = self.chat(c,owner),self.chat(c,owner)
            pending,completed = self.task(c,scope),self.task(c,scope)
            self.post(c,"task-edit",profile_id=owner,action_id=completed,revision=0,status="completed",
                      title="示例学习",detail="已复盘",operation_id=uuid4().hex,confirmed=True)
            self.post(c,"retention/pin",profile_id=owner,kind="chat",item_id=pinned,pinned=True)
            ninety = (self.clock-timedelta(days=90)).isoformat()
            almost = (self.clock-timedelta(days=179)).isoformat()
            with WorkspaceStore(self.directory).transaction(write=True) as db:
                db.executemany("UPDATE free_conversations SET created=?,updated=? WHERE id=?",
                               [(ninety,ninety,old_chat),(ninety,ninety,pinned)])
                db.execute("UPDATE workspace_actions SET updated=? WHERE id=?",(ninety,pending))
                db.execute("UPDATE task_events SET created=? WHERE action_id=?",(almost,completed))
            self.post(c,"retention/poll",profile_id=owner)
            initial = self.post(c,"retention/view",profile_id=owner)["items"]
            self.assertFalse(any(row["trashed"] for row in initial))
            settings = {**DEFAULT,"chat_days":90,"task_days":180}
            self.post(c,"retention/settings",profile_id=owner,revision=0,confirmed=True,**settings)
            self.post(c,"retention/poll",profile_id=owner)
            rows = {row["item_id"]:row for row in self.post(c,"retention/view",profile_id=owner)["items"]}
            self.assertTrue(rows[old_chat]["trashed"])
            self.assertFalse(any(rows[key]["trashed"] for key in (pending,pinned,completed)))
            self.clock += timedelta(days=1)
            self.post(c,"retention/poll",profile_id=owner)
            self.assertTrue(next(row for row in self.post(c,"retention/view",profile_id=owner)["items"]
                                 if row["item_id"]==completed)["trashed"])
            self.clock += timedelta(days=28)
            self.post(c,"retention/poll",profile_id=owner)
            self.assertIn(old_chat,[row["item_id"] for row in self.post(c,"retention/view",profile_id=owner)["items"]])
            self.clock += timedelta(days=1)
            self.post(c,"retention/poll",profile_id=owner)
            self.assertNotIn(old_chat,[row["item_id"] for row in self.post(c,"retention/view",profile_id=owner)["items"]])

    def test_chat_trash_restore_purge_and_independent_memory(self):
        with self.browser() as c:
            owner = self.profile(c)
            scope = {"profile_id":owner,"conversation_id":self.chat(c,owner)}
            memory = self.post(c,"free-chat/memory-preview",**scope,operation_id=uuid4().hex,
                               change="add",category="goal",text="复习字典")
            self.post(c,"free-chat/memory-confirm",**scope,preview_id=memory["preview_id"],confirmed=True)
            chat = scope["conversation_id"]
            self.apply(c,owner,"chat",chat,"trash")
            response = c.post("/workspace/api/free-chat/view",json=scope)
            self.assertEqual(response.status_code,404)
            self.apply(c,owner,"chat",chat,"restore")
            self.assertTrue(self.post(c,"free-chat/view",**scope)["memories"][0]["source_available"])
            self.apply(c,owner,"chat",chat,"trash")
            self.apply(c,owner,"chat",chat,"purge")
            other = self.chat(c,owner)
            restored = self.post(c,"free-chat/view",profile_id=owner,conversation_id=other)
            self.assertEqual(restored["memories"][0]["text"],"复习字典")
            self.assertFalse(restored["memories"][0]["source_available"])

    def test_popup_claim_snooze_keeps_task_and_survives_service_restart(self):
        with self.browser() as c:
            owner = self.profile(c)
            scope = {"profile_id":owner,"conversation_id":self.chat(c,owner)}
            task = self.task(c,scope)
            with WorkspaceStore(self.directory).transaction(write=True) as db:
                db.execute("UPDATE workspace_actions SET updated=? WHERE id=?",((self.clock-timedelta(days=91)).isoformat(),task))
            self.post(c,"retention/settings",profile_id=owner,revision=0,confirmed=True,
                      **{**DEFAULT,"popup":True,"repeat_limit":2})
            popup = self.post(c,"retention/poll",profile_id=owner,claim_popup=True)["popup"]
            self.assertEqual((popup["task_id"],popup["deliveries"]),(task,1))
            other_tab = self.post(c,"retention/poll",profile_id=owner,claim_popup=True)
            self.assertIsNone(other_tab["popup"])
            self.assertEqual(other_tab["count"],1)
            self.post(c,"retention/reminder",profile_id=owner,reminder_id=popup["id"],action="snooze",days=1,
                      operation_id=uuid4().hex)
        with self.browser() as c:
            self.assertEqual(self.post(c,"retention/poll",profile_id=owner,claim_popup=True)["count"],0)
            self.clock += timedelta(days=1)
            result = self.post(c,"retention/poll",profile_id=owner,claim_popup=True)
            self.assertEqual(result["popup"]["deliveries"],2)
            self.clock += timedelta(days=30)
            result = self.post(c,"retention/poll",profile_id=owner,claim_popup=True)
            self.assertIsNone(result["popup"])
            self.assertEqual(result["count"],1)
            self.assertEqual(len(self.post(c,"actions",profile_id=owner)["actions"]),1)

    def test_purging_source_chat_removes_attachment_but_preserves_saved_document(self):
        with self.browser() as c:
            owner = self.profile(c)
            chat = self.chat(c,owner)
            scope = {"profile_id":owner,"conversation_id":chat}
            file = c.post("/workspace/api/free-chat/attachment",content=b"Python practice notes.",headers={
                "content-type":"application/octet-stream","x-profile-id":owner,"x-conversation-id":chat,
                "x-operation-id":uuid4().hex,"x-attachment-name":quote("笔记.txt"),"x-attachment-consent":"true",
            })
            self.assertEqual(file.status_code,200,file.text)
            attachment = file.json()["id"]
            draft = self.post(c,"free-chat/attachment-document",**scope,kind="resume",title="练习记录",
                operation_id=uuid4().hex,selections=[{**scope,"attachment_id":attachment,"page":1,"revision":0}])
            saved = self.post(c,"free-chat/local-confirm",**scope,preview_id=draft["id"],confirmed=True)
            self.apply(c,owner,"chat",chat,"trash")
            self.apply(c,owner,"chat",chat,"purge")
            result = self.post(c,"document",profile_id=owner,document_id=saved["receipt"]["document_id"])
            self.assertEqual(result["versions"][0]["body"]["text"],"Python practice notes.")
            with WorkspaceStore(self.directory).transaction() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM free_attachments").fetchone()[0],0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM free_attachment_pages").fetchone()[0],0)
