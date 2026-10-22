"""会话真实HTTP/SQLite与可控模型替身；SDK适配只用替身客户端。"""

import json
import io
import logging
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.cli.start_services import build_plan, child_command, LaunchError
from career_agent.workbench.chat_model import qwen_reply, quiet_transport_logs, validate_response
from career_agent.workbench.chat_storage import ChatStore
from career_agent.workbench.models import AnalyseVersions, ConfirmVersion, CreateDocument, CreateProfile, DocumentBody
from career_agent.workbench.storage import SCHEMA_VERSION, WorkspaceStore


def key():
    return uuid4().hex


def reply(payload):
    jobs = payload['context']['rule_context']['snapshots'][1:]
    return {'output': {'summary': '替身建议，资格待核对。', 'cards': [
        {'job_version_id': j['version_id'], 'explanation': '核对来源与待核实证据。', 'requirement_ids': []} for j in jobs],
        'actions': [{'title': '核对证据', 'detail': '对照来源核对练习材料。', 'job_version_ids': [j['version_id'] for j in jobs]}]}, 'usage': None}


class ChatTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkspaceStore(self.tmp.name)
        self.owner = self.store.create_profile(CreateProfile(label='虚构会话A', storage_consent=True, operation_id=key()))['id']
        self.other = self.store.create_profile(CreateProfile(label='虚构会话B', storage_consent=True, operation_id=key()))['id']
        candidate = {'username': 'candidate', 'evidence': [{'evidence_id': 'ev_python', 'skill_id': 'python', 'description': '虚构练习', 'level': 'practice', 'source': '人工虚构', 'verified': False}]}
        job = {'job_id': 'job', 'title': '虚构岗位', 'requirements': [{'requirement_id': 'req_python', 'skill_id': 'python', 'description': 'Python基础', 'category': 'required', 'priority': 2}]}
        versions = []
        for kind, data in [('resume', candidate), ('jd', job)]:
            doc = self.store.create_document(CreateDocument(profile_id=self.owner, kind=kind, body=DocumentBody(title='虚构'+kind, text='人工虚构来源文字', structured_json=json.dumps(data)), operation_id=key()))
            versions.append(self.store.confirm_version(ConfirmVersion(profile_id=self.owner, document_id=doc['document_id'], revision=0, confirmed=True, operation_id=key()))['version_id'])
        self.analysis_id = self.store.analyse_versions(AnalyseVersions(profile_id=self.owner, resume_version_id=versions[0], job_version_ids=versions[1:], data_kind='synthetic_private_test', analysis_confirmed=True, operation_id=key()))['analysis_id']
        self.calls = []
        self.behavior = reply
        def provider(payload):
            self.calls.append(payload)
            return self.behavior(payload)
        self.provider = provider
        self.client = self.enterContext(self.open_client())
        self.conversation = self.post('conversations', {'profile_id': self.owner, 'analysis_id': self.analysis_id, 'operation_id': key()}).json()['conversation_id']

    def open_client(self, mode='fixture', timeout=1):
        return TestClient(create_import_app(port=8132, workspace_enabled=True, workspace_data_dir=self.tmp.name,
                                           workspace_chat_mode=mode, chat_provider=self.provider, chat_timeout=timeout),
                          base_url='http://127.0.0.1:8132', client=('127.0.0.1', 40000))

    def post(self, path, body):
        return self.client.post('/workspace/api/'+path, json=body, headers={'X-CareerAgent-Workspace': 'local-workbench'})

    def scope(self, **extra):
        return {'profile_id': self.owner, 'conversation_id': self.conversation, **extra}

    def preview(self, **extra):
        response = self.post('chat-preview', self.scope(text='请解释证据缺口', operation_id=key(), **extra))
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def send(self, preview=None):
        return self.scope(preview_id=(preview or self.preview())['preview_id'], confirmed=True, operation_id=key())

    def detail(self):
        return self.post('conversation', self.scope()).json()

    def wait(self):
        deadline = time.monotonic()+4
        while time.monotonic() < deadline:
            value = self.detail()
            if value['runs'] and value['runs'][-1]['status'] != 'running':
                return value
            time.sleep(.01)
        self.fail('替身请求未在测试限时内结束')

    def test_preview_is_exact_and_no_call_before_confirmation_then_one_message_pair(self):
        preview = self.preview()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.detail()['messages'], [])
        self.assertEqual(preview['mode'], 'fixture')
        command = self.send(preview)
        r = self.post('chat-send', command)
        self.assertEqual(r.status_code, 200, r.text)
        result = self.wait()
        self.assertEqual(self.post('chat-send', command).json(), r.json())
        self.assertEqual(self.post('chat-send', {**command, 'operation_id': key()}).json(), r.json())
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0], preview['payload'])
        self.assertEqual([m['role'] for m in result['messages']], ['user', 'assistant'])
        self.assertIsNone(result['messages'][-1]['content']['usage'])
        self.assertTrue(result['messages'][-1]['content']['simulated'])
        self.assertEqual(len(result['proposals']), 1)
        self.assertEqual(self.post('actions', {'profile_id': self.owner}).json()['actions'], [])

    def test_confirm_action_has_real_transactional_effect_once_even_new_operation_id(self):
        self.post('chat-send', self.send())
        proposal = self.wait()['proposals'][0]
        request = self.scope(proposal_id=proposal['proposal_id'], title='编辑后核对证据', detail='人工确认来源。', confirmed=True, operation_id=key())
        saved = self.post('proposal-confirm', request)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(self.post('proposal-confirm', request).json(), saved.json())
        self.assertEqual(self.post('proposal-confirm', {**request, 'operation_id': key()}).json(), saved.json())
        self.assertEqual(self.post('proposal-confirm', {**request, 'title': '其他内容', 'operation_id': key()}).status_code, 409)
        actions = self.post('actions', {'profile_id': self.owner}).json()['actions']
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]['body']['title'], '编辑后核对证据')
        self.assertEqual(actions[0]['body']['source_mode'], 'fixture')

    def test_all_conversation_reads_writes_and_proposals_enforce_owner_and_exact_consent(self):
        preview = self.preview()
        for path, body in [('conversation', self.scope(profile_id=self.other)), ('chat-preview', self.scope(profile_id=self.other, text='虚构问题', operation_id=key())),
                           ('chat-send', self.scope(profile_id=self.other, preview_id=preview['preview_id'], confirmed=True, operation_id=key()))]:
            self.assertEqual(self.post(path, body).status_code, 404)
        for confirmed in [1, 'true', False]:
            self.assertEqual(self.post('chat-send', {**self.send(preview), 'confirmed': confirmed}).status_code, 422)
        for malformed in [[], 'synthetic', None]:
            self.assertEqual(self.client.post('/workspace/api/chat-send', content=json.dumps(malformed),
                headers={'X-CareerAgent-Workspace':'local-workbench', 'Content-Type':'application/json'}).status_code, 422)
        self.assertEqual(self.calls, [])
        self.post('chat-send', self.send(preview))
        proposal = self.wait()['proposals'][0]
        self.assertEqual(self.post('proposal-confirm', self.scope(profile_id=self.other, proposal_id=proposal['proposal_id'], title='虚构', detail='虚构', confirmed=True, operation_id=key())).status_code, 404)
        self.assertEqual(self.post('actions', {'profile_id': self.other}).json()['actions'], [])

    def test_invalid_output_timeout_and_cancel_preserve_rule_results_and_ignore_late_response(self):
        for behavior, code in [(lambda p: {'output': {'summary': 'invalid'}, 'usage': None}, 'invalid_output'),
                               (lambda p: (_ for _ in ()).throw(TimeoutError()), 'timeout')]:
            self.behavior = behavior
            self.post('chat-send', self.send())
            result = self.wait()
            self.assertEqual(result['runs'][-1]['result']['error_code'], code)
            self.assertEqual([m['role'] for m in result['messages']], ['user'] * len(result['runs']))
        ready, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def slow(payload):
            ready.set(); release.wait(2); return reply(payload)
        self.behavior = slow
        run = self.post('chat-send', self.send()).json()['run_id']
        self.assertTrue(ready.wait(1))
        self.assertEqual(self.post('chat-cancel', self.scope(run_id=run, operation_id=key())).status_code, 200)
        release.set()
        result = self.wait()
        self.assertEqual(result['runs'][-1]['result']['error_code'], 'cancelled')
        # 直接模拟更晚的工作线程完成，比较并写入必须拒绝。
        chat = ChatStore(self.store, 'fixture')
        self.assertFalse(chat.finish(run, response=validate_response(reply(self.calls[-1]), self.calls[-1], 'fixture')))
        self.assertEqual(self.detail()['proposals'], [])
        self.assertEqual(self.store.analysis(self.owner, self.analysis_id)['result'][0]['matches'][0]['status'], 'unverified')

    def test_preview_staleness_and_reference_validation(self):
        old = self.preview()
        self.post('chat-send', self.send())
        self.wait()
        self.assertEqual(self.post('chat-send', self.send(old)).status_code, 409)
        payload = self.preview()['payload']
        response = reply(payload)
        response['output']['cards'][0]['requirement_ids'] = ['invented_requirement']
        with self.assertRaises(ValueError):
            validate_response(response, payload, 'fixture')
        response = reply(payload)
        response['output']['actions'][0]['job_version_ids'] = [key()]
        with self.assertRaises(ValueError):
            validate_response(response, payload, 'fixture')

    def test_disabled_mode_and_restart_interruption_without_resend(self):
        preview = self.preview()
        from career_agent.workbench.models import SendChat
        chat = ChatStore(self.store, 'fixture')
        run = chat.start(SendChat.model_validate(self.send(preview)))['run_id']
        self.assertEqual(self.calls, [])
        with self.open_client('disabled') as reopened:
            headers = {'X-CareerAgent-Workspace': 'local-workbench'}
            result = reopened.post('/workspace/api/conversation', json=self.scope(), headers=headers).json()
            self.assertEqual(result['runs'][-1]['status'], 'interrupted')
            self.assertEqual(reopened.post('/workspace/api/chat-send', json=self.send(preview), headers=headers).status_code, 409)
        self.assertIsNone(chat.claim(run))
        self.assertEqual(len(self.detail()['messages']), 1)
        self.assertEqual(self.calls, [])

    def test_qwen_adapter_uses_only_explicit_context_no_retries_and_no_real_client(self):
        payload = self.preview()['payload']
        client = Mock()
        configured = client.with_options.return_value
        configured.chat.completions.create.return_value = SimpleNamespace(choices=[SimpleNamespace(finish_reason='stop', message=SimpleNamespace(content=json.dumps(reply(payload)['output']), tool_calls=None, refusal=None, function_call=None))], usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8))
        result = validate_response(qwen_reply(payload, client_factory=lambda: client), payload, 'qwen')
        client.with_options.assert_called_once_with(timeout=20.0, max_retries=0)
        client.close.assert_called_once()
        self.assertEqual(result['usage'], {'input_tokens': 12, 'output_tokens': 8})
        self.assertFalse(result['simulated'])

    def test_schema_one_upgrade_backs_up_existing_records(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('career_agent.workbench.storage.SCHEMA_VERSION', 1), patch('career_agent.workbench.chat_storage.migrate_chat'), patch('career_agent.workbench.tracking.migrate_tracking'), patch('career_agent.workbench.timing.migrate_timing'):
                old = WorkspaceStore(directory)
                old.create_profile(CreateProfile(label='虚构旧库', storage_consent=True, operation_id=key()))
            current = WorkspaceStore(directory)
            self.assertEqual(current.profiles()[0]['label'], '虚构旧库')
            backups = list(Path(directory).glob('*.backup-*'))
            self.assertEqual(len(backups), 1)
            with closing(sqlite3.connect(backups[0])) as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 1)
            with current.connection() as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], SCHEMA_VERSION)

    def test_runtime_deadline_ignores_underlying_thread_late_result(self):
        self.behavior = lambda payload: (time.sleep(.15), reply(payload))[1]
        original = self.client
        with self.open_client(timeout=.03) as client:
            self.client = client
            try:
                run = self.post('chat-send', self.send()).json()['run_id']
                self.assertEqual(self.wait()['runs'][-1]['result']['error_code'], 'timeout')
                self.assertFalse(ChatStore(self.store, 'fixture').finish(run, response=reply(self.calls[-1])))
                self.assertEqual(self.detail()['proposals'], [])
            finally:
                self.client = original

    def test_busy_conversation_and_expired_preview_require_new_confirmation(self):
        preview = self.preview()
        from career_agent.workbench.models import SendChat
        chat = ChatStore(self.store, 'fixture')
        chat.start(SendChat.model_validate(self.send(preview)))
        self.assertEqual(self.post('chat-send', self.send()).status_code, 409)
        with self.store.transaction(write=True) as db:
            db.execute("UPDATE runs SET status='interrupted' WHERE status='running'")
            db.execute("UPDATE chat_previews SET created='2000-01-01T00:00:00+00:00' WHERE run_id IS NULL")
            pending = db.execute('SELECT id FROM chat_previews WHERE run_id IS NULL').fetchone()[0]
        self.assertEqual(self.post('chat-send', self.send({'preview_id': pending})).status_code, 409)
        self.assertEqual(self.calls, [])

    def test_action_receipt_failure_rolls_back_business_record(self):
        self.post('chat-send', self.send())
        proposal = self.wait()['proposals'][0]
        with self.store.transaction(write=True) as db:
            db.execute("CREATE TRIGGER block_chat_receipt BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        response = self.post('proposal-confirm', self.scope(proposal_id=proposal['proposal_id'], title='核对资料', detail='人工核对', confirmed=True, operation_id=key()))
        self.assertEqual(response.status_code, 503)
        self.assertEqual(ChatStore(WorkspaceStore(self.tmp.name), 'fixture').actions(self.owner), [])

    def test_sdk_transport_debug_log_does_not_emit_request_content(self):
        buffer = io.StringIO()
        handler = logging.StreamHandler(buffer)
        root = logging.getLogger()
        root.addHandler(handler)
        try:
            with quiet_transport_logs():
                logging.getLogger('httpx.new_fixture_logger').warning('SYNTHETIC_PRIVATE_MARKER')
            self.assertNotIn('SYNTHETIC_PRIVATE_MARKER', buffer.getvalue())
        finally:
            root.removeHandler(handler)
            handler.close()

    def test_chat_flag_is_independent_and_never_creates_client_at_startup(self):
        args = SimpleNamespace(workspace=True, workspace_data_dir=self.tmp.name, workspace_chat_mode='fixture',
                               demo_port=8130, import_port=8132, private_port=8131, case_file=None, enable_model_format=True)
        plan = build_plan(args)
        self.assertIn('--workspace-chat-mode', child_command(plan[1]))
        self.assertNotIn('--workspace-chat-mode', child_command(plan[0]))
        args.workspace = False
        with self.assertRaises(LaunchError):
            build_plan(args)
        with patch('career_agent.agents.qwen_agent.create_qwen_client') as factory:
            with TestClient(create_import_app(port=8132, workspace_enabled=True, workspace_data_dir=self.tmp.name,
                                             enable_model_format=True), base_url='http://127.0.0.1:8132', client=('127.0.0.1',40000)) as client:
                response = client.get('/workspace/api/chat-config', headers={'X-CareerAgent-Workspace':'local-workbench'})
                self.assertEqual(response.json()['mode'], 'disabled')
            factory.assert_not_called()


if __name__ == '__main__':
    unittest.main()
