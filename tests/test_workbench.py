"""工作台真实临时SQLite/HTTP边界；仅虚构资料，不调用模型。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.cli.start_services import build_plan, child_command, LaunchError
from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.models import (
    ConfirmVersion, CreateDocument, CreateProfile, DocumentBody, SaveDraft,
)
from career_agent.workbench.storage import SCHEMA_VERSION, StoreError, WorkspaceStore


def key():
    return uuid4().hex


def candidate():
    return {"username": "fictional_candidate", "evidence": [{
        "evidence_id": "python_practice", "skill_id": "python", "description": "虚构Python练习",
        "level": "practice", "source": "人工虚构资料", "verified": False}]}


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkspaceStore(self.tmp.name)
        self.profile = self.store.create_profile(CreateProfile(label="虚构档案A", storage_consent=True, operation_id=key()))["id"]
        self.body = DocumentBody(title="虚构简历", text="虚构原始文字", structured_json=json.dumps(candidate(), ensure_ascii=False))
        self.created = self.store.create_document(CreateDocument(profile_id=self.profile, kind="resume", body=self.body, operation_id=key()))
        self.document = self.created["document_id"]

    def save(self, revision=0, body=None, profile=None):
        return SaveDraft(profile_id=profile or self.profile, document_id=self.document,
                         revision=revision, body=body or self.body, operation_id=key())

    def confirm(self, revision=0, profile=None):
        return ConfirmVersion(profile_id=profile or self.profile, document_id=self.document,
                              revision=revision, confirmed=True, operation_id=key())

    def test_restart_recovers_original_draft_and_immutable_versions(self):
        v1 = self.store.confirm_version(self.confirm())
        changed = self.body.model_copy(update={"text": "虚构第二版文字"})
        self.store.save_draft(self.save(body=changed))
        self.store.confirm_version(self.confirm(1))
        reopened = WorkspaceStore(self.tmp.name).document(self.profile, self.document)
        self.assertEqual(reopened["draft"]["body"]["text"], "虚构第二版文字")
        self.assertEqual([v["number"] for v in reopened["versions"]], [2, 1])
        self.assertEqual(reopened["versions"][1]["body"]["text"], "虚构原始文字")
        self.assertEqual(reopened["versions"][1]["id"], v1["version_id"])
        self.assertTrue(reopened["versions"][1]["analysis_ready"])

    def test_two_profiles_and_same_company_multiple_jobs_persist_separately(self):
        other = self.store.create_profile(CreateProfile(label="虚构档案B", storage_consent=True, operation_id=key()))["id"]
        for title in ("虚构后端", "虚构AI应用", "虚构平台"):
            body = DocumentBody(title=title, metadata={"company": "虚构公司甲" if title != "虚构平台" else "虚构公司乙"})
            self.store.create_document(CreateDocument(profile_id=self.profile, kind="jd", body=body, operation_id=key()))
        reopened = WorkspaceStore(self.tmp.name)
        self.assertEqual(len(reopened.overview(self.profile)), 4)
        self.assertEqual(reopened.overview(other), [])
        for operation in (lambda: reopened.document(other, self.document),
                          lambda: reopened.save_draft(self.save(profile=other)),
                          lambda: reopened.confirm_version(self.confirm(profile=other))):
            with self.assertRaises(StoreError) as ctx:
                operation()
            self.assertEqual(ctx.exception.status, 404)

    def test_stale_revision_cannot_overwrite_or_confirm_latest(self):
        self.store.save_draft(self.save(body=self.body.model_copy(update={"text": "虚构最新文字"})))
        for operation in (lambda: self.store.save_draft(self.save()), lambda: self.store.confirm_version(self.confirm())):
            with self.assertRaises(StoreError) as ctx:
                operation()
            self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.store.document(self.profile, self.document)["draft"]["body"]["text"], "虚构最新文字")

    def test_operation_replay_is_exact_and_wrong_payload_is_conflict(self):
        request = self.save()
        first = self.store.save_draft(request)
        self.assertEqual(self.store.save_draft(request), first)
        changed = request.model_copy(update={"body": self.body.model_copy(update={"text": "不同内容"})})
        with self.assertRaises(StoreError) as ctx:
            self.store.save_draft(changed)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(self.store.document(self.profile, self.document)["draft"]["revision"], 1)

    def test_confirmation_double_click_and_new_operation_same_revision_create_one_version(self):
        request = self.confirm()
        first = self.store.confirm_version(request)
        self.assertEqual(self.store.confirm_version(request), first)
        self.assertEqual(self.store.confirm_version(self.confirm()), first)
        self.assertEqual(len(self.store.document(self.profile, self.document)["versions"]), 1)

    def test_simultaneous_writers_cannot_silently_overwrite(self):
        requests = [self.save(body=self.body.model_copy(update={"text": text})) for text in ("虚构并发甲", "虚构并发乙")]
        def write(request):
            try:
                return self.store.save_draft(request)["revision"]
            except StoreError as error:
                return error.status
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(write, requests)), [1, 409])

    def test_save_and_receipt_rollback_together_after_database_error(self):
        request = self.save(body=self.body.model_copy(update={"text": "事务不应部分落盘"}))
        with self.store.connection() as db:
            db.execute("CREATE TRIGGER refuse_receipt BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        with self.assertRaises(StoreError):
            self.store.save_draft(request)
        self.assertEqual(self.store.document(self.profile, self.document)["draft"]["revision"], 0)
        with self.store.connection() as db:
            db.execute("DROP TRIGGER refuse_receipt")
        self.assertEqual(self.store.save_draft(request)["revision"], 1)

    def test_readonly_connection_reports_save_failure_without_changing_draft(self):
        @contextmanager
        def readonly():
            db = sqlite3.connect(self.store.path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
            db.row_factory = sqlite3.Row
            try:
                yield db
            finally:
                db.close()
        with patch.object(self.store, "connection", readonly), self.assertRaises(StoreError):
            self.store.save_draft(self.save())
        self.assertEqual(self.store.document(self.profile, self.document)["draft"]["revision"], 0)

    def test_plain_text_version_can_be_confirmed_but_is_not_analysis_ready(self):
        body = self.body.model_copy(update={"structured_json": ""})
        self.store.save_draft(self.save(body=body))
        self.assertFalse(self.store.confirm_version(self.confirm(1))["analysis_ready"])

    def test_invalid_or_verified_structure_stays_draft_and_cannot_be_confirmed(self):
        bad = candidate()
        bad["evidence"][0]["verified"] = True
        for raw in ("{invalid", json.dumps(bad), '{"unexpected":true}'):
            current = self.store.document(self.profile, self.document)["draft"]["revision"]
            body = self.body.model_copy(update={"structured_json": raw})
            self.store.save_draft(self.save(current, body=body))
            with self.assertRaises(StoreError) as ctx:
                self.store.confirm_version(self.confirm(current + 1))
            self.assertEqual(ctx.exception.status, 422)
        self.assertEqual(self.store.document(self.profile, self.document)["versions"], [])

    def test_schema_upgrade_backs_up_and_rolls_back_on_failure(self):
        def broken_migration(store, db, version):
            db.execute("CREATE TABLE migration_incomplete(id TEXT)")
            raise sqlite3.OperationalError("synthetic upgrade error")
        with patch("career_agent.workbench.storage.SCHEMA_VERSION", SCHEMA_VERSION + 1), \
             patch.object(WorkspaceStore, "_migrate", broken_migration), self.assertRaises(StoreError):
            WorkspaceStore(self.tmp.name)
        backups = list(Path(self.tmp.name).glob("*.backup-*"))
        self.assertEqual(len(backups), 1)
        with closing(sqlite3.connect(backups[0])) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM profiles").fetchone()[0], 1)
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], SCHEMA_VERSION)
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='migration_incomplete'").fetchone())
        self.assertEqual(len(WorkspaceStore(self.tmp.name).overview(self.profile)), 1)

    def test_future_and_unknown_schema_are_not_replaced(self):
        with self.store.connection() as db:
            db.execute("PRAGMA user_version=99")
        with self.assertRaises(StoreError):
            WorkspaceStore(self.tmp.name)
        with self.store.connection() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 99)
            db.execute("PRAGMA user_version=0")
        with self.assertRaises(StoreError):
            WorkspaceStore(self.tmp.name)
        self.assertEqual(len(self.store.profiles()), 1)

    def test_corrupt_database_is_not_replaced_by_empty_database(self):
        directory = Path(self.tmp.name) / "corrupt_fixture"
        directory.mkdir()
        path = directory / "workspace.sqlite3"
        sentinel = b"synthetic corrupt fixture, preserve me"
        path.write_bytes(sentinel)
        with self.assertRaises(StoreError):
            WorkspaceStore(directory)
        self.assertEqual(path.read_bytes(), sentinel)

    def test_startup_marks_pending_runs_interrupted_without_replaying(self):
        with self.store.connection() as db:
            db.execute("INSERT INTO runs VALUES(?,?,?,?,?,?)", (key(), self.profile, "running", "{}", None, "synthetic"))
        self.store.interrupt_runs()
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT status FROM runs").fetchone()[0], "interrupted")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.headers = {"X-CareerAgent-Workspace": "local-workbench"}
        self.client = TestClient(create_import_app(port=8132, workspace_enabled=True, workspace_data_dir=self.tmp.name),
                                 base_url="http://127.0.0.1:8132", client=("127.0.0.1", 40000))
        self.addCleanup(self.client.close)

    def post(self, route, body):
        return self.client.post('/workspace/api/' + route, json=body, headers=self.headers)

    def test_http_create_save_version_then_reopen_in_new_application(self):
        p = self.post("profiles", {"label": "虚构HTTP档案", "storage_consent": True, "operation_id": key()}).json()["id"]
        created = self.post("documents", {"profile_id": p, "kind": "resume", "operation_id": key(),
                                         "body": {"title": "HTTP简历", "text": "虚构初稿"}}).json()
        document = created["document_id"]
        self.assertEqual(self.post("drafts", {"profile_id": p, "document_id": document, "revision": 0,
                                             "operation_id": key(), "body": {"title": "HTTP简历", "text": "虚构新稿"}}).status_code, 200)
        v = self.post("versions", {"profile_id": p, "document_id": document, "revision": 1,
                                   "operation_id": key(), "confirmed": True})
        self.assertEqual(v.status_code, 200)
        with TestClient(create_import_app(port=8132, workspace_enabled=True, workspace_data_dir=self.tmp.name),
                        base_url="http://127.0.0.1:8132", client=("127.0.0.1", 40000)) as reopened:
            result = reopened.post("/workspace/api/document", headers=self.headers,
                                   json={"profile_id": p, "document_id": document}).json()
        self.assertEqual(result["versions"][0]["body"]["text"], "虚构新稿")

    def test_workbench_page_and_api_keep_local_same_origin_boundary(self):
        response = self.client.get("/workspace")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        for path in ("/workspace", "/workspace/api/profiles"):
            for headers in ({"Host": "invalid.example"}, {"Origin": "https://invalid.example"},
                            {"Sec-Fetch-Site": "same-site"}, {"Forwarded": "for=127.0.0.1"}):
                self.assertEqual(self.client.get(path, headers=self.headers | headers).status_code, 403)
            self.assertEqual(self.client.get(path + "?path=synthetic", headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get("/workspace/api/profiles").status_code, 403)
        self.assertEqual(self.client.get("/workspace/api/profiles", headers=self.headers).status_code, 200)

    def test_confirmation_must_be_exact_boolean_and_errors_hide_input(self):
        for consent in (False, 1, "true", None):
            response = self.post("profiles", {"label": "PRIVATE_MARKER", "storage_consent": consent, "operation_id": key()})
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("PRIVATE_MARKER", response.text)
        self.assertEqual(self.client.get("/workspace/api/profiles", headers=self.headers).json()["profiles"], [])

    def test_invalid_dates_sensitive_content_and_unknown_fields_do_not_persist(self):
        p = self.post("profiles", {"label": "虚构档案", "storage_consent": True, "operation_id": key()}).json()["id"]
        for body in ({"title": "虚构", "metadata": {"deadline": "2026-02-31"}},
                     {"title": "虚构", "text": "synthetic@example.invalid"},
                     {"title": "虚构", "text": "control\x00"},
                     {"title": "虚构", "path": "PRIVATE_MARKER"}):
            r = self.post("documents", {"profile_id": p, "kind": "jd", "body": body, "operation_id": key()})
            self.assertEqual(r.status_code, 422)
            self.assertNotIn("PRIVATE_MARKER", r.text)
        self.assertEqual(self.post("overview", {"profile_id": p}).json()["documents"], [])

    def test_source_url_is_preserved_without_fetching_but_local_path_is_rejected(self):
        p = self.post("profiles", {"label": "虚构来源档案", "storage_consent": True, "operation_id": key()}).json()["id"]
        source = "https://example.invalid/campus/jobs/synthetic"
        created = self.post("documents", {"profile_id": p, "kind": "jd", "operation_id": key(),
                                         "body": {"title": "虚构岗位", "metadata": {"source": source}}})
        self.assertEqual(created.status_code, 200)
        result = self.post("document", {"profile_id": p, "document_id": created.json()["document_id"]}).json()
        self.assertEqual(result["draft"]["body"]["metadata"]["source"], source)
        refused = self.post("documents", {"profile_id": p, "kind": "jd", "operation_id": key(),
                                         "body": {"title": "虚构岗位", "metadata": {"source": "C:\\synthetic\\resume.txt"}}})
        self.assertEqual(refused.status_code, 422)

    def test_disabled_mode_never_initializes_store_or_serves_data(self):
        with patch("career_agent.workbench.storage.WorkspaceStore") as store:
            app = create_import_app()
        store.assert_not_called()
        with TestClient(app, base_url="http://127.0.0.1:8002", client=("127.0.0.1", 40000)) as client:
            self.assertEqual(client.get("/workspace").status_code, 404)
            self.assertEqual(client.get("/workspace/api/profiles", headers=self.headers).status_code, 404)
            self.assertEqual(client.get("/workspace/prototype").status_code, 200)

    def test_launch_plan_uses_same_import_process_and_explicit_data_dir(self):
        args = SimpleNamespace(demo_port=8130, import_port=8132, private_port=8131, case_file=None,
                               enable_model_format=False, workspace=True, workspace_data_dir=self.tmp.name)
        plan = build_plan(args)
        self.assertEqual(len(plan), 2)
        self.assertEqual(plan[1].route, "/workspace")
        self.assertIn("--workspace", child_command(plan[1]))
        self.assertNotIn("--workspace", child_command(plan[0]))
        self.assertFalse(plan[1].enable_model_format)
        args.workspace = False
        with self.assertRaises(LaunchError):
            build_plan(args)


if __name__ == "__main__":
    unittest.main()
