"""版本绑定会话及受控提案；模型只返回值，不能操作存储。"""

from datetime import datetime, timedelta, timezone
import json
from uuid import uuid4

from career_agent.workbench.lifecycle import visible_table
from career_agent.workbench.storage import StoreError, encode, now


def migrate_chat(db):
    for statement in (
        """CREATE TABLE conversations(id TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES profiles(id),
            analysis_id TEXT NOT NULL REFERENCES runs(id),context TEXT NOT NULL,created TEXT NOT NULL,UNIQUE(id,profile_id))""",
        """CREATE TABLE messages(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL REFERENCES conversations(id),
            run_id TEXT NOT NULL REFERENCES runs(id),role TEXT NOT NULL CHECK(role IN ('user','assistant')),
            content TEXT NOT NULL,created TEXT NOT NULL,UNIQUE(run_id,role))""",
        """CREATE TABLE chat_previews(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL,profile_id TEXT NOT NULL,
            payload TEXT NOT NULL,history_ids TEXT NOT NULL,mode TEXT NOT NULL,created TEXT NOT NULL,run_id TEXT REFERENCES runs(id),
            FOREIGN KEY(conversation_id,profile_id) REFERENCES conversations(id,profile_id))""",
        """CREATE TABLE action_proposals(id TEXT PRIMARY KEY,conversation_id TEXT NOT NULL,profile_id TEXT NOT NULL,
            run_id TEXT NOT NULL REFERENCES runs(id),body TEXT NOT NULL,
            FOREIGN KEY(conversation_id,profile_id) REFERENCES conversations(id,profile_id))""",
        """CREATE TABLE workspace_actions(id TEXT PRIMARY KEY,proposal_id TEXT NOT NULL UNIQUE REFERENCES action_proposals(id),
            profile_id TEXT NOT NULL REFERENCES profiles(id),body TEXT NOT NULL,created TEXT NOT NULL)""",
        "CREATE INDEX conversations_owner ON conversations(profile_id,created)",
        "CREATE INDEX messages_conversation ON messages(conversation_id,created)",
    ):
        db.execute(statement)


class ChatStore:
    def __init__(self, store, mode):
        self.store, self.mode = store, mode

    @staticmethod
    def session(db, profile_id, conversation_id):
        table = visible_table(db,"conversations")
        row = db.execute(f"SELECT * FROM {table} WHERE id=? AND profile_id=?", (conversation_id, profile_id)).fetchone()
        if row is None:
            raise StoreError("未找到当前档案的会话。", 404)
        return row

    def create(self, request):
        analysis = self.store.analysis(request.profile_id, request.analysis_id)
        if analysis["status"] != "completed" or not analysis["result"]:
            raise StoreError("请先完成规则分析再创建会话。", 422)
        def operation(db):
            conversation_id = uuid4().hex
            context = {"analysis_id": request.analysis_id, "rule_context": analysis["context"], "reports": analysis["result"]}
            db.execute("INSERT INTO conversations VALUES(?,?,?,?,?)", (conversation_id, request.profile_id,
                       request.analysis_id, encode(context), now()))
            return {"conversation_id": conversation_id, "saved": True}
        return self.store._write("create_conversation", request.model_dump(), operation)

    def listing(self, profile_id):
        with self.store.transaction() as db:
            self.store._profile(db, profile_id)
            result = []
            table = visible_table(db,"conversations")
            query = f"SELECT * FROM {table} WHERE profile_id=? ORDER BY created DESC,id"
            if table=="active_conversations":
                query = """SELECT c.* FROM active_conversations c LEFT JOIN retention_marks m
                    ON m.profile_id=c.profile_id AND m.kind='analysis_chat' AND m.item_id=c.id
                    WHERE c.profile_id=? ORDER BY COALESCE(m.pinned,0) DESC,c.created DESC,c.id"""
            for row in db.execute(query,(profile_id,)):
                context = json.loads(row["context"])
                result.append({"conversation_id": row["id"], "created": row["created"], "titles": [
                    s["body"]["title"] + " · V" + str(s["number"]) for s in context["rule_context"]["snapshots"]]})
            return result

    def detail(self, request):
        with self.store.transaction() as db:
            session = self.session(db, request.profile_id, request.conversation_id)
            context = json.loads(session["context"])
            messages = [{**dict(row), "content": json.loads(row["content"])} for row in db.execute(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY created,id", (request.conversation_id,))]
            runs = []
            for row in db.execute("SELECT * FROM runs WHERE profile_id=? ORDER BY created,id", (request.profile_id,)):
                if json.loads(row["context"]).get("conversation_id") == request.conversation_id:
                    runs.append({"run_id": row["id"], "status": row["status"], "result": json.loads(row["result"]) if row["result"] else None})
            proposals = []
            for row in db.execute("""SELECT p.*,a.id AS action_id FROM action_proposals p LEFT JOIN workspace_actions a ON a.proposal_id=p.id
                WHERE p.conversation_id=? AND p.profile_id=? ORDER BY p.rowid""", (request.conversation_id, request.profile_id)):
                proposals.append({"proposal_id": row["id"], "body": json.loads(row["body"]), "action_id": row["action_id"]})
            historical = any(db.execute("SELECT 1 FROM versions WHERE document_id=? AND number>?", (s["document_id"], s["number"])).fetchone()
                             for s in context["rule_context"]["snapshots"])
            return {"conversation_id": session["id"], "context": context, "messages": messages, "runs": runs,
                    "proposals": proposals, "historical_inputs": historical, "mode": self.mode}

    def preview(self, request):
        from career_agent.workbench.chat_model import SYSTEM_PROMPT
        from career_agent.agents.qwen_agent import DEFAULT_QWEN_MODEL, QWEN_BASE_URL
        if self.mode == "disabled":
            raise StoreError("聊天模型关闭；仍可查看历史及使用规则分析。", 409)
        def operation(db):
            session = self.session(db, request.profile_id, request.conversation_id)
            context = json.loads(session["context"])
            rows = db.execute("SELECT * FROM messages WHERE conversation_id=? ORDER BY created DESC,id DESC LIMIT 6", (request.conversation_id,)).fetchall()[::-1]
            history = [{"role": row["role"], "content": json.loads(row["content"])} for row in rows]
            payload = {"system": SYSTEM_PROMPT, "context": context, "recent_messages": history, "question": request.text}
            if len(encode(payload)) > 40000:
                raise StoreError("会话上下文超过40000字符；请选择更少岗位或建立更精简资料版本。未截断或发送。", 422)
            preview_id = uuid4().hex
            db.execute("INSERT INTO chat_previews VALUES(?,?,?,?,?,?,?,NULL)",
                       (preview_id, request.conversation_id, request.profile_id, encode(payload), encode([r["id"] for r in rows]), self.mode, now()))
            return {"preview_id": preview_id, "payload": payload, "mode": self.mode, "saved": True,
                    "notice": "本机替身，无外发、无真实用量。" if self.mode == "fixture" else
                    f"发送到千问 {DEFAULT_QWEN_MODEL}（{QWEN_BASE_URL}），可能收费；失败或取消仍可能产生用量，不自动重试。"}
        return self.store._write("preview_chat", request.model_dump(), operation)

    def start(self, request):
        if self.mode == "disabled":
            raise StoreError("聊天模型关闭。", 409)
        def operation(db):
            self.session(db, request.profile_id, request.conversation_id)
            preview = db.execute("SELECT * FROM chat_previews WHERE id=? AND conversation_id=? AND profile_id=?",
                                 (request.preview_id, request.conversation_id, request.profile_id)).fetchone()
            if preview is None:
                raise StoreError("未找到当前会话的发送预览。", 404)
            if preview["run_id"]:
                return {"run_id": preview["run_id"], "saved": True}
            if preview["mode"] != self.mode or datetime.fromisoformat(preview["created"]) < datetime.now(timezone.utc) - timedelta(minutes=15):
                raise StoreError("预览已过期或模型模式改变，请重新预览。", 409)
            latest = db.execute("SELECT id FROM messages WHERE conversation_id=? ORDER BY created DESC,id DESC LIMIT 6", (request.conversation_id,)).fetchall()[::-1]
            if [r["id"] for r in latest] != json.loads(preview["history_ids"]):
                raise StoreError("会话消息已更新，请重新预览发送范围。", 409)
            active = db.execute("SELECT context FROM runs WHERE status='running'").fetchall()
            if len(active) >= 4:
                raise StoreError("已有请求处理中，请稍后再试。", 503)
            if any(json.loads(r["context"]).get("conversation_id") == request.conversation_id for r in active):
                raise StoreError("当前会话已有请求处理中，请等待或取消。", 409)
            run_id, timestamp = uuid4().hex, now()
            context = {"kind": "chat", "conversation_id": request.conversation_id, "mode": self.mode,
                       "preview_id": request.preview_id, "dispatched": False}
            db.execute("INSERT INTO runs VALUES(?,?,?,?,NULL,?)", (run_id, request.profile_id, "running", encode(context), timestamp))
            db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?)", (uuid4().hex, request.conversation_id, run_id, "user",
                       encode(json.loads(preview["payload"])["question"]), timestamp))
            db.execute("UPDATE chat_previews SET run_id=? WHERE id=?", (run_id, request.preview_id))
            return {"run_id": run_id, "saved": True}
        return self.store._write("start_chat", request.model_dump(), operation)

    def claim(self, run_id):
        with self.store.transaction(write=True) as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None or row["status"] != "running":
                return None
            context = json.loads(row["context"])
            if context.get("kind") != "chat" or context["dispatched"]:
                return None
            context["dispatched"] = True
            db.execute("UPDATE runs SET context=? WHERE id=?", (encode(context), run_id))
            preview = db.execute("SELECT payload FROM chat_previews WHERE id=?", (context["preview_id"],)).fetchone()
            return json.loads(preview["payload"])

    def finish(self, run_id, *, response=None, error_code=None):
        with self.store.transaction(write=True) as db:
            row = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None or row["status"] != "running":
                return False  # 取消、中断或已完成后，晚响应不能写入消息或提案。
            context = json.loads(row["context"])
            result = response if error_code is None else {"error_code": error_code, "usage": None}
            db.execute("UPDATE runs SET status=?,result=? WHERE id=?", ("completed" if error_code is None else "failed", encode(result), run_id))
            if error_code is None:
                db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?)", (uuid4().hex, context["conversation_id"], run_id, "assistant", encode(response), now()))
                for proposal in response["output"]["actions"]:
                    db.execute("INSERT INTO action_proposals VALUES(?,?,?,?,?)", (uuid4().hex, context["conversation_id"], row["profile_id"], run_id, encode({**proposal, "source_mode": context["mode"]})))
            return True

    def cancel(self, request):
        def operation(db):
            self.session(db, request.profile_id, request.conversation_id)
            row = db.execute("SELECT * FROM runs WHERE id=? AND profile_id=?", (request.run_id, request.profile_id)).fetchone()
            if row is None or json.loads(row["context"]).get("conversation_id") != request.conversation_id:
                raise StoreError("未找到当前会话的请求。", 404)
            db.execute("UPDATE runs SET status='failed',result=? WHERE id=? AND status='running'", (encode({"error_code": "cancelled", "usage": None}), request.run_id))
            return {"run_id": request.run_id, "saved": True}
        return self.store._write("cancel_chat", request.model_dump(), operation)

    def accept(self, request):
        def operation(db):
            self.session(db, request.profile_id, request.conversation_id)
            proposal = db.execute("SELECT * FROM action_proposals WHERE id=? AND profile_id=? AND conversation_id=?",
                                  (request.proposal_id, request.profile_id, request.conversation_id)).fetchone()
            if proposal is None:
                raise StoreError("未找到当前会话的待确认行动。", 404)
            body = {**json.loads(proposal["body"]), "title": request.title, "detail": request.detail,
                    "origin": "chat_proposal", "status": "pending"}
            previous = db.execute("SELECT * FROM workspace_actions WHERE proposal_id=?", (request.proposal_id,)).fetchone()
            if previous:
                if previous["body"] != encode(body):
                    raise StoreError("此提案已保存为行动，请先查看已保存内容。", 409)
                return {"action_id": previous["id"], "saved": True}
            action_id = uuid4().hex
            timestamp = now()
            db.execute("INSERT INTO workspace_actions(id,proposal_id,profile_id,body,created,updated) VALUES(?,?,?,?,?,?)", (action_id, request.proposal_id, request.profile_id, encode(body), timestamp, timestamp))
            from career_agent.workbench.tracking import task_event
            task_event(db, request.profile_id, action_id, "create_chat_proposal", None, body)
            return {"action_id": action_id, "saved": True}
        return self.store._write("accept_chat_proposal", request.model_dump(), operation)

    def actions(self, profile_id):
        from career_agent.workbench.tracking import TrackingStore
        return TrackingStore(self.store).tasks(profile_id)
