"""Local study planning, immutable revisions, and explicitly recorded progress."""

from datetime import date, datetime, time, timedelta, timezone
import json
from statistics import median
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from career_agent.evaluation.evaluation_privacy import find_sensitive_kinds
from career_agent.services.private_case_runner import _validate_text_safety
from career_agent.workbench.models import ControlTimer, InputModel, Scope, StartTimer, TaskText
from career_agent.workbench.priority import hong_kong_today
from career_agent.workbench.storage import StoreError, encode, now


ID = r"^[a-f0-9]{32}$"
DATE = r"^20\d{2}-\d{2}-\d{2}$"
CLOCK = r"^(?:[01]\d|2[0-3]):[0-5]\d$"
PREVIEW_LIFETIME = timedelta(minutes=15)
MAX_STUDY_TASKS = 10


def safe_text(value):
    _validate_text_safety(value)
    if not value.strip() or find_sensitive_kinds(value):
        raise ValueError("请填写脱敏内容。")
    return value.strip()


class PlanScope(Scope):
    plan_id: str = Field(pattern=ID)


class PlanRevision(PlanScope):
    revision: int = Field(ge=1)


class StudyTask(TaskText):
    phase: str = Field(min_length=1,max_length=40)
    day: str = Field(pattern=DATE)
    at: str = Field(pattern=CLOCK)
    low: int = Field(ge=5,le=240)
    high: int = Field(ge=5,le=240)

    @model_validator(mode="after")
    def ordered(self):
        safe_text(self.phase)
        date.fromisoformat(self.day)
        if self.low>self.high:
            raise ValueError("预计区间上下限倒置。")
        return self


class StudyBody(InputModel):
    goal: str = Field(min_length=1,max_length=140)
    level: Literal["beginner","some","review"]
    minutes: int = Field(ge=15,le=240)
    tasks: list[StudyTask] = Field(min_length=1,max_length=MAX_STUDY_TASKS)

    @model_validator(mode="after")
    def valid_goal(self):
        safe_text(self.goal)
        if any(task.high>self.minutes for task in self.tasks):
            raise ValueError("单项预计上限不能超过本次可用时间。")
        return self


class StudyGenerate(Scope):
    goal: str = Field(min_length=1,max_length=140)
    level: Literal["beginner","some","review"]
    minutes: int = Field(ge=15,le=240)
    first_day: str = Field(pattern=DATE)
    at: str = Field(pattern=CLOCK)


class StudyPreview(Scope):
    operation_id: str = Field(pattern=ID)
    plan_id: str | None = Field(default=None,pattern=ID)
    revision: int | None = Field(default=None,ge=1)
    body: StudyBody
    basis: str = Field(default="",max_length=400)

    @model_validator(mode="after")
    def binding(self):
        if (self.plan_id is None)!=(self.revision is None):
            raise ValueError()
        return self


class StudyConfirm(Scope):
    preview_id: str = Field(pattern=ID)
    confirmed: Literal[True]


class StudyAdjust(PlanRevision):
    first_day: str = Field(pattern=DATE)
    at: str = Field(pattern=CLOCK)


class StudyEntry(PlanScope):
    slot: int = Field(ge=0,le=MAX_STUDY_TASKS - 1)
    operation_id: str = Field(pattern=ID)


class StudyLog(StudyEntry):
    origin: Literal["manual","external","chat"]
    note: str = Field(min_length=1,max_length=4000)
    minutes: int | None = Field(default=None,ge=1,le=720)
    progress: Literal["note","working","done"] = "note"
    confirmed: Literal[True]

    @model_validator(mode="after")
    def safe_note(self):
        safe_text(self.note)
        return self


class StudyTimer(StudyEntry):
    action: Literal["start","pause","resume","stop"]
    timer_id: str | None = Field(default=None,pattern=ID)
    timer_revision: int | None = Field(default=None,ge=0)

    @model_validator(mode="after")
    def target(self):
        if self.action=="start":
            if self.timer_id is not None or self.timer_revision is not None:
                raise ValueError()
        elif self.timer_id is None or self.timer_revision is None:
            raise ValueError()
        return self


def migrate_study(db):
    db.execute("""CREATE TABLE study_plans(
        id TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES profiles(id),revision INTEGER NOT NULL,created TEXT NOT NULL,
        UNIQUE(id,profile_id))""")
    db.execute("""CREATE TABLE study_revisions(
        plan_id TEXT NOT NULL REFERENCES study_plans(id),revision INTEGER NOT NULL,body TEXT NOT NULL,
        basis TEXT NOT NULL,created TEXT NOT NULL,PRIMARY KEY(plan_id,revision))""")
    db.execute("""CREATE TABLE study_tasks(
        plan_id TEXT NOT NULL,profile_id TEXT NOT NULL,slot INTEGER NOT NULL,
        action_id TEXT NOT NULL UNIQUE REFERENCES workspace_actions(id),PRIMARY KEY(plan_id,slot),
        FOREIGN KEY(plan_id,profile_id) REFERENCES study_plans(id,profile_id))""")
    db.execute("""CREATE TABLE study_logs(
        id TEXT PRIMARY KEY,plan_id TEXT NOT NULL,slot INTEGER NOT NULL,origin TEXT NOT NULL,
        note TEXT NOT NULL,minutes INTEGER,progress TEXT NOT NULL,created TEXT NOT NULL,
        FOREIGN KEY(plan_id,slot) REFERENCES study_tasks(plan_id,slot))""")
    db.execute("""CREATE TABLE study_timers(
        timer_id TEXT PRIMARY KEY REFERENCES timers(id),plan_id TEXT NOT NULL,slot INTEGER NOT NULL,
        FOREIGN KEY(plan_id,slot) REFERENCES study_tasks(plan_id,slot))""")
    db.execute("""CREATE TABLE study_previews(
        id TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES profiles(id),
        plan_id TEXT,revision INTEGER,body TEXT NOT NULL,basis TEXT NOT NULL,
        task_revisions TEXT NOT NULL,conflicts TEXT NOT NULL,receipt TEXT,created TEXT NOT NULL,
        FOREIGN KEY(plan_id,profile_id) REFERENCES study_plans(id,profile_id))""")
    db.execute("CREATE INDEX study_plans_profile ON study_plans(profile_id,created)")
    db.execute("CREATE INDEX study_logs_task ON study_logs(plan_id,slot,created)")
    db.execute("CREATE INDEX study_timers_task ON study_timers(plan_id,slot)")


def initial_plan(request):
    first = date.fromisoformat(request.first_day)
    goal = safe_text(request.goal)
    tiers = {
        "beginner": ("用自己的话解释一个基础概念，并写出一个最小示例。",
                     "按照示例完成一道小练习，记录卡住的步骤。",
                     "合上资料重做一遍，列出错误和下一步练习。"),
        "some": ("先独立做一道诊断题，标出已经会和还不确定的步骤。",
                 "选一个薄弱步骤，完成一项小型实践并留存结果。",
                 "比较预期和实际结果，总结一个可用于下次的检查方法。"),
        "review": ("闭卷写出三个要点，标记遗漏。",
                   "做一道变式练习并检查结果，说明与原案例的区别。",
                   "记录复盘结论，安排下一次复习。"),
    }
    tasks = []
    for index,(phase,detail) in enumerate(zip(("起步","动手","复盘"),tiers[request.level],strict=True)):
        high = max(10,round(request.minutes*(.65,.90,.55)[index]))
        tasks.append(StudyTask(title=f"{phase} · {goal}",phase=phase,detail=detail,
                     day=(first+timedelta(days=index)).isoformat(),at=request.at,low=max(5,round(high*.65)),high=high))
    return StudyBody(goal=goal,level=request.level,minutes=request.minutes,tasks=tasks)


class StudyStore:
    def __init__(self, store, tracking, timing):
        self.store,self.tracking,self.timing = store,tracking,timing

    @staticmethod
    def _plan(db, scope):
        row = db.execute("SELECT * FROM study_plans WHERE profile_id=? AND id=?",(scope.profile_id,scope.plan_id)).fetchone()
        if row is None:
            raise StoreError("未找到当前档案的学习计划。",404)
        return row

    @staticmethod
    def _body(db, plan_id, revision):
        row = db.execute("SELECT * FROM study_revisions WHERE plan_id=? AND revision=?",(plan_id,revision)).fetchone()
        if row is None:
            raise StoreError("未找到该计划的历史版本。",404)
        return {**dict(row),"body":json.loads(row["body"])}

    @staticmethod
    def _links(db, plan_id):
        rows = db.execute("""SELECT st.slot,a.id,a.revision,a.body FROM study_tasks st
            JOIN workspace_actions a ON a.id=st.action_id AND a.profile_id=st.profile_id
            WHERE st.plan_id=? ORDER BY st.slot""",(plan_id,))
        return [{**dict(row),"body":json.loads(row["body"])} for row in rows]

    def _conflicts(self, db, owner, target, tasks):
        windows = []
        for row in db.execute("SELECT id,revision FROM study_plans WHERE profile_id=? AND id<>?",(owner,target or "")):
            tasks_other = self._body(db,row["id"],row["revision"])["body"]["tasks"]
            windows.extend((slot,entry,False) for slot,entry in enumerate(tasks_other))
        windows.extend((slot,entry,True) for slot,entry in enumerate(tasks))
        spans = []
        for slot,entry,current in windows:
            start = datetime.combine(date.fromisoformat(entry["day"]),time.fromisoformat(entry["at"]))
            spans.append((start,start+timedelta(minutes=entry["high"]),entry["title"],current,slot))
        conflicts = set()
        spans.sort()
        for i,(start,end,title,current,slot) in enumerate(spans):
            for next_start,_,other,adjacent,next_slot in spans[i+1:]:
                if next_start>=end:
                    break
                if current or adjacent:
                    conflicts.add(f"{title} ↔ {other} · {max(start,next_start):%Y-%m-%d %H:%M}")
        return sorted(conflicts)[:20]

    def list(self, scope):
        with self.store.transaction() as db:
            self.store._profile(db,scope.profile_id)
            return {"today":hong_kong_today().isoformat(),"plans":[
                {"id":row["id"],"revision":row["revision"],"goal":self._body(db,row["id"],row["revision"])["body"]["goal"]}
                for row in db.execute("SELECT * FROM study_plans WHERE profile_id=? ORDER BY created DESC,id",(scope.profile_id,))]}

    def generate(self, request):
        with self.store.transaction() as db:
            self.store._profile(db,request.profile_id)
        return {"body":initial_plan(request).model_dump(),
                "basis":"按基础、目标及每次可用时间生成三个示例时间窗，保存前可修改。"}

    def preview(self, request):
        def insert(db):
            self.store._profile(db,request.profile_id)
            revisions = []
            if request.plan_id:
                plan = self._plan(db,request)
                if plan["revision"]!=request.revision:
                    raise StoreError("计划已有新版本，请重新读取后预览。",409)
                links = self._links(db,request.plan_id)
                if any(link["body"].get("status")=="merged" for link in links):
                    raise StoreError("有任务已在工作台合并，请保留原计划并新建。",409)
                revisions = [link["revision"] for link in links]
            body = request.body.model_dump()
            conflicts = self._conflicts(db,request.profile_id,request.plan_id,body["tasks"])
            preview = uuid4().hex
            db.execute("INSERT INTO study_previews VALUES(?,?,?,?,?,?,?,?,NULL,?)",
                       (preview,request.profile_id,request.plan_id,request.revision,encode(body),request.basis,
                        encode(revisions),encode(conflicts),now()))
            return {"preview_id":preview,"body":body,"conflicts":conflicts,"revision":(request.revision or 0)+1}
        if request.basis:
            safe_text(request.basis)
        return self.store._write("study_preview",request.model_dump(),insert)

    def confirm(self, request):
        with self.store.transaction(write=True) as db:
            row = db.execute("SELECT * FROM study_previews WHERE id=? AND profile_id=?",
                             (request.preview_id,request.profile_id)).fetchone()
            if row is None:
                raise StoreError("未找到当前档案的计划预览。",404)
            if row["receipt"]:
                return json.loads(row["receipt"])
            if datetime.now(timezone.utc)>=datetime.fromisoformat(row["created"])+PREVIEW_LIFETIME:
                raise StoreError("计划预览已过期，请重新预览。",409)
            body,plan_id = json.loads(row["body"]), row["plan_id"]
            if self._conflicts(db,request.profile_id,plan_id,body["tasks"])!=json.loads(row["conflicts"]):
                raise StoreError("时间冲突情况已经改变，请重新预览。",409)
            if plan_id:
                scope = PlanScope(profile_id=request.profile_id,plan_id=plan_id)
                plan,links = self._plan(db,scope),self._links(db,plan_id)
                if plan["revision"]!=row["revision"] or [link["revision"] for link in links]!=json.loads(row["task_revisions"]):
                    raise StoreError("计划或关联任务已改变，请重新读取。",409)
                if len(body["tasks"]) < len(links):
                    raise StoreError("已保存计划不支持删减已有任务，可修改内容或追加新任务；如需全新结构请新建计划。",422)
                revision = plan["revision"]+1
                db.execute("UPDATE study_plans SET revision=? WHERE id=?",(revision,plan_id))
                for link,task in zip(links,body["tasks"][:len(links)],strict=True):
                    self.tracking._update_task(db,request.profile_id,link,
                        {**link["body"],"title":task["title"],"detail":task["detail"]},"study_revision")
                for slot,task in enumerate(body["tasks"][len(links):],start=len(links)):
                    action_id = self.tracking.create_study_task(db,request.profile_id,TaskText(title=task["title"],detail=task["detail"]))
                    db.execute("INSERT INTO study_tasks VALUES(?,?,?,?)",(plan_id,request.profile_id,slot,action_id))
            else:
                plan_id,revision = uuid4().hex,1
                db.execute("INSERT INTO study_plans VALUES(?,?,?,?)",(plan_id,request.profile_id,revision,now()))
                for slot,task in enumerate(body["tasks"]):
                    action_id = self.tracking.create_study_task(db,request.profile_id,TaskText(title=task["title"],detail=task["detail"]))
                    db.execute("INSERT INTO study_tasks VALUES(?,?,?,?)",(plan_id,request.profile_id,slot,action_id))
            db.execute("INSERT INTO study_revisions VALUES(?,?,?,?,?)",(plan_id,revision,row["body"],row["basis"],now()))
            result = {"plan_id":plan_id,"revision":revision,"saved":True}
            db.execute("UPDATE study_previews SET receipt=? WHERE id=?",(encode(result),request.preview_id))
            return result

    def _progress(self, db, plan, owner):
        active = self.timing.active(db,owner)
        groups = []
        for link in self._links(db,plan):
            slot = link["slot"]
            logs = [dict(row) for row in db.execute("""SELECT * FROM study_logs WHERE plan_id=? AND slot=?
                    ORDER BY created,id""",(plan,slot))]
            totals = db.execute("""SELECT SUM(t.elapsed_ms) FROM study_timers st JOIN timers t ON t.id=st.timer_id
                    WHERE st.plan_id=? AND st.slot=? AND t.status IN ('completed','stopped')""",(plan,slot)).fetchone()
            timer_ms = totals[0]
            confirmed_minutes = [log["minutes"] for log in logs if log["minutes"] is not None]
            # Manual minutes represent extra, distinct sessions. Note-only entries leave time unknown.
            actual_ms = (timer_ms or 0)+sum(confirmed_minutes)*60000 if timer_ms is not None or confirmed_minutes else None
            linked = active if active and db.execute("SELECT 1 FROM study_timers WHERE timer_id=? AND plan_id=? AND slot=?",
                                                     (active["id"],plan,slot)).fetchone() else None
            status = link["body"].get("status","pending")
            if status=="pending" and any(log["progress"]=="working" for log in logs):
                status = "working"
            groups.append({"slot":slot,"action_id":link["id"],"status":status,"logs":logs,
                           "actual_ms":actual_ms,"timer":linked})
        return groups,active is not None

    def view(self, request):
        with self.store.transaction(write=True) as db:
            plan = self._plan(db,request)
            current = self._body(db,request.plan_id,plan["revision"])
            progress,busy = self._progress(db,request.plan_id,request.profile_id)
            history = [dict(row) for row in db.execute("""SELECT revision,created,basis FROM study_revisions
                WHERE plan_id=? ORDER BY revision DESC""",(request.plan_id,))]
            return {"id":plan["id"],"revision":plan["revision"],"body":current["body"],"basis":current["basis"],
                    "progress":progress,"timer_busy":busy,"history":history}

    def history(self, request):
        with self.store.transaction() as db:
            self._plan(db,request)
            return self._body(db,request.plan_id,request.revision)

    def adjust(self, request):
        with self.store.transaction(write=True) as db:
            plan = self._plan(db,request)
            if plan["revision"]!=request.revision:
                raise StoreError("计划已更新，请重新读取。",409)
            body = self._body(db,request.plan_id,request.revision)["body"]
            progress,_ = self._progress(db,request.plan_id,request.profile_id)
        ratios = []
        for row,task in zip(progress,body["tasks"],strict=True):
            if row["status"]=="completed" and row["actual_ms"] is not None and row["actual_ms"]>=60000:
                ratios.append((row["actual_ms"]/60000)/((task["low"]+task["high"])/2))
        pace = min(2,max(.5,median(ratios))) if ratios else 1
        first = date.fromisoformat(request.first_day)
        changed = 0
        for row,task in zip(progress,body["tasks"],strict=True):
            if row["status"] in {"completed","merged"}:
                continue
            if ratios:
                task["low"] = min(body["minutes"],max(5,round(task["low"]*pace)))
                task["high"] = min(body["minutes"],max(task["low"],round(task["high"]*pace)))
            task.update(day=(first+timedelta(days=changed)).isoformat(),at=request.at)
            changed += 1
        if not changed:
            raise StoreError("所有任务均已结束，无待重新排期的任务。",409)
        basis = (f"参考 {len(ratios)} 个已完成且有实测用时的任务生成建议。样本有限，预计上限受可用时间约束。"
                 if ratios else "没有可用于重新估时的完成记录，保留原预计区间，仅提出新排期。")
        return {"body":body,"basis":basis}

    def log(self, request, *, db=None):
        def insert(db):
            self._plan(db,request)
            links = self._links(db,request.plan_id)
            if request.slot >= len(links):
                raise StoreError("未找到该学习任务。",404)
            task = links[request.slot]
            if task["body"].get("status")=="merged":
                raise StoreError("关联任务已合并，不能继续记录。",409)
            id = uuid4().hex
            db.execute("INSERT INTO study_logs VALUES(?,?,?,?,?,?,?,?)",(id,request.plan_id,request.slot,request.origin,
                       request.note.strip(),request.minutes,request.progress,now()))
            if request.progress=="done":
                self.tracking._update_task(db,request.profile_id,task,{**task["body"],"status":"completed"},"study_progress")
            return {"id":id,"saved":True}
        return insert(db) if db is not None else self.store._write("study_log",request.model_dump(),insert)

    def chat_log_preview(self, db, owner, title):
        rows = db.execute("""SELECT t.plan_id,t.slot,a.revision,a.body FROM study_tasks t
            JOIN workspace_actions a ON a.id=t.action_id AND a.profile_id=t.profile_id WHERE t.profile_id=?""",(owner,))
        matches = []
        for row in rows:
            body = json.loads(row["body"])
            if body["title"]==title and body.get("status")!="merged":
                matches.append(dict(row))
        if len(matches)!=1:
            raise StoreError("请使用唯一的完整学习任务名称，可在学习计划页查看。",422)
        return matches[0]

    def timer(self, request):
        def operation(db):
            self._plan(db,request)
            links = self._links(db,request.plan_id)
            if request.slot >= len(links):
                raise StoreError("未找到该学习任务。",404)
            task = links[request.slot]
            if request.action=="start":
                if task["body"].get("status") in {"merged","completed"}:
                    raise StoreError("当前任务已结束。",409)
                result = self.timing.start(StartTimer(profile_id=request.profile_id,mode="stopwatch",
                                                      operation_id=request.operation_id),db=db)
                db.execute("INSERT INTO study_timers VALUES(?,?,?)",(result["timer"]["id"],request.plan_id,request.slot))
                return result
            if not db.execute("SELECT 1 FROM study_timers WHERE timer_id=? AND plan_id=? AND slot=?",
                              (request.timer_id,request.plan_id,request.slot)).fetchone():
                raise StoreError("计时与该学习任务无关。",404)
            return self.timing.control(ControlTimer(profile_id=request.profile_id,timer_id=request.timer_id,
                revision=request.timer_revision,action=request.action,operation_id=request.operation_id),db=db)
        return self.store._write("study_timer",request.model_dump(),operation)
