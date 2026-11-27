"""Profile-local retention, trash and durable page reminders."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from career_agent.workbench.models import InputModel, Scope
from career_agent.workbench.storage import StoreError, encode


ID = r"^[a-f0-9]{32}$"
HK = timezone(timedelta(hours=8))
DEFAULT = {
    "chat_days": None, "task_days": None, "trash_days": 30, "idle_days": 90,
    "repeat_days": 7, "repeat_limit": 3, "popup": False,
}
KIND = Literal["chat", "analysis_chat", "task"]


class RetentionSettings(Scope):
    revision: int = Field(ge=0)
    chat_days: int | None = Field(ge=1,le=3650)
    task_days: int | None = Field(ge=1,le=3650)
    trash_days: int | None = Field(ge=1,le=3650)
    idle_days: int | None = Field(ge=1,le=3650)
    repeat_days: int = Field(ge=1,le=3650)
    repeat_limit: int = Field(ge=0,le=20)
    popup: bool
    confirmed: Literal[True]


class RetentionItem(InputModel):
    kind: KIND
    item_id: str = Field(pattern=ID)


class PinItem(Scope, RetentionItem):
    pinned: bool


class RetentionPreview(Scope):
    action: Literal["trash","restore","purge"]
    items: list[RetentionItem] = Field(min_length=1,max_length=20)

    @model_validator(mode="after")
    def unique_items(self):
        if len({(entry.kind,entry.item_id) for entry in self.items}) != len(self.items):
            raise ValueError()
        return self


class RetentionConfirm(Scope):
    preview_id: str = Field(pattern=ID)
    confirmed: Literal[True]


class ReminderPoll(Scope):
    claim_popup: bool = False


class ReminderControl(Scope):
    reminder_id: str = Field(pattern=ID)
    action: Literal["keep","snooze"]
    days: int | None = Field(default=None,ge=1,le=3650)
    operation_id: str = Field(pattern=ID)

    @model_validator(mode="after")
    def action_has_days(self):
        if (self.action=="snooze") != (self.days is not None):
            raise ValueError()
        return self


def migrate_lifecycle(db):
    db.execute("""CREATE TABLE retention_settings(
        profile_id TEXT PRIMARY KEY REFERENCES profiles(id),revision INTEGER NOT NULL,body TEXT NOT NULL)""")
    db.execute("""CREATE TABLE retention_marks(
        profile_id TEXT NOT NULL REFERENCES profiles(id),kind TEXT NOT NULL,item_id TEXT NOT NULL,
        pinned INTEGER NOT NULL DEFAULT 0,trashed TEXT,restored TEXT,PRIMARY KEY(profile_id,kind,item_id))""")
    db.execute("""CREATE TABLE retention_previews(
        id TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES profiles(id),
        action TEXT NOT NULL,items TEXT NOT NULL,created TEXT NOT NULL,receipt TEXT)""")
    db.execute("""CREATE TABLE page_reminders(
        id TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES profiles(id),key TEXT NOT NULL,
        kind TEXT NOT NULL,task_id TEXT NOT NULL,title TEXT NOT NULL,next_at TEXT NOT NULL,
        deliveries INTEGER NOT NULL DEFAULT 0,dismissed INTEGER NOT NULL DEFAULT 0,snoozed_until TEXT,
        active INTEGER NOT NULL DEFAULT 1, UNIQUE(profile_id,key))""")
    db.execute("CREATE INDEX page_reminders_due ON page_reminders(profile_id,active,dismissed,next_at)")
    for kind,table in (("chat","free_conversations"),("analysis_chat","conversations"),("task","workspace_actions")):
        db.execute(f"""CREATE VIEW active_{table} AS SELECT a.* FROM {table} a WHERE NOT EXISTS
            (SELECT 1 FROM retention_marks m WHERE m.profile_id=a.profile_id AND m.kind='{kind}'
             AND m.item_id=a.id AND m.trashed IS NOT NULL)""")


def visible_table(db, table):
    # Allows the original storage contract to be exercised against old migration fixtures.
    active = "active_"+table
    return active if db.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name=?",(active,)).fetchone() else table


def _analysis_title(context):
    snapshots = context.get("rule_context",{}).get("snapshots",[])
    return " / ".join(row.get("body",{}).get("title","") for row in snapshots[1:])[:180] or "分析会话"


class Lifecycle:
    def __init__(self,store,clock=None):
        self.store = store
        self.clock = clock or (lambda:datetime.now(timezone.utc))

    @staticmethod
    def settings(db,owner):
        row = db.execute("SELECT * FROM retention_settings WHERE profile_id=?",(owner,)).fetchone()
        return {"revision":row["revision"],**json.loads(row["body"])} if row else {"revision":0,**DEFAULT}

    def save(self,request):
        with self.store.transaction(write=True) as db:
            self.store._profile(db,request.profile_id)
            previous = self.settings(db,request.profile_id)
            if previous["revision"]!=request.revision:
                raise StoreError("设置已在其他页面改变，请重新读取。",409)
            value = request.model_dump(exclude={"profile_id","revision","confirmed"})
            revision = request.revision+1
            db.execute("""INSERT INTO retention_settings VALUES(?,?,?)
                ON CONFLICT(profile_id) DO UPDATE SET revision=excluded.revision,body=excluded.body""",
                (request.profile_id,revision,encode(value)))
            return {"revision":revision,**value}

    def _record(self,db,owner,kind,key):
        mark = db.execute("SELECT pinned,trashed,restored FROM retention_marks WHERE profile_id=? AND kind=? AND item_id=?",
                          (owner,kind,key)).fetchone()
        protection = None
        status = None
        if kind=="chat":
            row = db.execute("SELECT * FROM free_conversations WHERE profile_id=? AND id=?",(owner,key)).fetchone()
            if not row:
                return None
            title = row["title"]
            age = db.execute("""SELECT MAX(ended) FROM (
                SELECT COALESCE(finished,created) AS ended FROM free_runs WHERE conversation_id=?
                UNION ALL SELECT created FROM free_operations WHERE conversation_id=?
                UNION ALL SELECT created FROM free_research WHERE conversation_id=? AND status<>'preview'
            )""",(key,key,key)).fetchone()[0] or row["created"]
            if (db.execute("SELECT 1 FROM free_runs WHERE conversation_id=? AND status IN ('running','queued')",(key,)).fetchone()
                or db.execute("SELECT 1 FROM free_research WHERE conversation_id=? AND status IN ('running','queued')",(key,)).fetchone()):
                protection = "聊天仍在生成或联网。"
        elif kind=="analysis_chat":
            row = db.execute("SELECT * FROM conversations WHERE profile_id=? AND id=?",(owner,key)).fetchone()
            if not row:
                return None
            title = _analysis_title(json.loads(row["context"]))
            age = db.execute("SELECT MAX(created) FROM messages WHERE conversation_id=?",(key,)).fetchone()[0] or row["created"]
            if db.execute("""SELECT 1 FROM runs WHERE profile_id=? AND status='running'
                          AND json_extract(context,'$.conversation_id')=?""",(owner,key)).fetchone():
                protection = "分析会话仍在运行。"
            elif db.execute("""SELECT 1 FROM workspace_actions a JOIN action_proposals p ON a.proposal_id=p.id
                WHERE a.profile_id=? AND p.conversation_id=?""",(owner,key)).fetchone():
                protection = "已有工作台任务引用此分析会话。"
        else:
            row = db.execute("SELECT * FROM workspace_actions WHERE profile_id=? AND id=?",(owner,key)).fetchone()
            if not row:
                return None
            body = json.loads(row["body"])
            title,status = body["title"],body.get("status","pending")
            age = row["updated"]
            if status=="completed":
                age = db.execute("""SELECT MAX(created) FROM task_events WHERE action_id=? AND profile_id=?
                    AND json_extract(body,'$.after.status')='completed'
                    AND COALESCE(json_extract(body,'$.before.status'),'')<>'completed'""",(key,owner)).fetchone()[0] or age
            if (row["proposal_id"] or status=="merged"
                or db.execute("SELECT 1 FROM study_tasks WHERE profile_id=? AND action_id=?",(owner,key)).fetchone()
                or db.execute("SELECT 1 FROM workspace_actions WHERE profile_id=? AND json_extract(body,'$.merged_into')=?",
                              (owner,key)).fetchone()):
                protection = "此任务与学习计划、旧分析提案或合并记录有关联。"
        if mark and mark["restored"]:
            age = max(age,mark["restored"])
        return {"kind":kind,"item_id":key,"title":title,"age_at":age,"status":status,
                "pinned":bool(mark and mark["pinned"]),"trashed":mark["trashed"] if mark else None,
                "protection":protection}

    def _items(self,db,owner):
        result = []
        for kind,table in (("chat","free_conversations"),("analysis_chat","conversations"),("task","workspace_actions")):
            for row in db.execute(f"SELECT id FROM {table} WHERE profile_id=?",(owner,)):
                result.append(self._record(db,owner,kind,row["id"]))
        return sorted(result,key=lambda item:item["trashed"] or item["age_at"],reverse=True)

    def pin(self,request):
        with self.store.transaction(write=True) as db:
            row = self._record(db,request.profile_id,request.kind,request.item_id)
            if row is None or row["trashed"]:
                raise StoreError("未找到可置顶的记录。",404)
            db.execute("""INSERT INTO retention_marks(profile_id,kind,item_id,pinned) VALUES(?,?,?,?)
                ON CONFLICT(profile_id,kind,item_id) DO UPDATE SET pinned=excluded.pinned""",
                (request.profile_id,request.kind,request.item_id,int(request.pinned)))
            return {"pinned":request.pinned}

    @staticmethod
    def _trash(db,owner,item,stamp):
        db.execute("""INSERT INTO retention_marks(profile_id,kind,item_id,trashed) VALUES(?,?,?,?)
            ON CONFLICT(profile_id,kind,item_id) DO UPDATE SET trashed=excluded.trashed""",
            (owner,item["kind"],item["item_id"],stamp))

    def _purge(self,db,owner,item):
        kind,key = item["kind"],item["item_id"]
        if kind!="task":
            # Clear cached history excerpts in other chats, while preserving their own messages.
            ref = "conversation_id" if kind=="chat" else "analysis_conversation_id"
            for op in db.execute("SELECT id,display FROM free_operations WHERE profile_id=? AND kind='query'",(owner,)).fetchall():
                shown = json.loads(op["display"])
                items = [line for line in shown["items"] if line.get(ref)!=key]
                if len(items)!=len(shown["items"]):
                    shown["items"] = items
                    if not items:
                        shown["message"] = "来源聊天已清理。"
                    db.execute("UPDATE free_operations SET display=? WHERE id=?",(encode(shown),op["id"]))
        if kind=="chat":
            db.execute("""DELETE FROM receipts WHERE action='free_memory_preview' AND
                json_extract(response,'$.preview_id') IN (SELECT id FROM free_memory_previews WHERE conversation_id=?)""",(key,))
            db.execute("DELETE FROM free_attachment_send_previews WHERE conversation_id=?",(key,))
            for table in ("free_events","free_attachment_uses","free_memory_uses"):
                db.execute(f"DELETE FROM {table} WHERE run_id IN (SELECT id FROM free_runs WHERE conversation_id=?)",(key,))
            db.execute("DELETE FROM free_attachment_pages WHERE attachment_id IN (SELECT id FROM free_attachments WHERE conversation_id=?)",(key,))
            for table in ("free_runs","free_attachments","free_operations","free_research","free_memory_previews"):
                db.execute(f"DELETE FROM {table} WHERE conversation_id=?",(key,))
            db.execute("DELETE FROM free_conversations WHERE id=? AND profile_id=?",(key,owner))
        elif kind=="analysis_chat":
            runs = [row["id"] for row in db.execute("""SELECT id FROM runs WHERE profile_id=?
                AND json_extract(context,'$.conversation_id')=?""",(owner,key)).fetchall()]
            for table in ("action_proposals","chat_previews","messages"):
                db.execute(f"DELETE FROM {table} WHERE conversation_id=?",(key,))
            db.executemany("DELETE FROM runs WHERE id=? AND profile_id=?",[(rid,owner) for rid in runs])
            db.execute("DELETE FROM conversations WHERE id=? AND profile_id=?",(key,owner))
        else:
            db.execute("DELETE FROM page_reminders WHERE task_id=? AND profile_id=?",(key,owner))
            db.execute("DELETE FROM task_events WHERE action_id=? AND profile_id=?",(key,owner))
            db.execute("DELETE FROM workspace_actions WHERE id=? AND profile_id=?",(key,owner))
        db.execute("DELETE FROM retention_marks WHERE profile_id=? AND kind=? AND item_id=?",(owner,kind,key))

    def _check(self,db,owner,action,selected):
        current = []
        for key in selected:
            row = self._record(db,owner,key["kind"],key["item_id"])
            if row is None:
                raise StoreError("该记录已不存在或不属于当前档案。",404)
            if (action=="trash")==bool(row["trashed"]):
                raise StoreError("记录已移动，请重新读取并预览。",409)
            if action!="restore" and row["protection"]:
                raise StoreError(row["protection"],409)
            current.append(row)
        return current

    def preview(self,request):
        with self.store.transaction(write=True) as db:
            items = self._check(db,request.profile_id,request.action,[value.model_dump() for value in request.items])
            fields = ("kind","item_id","age_at","status","trashed","pinned","title")
            state = [{key:row[key] for key in fields} for row in items]
            # Persist only a fingerprint, so a purge preview does not retain the deleted title.
            fingerprint = hashlib.sha256(encode(state).encode()).hexdigest()
            preview_id = uuid4().hex
            payload = {"keys":[value.model_dump() for value in request.items],"fingerprint":fingerprint}
            db.execute("INSERT INTO retention_previews VALUES(?,?,?,?,?,NULL)",
                       (preview_id,request.profile_id,request.action,encode(payload),self.clock().isoformat()))
            return {"preview_id":preview_id,"items":items,"action":request.action}

    def confirm(self,request):
        with self.store.transaction(write=True) as db:
            row = db.execute("SELECT * FROM retention_previews WHERE id=? AND profile_id=?",
                             (request.preview_id,request.profile_id)).fetchone()
            if row is None:
                raise StoreError("找不到当前档案的清理预览。",404)
            if row["receipt"]:
                return json.loads(row["receipt"])
            current = self.clock()
            if current>=datetime.fromisoformat(row["created"])+timedelta(minutes=15):
                raise StoreError("预览已过期，请重新检查清理范围。",409)
            owner,action = request.profile_id,row["action"]
            payload = json.loads(row["items"])
            items = self._check(db,owner,action,payload["keys"])
            fields = ("kind","item_id","age_at","status","trashed","pinned","title")
            state = [{key:item[key] for key in fields} for item in items]
            if hashlib.sha256(encode(state).encode()).hexdigest()!=payload["fingerprint"]:
                raise StoreError("记录已更新，请重新检查清理范围。",409)
            for item in items:
                if action=="trash":
                    self._trash(db,owner,item,current.isoformat())
                elif action=="restore":
                    db.execute("""UPDATE retention_marks SET trashed=NULL,restored=? WHERE profile_id=? AND kind=? AND item_id=?""",
                               (current.isoformat(),owner,item["kind"],item["item_id"]))
                else:
                    self._purge(db,owner,item)
            result = {"saved":True,"count":len(items),"action":action}
            db.execute("UPDATE retention_previews SET receipt=? WHERE id=?",(encode(result),row["id"]))
            return result

    def _retention(self,db,owner,settings,current,items):
        for item in items:
            if not item["protection"] and item["trashed"]:
                days = settings["trash_days"]
                if days and current>=datetime.fromisoformat(item["trashed"])+timedelta(days=days):
                    self._purge(db,owner,item)
            elif not item["protection"] and not item["pinned"] and not item["trashed"]:
                days = settings["chat_days"] if item["kind"]!="task" else settings["task_days"] if item["status"]=="completed" else None
                if days and current>=datetime.fromisoformat(item["age_at"])+timedelta(days=days):
                    self._trash(db,owner,item,current.isoformat())

    def view(self,request):
        with self.store.transaction() as db:
            self.store._profile(db,request.profile_id)
            return {"settings":self.settings(db,request.profile_id),"items":self._items(db,request.profile_id)}

    def _due(self,db,owner,settings,current):
        result = {}
        if settings["idle_days"]:
            cutoff = current-timedelta(days=settings["idle_days"])
            for row in db.execute("SELECT id,body,updated FROM active_workspace_actions WHERE profile_id=?",(owner,)):
                body = json.loads(row["body"])
                if body.get("status","pending")=="pending" and datetime.fromisoformat(row["updated"])<=cutoff:
                    result["idle:"+row["id"]] = ("idle",row["id"],body["title"])
        plans = db.execute("""SELECT p.id,r.body FROM study_plans p JOIN study_revisions r
            ON r.plan_id=p.id AND r.revision=p.revision WHERE p.profile_id=?""",(owner,))
        for plan in plans:
            tasks = json.loads(plan["body"])["tasks"]
            for row in db.execute("""SELECT t.slot,a.id,a.body FROM study_tasks t
                JOIN active_workspace_actions a ON a.id=t.action_id AND a.profile_id=t.profile_id
                WHERE t.plan_id=? AND t.profile_id=?""",(plan["id"],owner)):
                body = json.loads(row["body"])
                task = tasks[row["slot"]]
                due = datetime.fromisoformat(task["day"]+"T"+task["at"]).replace(tzinfo=HK)
                if body.get("status","pending")=="pending" and due<=current:
                    result["due:"+row["id"]+":"+due.isoformat()] = ("study",row["id"],body["title"])
        return result

    def poll(self,request):
        owner,current = request.profile_id,self.clock()
        with self.store.transaction(write=True) as db:
            self.store._profile(db,owner)
            settings = self.settings(db,owner)
            if settings["chat_days"] or settings["task_days"] or db.execute(
                    "SELECT 1 FROM retention_marks WHERE profile_id=? AND trashed IS NOT NULL",(owner,)).fetchone():
                self._retention(db,owner,settings,current,self._items(db,owner))
            due = self._due(db,owner,settings,current)
            old = {row["key"]:bool(row["active"]) for row in db.execute(
                "SELECT key,active FROM page_reminders WHERE profile_id=?",(owner,))}
            for key in old.keys()-due.keys():
                if old[key]:
                    db.execute("UPDATE page_reminders SET active=0 WHERE profile_id=? AND key=?",(owner,key))
            for key,(kind,task,title) in due.items():
                db.execute("""INSERT INTO page_reminders(id,profile_id,key,kind,task_id,title,next_at)
                    VALUES(?,?,?,?,?,?,?) ON CONFLICT(profile_id,key) DO UPDATE SET active=1,title=excluded.title""",
                    (uuid4().hex,owner,key,kind,task,title,current.isoformat()))
            where = "profile_id=? AND active=1 AND dismissed=0 AND (snoozed_until IS NULL OR snoozed_until<=?)"
            rows = db.execute(f"SELECT id,kind,task_id,title,deliveries,next_at FROM page_reminders WHERE {where} ORDER BY next_at,id",
                              (owner,current.isoformat())).fetchall()
            popup = None
            if settings["popup"] and request.claim_popup:
                popup = next((dict(row) for row in rows if row["deliveries"]<settings["repeat_limit"]
                              and datetime.fromisoformat(row["next_at"])<=current),None)
                if popup:
                    following = (current+timedelta(days=settings["repeat_days"])).isoformat()
                    db.execute("UPDATE page_reminders SET deliveries=deliveries+1,next_at=? WHERE id=?",(following,popup["id"]))
                    popup["deliveries"] += 1
            # Recently displayed reminders remain actionable in the center until dismissed.
            return {"count":len(rows),"reminders":[dict(row) for row in rows[:50]],"popup":popup,
                    "repeat_days":settings["repeat_days"]}

    def reminder_control(self,request):
        def operation(db):
            row = db.execute("SELECT 1 FROM page_reminders WHERE profile_id=? AND id=? AND active=1 AND dismissed=0",
                             (request.profile_id,request.reminder_id)).fetchone()
            if not row:
                raise StoreError("提醒已处理，请重新读取。",409)
            if request.action=="keep":
                db.execute("UPDATE page_reminders SET dismissed=1 WHERE id=?",(request.reminder_id,))
            else:
                next_at = (self.clock()+timedelta(days=request.days)).isoformat()
                db.execute("UPDATE page_reminders SET next_at=?,snoozed_until=? WHERE id=?",(next_at,next_at,request.reminder_id))
            return {"saved":True}
        return self.store._write("page_reminder_control",request.model_dump(),operation)
