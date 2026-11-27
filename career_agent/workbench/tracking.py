"""岗位偏好、不可变比较、共享任务和显式投递历史。"""

import hashlib
import json
from uuid import uuid4

from career_agent.workbench.lifecycle import visible_table
from career_agent.workbench.priority import RULE_VERSION, hong_kong_today, rank_jobs
from career_agent.workbench.storage import StoreError, encode, now


def migrate_tracking(db):
    # 重建仅放宽提案来源约束，原ID/正文/回执保留；升级整体仍在外层备份后的事务内。
    db.execute("ALTER TABLE workspace_actions RENAME TO workspace_actions_v2")
    db.execute("""CREATE TABLE workspace_actions(id TEXT PRIMARY KEY,proposal_id TEXT UNIQUE REFERENCES action_proposals(id),
        profile_id TEXT NOT NULL REFERENCES profiles(id),body TEXT NOT NULL,created TEXT NOT NULL,
        revision INTEGER NOT NULL DEFAULT 0,updated TEXT NOT NULL,gap_key TEXT,UNIQUE(profile_id,gap_key))""")
    db.execute("INSERT INTO workspace_actions(id,proposal_id,profile_id,body,created,revision,updated) SELECT id,proposal_id,profile_id,body,created,0,created FROM workspace_actions_v2")
    db.execute("DROP TABLE workspace_actions_v2")
    for statement in (
        "CREATE TABLE preferences(profile_id TEXT PRIMARY KEY REFERENCES profiles(id),revision INTEGER NOT NULL,body TEXT NOT NULL,updated TEXT NOT NULL)",
        """CREATE TABLE job_states(profile_id TEXT NOT NULL,document_id TEXT NOT NULL,revision INTEGER NOT NULL,
            availability TEXT NOT NULL,application_status TEXT NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(profile_id,document_id),
            FOREIGN KEY(document_id,profile_id) REFERENCES documents(id,profile_id))""",
        """CREATE TABLE job_events(id TEXT PRIMARY KEY,profile_id TEXT NOT NULL,document_id TEXT NOT NULL,body TEXT NOT NULL,created TEXT NOT NULL,
            FOREIGN KEY(document_id,profile_id) REFERENCES documents(id,profile_id))""",
        """CREATE TABLE task_events(id TEXT PRIMARY KEY,action_id TEXT NOT NULL REFERENCES workspace_actions(id),
            profile_id TEXT NOT NULL REFERENCES profiles(id),body TEXT NOT NULL,created TEXT NOT NULL)""",
        """CREATE TABLE workflow_previews(id TEXT PRIMARY KEY,profile_id TEXT NOT NULL REFERENCES profiles(id),payload TEXT NOT NULL,
            response TEXT,digest TEXT,created TEXT NOT NULL)""",
        "CREATE INDEX job_events_owner ON job_events(profile_id,document_id,created)",
        "CREATE INDEX task_events_owner ON task_events(profile_id,action_id,created)",
    ):
        db.execute(statement)
    for row in db.execute("SELECT * FROM workspace_actions").fetchall():
        task_event(db, row["profile_id"], row["id"], "legacy_import", None, json.loads(row["body"]))


def task_event(db, profile_id, action_id, kind, before, after):
    db.execute("INSERT INTO task_events VALUES(?,?,?,?,?)", (uuid4().hex, action_id, profile_id,
               encode({"kind": kind, "before": before, "after": after}), now()))


class TrackingStore:
    def __init__(self, store, today=None):
        self.store, self.today = store, today or hong_kong_today

    @staticmethod
    def _preferences(db, profile_id):
        row = db.execute("SELECT * FROM preferences WHERE profile_id=?", (profile_id,)).fetchone()
        return {"revision": row["revision"], "body": json.loads(row["body"])} if row else {"revision": 0, "body": {"directions": [], "cities": []}}

    @staticmethod
    def _state(db, profile_id, document_id):
        row = db.execute("SELECT * FROM job_states WHERE profile_id=? AND document_id=?", (profile_id, document_id)).fetchone()
        return dict(row) if row else {"profile_id": profile_id, "document_id": document_id, "revision": 0, "availability": "open", "application_status": "未投递", "updated": None}

    def preferences(self, profile_id):
        with self.store.transaction() as db:
            self.store._profile(db, profile_id)
            return self._preferences(db, profile_id)

    def save_preferences(self, request):
        def operation(db):
            self.store._profile(db, request.profile_id)
            previous = self._preferences(db, request.profile_id)
            if previous["revision"] != request.revision:
                raise StoreError("偏好已在其他页面更新，请重新读取后核对。", 409)
            revision = request.revision + 1
            db.execute("INSERT INTO preferences VALUES(?,?,?,?) ON CONFLICT(profile_id) DO UPDATE SET revision=excluded.revision,body=excluded.body,updated=excluded.updated",
                       (request.profile_id, revision, encode(request.body.model_dump()), now()))
            return {"saved": True, "revision": revision}
        return self.store._write("save_preferences", request.model_dump(), operation)

    @staticmethod
    def _run(db, profile_id, run_id, kind):
        row = db.execute("SELECT * FROM runs WHERE id=? AND profile_id=?", (run_id, profile_id)).fetchone()
        if row is None or row["status"] != "completed" or json.loads(row["context"]).get("kind") != kind:
            raise StoreError("未找到当前档案的完整结果。", 404)
        return {**dict(row), "context": json.loads(row["context"]), "result": json.loads(row["result"])}

    def compare(self, request):
        def operation(db):
            analysis = self._run(db, request.profile_id, request.analysis_id, "rule_analysis")
            preferences = self._preferences(db, request.profile_id)
            if preferences["revision"] != request.preference_revision:
                raise StoreError("偏好已改变，请重新读取后再比较。", 409)
            snapshots = analysis["context"]["snapshots"][1:]
            ids = [s["document_id"] for s in snapshots]
            if len(set(ids)) != len(ids):
                raise StoreError("比较时每个岗位只能选择一个版本，请重新选择版本分析。", 422)
            states = {doc: self._state(db, request.profile_id, doc) for doc in ids}
            joined = {doc: (self.store._document(db, request.profile_id, doc)["created"], doc) for doc in ids}
            today = self.today()
            rows = rank_jobs(snapshots, analysis["result"], preferences["body"], states, joined, today)
            context = {"kind": "priority_comparison", "analysis_id": request.analysis_id, "rule_version": RULE_VERSION,
                       "calculated_on": today.isoformat(), "preferences": preferences, "analysis_context": analysis["context"],
                       "reports": analysis["result"], "job_states": states}
            comparison_id = uuid4().hex
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", (comparison_id, request.profile_id, "completed", encode(context), encode(rows), now()))
            return {"comparison_id": comparison_id, "saved": True}
        return self.store._write("compare_jobs", request.model_dump(), operation)

    def comparisons(self, profile_id):
        with self.store.transaction() as db:
            self.store._profile(db, profile_id)
            return [{"comparison_id": row["id"], "created": row["created"], "titles": [r["title"] for r in json.loads(row["result"])]}
                    for row in db.execute("SELECT * FROM runs WHERE profile_id=? ORDER BY created DESC,id", (profile_id,))
                    if json.loads(row["context"]).get("kind") == "priority_comparison"]

    def comparison(self, request):
        with self.store.transaction() as db:
            result = self._run(db, request.profile_id, request.comparison_id, "priority_comparison")
            context = result["context"]
            changes = []
            if self._preferences(db, request.profile_id)["revision"] != context["preferences"]["revision"]:
                changes.append("偏好已更新")
            if any(self._state(db, request.profile_id, doc)["revision"] != state["revision"] for doc, state in context["job_states"].items()):
                changes.append("岗位状态已更新")
            if any(db.execute("SELECT 1 FROM versions WHERE document_id=? AND number>?", (s["document_id"], s["number"])).fetchone()
                   for s in context["analysis_context"]["snapshots"]):
                changes.append("资料已有新版本")
            if context["calculated_on"] != self.today().isoformat():
                changes.append("计算日期为历史日期")
            return {**result, "changes_since": changes}

    def jobs(self, profile_id):
        documents = self.store.overview(profile_id)
        with self.store.transaction() as db:
            return [{**doc, "state": self._state(db, profile_id, doc["id"])} for doc in documents if doc["kind"] == "jd"]

    def set_job_state(self, request, *, db=None):
        def operation(db):
            doc = self.store._document(db, request.profile_id, request.document_id)
            if doc["kind"] != "jd":
                raise StoreError("只能修改岗位的投递状态。", 422)
            previous = self._state(db, request.profile_id, request.document_id)
            if previous["revision"] != request.revision:
                raise StoreError("岗位状态已在其他页面改变，请重新读取后核对。", 409)
            if (previous["availability"], previous["application_status"]) == (request.availability, request.application_status):
                return {"saved": True, "changed": False, "revision": request.revision}
            after = {**previous, "revision": request.revision + 1, "availability": request.availability,
                     "application_status": request.application_status, "updated": now()}
            db.execute("INSERT INTO job_states VALUES(?,?,?,?,?,?) ON CONFLICT(profile_id,document_id) DO UPDATE SET revision=excluded.revision,availability=excluded.availability,application_status=excluded.application_status,updated=excluded.updated",
                       tuple(after[k] for k in ("profile_id", "document_id", "revision", "availability", "application_status", "updated")))
            db.execute("INSERT INTO job_events VALUES(?,?,?,?,?)", (uuid4().hex, request.profile_id, request.document_id,
                       encode({"before": previous, "after": after, "note": request.note}), now()))
            return {"saved": True, "changed": True, "revision": after["revision"]}
        return operation(db) if db is not None else self.store._write("set_job_state", request.model_dump(), operation)

    @staticmethod
    def create_chat_task(db, profile_id, task):
        return TrackingStore._create_local_task(db,profile_id,task,"free_chat","create_chat_task")

    @staticmethod
    def create_study_task(db, profile_id, task):
        return TrackingStore._create_local_task(db,profile_id,task,"study_plan","create_study_task")

    @staticmethod
    def _create_local_task(db, profile_id, task, origin, event):
        action_id, timestamp = uuid4().hex, now()
        body = {**task.model_dump(), "job_version_ids": [], "source_mode": "local",
                "origin": origin, "status": "pending"}
        db.execute("INSERT INTO workspace_actions(id,profile_id,body,created,updated) VALUES(?,?,?,?,?)",
                   (action_id, profile_id, encode(body), timestamp, timestamp))
        task_event(db, profile_id, action_id, event, None, body)
        return action_id

    def job_history(self, request):
        with self.store.transaction() as db:
            self.store._document(db, request.profile_id, request.document_id)
            return [{"created": r["created"], "body": json.loads(r["body"])} for r in db.execute(
                "SELECT * FROM job_events WHERE profile_id=? AND document_id=? ORDER BY created,rowid", (request.profile_id, request.document_id))]

    @staticmethod
    def _task(db, profile_id, action_id):
        table = visible_table(db,"workspace_actions")
        row = db.execute(f"SELECT * FROM {table} WHERE id=? AND profile_id=?", (action_id, profile_id)).fetchone()
        if row is None:
            raise StoreError("未找到当前档案的行动。", 404)
        return {**dict(row), "body": json.loads(row["body"])}

    def _canonical(self, db, profile_id, task):
        visited = set()
        while task["body"].get("status") == "merged":
            if task["id"] in visited:
                raise StoreError("行动合并关系需核对，未写入。", 409)
            visited.add(task["id"])
            task = self._task(db, profile_id, task["body"]["merged_into"])
        return task

    def tasks(self, profile_id):
        with self.store.transaction() as db:
            self.store._profile(db, profile_id)
            result = []
            table = visible_table(db,"workspace_actions")
            for row in db.execute(f"SELECT * FROM {table} WHERE profile_id=? ORDER BY created,id", (profile_id,)):
                body, links = json.loads(row["body"]), []
                for version_id in body["job_version_ids"]:
                    version = db.execute("SELECT body,number FROM versions WHERE id=? AND profile_id=?", (version_id, profile_id)).fetchone()
                    if version:
                        links.append({"title": json.loads(version["body"])["title"], "number": version["number"]})
                result.append({"action_id": row["id"], "body": body, "revision": row["revision"], "created": row["created"], "links": links})
            return result

    def preview_tasks(self, request):
        def operation(db):
            comparison = self._run(db, request.profile_id, request.comparison_id, "priority_comparison")
            context, grouped = comparison["context"], {}
            active = {row["version_id"] for row in comparison["result"] if row["group"] == "active"}
            for snapshot, report in zip(context["analysis_context"]["snapshots"][1:], context["reports"], strict=True):
                if snapshot["version_id"] not in active:
                    continue
                for match in report["matches"]:
                    if match["category"] != "required" or match["status"] == "matched":
                        continue
                    category = {"unverified": "verify", "missing": "collect", "partial": "improve"}[match["status"]]
                    key = category + ":" + match["skill_id"]
                    if len(key) > 200 or len(match["skill_id"]) > 180:
                        raise StoreError("技能标识过长，请先校对结构化资料后重新分析。", 422)
                    if key not in grouped:
                        label = {"verify": "核对", "collect": "补充", "improve": "完善"}[category]
                        grouped[key] = {"key": key, "title": label + match["skill_id"] + "关联证据", "detail": "对照原资料人工" + label + "来源与练习/项目材料，不自动提升能力或核实状态。",
                                        "job_version_ids": [], "job_titles": [], "existing_action_id": None, "existing_revision": None}
                    if snapshot["version_id"] not in grouped[key]["job_version_ids"]:
                        grouped[key]["job_version_ids"].append(snapshot["version_id"])
                        grouped[key]["job_titles"].append(snapshot["body"]["title"] + " · V" + str(snapshot["number"]))
            if len(grouped) > 100:
                raise StoreError("差距行动超过100项，请选择更少岗位进行比较。", 422)
            for item in grouped.values():
                row = db.execute("SELECT id FROM workspace_actions WHERE profile_id=? AND gap_key=?", (request.profile_id, item["key"])).fetchone()
                if row:
                    task = self._canonical(db, request.profile_id, self._task(db, request.profile_id, row["id"]))
                    item.update(existing_action_id=task["id"], existing_revision=task["revision"], title=task["body"]["title"], detail=task["body"]["detail"])
            payload = {"comparison_id": request.comparison_id, "items": list(grouped.values())}
            preview_id = uuid4().hex
            db.execute("INSERT INTO workflow_previews VALUES(?,?,?,NULL,NULL,?)", (preview_id, request.profile_id, encode(payload), now()))
            return {"preview_id": preview_id, **payload, "saved": True}
        return self.store._write("preview_tasks", request.model_dump(), operation)

    def confirm_tasks(self, request):
        def operation(db):
            preview = db.execute("SELECT * FROM workflow_previews WHERE id=? AND profile_id=?", (request.preview_id, request.profile_id)).fetchone()
            if preview is None:
                raise StoreError("未找到当前档案的行动预览。", 404)
            items = [item.model_dump() for item in request.items]
            digest = hashlib.sha256(encode(items).encode()).hexdigest()
            if preview["response"]:
                if preview["digest"] != digest:
                    raise StoreError("此预览已确认，请重新预览最新行动。", 409)
                return json.loads(preview["response"])
            payload = json.loads(preview["payload"])
            available = {item["key"]: item for item in payload["items"]}
            if len({item["key"] for item in items}) != len(items) or any(item["key"] not in available for item in items):
                raise StoreError("行动选择与原预览不一致，未写入。", 422)
            edits = {}
            for item in items:
                original = available[item["key"]]
                existing = db.execute("SELECT id FROM workspace_actions WHERE profile_id=? AND gap_key=?", (request.profile_id, item["key"])).fetchone()
                task = self._canonical(db, request.profile_id, self._task(db, request.profile_id, existing["id"])) if existing else None
                if (task["id"] if task else None) != original["existing_action_id"] or (task["revision"] if task else None) != original["existing_revision"]:
                    raise StoreError("关联行动已改变；请重新预览，整批未写入。", 409)
                if task:
                    text = (item["title"], item["detail"])
                    if task["id"] in edits and edits[task["id"]] != text:
                        raise StoreError("多个差距已合入同一行动，请使用一致的标题与内容或只勾选其中一项。", 422)
                    edits[task["id"]] = text
            saved = []
            for item in items:
                original = available[item["key"]]
                task = self._task(db, request.profile_id, original["existing_action_id"]) if original["existing_action_id"] else None
                if task:
                    body = {**task["body"], "title": item["title"], "detail": item["detail"],
                            "job_version_ids": list(dict.fromkeys(task["body"]["job_version_ids"] + original["job_version_ids"])),
                            "comparison_ids": list(dict.fromkeys(task["body"].get("comparison_ids", []) + [payload["comparison_id"]]))}
                    self._update_task(db, request.profile_id, task, body, "link_gap")
                    action_id = task["id"]
                else:
                    action_id, timestamp = uuid4().hex, now()
                    body = {"title": item["title"], "detail": item["detail"], "job_version_ids": original["job_version_ids"],
                            "source_mode": "rules", "origin": "rule_gap", "status": "pending", "comparison_id": payload["comparison_id"], "comparison_ids": [payload["comparison_id"]]}
                    db.execute("INSERT INTO workspace_actions(id,profile_id,body,created,updated,gap_key) VALUES(?,?,?,?,?,?)",
                               (action_id, request.profile_id, encode(body), timestamp, timestamp, item["key"]))
                    task_event(db, request.profile_id, action_id, "create_gap", None, body)
                saved.append(action_id)
            result = {"saved": True, "action_ids": list(dict.fromkeys(saved))}
            db.execute("UPDATE workflow_previews SET response=?,digest=? WHERE id=?", (encode(result), digest, request.preview_id))
            return result
        return self.store._write("confirm_tasks", request.model_dump(), operation)

    @staticmethod
    def _update_task(db, profile_id, task, body, kind):
        if body == task["body"]:
            return task["revision"]
        revision = task["revision"] + 1
        db.execute("UPDATE workspace_actions SET body=?,revision=?,updated=? WHERE id=? AND profile_id=?", (encode(body), revision, now(), task["id"], profile_id))
        task_event(db, profile_id, task["id"], kind, task["body"], body)
        return revision

    def edit_task(self, request, *, db=None):
        def operation(db):
            task = self._task(db, request.profile_id, request.action_id)
            if task["revision"] != request.revision or task["body"].get("status") == "merged":
                raise StoreError("行动已改变或合并，请重新读取核对。", 409)
            revision = self._update_task(db, request.profile_id, task, {**task["body"], "title": request.title, "detail": request.detail, "status": request.status}, "edit")
            return {"saved": True, "action_id": request.action_id, "revision": revision}
        return operation(db) if db is not None else self.store._write("edit_task", request.model_dump(), operation)

    def merge_tasks(self, request):
        def operation(db):
            source, target = [self._task(db, request.profile_id, value) for value in (request.action_id, request.target_action_id)]
            if source["id"] == target["id"] or source["revision"] != request.revision or target["revision"] != request.target_revision or any(t["body"].get("status") == "merged" for t in (source, target)):
                raise StoreError("行动已改变、合并或选择了自身，请重新核对。", 409)
            self._update_task(db, request.profile_id, target, {**target["body"], "job_version_ids": list(dict.fromkeys(target["body"]["job_version_ids"] + source["body"]["job_version_ids"])),
                "merged_from": list(dict.fromkeys(target["body"].get("merged_from", []) + [source["id"]])),
                "comparison_ids": list(dict.fromkeys(target["body"].get("comparison_ids", []) + source["body"].get("comparison_ids", [])))}, "merge_target")
            self._update_task(db, request.profile_id, source, {**source["body"], "status": "merged", "merged_into": target["id"]}, "merge_source")
            return {"saved": True, "action_id": target["id"]}
        return self.store._write("merge_tasks", request.model_dump(), operation)

    def task_history(self, request):
        with self.store.transaction() as db:
            self._task(db, request.profile_id, request.action_id)
            return [{"created": r["created"], "body": json.loads(r["body"])} for r in db.execute(
                "SELECT * FROM task_events WHERE action_id=? AND profile_id=? ORDER BY created,rowid", (request.action_id, request.profile_id))]
