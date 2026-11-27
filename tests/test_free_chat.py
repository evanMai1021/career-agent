import asyncio
import base64
from datetime import datetime, timedelta, timezone
import io
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import quote
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.free_chat import FreeChatStore, FreeSend, qwen_stream
from career_agent.workbench.free_attachments import attachment_capabilities, parse_attachment
from career_agent.workbench.storage import WorkspaceStore


class FreeChatTests(unittest.TestCase):
    headers = {"x-careeragent-workspace": "local-workbench"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name

    def browser(self, mode="fixture", provider=None, timeout=5):
        return TestClient(create_import_app(
            port=8137, workspace_enabled=True, workspace_data_dir=self.directory,
            workspace_chat_mode=mode, free_chat_provider=provider, chat_timeout=timeout,
        ), base_url="http://127.0.0.1:8137", client=("127.0.0.1", 12345))

    def request(self, client, route, **body):
        return client.post("/workspace/api/" + route, headers=self.headers, json=body)

    def chat(self, client, label="验收档案"):
        profile = self.request(client, "profiles", label=label, storage_consent=True,
                               operation_id=uuid4().hex).json()["id"]
        chat = self.request(client, "free-chat/new", profile_id=profile, operation_id=uuid4().hex)
        return {"profile_id": profile, "conversation_id": chat.json()["id"]}

    def event_until(self, client, scope, predicate):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = self.request(client, "free-chat/events", **scope).json()
            if predicate(result):
                return result
            time.sleep(.02)
        self.fail("未获得预期的生成状态")

    def test_incremental_resume_cancel_idempotency_and_isolation(self):
        calls = []

        async def provider(messages):
            calls.append(messages)
            yield "第一段", None
            await asyncio.sleep(3)
            yield "不会在停止后写入", None

        with self.browser(provider=provider) as client:
            a, b = self.chat(client), self.chat(client, "档案B")
            body = {**a, "question": "请解释字典", "operation_id": uuid4().hex}
            sent = self.request(client, "free-chat/send", **body)
            self.assertEqual(sent.status_code, 200)
            self.assertEqual(self.request(client,"free-chat/send",**body).json(),sent.json())
            scope = {**a, **sent.json()}
            first = self.event_until(client, scope, lambda item: bool(item["events"]))
            self.assertEqual(first["status"], "running")
            self.assertEqual(first["events"][0]["content"], "第一段")
            self.assertEqual(self.request(client,"free-chat/events",**scope,after=first["events"][0]["seq"]).json()["events"], [])
            self.assertEqual(self.request(client,"free-chat/stop",**{**scope,"profile_id":b["profile_id"]}).status_code,404)
            self.assertEqual(self.request(client,"free-chat/view",**{**a,"profile_id":b["profile_id"]}).status_code,404)
            self.assertEqual(self.request(client,"free-chat/stop",**scope).json()["status"],"cancelled")
            self.assertEqual(len(calls), 1)
        with self.browser("disabled") as client:
            turn = self.request(client,"free-chat/view",**a).json()["turns"][0]
            self.assertEqual((turn["status"],turn["answer"]),("cancelled","第一段"))
            self.assertEqual(self.request(client,"free-chat/send",**{**a,"question":" 新消息 ","operation_id":uuid4().hex}).status_code,409)

    def test_timeout_failure_and_context_only_contains_completed_turns(self):
        calls = []

        async def provider(messages):
            question = messages[-1]["content"]
            calls.append(messages)
            if question == "慢请求":
                yield "半段", None
                await asyncio.sleep(5)
            elif question == "故障":
                raise RuntimeError("private provider error")
            else:
                yield "完成回答", None

        with self.browser(provider=provider,timeout=.5) as client:
            scope = self.chat(client)
            for question, status in [
                ("第一问","completed"), ("慢请求","timeout"), ("故障","failed"), ("下一问","completed"),
            ]:
                sent = self.request(client,"free-chat/send",**scope,question=question,operation_id=uuid4().hex).json()
                result = self.event_until(client,{**scope,**sent},lambda data:data["status"] not in {"queued","running"})
                self.assertEqual(result["status"],status)
                self.assertIsNone(result["usage"])
            self.assertEqual([item["content"] for item in calls[-1][1:]], ["第一问","完成回答","下一问"])

    def test_v4_migration_and_interrupted_run(self):
        with patch("career_agent.workbench.storage.SCHEMA_VERSION",4):
            old = WorkspaceStore(self.directory)
        with old.transaction(write=True) as db:
            profile = uuid4().hex
            db.execute("INSERT INTO profiles VALUES(?,?,'before-migration')",(profile,"保留的档案"))
        with self.browser() as client:
            profiles = client.get("/workspace/api/profiles",headers=self.headers).json()["profiles"]
            self.assertEqual(profiles[0]["id"],profile)
            scope = self.chat(client)
        self.assertTrue(list(Path(self.directory).glob("workspace.sqlite3.backup-*")))
        store = FreeChatStore(WorkspaceStore(self.directory),"fixture")
        run_id = store.start(FreeSend(**scope,question="崩溃前发送",operation_id=uuid4().hex))["run_id"]
        store.claim(run_id)
        store.append(run_id,"保存的部分回答")
        with self.browser() as client:
            turn = self.request(client,"free-chat/view",**scope).json()["turns"][0]
            self.assertEqual((turn["status"],turn["answer"]),("interrupted","保存的部分回答"))

    def test_qwen_requires_consent_and_stream_handles_usage_only_chunk(self):
        chunks = [
            SimpleNamespace(usage=None, choices=[SimpleNamespace(
                delta=SimpleNamespace(content="流式测试",tool_calls=None,function_call=None,refusal=None),
                finish_reason="stop",
            )]),
            SimpleNamespace(usage=SimpleNamespace(prompt_tokens=12,completion_tokens=4),choices=[]),
        ]

        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self,*args): return None
            async def __aiter__(self):
                for chunk in chunks:
                    yield chunk

        class Client:
            chat = SimpleNamespace(completions=SimpleNamespace())

            def __init__(self,test):
                self.test = test
                self.chat.completions.create = self.create

            async def __aenter__(self): return self
            async def __aexit__(self,*args): return None

            def with_options(self,**options):
                self.test.assertEqual(options["max_retries"],0)
                return self

            async def create(self,**options):
                self.test.assertTrue(options["stream"])
                self.test.assertTrue(options["stream_options"]["include_usage"])
                return Stream()

        with patch("career_agent.agents.qwen_agent.create_qwen_client",return_value=Client(self)) as factory:
            with self.browser("qwen",provider=qwen_stream) as client:
                scope = self.chat(client)
                body = {**scope,"question":"模拟千问输出","operation_id":uuid4().hex}
                self.assertEqual(self.request(client,"free-chat/send",**body).status_code,409)
                factory.assert_not_called()
                sent = self.request(client,"free-chat/send",**body,model_acknowledged=True).json()
                result = self.event_until(client,{**scope,**sent},lambda data:data["status"]=="completed")
                self.assertEqual(result["usage"],{"input_tokens":12,"output_tokens":4})
                self.assertEqual(result["events"][0]["content"],"流式测试")
                factory.assert_called_once_with(asynchronous=True)

    def local(self, client, scope, text, operation_id=None):
        result = self.request(client,"free-chat/local",**scope,command=text,operation_id=operation_id or uuid4().hex)
        self.assertEqual(result.status_code,200,result.text)
        return result.json()["id"]

    def confirm(self, client, scope, id, **flags):
        return self.request(client,"free-chat/local-confirm",**scope,preview_id=id,**(flags or {"confirmed":True}))

    def test_local_tools_use_existing_history_timer_and_workbench_records(self):
        async def provider(messages):
            yield "单独的历史关键词",None

        with self.browser(provider=provider) as client:
            scope = self.chat(client)
            body = self.request(client,"free-chat/send",**scope,question="请解释字典",operation_id=uuid4().hex).json()
            self.event_until(client,{**scope,**body},lambda result:result["status"]=="completed")
            history = self.local(client,scope,"查找历史：单独的历史关键词")
            token = uuid4().hex
            timer = self.local(client,scope,"开始番茄钟",token)
            self.assertEqual(self.local(client,scope,"开始番茄钟",token),timer)
            pause = self.local(client,scope,"暂停计时")
            existing_timer = self.request(client,"timers",profile_id=scope["profile_id"]).json()["active"]
            self.assertEqual(existing_timer["status"],"paused")
            task = self.local(client,scope,"请帮我创建任务：复习字典；练习添加和更新一条记录。")
            self.assertEqual(self.request(client,"actions",profile_id=scope["profile_id"]).json()["actions"],[])
            self.assertEqual(self.confirm(client,scope,task,confirmed=False).status_code,422)
            receipt = self.confirm(client,scope,task).json()
            self.assertEqual(self.confirm(client,scope,task).json(),receipt)
            actions = self.request(client,"actions",profile_id=scope["profile_id"]).json()["actions"]
            self.assertEqual([a["action_id"] for a in actions],[receipt["receipt"]["action_id"]])
            edit = self.local(client,scope,"将任务「复习字典」改为「复习 Python 字典」")
            self.assertEqual(self.confirm(client,scope,edit).status_code,200)
            self.local(client,scope,"查看任务")
            records = self.request(client,"free-chat/view",**scope).json()["operations"]
            self.assertEqual(next(row for row in records if row["id"]==history)["display"]["items"][0]["conversation_id"],scope["conversation_id"])
            self.assertEqual(next(row for row in records if row["id"]==pause)["receipt"]["timer_id"],existing_timer["id"])
        with self.browser("disabled") as client:
            reopened = self.request(client,"free-chat/view",**scope).json()["operations"]
            self.assertEqual(len(reopened),len(records))
            active_timer = self.request(client,"timers",profile_id=scope["profile_id"]).json()["active"]
            self.assertEqual((active_timer["id"],active_timer["status"]),(existing_timer["id"],"paused"))
            self.local(client,scope,"查看资料")

    def test_document_and_job_previews_are_owner_bound_and_reject_stale_or_cancelled(self):
        with self.browser("disabled") as client:
            scope = self.chat(client)
            other = self.chat(client,"档案 B")
            doc = self.local(client,scope,"保存岗位：Python 应用岗\n维护应用并编写测试。")
            self.assertEqual(self.request(client,"jobs",profile_id=scope["profile_id"]).json()["jobs"],[])
            self.assertEqual(self.confirm(client,other,doc).status_code,404)
            result = self.confirm(client,scope,doc).json()["receipt"]
            self.assertEqual((result["number"],result["analysis_ready"]),(1,False))
            command = "将「Python 应用岗」投递状态改为「已投递」"
            cancelled = self.local(client,scope,command)
            self.assertEqual(self.request(client,"free-chat/local-cancel",**scope,preview_id=cancelled).json()["status"],"cancelled")
            self.assertEqual(self.confirm(client,scope,cancelled).status_code,409)
            stale = self.local(client,scope,command)
            latest = self.local(client,scope,"将「Python 应用岗」投递状态改为「面试」")
            self.assertEqual(self.confirm(client,scope,latest).status_code,200)
            self.assertEqual(self.confirm(client,scope,stale).status_code,409)
            expired = self.local(client,scope,command)
            with WorkspaceStore(self.directory).transaction(write=True) as db:
                timestamp = (datetime.now(timezone.utc)-timedelta(minutes=16)).isoformat()
                db.execute("UPDATE free_operations SET created=? WHERE id=?",(timestamp,expired))
            self.assertEqual(self.confirm(client,scope,expired).status_code,409)
            jobs = self.request(client,"jobs",profile_id=scope["profile_id"]).json()["jobs"]
            self.assertEqual(jobs[0]["state"]["application_status"],"面试")

    def test_confirmation_rolls_back_business_write_when_receipt_fails(self):
        with self.browser("disabled") as client:
            scope = self.chat(client)
            id = self.local(client,scope,"创建任务：完整事务检查")
            with patch("career_agent.workbench.tracking.task_event", side_effect=sqlite3.OperationalError()):
                self.assertEqual(self.confirm(client,scope,id).status_code,503)
            self.assertEqual(self.request(client,"actions",profile_id=scope["profile_id"]).json()["actions"],[])
            result = self.confirm(client,scope,id)
            self.assertEqual(result.status_code,200)
            self.assertEqual(len(self.request(client,"actions",profile_id=scope["profile_id"]).json()["actions"]),1)

    def send_turn(self,client,scope,**fields):
        response = self.request(client,"free-chat/send",**scope,operation_id=uuid4().hex,**fields)
        self.assertEqual(response.status_code,200,response.text)
        return self.event_until(client,{**scope,**response.json()},lambda item:item["status"]=="completed")

    def test_memory_requires_confirmation_and_respects_scope_changes(self):
        prompts = []
        async def provider(messages):
            prompts.append(messages)
            yield "\n".join(message["content"] for message in messages[1:]),None
        with self.browser(provider=provider) as client:
            home, other = self.chat(client), self.chat(client,"档案 B")
            def preview(**fields):
                result = self.request(client,"free-chat/memory-preview",**home,operation_id=uuid4().hex,**fields)
                self.assertEqual(result.status_code,200,result.text)
                return result.json()["preview_id"]
            def confirm(id, scope=home):
                return self.request(client,"free-chat/memory-confirm",**scope,preview_id=id,confirmed=True)
            draft = preview(change="add",category="goal",text="用案例练习数据验证")
            self.send_turn(client,home,question="未确认时提问")
            self.assertNotIn("用案例练习数据验证",str(prompts[-1]))
            self.assertEqual(confirm(draft,other).status_code,404)
            saved = confirm(draft).json()
            self.assertEqual(confirm(draft).json(),saved)
            conversation = self.request(client,"free-chat/new",profile_id=home["profile_id"],operation_id=uuid4().hex)
            alternate = {**home,"conversation_id":conversation.json()["id"]}
            self.send_turn(client,alternate,question="新会话提问")
            self.assertIn("用案例练习数据验证",str(prompts[-1]))
            self.send_turn(client,alternate,question="单次略过记忆",use_memories=False)
            self.assertNotIn("用案例练习数据验证",str(prompts[-1]))
            self.send_turn(client,other,question="其他档案的问题")
            self.assertNotIn("用案例练习数据验证",str(prompts[-1]))
            edit = preview(change="edit",category="preference",text="偏好短小案例",memory_id=saved["memory_id"],revision=0)
            self.assertEqual(confirm(edit).status_code,200)
            self.send_turn(client,alternate,question="读取编辑后记忆")
            self.assertIn("偏好短小案例",str(prompts[-1]))
            self.assertNotIn("用案例练习数据验证",str(prompts[-1]))
            revoke = preview(change="revoke",memory_id=saved["memory_id"],revision=1)
            self.assertEqual(confirm(revoke).status_code,200)
            self.send_turn(client,alternate,question="撤销后提问")
            self.assertNotIn("偏好短小案例",str(prompts[-1]))
        with self.browser("disabled") as client:
            self.assertEqual(self.request(client,"free-chat/view",**alternate).json()["memories"],[])

    def upload_attachment(self,client,scope,name,data,consent="true"):
        return client.post("/workspace/api/free-chat/attachment",content=data,headers={
            **self.headers,"content-type":"application/octet-stream","x-profile-id":scope["profile_id"],
            "x-conversation-id":scope["conversation_id"],"x-attachment-name":quote(name),
            "x-operation-id":uuid4().hex,"x-attachment-consent":consent,
        })

    def test_attachment_review_scope_staleness_and_formal_version(self):
        calls = []
        async def provider(messages):
            calls.append(messages)
            yield "已收到所选内容。",None
        with self.browser(provider=provider) as client:
            chat, other = self.chat(client), self.chat(client,"档案 B")
            data = "文字原件\n参加过虚构项目训练。".encode()
            self.assertEqual(self.upload_attachment(client,chat,"学习记录.md",data,"false").status_code,415)
            uploaded = self.upload_attachment(client,chat,"学习记录.md",data)
            self.assertEqual(uploaded.status_code,200,uploaded.text)
            page = {**chat,"attachment_id":uploaded.json()["id"],"page":1}
            self.assertEqual(self.request(client,"free-chat/attachment-page",**{**page,**other}).status_code,404)
            self.send_turn(client,chat,question="普通聊天")
            self.assertNotIn("虚构项目训练",str(calls[-1]))
            def preview(revision):
                outgoing = self.request(client,"free-chat/attachment-preview",**chat,question="帮我校对",
                                        selections=[{**page,"revision":revision,"image":False}])
                self.assertEqual(outgoing.status_code,200,outgoing.text)
                return outgoing.json()
            old = preview(0)
            edited = self.request(client,"free-chat/attachment-edit",**page,revision=0,text="校对后仅保留 Python 练习。")
            self.assertEqual(edited.json()["revision"],1)
            stale = self.request(client,"free-chat/send",**chat,question="帮我校对",operation_id=uuid4().hex,attachment_preview_id=old["preview_id"])
            self.assertEqual(stale.status_code,409)
            fresh = preview(1)
            self.assertEqual(fresh["pages"][0]["text"],"校对后仅保留 Python 练习。")
            self.send_turn(client,chat,question="帮我校对",attachment_preview_id=fresh["preview_id"])
            self.assertIn("校对后仅保留 Python 练习",calls[-1][-1]["content"][1]["text"])
            reused = self.request(client,"free-chat/send",**chat,question="帮我校对",operation_id=uuid4().hex,attachment_preview_id=fresh["preview_id"])
            self.assertEqual(reused.status_code,409)
            self.send_turn(client,chat,question="附件后发普通消息")
            self.assertNotIn("校对后仅保留 Python 练习",str(calls[-1]))
            doc = self.request(client,"free-chat/attachment-document",**chat,kind="resume",title="虚构简历",
                               operation_id=uuid4().hex,selections=[{**page,"revision":1}]).json()["id"]
            saved = self.confirm(client,chat,doc).json()["receipt"]
            self.assertEqual(saved["number"],1)
        with self.browser("disabled") as client:
            restored = self.request(client,"free-chat/attachment-page",**page).json()
            self.assertIn("虚构项目训练",restored["extracted_text"])
            self.assertEqual(restored["text"],"校对后仅保留 Python 练习。")
            document = self.request(client,"document",profile_id=chat["profile_id"],document_id=saved["document_id"]).json()
            self.assertEqual(document["versions"][0]["body"]["segments"][0]["location"],"学习记录.md · 正文")

    def test_vision_selection_only_resolves_checked_image(self):
        calls = []
        async def provider(messages):
            calls.append(messages)
            yield "替身图像回执",None
        sources = [{"location":"第 1 页","text":"未选正文"},
                   {"location":"第 2 页","text":"","image":base64.b64encode(b"fixture-image").decode()}]
        with self.browser(provider=provider) as client:
            scope = self.chat(client)
            with patch("career_agent.workbench.free_attachments.parse_attachment",return_value={"pages":sources,"warnings":[]}):
                result = self.upload_attachment(client,scope,"混合示例.pdf",b"fixture pdf")
            page = {**scope,"attachment_id":result.json()["id"],"page":2,"revision":0,"image":True}
            preview = self.request(client,"free-chat/attachment-preview",**scope,question="看第二页",selections=[page]).json()
            self.send_turn(client,scope,question="看第二页",attachment_preview_id=preview["preview_id"])
            self.assertNotIn("未选正文",str(calls[-1]))
            self.assertEqual(calls[-1][-1]["content"][-1],{"type":"image_url","image_url":{
                "url":"data:image/jpeg;base64,"+sources[1]["image"]}})

    def test_worker_reads_docx_and_text_pdf_without_image_dependencies(self):
        from docx import Document
        from pypdf import PdfWriter
        from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
        document = Document()
        document.add_paragraph("Practice notes")
        docx = io.BytesIO()
        document.save(docx)
        self.assertIn("Practice notes",parse_attachment(docx.getvalue(),"docx")["pages"][0]["text"])
        writer = PdfWriter()
        page = writer.add_blank_page(595,842)
        name = NameObject
        page[name("/Resources")] = DictionaryObject({name("/Font"):DictionaryObject({name("/F1"):DictionaryObject({
            name("/Type"):name("/Font"),name("/Subtype"):name("/Type1"),name("/BaseFont"):name("/Helvetica")})})})
        contents = DecodedStreamObject()
        contents.set_data(b"BT /F1 12 Tf 72 740 Td (Page text) Tj ET")
        page[name("/Contents")] = contents
        pdf = io.BytesIO()
        writer.write(pdf)
        self.assertIn("Page text",parse_attachment(pdf.getvalue(),"pdf")["pages"][0]["text"])

    @unittest.skipUnless(attachment_capabilities()["scans"],"尚未安装本机图片和扫描件依赖")
    def test_real_local_worker_prepares_photo_and_scanned_pdf(self):
        from PIL import Image
        with Image.new("RGB",(180,210),"white") as image:
            for suffix,format_name in (("png","PNG"),("pdf","PDF")):
                with self.subTest(suffix=suffix):
                    stream = io.BytesIO()
                    image.save(stream,format=format_name)
                    parsed = parse_attachment(stream.getvalue(),suffix)
                    self.assertEqual(len(parsed["pages"]),1)
                    self.assertTrue(base64.b64decode(parsed["pages"][0]["image"]).startswith(b"\xff\xd8"))

    def test_v10_to_v11_migration_with_backup(self):
        with patch("career_agent.workbench.storage.SCHEMA_VERSION", 10):
            old = WorkspaceStore(self.directory)
        with old.transaction(write=True) as db:
            pid = uuid4().hex
            cid = uuid4().hex
            db.execute("INSERT INTO profiles VALUES(?,?,'2026-11-24T00:00:00Z')", (pid, "旧版档案"))
            db.execute("INSERT INTO free_conversations VALUES(?,?,?,?,?)",
                       (cid, pid, "v10会话", "2026-11-24T00:00:00Z", "2026-11-24T00:00:00Z"))
        with self.browser("disabled") as client:
            view = self.request(client, "free-chat/view", profile_id=pid, conversation_id=cid)
            self.assertEqual(view.status_code, 200, view.text)
            self.assertEqual(view.json()["conversation"]["title"], "v10会话")
        self.assertTrue(list(Path(self.directory).glob("workspace.sqlite3.backup-*")))

    def test_show_thinking_stream_and_vision_model_routing(self):
        with self.browser("fixture") as client:
            scope = self.chat(client)
            turn = self.send_turn(client, scope, question="什么是装饰器", show_thinking=True)
            self.assertTrue(any(ev.get("kind") == "reasoning" for ev in turn["events"]))
            viewed = self.request(client, "free-chat/view", **scope).json()["turns"][0]
            self.assertTrue(viewed["show_thinking"])
            self.assertIn("本机思路说明", viewed["reasoning"])

        seen_models = []
        seen_thinking = []
        chunks = [
            SimpleNamespace(usage=None, choices=[SimpleNamespace(
                delta=SimpleNamespace(content=None, reasoning_content="先检查图片结构。", tool_calls=None, function_call=None, refusal=None),
                finish_reason=None,
            )]),
            SimpleNamespace(usage=None, choices=[SimpleNamespace(
                delta=SimpleNamespace(content="已阅读。", reasoning_content=None, tool_calls=None, function_call=None, refusal=None),
                finish_reason="stop",
            )]),
            SimpleNamespace(usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5), choices=[]),
        ]

        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return None
            async def __aiter__(self):
                for c in chunks:
                    yield c

        class Client:
            chat = SimpleNamespace(completions=SimpleNamespace())
            def __init__(self): self.chat.completions.create = self.create
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return None
            def with_options(self, **options): return self
            async def create(self, **options):
                seen_models.append(options["model"])
                seen_thinking.append(options["extra_body"]["enable_thinking"])
                return Stream()

        with patch("career_agent.agents.qwen_agent.create_qwen_client", return_value=Client()):
            with self.browser("qwen", provider=qwen_stream) as client:
                scope = self.chat(client)
                self.send_turn(client, scope, question="带思路提问", model_acknowledged=True, show_thinking=True)
                self.assertEqual(seen_models[-1], "qwen3.8-flash")
                self.assertTrue(seen_thinking[-1])

                img_sources = [{"location": "第 1 页", "text": "", "image": base64.b64encode(b"img-bytes").decode()}]
                with patch("career_agent.workbench.free_attachments.parse_attachment", return_value={"pages": img_sources, "warnings": []}):
                    up = self.upload_attachment(client, scope, "shot.png", b"png-data")
                prev = self.request(client, "free-chat/attachment-preview", **scope, question="看截图",
                                    selections=[{**scope, "attachment_id": up.json()["id"], "page": 1, "revision": 0, "image": True}]).json()
                self.send_turn(client, scope, question="看截图", model_acknowledged=True, show_thinking=True,
                               attachment_preview_id=prev["preview_id"])
                self.assertEqual(seen_models[-1], "qwen3-vl-plus")
                self.assertFalse(seen_thinking[-1])

    def test_research_context_inclusion_and_relaxed_local_commands(self):
        prompts = []
        async def provider(messages):
            prompts.append(messages)
            yield "基于参考资料回答。", None

        with self.browser(provider=provider) as client:
            scope = self.chat(client)
            other = self.chat(client, "隔离档案")
            res_prev = self.request(client, "free-chat/research-preview", **scope, operation_id=uuid4().hex,
                                    kind="search", request="Python 字典").json()
            self.request(client, "free-chat/research-confirm", **scope, preview_id=res_prev["preview_id"], confirmed=True)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                st = self.request(client, "free-chat/research-status", **scope, preview_id=res_prev["preview_id"]).json()
                if st["status"] == "completed":
                    break
                time.sleep(.02)
            # Cross-profile research ID rejected.
            self.assertEqual(self.request(client, "free-chat/send", **other, question="越权",
                                          operation_id=uuid4().hex, research_ids=[res_prev["preview_id"]]).status_code, 404)
            # Included research appears in prompt and turn metadata, but does not leak into next plain turn.
            self.send_turn(client, scope, question="总结来源", research_ids=[res_prev["preview_id"]])
            self.assertIn("Python 官方教程", str(prompts[-1]))
            viewed = self.request(client, "free-chat/view", **scope).json()["turns"][0]
            self.assertEqual(len(viewed["research_refs"]), 1)
            self.send_turn(client, scope, question="后续普通问题")
            self.assertNotIn("Python 官方教程", str(prompts[-1]))

            # Relaxed local commands + resume/stop timer.
            self.local(client, scope, "开始番茄钟")
            self.local(client, scope, "暂停计时")
            self.local(client, scope, "继续计时")
            self.local(client, scope, "结束计时")
            self.assertIsNone(self.request(client, "timers", profile_id=scope["profile_id"]).json()["active"])

            doc_op = self.local(client, scope, "保存岗位：后端研发岗\n负责 Python 服务。")
            self.confirm(client, scope, doc_op)
            job_op = self.local(client, scope, '把 "后端研发岗" 的投递状态更新为 已投递')
            self.confirm(client, scope, job_op)
            jobs = self.request(client, "jobs", profile_id=scope["profile_id"]).json()["jobs"]
            self.assertEqual(jobs[0]["state"]["application_status"], "已投递")

            task_op = self.local(client, scope, "新建任务：练习正则；写出三个示例")
            self.confirm(client, scope, task_op)
            edit_op = self.local(client, scope, '把任务 "练习正则" 改成 "精通正则"')
            self.confirm(client, scope, edit_op)
            actions = self.request(client, "actions", profile_id=scope["profile_id"]).json()["actions"]
            self.assertEqual(actions[0]["body"]["title"], "精通正则")
