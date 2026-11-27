"""事务化本机资料存储：归属、修订、不可变版本和可重试确认。"""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from career_agent.workbench.models import validate_snapshot


SCHEMA_VERSION = 11


class StoreError(ValueError):
    def __init__(self, message="资料存储暂不可用；未确认保存，请保留当前编辑后重试。", status=503):
        super().__init__(message)
        self.status = status


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def now():
    return datetime.now(timezone.utc).isoformat()


def default_data_dir():
    root = os.environ.get("LOCALAPPDATA")
    if not root:
        raise StoreError("未找到本机数据目录，请通过启动参数明确指定。")
    return Path(root) / "CareerAgent"


class WorkspaceStore:
    def __init__(self, data_dir):
        self.path = Path(data_dir).resolve() / "workspace.sqlite3"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.connection() as db:
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version > SCHEMA_VERSION:
                    raise StoreError("资料库由更新版本创建，请使用对应版本程序；未改动资料库。")
                if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise StoreError("资料库检查失败；请保留原文件并使用已知备份恢复。")
                tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                if version == 0 and tables:
                    raise StoreError("未识别的资料库结构；未自动覆盖或创建替代空库。")
                if version < SCHEMA_VERSION:
                    if tables or self.path.stat().st_size:
                        self._backup(db)
                    db.execute("BEGIN IMMEDIATE")
                    try:
                        self._migrate(db, version)
                        db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
                        db.commit()
                    except Exception:
                        db.rollback()
                        raise
        except StoreError:
            raise
        except (sqlite3.Error, OSError, ValueError):
            raise StoreError("资料库初始化或升级失败；已停止工作台，未自动重建空库。") from None

    @contextmanager
    def connection(self):
        db = None
        try:
            db = sqlite3.connect(self.path, timeout=3, isolation_level=None)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            if db is not None:
                db.close()

    @contextmanager
    def transaction(self, *, write=False):
        try:
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                try:
                    yield db
                    db.commit()
                except Exception:
                    db.rollback()
                    raise
        except sqlite3.Error:
            raise StoreError() from None

    def _backup(self, db):
        destination = self.path.with_name(self.path.name + ".backup-" + uuid4().hex)
        with closing(sqlite3.connect(destination)) as backup:
            db.backup(backup)

    def _migrate(self, db, version):
        """每次升级在同一事务内执行；未来迁移仍须先备份，不使用executescript隐式提交。"""
        self._migrate_legacy(db, version)
        if version < 5 <= SCHEMA_VERSION:
            from career_agent.workbench.free_chat import migrate_free_chat
            migrate_free_chat(db)
        if version < 6 <= SCHEMA_VERSION:
            from career_agent.workbench.free_operations import migrate_free_operations
            migrate_free_operations(db)
        if version < 7 <= SCHEMA_VERSION:
            from career_agent.workbench.free_memory import migrate_free_memory
            from career_agent.workbench.free_attachments import migrate_free_attachments
            migrate_free_memory(db)
            migrate_free_attachments(db)
        if version < 8 <= SCHEMA_VERSION:
            from career_agent.workbench.free_research import migrate_free_research
            migrate_free_research(db)
        if version < 9 <= SCHEMA_VERSION:
            from career_agent.workbench.study import migrate_study
            migrate_study(db)
        if version < 10 <= SCHEMA_VERSION:
            from career_agent.workbench.lifecycle import migrate_lifecycle
            migrate_lifecycle(db)
        if version < 11 <= SCHEMA_VERSION:
            from career_agent.workbench.free_chat import migrate_free_chat_v11
            migrate_free_chat_v11(db)

    def _migrate_legacy(self, db, version):
        from career_agent.workbench.timing import migrate_timing
        if version >= 4:
            return
        if version == 3:
            migrate_timing(db)
            return
        if version == 1:
            from career_agent.workbench.chat_storage import migrate_chat
            migrate_chat(db)
            from career_agent.workbench.tracking import migrate_tracking
            migrate_tracking(db)
            migrate_timing(db)
            return
        if version == 2:
            from career_agent.workbench.tracking import migrate_tracking
            migrate_tracking(db)
            migrate_timing(db)
            return
        if version != 0:
            raise StoreError("没有对应的资料库升级路径。")
        statements = [
            "CREATE TABLE profiles(id TEXT PRIMARY KEY, label TEXT NOT NULL, created TEXT NOT NULL)",
            """CREATE TABLE documents(
                id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
                kind TEXT NOT NULL CHECK(kind IN ('resume','jd')), created TEXT NOT NULL,
                UNIQUE(id,profile_id))""",
            """CREATE TABLE drafts(
                document_id TEXT PRIMARY KEY, profile_id TEXT NOT NULL, revision INTEGER NOT NULL,
                body TEXT NOT NULL, updated TEXT NOT NULL,
                FOREIGN KEY(document_id,profile_id) REFERENCES documents(id,profile_id))""",
            """CREATE TABLE versions(
                id TEXT PRIMARY KEY, document_id TEXT NOT NULL, profile_id TEXT NOT NULL,
                number INTEGER NOT NULL, body TEXT NOT NULL, analysis_ready INTEGER NOT NULL,
                created TEXT NOT NULL, draft_revision INTEGER NOT NULL,
                UNIQUE(document_id,number), UNIQUE(document_id,draft_revision), UNIQUE(id,profile_id),
                FOREIGN KEY(document_id,profile_id) REFERENCES documents(id,profile_id))""",
            """CREATE TABLE receipts(
                operation_id TEXT PRIMARY KEY, action TEXT NOT NULL, digest TEXT NOT NULL,
                response TEXT NOT NULL, created TEXT NOT NULL)""",
            """CREATE TABLE runs(
                id TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id),
                status TEXT NOT NULL CHECK(status IN ('running','completed','failed','interrupted')),
                context TEXT NOT NULL, result TEXT, created TEXT NOT NULL)""",
            "CREATE INDEX documents_owner ON documents(profile_id)",
            "CREATE INDEX versions_owner ON versions(profile_id,document_id)",
        ]
        for statement in statements:
            db.execute(statement)
        from career_agent.workbench.chat_storage import migrate_chat
        migrate_chat(db)
        from career_agent.workbench.tracking import migrate_tracking
        migrate_tracking(db)
        migrate_timing(db)

    @staticmethod
    def _profile(db, profile_id):
        if not db.execute("SELECT 1 FROM profiles WHERE id=?", (profile_id,)).fetchone():
            raise StoreError("未找到当前档案。", 404)

    @staticmethod
    def _document(db, profile_id, document_id):
        row = db.execute("SELECT * FROM documents WHERE id=? AND profile_id=?", (document_id, profile_id)).fetchone()
        if row is None:
            raise StoreError("未找到当前档案的资料。", 404)
        return row

    def _write(self, action, payload, operation):
        """相同操作标识返回已提交结果；不同载荷复用标识则拒绝。"""
        digest = hashlib.sha256(encode(payload).encode("utf-8")).hexdigest()
        with self.transaction(write=True) as db:
            prior = db.execute("SELECT * FROM receipts WHERE operation_id=?", (payload["operation_id"],)).fetchone()
            if prior:
                if prior["action"] != action or prior["digest"] != digest:
                    raise StoreError("操作标识已用于其他内容，请重新读取当前资料。", 409)
                return json.loads(prior["response"])
            result = operation(db)
            db.execute("INSERT INTO receipts VALUES(?,?,?,?,?)",
                       (payload["operation_id"], action, digest, encode(result), now()))
            return result

    def create_profile(self, request):
        payload = request.model_dump()
        def operation(db):
            profile_id = uuid4().hex
            db.execute("INSERT INTO profiles VALUES(?,?,?)", (profile_id, request.label.strip(), now()))
            return {"id": profile_id, "label": request.label.strip(), "saved": True}
        return self._write("create_profile", payload, operation)

    def profiles(self):
        with self.transaction() as db:
            return [dict(row) for row in db.execute("SELECT * FROM profiles ORDER BY created,id")]

    def overview(self, profile_id):
        with self.transaction() as db:
            self._profile(db, profile_id)
            result = []
            rows = db.execute("""SELECT d.id,d.kind,d.created,f.revision,f.body,f.updated,
                (SELECT COUNT(*) FROM versions v WHERE v.document_id=d.id) AS version_count
                FROM documents d JOIN drafts f ON f.document_id=d.id
                WHERE d.profile_id=? ORDER BY d.created,d.id""", (profile_id,))
            for row in rows:
                item = dict(row)
                body = json.loads(item.pop("body"))
                item.update(title=body["title"], metadata=body["metadata"])
                result.append(item)
            return result

    def document(self, profile_id, document_id):
        with self.transaction() as db:
            document = dict(self._document(db, profile_id, document_id))
            draft = dict(db.execute("SELECT * FROM drafts WHERE document_id=? AND profile_id=?",
                                    (document_id, profile_id)).fetchone())
            draft["body"] = json.loads(draft["body"])
            versions = []
            for row in db.execute("SELECT * FROM versions WHERE document_id=? AND profile_id=? ORDER BY number DESC",
                                  (document_id, profile_id)):
                item = dict(row)
                item["body"] = json.loads(item["body"])
                item["analysis_ready"] = bool(item["analysis_ready"])
                versions.append(item)
            return {"document": document, "draft": draft, "versions": versions}

    def create_document(self, request, *, db=None):
        payload = request.model_dump()
        def operation(db):
            self._profile(db, request.profile_id)
            document_id, timestamp = uuid4().hex, now()
            db.execute("INSERT INTO documents VALUES(?,?,?,?)", (document_id, request.profile_id, request.kind, timestamp))
            db.execute("INSERT INTO drafts VALUES(?,?,?,?,?)",
                       (document_id, request.profile_id, 0, encode(payload["body"]), timestamp))
            return {"document_id": document_id, "revision": 0, "saved": True}
        return operation(db) if db is not None else self._write("create_document", payload, operation)

    def save_draft(self, request):
        payload = request.model_dump()
        def operation(db):
            self._document(db, request.profile_id, request.document_id)
            updated = db.execute("""UPDATE drafts SET revision=revision+1,body=?,updated=?
                WHERE document_id=? AND profile_id=? AND revision=?""",
                (encode(payload["body"]), now(), request.document_id, request.profile_id, request.revision))
            if updated.rowcount != 1:
                raise StoreError("草稿已在其他页面更新；当前编辑仍保留，请核对后另存为新资料。", 409)
            return {"document_id": request.document_id, "revision": request.revision + 1, "saved": True}
        return self._write("save_draft", payload, operation)

    def confirm_version(self, request, *, db=None):
        payload = request.model_dump()
        def operation(db):
            document = self._document(db, request.profile_id, request.document_id)
            draft = db.execute("SELECT * FROM drafts WHERE document_id=? AND profile_id=?",
                               (request.document_id, request.profile_id)).fetchone()
            if draft["revision"] != request.revision:
                raise StoreError("草稿已改变，请重新核对后再确认版本。", 409)
            previous = db.execute("SELECT * FROM versions WHERE document_id=? AND draft_revision=?",
                                  (request.document_id, request.revision)).fetchone()
            if previous:
                return {"version_id": previous["id"], "number": previous["number"],
                        "analysis_ready": bool(previous["analysis_ready"]), "saved": True}
            body = json.loads(draft["body"])
            try:
                ready = validate_snapshot(document["kind"], body)
            except ValueError:
                raise StoreError("结构化资料未通过校验；请修正，或清空结构化区后仅保存文字版本。", 422) from None
            number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM versions WHERE document_id=?",
                                (request.document_id,)).fetchone()[0]
            version_id = uuid4().hex
            db.execute("INSERT INTO versions VALUES(?,?,?,?,?,?,?,?)",
                       (version_id, request.document_id, request.profile_id, number, encode(body), int(ready), now(), request.revision))
            return {"version_id": version_id, "number": number, "analysis_ready": ready, "saved": True}
        return operation(db) if db is not None else self._write("confirm_version", payload, operation)

    def interrupt_runs(self):
        """仅供服务启动时调用；不自动重发此前运行中的请求。"""
        with self.transaction(write=True) as db:
            db.execute("UPDATE runs SET status='interrupted' WHERE status='running'")

    def check_extract_scope(self, request):
        with self.transaction() as db:
            self._document(db, request.profile_id, request.document_id)
            row = db.execute("SELECT revision FROM drafts WHERE document_id=?", (request.document_id,)).fetchone()
            if row[0] != request.revision:
                raise StoreError("草稿已改变，请重新读取并校对后再提取。", 409)

    def analysis_catalog(self, profile_id):
        with self.transaction() as db:
            self._profile(db, profile_id)
            return [{**dict(row), "body": json.loads(row["body"]), "analysis_ready": bool(row["analysis_ready"])}
                    for row in db.execute("""SELECT v.*,d.kind FROM versions v JOIN documents d ON d.id=v.document_id
                        WHERE v.profile_id=? ORDER BY d.created,d.id,v.number DESC""", (profile_id,))]

    def analyse_versions(self, request):
        from career_agent.imports.text_json_formatter import read_json
        from career_agent.services.private_case_runner import analyse_private_case, validate_private_case

        def operation(db):
            self._profile(db, request.profile_id)
            snapshots = []
            for version_id, kind in [(request.resume_version_id, "resume"), *[(v, "jd") for v in request.job_version_ids]]:
                row = db.execute("""SELECT v.*,d.kind FROM versions v JOIN documents d ON d.id=v.document_id
                    WHERE v.id=? AND v.profile_id=?""", (version_id, request.profile_id)).fetchone()
                if row is None:
                    raise StoreError("未找到当前档案的分析版本。", 404)
                body = json.loads(row["body"])
                if row["kind"] != kind or not row["analysis_ready"] or not validate_snapshot(kind, body):
                    raise StoreError("请选择已确认且结构可分析的简历及岗位版本。", 422)
                snapshots.append({"version_id": row["id"], "document_id": row["document_id"],
                                  "number": row["number"], "kind": kind, "body": body})
            cases = []
            for index, job in enumerate(snapshots[1:]):
                case = {"case_id": "workspace_case_" + str(index + 1), "data_kind": request.data_kind,
                        "candidate": read_json(snapshots[0]["body"]["structured_json"]),
                        "job": read_json(job["body"]["structured_json"])}
                validate_private_case(case)
                cases.append(case)
            # 全批次完成校验后才计算和写入；报告与一次性回执共享事务。
            reports = [analyse_private_case(case) for case in cases]
            analysis_id, timestamp = uuid4().hex, now()
            context = {"kind": "rule_analysis", "engine_version": "workspace_rules_v1", "data_kind": request.data_kind,
                       "calculated_at": timestamp, "snapshots": snapshots,
                       "qualification_status": "unverified"}
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)",
                       (analysis_id, request.profile_id, "completed", encode(context), encode(reports), timestamp))
            return {"analysis_id": analysis_id, "saved": True, "status": "completed"}
        try:
            return self._write("analyse_versions", request.model_dump(), operation)
        except StoreError:
            raise
        except ValueError:
            raise StoreError("分析资料未通过校验，请检查匿名标识、结构化资料及待核实证据。", 422) from None

    def analysis_history(self, profile_id):
        with self.transaction() as db:
            self._profile(db, profile_id)
            result = []
            for row in db.execute("SELECT * FROM runs WHERE profile_id=? ORDER BY created DESC,id", (profile_id,)):
                context = json.loads(row["context"])
                if context.get("kind") == "rule_analysis":
                    result.append({"analysis_id": row["id"], "status": row["status"], "created": row["created"],
                                   "titles": [s["body"]["title"] + " · V" + str(s["number"]) for s in context["snapshots"]]})
            return result

    def analysis(self, profile_id, analysis_id):
        with self.transaction() as db:
            row = db.execute("SELECT * FROM runs WHERE id=? AND profile_id=?", (analysis_id, profile_id)).fetchone()
            if row is None or json.loads(row["context"]).get("kind") != "rule_analysis":
                raise StoreError("未找到当前档案的分析记录。", 404)
            result = dict(row)
            result["context"] = json.loads(row["context"])
            result["result"] = json.loads(row["result"]) if row["result"] else None
            result["historical_inputs"] = any(db.execute(
                "SELECT 1 FROM versions WHERE document_id=? AND number>?", (s["document_id"], s["number"])
            ).fetchone() is not None for s in result["context"]["snapshots"])
            return result
