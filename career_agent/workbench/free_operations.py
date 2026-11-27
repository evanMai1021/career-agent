"""本机聊天指令、确认预览与业务回执。模型输出不进入此接口。"""

from datetime import datetime, timedelta, timezone
import json
import re
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from career_agent.evaluation.evaluation_privacy import find_sensitive_kinds
from career_agent.services.private_case_runner import _validate_text_safety
from career_agent.workbench.free_chat import FreeConversation, FreeChatStore
from career_agent.workbench.models import (
    ConfirmVersion, ControlTimer, CreateDocument, EditTask, SetJobState, StartTimer, TaskText,
)
from career_agent.workbench.storage import StoreError, encode, now


PREVIEW_LIFETIME = timedelta(minutes=15)
RESULT_LIMIT = 10
PREVIEW_KINDS = {"task","task_edit","job","document","study_log"}


class LocalCommand(FreeConversation):
    operation_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    command: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def safe(self):
        _validate_text_safety(self.command)
        if find_sensitive_kinds(self.command):
            raise ValueError("请使用脱敏内容。")
        return self


class LocalPreview(FreeConversation):
    preview_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class ConfirmLocalPreview(LocalPreview):
    confirmed: Literal[True]


def migrate_free_operations(db):
    db.execute("""CREATE TABLE free_operations(
        id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, conversation_id TEXT NOT NULL,
        command TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL
            CHECK(status IN ('preview','executed','confirmed','cancelled')),
        payload TEXT NOT NULL, display TEXT NOT NULL, receipt TEXT, created TEXT NOT NULL,
        FOREIGN KEY(conversation_id,profile_id) REFERENCES free_conversations(id,profile_id))""")
    db.execute("CREATE INDEX free_operations_chat ON free_operations(conversation_id,created,id)")


def display(message, items=()):
    return {"message": message, "items": list(items)}


def item(label, value, **extra):
    return {"label": label, "value": value, **extra}


def public_operation(row, timestamp=None):
    state = row["status"]
    if state == "preview" and (timestamp or datetime.now(timezone.utc)) >= datetime.fromisoformat(row["created"]) + PREVIEW_LIFETIME:
        state = "expired"
    return {"id": row["id"], "command": row["command"], "kind": row["kind"], "status": state,
            "display": json.loads(row["display"]), "receipt": json.loads(row["receipt"]) if row["receipt"] else None,
            "created": row["created"]}


def chat_operations(db, conversation_id):
    timestamp = datetime.now(timezone.utc)
    records = []
    for row in db.execute("SELECT * FROM free_operations WHERE conversation_id=? ORDER BY created,id",(conversation_id,)):
        record = public_operation(row,timestamp)
        shown = record["display"]
        items = []
        for line in shown["items"]:
            ref,table = (line["conversation_id"],"active_free_conversations") if "conversation_id" in line else (
                line.get("analysis_conversation_id"),"active_conversations")
            if not ref or db.execute(f"SELECT 1 FROM {table} WHERE id=? AND profile_id=?",(ref,row["profile_id"])).fetchone():
                items.append(line)
        if len(items)!=len(shown["items"]):
            shown["items"] = items
            if not items:
                shown["message"] = "来源聊天暂不可用。"
        records.append(record)
    return records


class FreeOperations:
    def __init__(self, store, tracking, timing, study):
        self.store, self.tracking, self.timing = store, tracking, timing
        self.study = study

    def start(self, request):
        command = request.command.strip()
        def operation(db):
            conversation = FreeChatStore._conversation(db, request)
            if db.execute("""SELECT 1 FROM free_runs WHERE conversation_id=?
                             AND status IN ('queued','running')""", (request.conversation_id,)).fetchone():
                raise StoreError("这条聊天正在生成，请先等待或停止。",409)
            kind, payload, shown = self._interpret(db, request.profile_id, request.operation_id, command)
            status = "preview" if kind in PREVIEW_KINDS else "executed"
            record_id, timestamp = uuid4().hex, now()
            receipt = payload if kind == "timer" and payload else None
            db.execute("""INSERT INTO free_operations(id,profile_id,conversation_id,command,kind,status,payload,display,receipt,created)
                          VALUES(?,?,?,?,?,?,?,?,?,?)""", (record_id, request.profile_id, request.conversation_id, command,
                                                          kind,status,encode(payload),encode(shown),
                                                          encode(receipt) if receipt else None,timestamp))
            title = conversation["title"]
            if title == "新聊天":
                title = command.splitlines()[0][:40]
            db.execute("UPDATE free_conversations SET title=?,updated=? WHERE id=?", (title,timestamp,request.conversation_id))
            return {"id": record_id}
        return self.store._write("free_operation", request.model_dump(), operation)

    @staticmethod
    def _row(db, request):
        FreeChatStore._conversation(db,request)
        row = db.execute("""SELECT * FROM free_operations WHERE id=? AND profile_id=? AND conversation_id=?""",
                         (request.preview_id,request.profile_id,request.conversation_id)).fetchone()
        if row is None or row["kind"] not in PREVIEW_KINDS:
            raise StoreError("未找到当前聊天的操作预览。",404)
        return row

    def confirm(self, request):
        with self.store.transaction(write=True) as db:
            row = self._row(db, request)
            if row["status"] == "confirmed":
                return public_operation(row)
            if public_operation(row)["status"] != "preview":
                raise StoreError("预览已经失效，请重新执行本机指令。",409)
            owner, token = request.profile_id, row["id"]
            payload = json.loads(row["payload"])
            if row["kind"] == "task":
                task = TaskText.model_validate(payload)
                receipt = {"action_id": self.tracking.create_chat_task(db,owner,task),
                           "message":"已创建待完成任务，可在工作台「行动与投递」查看。"}
            elif row["kind"] == "task_edit":
                task = EditTask.model_validate(payload)
                result = self.tracking.edit_task(task,db=db)
                receipt = {**result,"action_id":task.action_id,
                           "message":"已保存任务修改，可在工作台「行动与投递」查看。"}
            elif row["kind"] == "study_log":
                from career_agent.workbench.study import StudyLog
                entry = StudyLog.model_validate(payload["entry"])
                latest = self.study.chat_log_preview(db,owner,payload["title"])
                if (latest["plan_id"],latest["slot"],latest["revision"]) != (
                        entry.plan_id,entry.slot,payload["revision"]):
                    raise StoreError("学习任务已改变，请重新预览学习记录。",409)
                receipt = {**self.study.log(entry,db=db),"message":"已保存到学习任务的进度记录。"}
            elif row["kind"] == "job":
                job = SetJobState.model_validate(payload["change"])
                draft = db.execute("SELECT revision FROM drafts WHERE document_id=? AND profile_id=?",
                                   (job.document_id,owner)).fetchone()
                if draft is None or draft["revision"] != payload["draft_revision"]:
                    raise StoreError("岗位资料已更新，请重新查看岗位并生成预览。",409)
                result = self.tracking.set_job_state(job,db=db)
                receipt = {**result,"document_id":job.document_id,
                           "message":"已更新投递状态。" if result["changed"] else "岗位已经是该投递状态。"}
            else:
                if "attachment" in payload:
                    from career_agent.workbench.free_attachments import SelectedAttachmentPage, check_page_revision
                    for page in SelectedAttachmentPage.model_validate(payload["attachment"]).selections:
                        check_page_revision(db,page)
                new = CreateDocument(profile_id=owner,kind=payload["kind"],body=payload["body"],operation_id=token)
                created = self.store.create_document(new,db=db)
                version = ConfirmVersion(profile_id=owner,document_id=created["document_id"],revision=0,
                                         confirmed=True,operation_id=token)
                receipt = {**self.store.confirm_version(version,db=db),"document_id":created["document_id"],
                           "message":"已保存正式文字版本 V1。需要规则分析时，请在资料页补充结构化内容。"}
            db.execute("UPDATE free_operations SET status='confirmed',receipt=? WHERE id=?", (encode(receipt),token))
            return public_operation(self._row(db,request))

    def cancel(self, request):
        with self.store.transaction(write=True) as db:
            row = self._row(db, request)
            if row["status"] == "preview":
                db.execute("UPDATE free_operations SET status='cancelled' WHERE id=?", (row["id"],))
            return public_operation(self._row(db,request))

    @staticmethod
    def _documents(db, owner, kind=None):
        sql = """SELECT d.id,d.kind,f.body,f.revision FROM documents d
                 JOIN drafts f ON f.document_id=d.id AND f.profile_id=d.profile_id
                 WHERE d.profile_id=?"""
        rows = db.execute(sql + (" AND d.kind=?" if kind else "") + " ORDER BY d.created,d.id",
                          (owner,kind) if kind else (owner,))
        for row in rows:
            yield {**dict(row), "body":json.loads(row["body"])}

    def _job_preview(self, db, owner, token, title, status):
        matches = [row for row in self._documents(db,owner,"jd") if row["body"]["title"] == title]
        if len(matches) != 1:
            raise StoreError("岗位名称未找到或有重名。请在工作台核对唯一的完整岗位名称。", 422)
        target = matches[0]
        before = self.tracking._state(db,owner,target["id"])
        change = SetJobState(profile_id=owner,document_id=target["id"],revision=before["revision"],
                             availability=before["availability"],application_status=status,
                             note="经自由聊天操作预览确认",confirmed=True,operation_id=token)
        return "job", {"change":change.model_dump(),"draft_revision":target["revision"]}, display(
            "预览更新投递状态", [item("岗位",title),item("当前",before["application_status"]),item("改为",status)])

    @staticmethod
    def _task_preview(db, owner, token, previous, title, detail):
        rows = db.execute("SELECT id,revision,body FROM active_workspace_actions WHERE profile_id=?", (owner,))
        matches = []
        for row in rows:
            body = json.loads(row["body"])
            if body["title"] == previous and body.get("status","pending") in {"pending","completed"}:
                matches.append((row,body))
        if len(matches) != 1:
            raise StoreError("任务名称未找到或有重名，请核对唯一的完整任务名称。",422)
        target, body = matches[0]
        change = EditTask(profile_id=owner,action_id=target["id"],revision=target["revision"],
                          title=title,detail=detail or body["detail"],status=body.get("status","pending"),
                          confirmed=True,operation_id=token)
        return "task_edit", change.model_dump(), display("预览修改任务", [
            item("原任务名称",previous),item("改为",change.title),item("任务内容",change.detail)])

    @staticmethod
    def _history(db, owner, keyword):
        rows = db.execute("""SELECT c.id,c.title,r.question,r.answer,r.created FROM free_runs r
            JOIN active_free_conversations c ON c.id=r.conversation_id AND c.profile_id=r.profile_id
            WHERE r.profile_id=? AND (instr(lower(r.question),lower(?))>0 OR instr(lower(r.answer),lower(?))>0)
            ORDER BY r.created DESC,r.id DESC LIMIT ?""", (owner,keyword,keyword,RESULT_LIMIT))
        items = []
        for row in rows:
            source = row["question"] if keyword.lower() in row["question"].lower() else row["answer"]
            start = max(0,source.lower().find(keyword.lower())-32)
            excerpt = source[start:start+140]
            items.append(item(row["title"],("…" if start else "")+excerpt+("…" if start+140<len(source) else ""),
                              conversation_id=row["id"]))
        if len(items) < RESULT_LIMIT:
            messages = db.execute("""SELECT m.content,c.id FROM messages m JOIN active_conversations c ON c.id=m.conversation_id
                WHERE c.profile_id=? AND instr(lower(m.content),lower(?))>0
                ORDER BY m.created DESC,m.id DESC LIMIT ?""", (owner,keyword,RESULT_LIMIT-len(items)))
            for row in messages:
                value = json.loads(row["content"])
                source = value if isinstance(value,str) else ""
                if isinstance(value,dict) and isinstance(value.get("output"),dict):
                    source = value["output"].get("summary","")
                if isinstance(source,str) and keyword.lower() in source.lower():
                    start = max(0,source.lower().find(keyword.lower())-32)
                    items.append(item("旧分析聊天", source[start:start+140], analysis_conversation_id=row["id"]))
        return display("找到以下聊天片段。" if items else "本档案的聊天记录没有找到这个关键词。",items)

    @staticmethod
    def _timer_display(message, timer):
        if not timer:
            return display(message)
        mode = {"stopwatch":"秒表","focus":"番茄专注","break":"休息","countdown":"倒计时"}[timer["mode"]]
        state = {"running":"运行中","paused":"已暂停","completed":"已到期","stopped":"已结束"}[timer["status"]]
        return display(message,[item("类型",mode),item("执行结果",state)])

    @staticmethod
    def _timer_receipt(timer):
        return {"timer_id":timer["id"],"revision":timer["revision"],"status":timer["status"]}

    def _interpret(self, db, owner, token, command):
        command = re.sub(r"^(?:请\s*)?(?:帮我\s*)?", "", command)
        if found := re.fullmatch(r"记录学习\s*[「\"“']([^\n」\"”']{1,200})[」\"”']\s*[：:]\s*(?:(\d{1,3})\s*分钟[；;]\s*)?(.+)",command,re.S):
            from career_agent.workbench.study import StudyLog
            title,minutes,note = found.groups()
            target = self.study.chat_log_preview(db,owner,title)
            entry = StudyLog(profile_id=owner,plan_id=target["plan_id"],slot=target["slot"],
                             operation_id=token,origin="chat",note=note,minutes=int(minutes) if minutes else None,confirmed=True)
            return "study_log",{"entry":entry.model_dump(),"title":title,"revision":target["revision"]},display(
                "预览学习记录",[item("任务",title),item("学习记录",note),
                                item("额外实际用时",(minutes+" 分钟") if minutes else "未记录")])
        if found := re.fullmatch(r"(?:查找|搜索)(?:聊天)?历史[：:\s]+([^\n]{1,80})",command):
            return "query", {}, self._history(db,owner,found[1].strip())
        if command == "查看任务":
            rows = db.execute("SELECT body FROM active_workspace_actions WHERE profile_id=? ORDER BY created DESC,id DESC LIMIT ?",
                              (owner,RESULT_LIMIT))
            tasks = [json.loads(row["body"]) for row in rows]
            labels = {"pending":"待完成","completed":"已完成","merged":"已合并"}
            return "query", {}, display("最近的工作台任务（最多 10 条）。" if tasks else "这个档案暂无任务。",
                                        [item(row["title"],labels.get(row.get("status","pending"),"状态未知")) for row in tasks])
        if command in {"查看岗位","查看资料"}:
            kind = "jd" if command == "查看岗位" else None
            documents = list(self._documents(db,owner,kind))
            items = []
            for row in documents[-RESULT_LIMIT:][::-1]:
                state = self.tracking._state(db,owner,row["id"])["application_status"] if row["kind"] == "jd" else "简历"
                items.append(item(row["body"]["title"],state))
            return "query", {}, display("当前档案的最近资料（最多 10 条）。" if items else "这个档案暂无对应资料。",items)
        if command == "查看计时":
            timer = self.timing.active(db,owner)
            return "timer", {}, self._timer_display("当前计时。" if timer else "当前没有活动计时。",timer)
        if command in {"开始计时","开始秒表","开始番茄钟","开始专注"}:
            mode = "focus" if command in {"开始番茄钟","开始专注"} else "stopwatch"
            timer = self.timing.start(StartTimer(profile_id=owner,mode=mode,operation_id=token),db=db)["timer"]
            return "timer", self._timer_receipt(timer), self._timer_display("已开始计时。",timer)
        if command in {"暂停计时","暂停番茄钟"}:
            current = self.timing.active(db,owner)
            if not current:
                raise StoreError("当前没有可控制的活动计时。",409)
            timer = self.timing.control(ControlTimer(profile_id=owner,timer_id=current["id"],revision=current["revision"],
                                                    action="pause",operation_id=token),db=db)["timer"]
            actual = {"paused":"已暂停计时。","completed":"计时已到期。"}
            return "timer", self._timer_receipt(timer), self._timer_display(actual[timer["status"]],timer)
        if command in {"继续计时","恢复计时","继续番茄钟","结束计时","停止计时","结束番茄钟"}:
            current = self.timing.active(db,owner)
            if not current:
                raise StoreError("当前没有可控制的活动计时。",409)
            action = "resume" if command in {"继续计时","恢复计时","继续番茄钟"} else "stop"
            timer = self.timing.control(ControlTimer(profile_id=owner,timer_id=current["id"],revision=current["revision"],
                                                    action=action,operation_id=token),db=db)["timer"]
            actual = {"running":"已继续计时。","paused":"计时已暂停。","stopped":"已结束计时并保存记录。","completed":"计时已到期。"}
            return "timer", self._timer_receipt(timer), self._timer_display(actual[timer["status"]],timer)
        if found := re.fullmatch(r"(?:创建|新建|添加)(?:一个)?任务[：:]\s*([^\n；;]{1,200})(?:[；;\n]\s*(.+))?",command,re.S):
            task = TaskText(title=found[1].strip(),detail=(found[2] or "待补充任务说明。").strip())
            return "task", task.model_dump(), display("预览创建任务",[item("任务名称",task.title),item("任务内容",task.detail),
                                                                     item("初始状态","待完成"),item("保存位置","行动与投递")])
        if found := re.fullmatch(r"(?:将|把)任务\s*[「\"“']([^\n」\"”']{1,200})[」\"”']\s*(?:改为|改成|修改为)\s*[「\"“']([^\n」\"”']{1,200})[」\"”']\s*(?:[；;]\s*(.+))?",command,re.S):
            return self._task_preview(db,owner,token,found[1],found[2].strip(),(found[3] or "").strip())
        if found := re.fullmatch(r"(?:将|把)\s*[「\"“']([^\n」\"”']{1,200})[」\"”']\s*(?:的)?投递状态(?:改为|改成|设为|更新为)\s*[「\"“']?(未投递|已投递|测评|面试|录用|未通过|已撤回)[」\"”']?",command):
            return self._job_preview(db,owner,token,found[1],found[2])
        if found := re.fullmatch(r"保存(简历|岗位|JD)[：:]\s*([^\n]{1,200})\n(.+)",command,re.S|re.I):
            new = CreateDocument(profile_id=owner,kind="resume" if found[1]=="简历" else "jd",
                                 body={"title":found[2].strip(),"text":found[3].strip()},operation_id=token)
            if not new.body.text:
                raise StoreError("请在标题下一行填写资料正文。",422)
            return "document", {"kind":new.kind,"body":new.body.model_dump()}, display("预览保存正式文字资料",[
                item("资料类型","简历" if new.kind=="resume" else "岗位"),item("标题",new.body.title),
                item("正文",new.body.text),item("版本","新资料 · V1")])
        raise StoreError("无法确定本机指令。请使用输入框下方的示例，或用「发送」与模型讨论。",422)
