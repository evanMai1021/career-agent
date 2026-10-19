"""工作台规则闭环：真实分析器、SQLite及HTTP；不调用模型。"""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.storage import WorkspaceStore


def key():
    return uuid4().hex


class AnalysisTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client = TestClient(create_import_app(port=8132, workspace_enabled=True, workspace_data_dir=self.tmp.name),
                                 base_url="http://127.0.0.1:8132", client=("127.0.0.1", 41000))
        self.addCleanup(self.client.close)
        self.headers = {"X-CareerAgent-Workspace": "local-workbench"}
        self.profile = self.post("profiles", {"label": "虚构规则档案A", "storage_consent": True, "operation_id": key()}).json()["id"]
        self.other = self.post("profiles", {"label": "虚构规则档案B", "storage_consent": True, "operation_id": key()}).json()["id"]
        self.candidate = {"username": "fictional_candidate", "evidence": [{"evidence_id": "ev_python", "skill_id": "python",
                          "description": "虚构Python练习", "level": "practice", "source": "人工虚构", "verified": False}]}
        self.resume, self.rv = self.version("resume", "虚构简历", self.candidate)
        self.jobs = []
        for skill in ("sql", "rag", "docker"):
            job = {"job_id": "job_" + skill, "title": "虚构" + skill, "requirements": [
                {"requirement_id": "req_" + s, "skill_id": s, "description": "虚构要求" + s, "category": "required", "priority": 2}
                for s in ("python", skill)]}
            self.jobs.append(self.version("jd", job["title"], job)[1])

    def post(self, route, payload):
        return self.client.post("/workspace/api/" + route, json=payload, headers=self.headers)

    def version(self, kind, title, structured=None):
        body = {"title": title, "text": "虚构来源文字", "structured_json": json.dumps(structured) if structured else "",
                "metadata": {"company": "虚构公司", "source": "https://example.invalid/jobs/fixture"}}
        document = self.post("documents", {"profile_id": self.profile, "kind": kind, "body": body, "operation_id": key()}).json()["document_id"]
        version = self.post("versions", {"profile_id": self.profile, "document_id": document, "revision": 0,
                                       "confirmed": True, "operation_id": key()}).json()["version_id"]
        return document, version

    def command(self, **changes):
        return {"profile_id": self.profile, "resume_version_id": self.rv, "job_version_ids": self.jobs,
                "data_kind": "synthetic_private_test", "analysis_confirmed": True, "operation_id": key(), **changes}

    def history(self):
        return self.post("analysis-history", {"profile_id": self.profile}).json()["analyses"]

    def test_three_distinct_jobs_real_rules_and_idempotent_receipt(self):
        command = self.command()
        response = self.post("analyses", command)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.post("analyses", command).json(), response.json())
        self.assertEqual(len(self.history()), 1)
        result = self.post("analysis", {"profile_id": self.profile, "analysis_id": response.json()["analysis_id"]}).json()
        self.assertEqual([s["version_id"] for s in result["context"]["snapshots"]], [self.rv, *self.jobs])
        for report in result["result"]:
            self.assertEqual([r["status"] for r in report["matches"]], ["unverified", "missing"])
            self.assertFalse(report["model_generated"])
            self.assertNotIn("expected", report["case"])
        self.assertEqual(self.post("analyses", {**command, "job_version_ids": self.jobs[::-1]}).status_code, 409)

    def test_old_history_retains_v1_after_v2_and_restart(self):
        run = self.post("analyses", self.command()).json()["analysis_id"]
        body = self.post("document", {"profile_id": self.profile, "document_id": self.resume}).json()["draft"]["body"]
        body["text"] = "虚构第二版来源文字"
        self.post("drafts", {"profile_id": self.profile, "document_id": self.resume, "revision": 0, "body": body, "operation_id": key()})
        self.post("versions", {"profile_id": self.profile, "document_id": self.resume, "revision": 1, "confirmed": True, "operation_id": key()})
        reopened = WorkspaceStore(self.tmp.name).analysis(self.profile, run)
        self.assertTrue(reopened["historical_inputs"])
        self.assertEqual(reopened["context"]["snapshots"][0]["body"]["text"], "虚构来源文字")

    def test_foreign_ids_wrong_kind_text_only_duplicates_and_consent_rejected(self):
        foreign = self.command(profile_id=self.other)
        plain = self.version("jd", "纯文字")[1]
        for command in (foreign, self.command(resume_version_id=self.jobs[0]), self.command(job_version_ids=[plain]),
                        self.command(job_version_ids=[self.jobs[0]] * 2), self.command(job_version_ids=[]),
                        self.command(analysis_confirmed=1), self.command(data_kind=""), self.command(report={})):
            self.assertIn(self.post("analyses", command).status_code, (404, 422))
        self.assertEqual(self.history(), [])
        completed = self.post("analyses", self.command()).json()["analysis_id"]
        self.assertEqual(self.post("analysis", {"profile_id": self.other, "analysis_id": completed}).status_code, 404)
        self.assertEqual(self.post("analysis-history", {"profile_id": self.other}).json()["analyses"], [])

    def test_batch_validation_and_receipt_failure_roll_back_everything(self):
        store = WorkspaceStore(self.tmp.name)
        with store.transaction(write=True) as db:
            body = json.loads(db.execute("SELECT body FROM versions WHERE id=?", (self.jobs[-1],)).fetchone()[0])
            body["structured_json"] = '{}'
            db.execute("UPDATE versions SET body=? WHERE id=?", (json.dumps(body), self.jobs[-1]))
        with patch("career_agent.services.private_case_runner.analyse_private_case") as analyser:
            self.assertEqual(self.post("analyses", self.command()).status_code, 422)
            analyser.assert_not_called()
        self.assertEqual(self.history(), [])
        with store.transaction(write=True) as db:
            db.execute("CREATE TRIGGER refuse_receipt BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        self.assertEqual(self.post("analyses", self.command(job_version_ids=self.jobs[:1])).status_code, 503)
        self.assertEqual(self.history(), [])

    def test_extract_real_txt_preview_never_writes_and_rejects_stale_or_foreign_target(self):
        headers = self.headers | {"Content-Type": "application/octet-stream", "X-File-Format": "txt", "X-Profile-Id": self.profile,
                                  "X-Document-Id": self.resume, "X-Draft-Revision": "0"}
        response = self.client.post("/workspace/api/extract", headers=headers, content="虚构提取文字".encode())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIs(response.json()["saved"], False)
        self.assertIn("虚构提取文字", str(response.json()["segments"]))
        for changes, status in (({"X-Profile-Id": self.other}, 404), ({"X-Draft-Revision": "9"}, 409), ({"Origin": "https://example.invalid"}, 403)):
            self.assertEqual(self.client.post("/workspace/api/extract", headers=headers | changes, content=b"synthetic").status_code, status)
        self.assertEqual(self.client.post("/workspace/api/extract", headers=headers, content=b"x" * (2 * 1024 * 1024 + 1)).status_code, 413)
        self.assertEqual(self.client.post("/workspace/api/extract", headers=headers | {"X-File-Format": "pdf"}, content=b"broken").status_code, 422)
        original = self.post("document", {"profile_id": self.profile, "document_id": self.resume}).json()["draft"]
        self.assertEqual(original["revision"], 0)
        self.assertEqual(original["body"]["text"], "虚构来源文字")
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), ["workspace.sqlite3"])


if __name__ == "__main__":
    unittest.main()
