from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app


class StudyPlanTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def browser(self):
        app = create_import_app(port=8141,workspace_enabled=True,workspace_data_dir=self.directory)
        return TestClient(app,base_url="http://127.0.0.1:8141",client=("127.0.0.1",1212),
                          headers={"x-careeragent-workspace":"local-workbench"})

    def post(self, client, endpoint, **payload):
        response = client.post("/workspace/api/"+endpoint,json=payload)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def profile(self, client):
        return self.post(client,"profiles",label="演示档案",storage_consent=True,operation_id=uuid4().hex)["id"]

    def draft(self, client, owner):
        return self.post(client,"study/generate",profile_id=owner,goal="Python 字典",level="beginner",
                         minutes=60,first_day="2026-11-24",at="19:30")["body"]

    def preview(self, client, owner, body, **revision):
        return self.post(client,"study/preview",profile_id=owner,body=body,operation_id=uuid4().hex,**revision)

    def confirm(self, client, owner, preview):
        return self.post(client,"study/confirm",profile_id=owner,preview_id=preview["preview_id"],confirmed=True)

    def test_versions_conflicts_and_scope(self):
        with self.browser() as c:
            owner,other = self.profile(c),self.profile(c)
            body = self.draft(c,owner)
            originally = body["tasks"][0]["title"]
            body["tasks"][1]["day"] = body["tasks"][0]["day"]
            preview = self.preview(c,owner,body)
            self.assertTrue(preview["conflicts"])
            self.assertEqual(self.post(c,"study/list", profile_id=owner)["plans"],[])
            refused = c.post("/workspace/api/study/confirm",
                             json={"profile_id":other,"preview_id":preview["preview_id"],"confirmed":True})
            self.assertEqual(refused.status_code,404)
            added = self.confirm(c,owner,preview)
            self.assertEqual(added,self.confirm(c,owner,preview))
            self.assertEqual(len(self.post(c,"actions",profile_id=owner)["actions"]),3)
            target = {"profile_id":owner,"plan_id":added["plan_id"]}
            original = self.post(c,"study/view",**target)
            self.assertIsNone(original["progress"][0]["actual_ms"])
            body["tasks"][0]["title"]="改后的练习"
            stale = self.preview(c,owner,body,plan_id=added["plan_id"],revision=1)
            fresh = self.preview(c,owner,body,plan_id=added["plan_id"],revision=1)
            self.assertEqual(self.confirm(c,owner,fresh)["revision"],2)
            response = c.post("/workspace/api/study/confirm",
                              json={"profile_id":owner,"preview_id":stale["preview_id"],"confirmed":True})
            self.assertEqual(response.status_code,409)
            self.assertEqual(self.post(c,"study/history",**target,revision=1)["body"]["tasks"][0]["title"],originally)
        with self.browser() as c:
            restored = self.post(c,"study/view",**target)
            self.assertEqual(restored["body"]["tasks"][0]["title"],"改后的练习")
            self.assertEqual(len(self.post(c,"actions",profile_id=owner)["actions"]),3)

    def test_task_timer_evidence_and_adaptive_suggestion(self):
        timestamp = [1_700_000_000_000]
        with patch("career_agent.workbench.timing.utc_ms",side_effect=lambda:timestamp[0]), self.browser() as c:
            owner = self.profile(c)
            draft = self.draft(c,owner)
            saved = self.confirm(c,owner,self.preview(c,owner,draft))
            target = {"profile_id":owner,"plan_id":saved["plan_id"]}
            def timer(action,**fields):
                return self.post(c,"study/timer",**target,slot=0,action=action,operation_id=uuid4().hex,**fields)["timer"]
            started = timer("start")
            timestamp[0] += 15 * 60_000
            paused = timer("pause",timer_id=started["id"],timer_revision=0)
            timestamp[0] += 120_000
            timer("stop",timer_id=paused["id"],timer_revision=1)
            log = dict(target,slot=0,operation_id=uuid4().hex,origin="external",note="附加的一次独立练习。",
                       minutes=45,progress="done",confirmed=True)
            first = self.post(c,"study/log",**log)
            self.assertEqual(first,self.post(c,"study/log",**log))
            current = self.post(c,"study/view",**target)
            self.assertEqual(current["progress"][0]["actual_ms"],60*60_000)
            self.assertEqual((current["progress"][0]["status"],len(current["progress"][0]["logs"])),("completed",1))
            suggestion = self.post(c,"study/adjust",**target,revision=1,first_day="2026-11-28",at="20:10")["body"]
            self.assertEqual(suggestion["tasks"][0],draft["tasks"][0])
            self.assertEqual(suggestion["tasks"][1]["day"],"2026-11-28")
            self.assertGreater(suggestion["tasks"][1]["low"],draft["tasks"][1]["low"])
            self.assertEqual(self.post(c,"study/view",**target)["revision"],1)
            free = self.post(c,"free-chat/new",profile_id=owner,operation_id=uuid4().hex)
            chat = {"profile_id":owner,"conversation_id":free["id"]}
            title = draft["tasks"][1]["title"]
            receipt = self.post(c,"free-chat/local",**chat,operation_id=uuid4().hex,
                                command=f"记录学习「{title}」：补记一条进展。")
            self.post(c,"free-chat/local-confirm",**chat,preview_id=receipt["id"],confirmed=True)
            updated = self.post(c,"study/view",**target)
            self.assertEqual(updated["progress"][1]["logs"][0]["origin"],"chat")
            self.assertIsNone(updated["progress"][1]["actual_ms"])

    def test_flexible_task_count_and_append_on_revision(self):
        with self.browser() as c:
            owner = self.profile(c)
            # Single-task plan works.
            single = {
                "goal": "单项集中练习",
                "level": "beginner",
                "minutes": 45,
                "tasks": [{"phase": "练习", "title": "手写装饰器", "detail": "完成日志装饰器", "day": "2026-11-28", "at": "19:30", "low": 20, "high": 40}],
            }
            saved_single = self.confirm(c, owner, self.preview(c, owner, single))
            self.assertEqual(len(self.post(c, "study/view", profile_id=owner, plan_id=saved_single["plan_id"])["body"]["tasks"]), 1)

            # 3-task plan appended to 4 tasks in V2; shrinking to 2 rejected with 422.
            draft = self.draft(c, owner)
            v1 = self.confirm(c, owner, self.preview(c, owner, draft))
            shrunk = {**draft, "tasks": draft["tasks"][:2]}
            shrunk_prev = self.preview(c, owner, shrunk, plan_id=v1["plan_id"], revision=1)
            refused = c.post("/workspace/api/study/confirm",
                             json={"profile_id": owner, "preview_id": shrunk_prev["preview_id"], "confirmed": True})
            self.assertEqual(refused.status_code, 422)

            appended = {
                **draft,
                "tasks": draft["tasks"] + [{"phase": "拓展", "title": "补充字典推导式", "detail": "写两个推导式", "day": "2026-11-27", "at": "19:30", "low": 15, "high": 30}],
            }
            v2 = self.confirm(c, owner, self.preview(c, owner, appended, plan_id=v1["plan_id"], revision=1))
            self.assertEqual(v2["revision"], 2)
            view_v2 = self.post(c, "study/view", profile_id=owner, plan_id=v1["plan_id"])
            self.assertEqual(len(view_v2["progress"]), 4)
            self.post(c, "study/log", profile_id=owner, plan_id=v1["plan_id"], slot=3,
                      operation_id=uuid4().hex, origin="manual", note="完成拓展任务", minutes=20, progress="done", confirmed=True)
            self.assertEqual(self.post(c, "study/view", profile_id=owner, plan_id=v1["plan_id"])["progress"][3]["status"], "completed")
