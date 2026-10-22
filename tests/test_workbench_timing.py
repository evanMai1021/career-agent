"""实际SQLite/HTTP计时状态、时间边界、故障与升级验证。"""

from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.models import CreateProfile
from career_agent.workbench.storage import WorkspaceStore, StoreError, SCHEMA_VERSION
from career_agent.workbench.timing import TimerStore


def key():
    return uuid4().hex


class TimingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.time = 1_000_000
        self.enterContext(patch('career_agent.workbench.timing.utc_ms', side_effect=lambda: self.time))
        self.client = TestClient(create_import_app(port=8142, workspace_enabled=True, workspace_data_dir=self.tmp.name),
                                 base_url='http://127.0.0.1:8142', client=('127.0.0.1', 41000))
        self.addCleanup(self.client.close)
        self.owner = self.post('profiles', {'label':'计时虚构A','storage_consent':True,'operation_id':key()}).json()['id']
        self.other = self.post('profiles', {'label':'计时虚构B','storage_consent':True,'operation_id':key()}).json()['id']

    def post(self, route, data):
        return self.client.post('/workspace/api/'+route, json=data, headers={'X-CareerAgent-Workspace':'local-workbench'})

    def listing(self, owner=None):
        response = self.post('timers', {'profile_id':owner or self.owner})
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def start(self, mode='stopwatch', **kwargs):
        command = {'profile_id':self.owner,'mode':mode,'operation_id':key(),**kwargs}
        response = self.post('timer-start', command)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()['timer'],command

    def control(self, timer, action, owner=None, operation_id=None):
        command = {'profile_id':owner or self.owner,'timer_id':timer['id'],'revision':timer['revision'],
                   'action':action,'operation_id':operation_id or key()}
        return self.post('timer-control',command),command

    def test_stopwatch_pause_resume_stop_uses_real_intervals_and_restarts(self):
        timer,_ = self.start()
        self.time += 4200
        paused,_ = self.control(timer,'pause');timer = paused.json()['timer']
        self.assertEqual(timer['elapsed_ms'],4200)
        self.time += 60_000
        self.assertEqual(self.listing()['active']['elapsed_ms'],4200)
        restarted = TimerStore(WorkspaceStore(self.tmp.name), clock=lambda:self.time)
        self.assertEqual(restarted.listing(self.owner)['active']['status'],'paused')
        resumed,_ = self.control(timer,'resume');timer = resumed.json()['timer']
        self.time += 2300
        stopped,command = self.control(timer,'stop')
        self.assertEqual(stopped.json()['timer']['elapsed_ms'],6500)
        self.assertEqual(stopped.json()['timer']['status'],'stopped')
        self.assertEqual(self.post('timer-control',command).json(),stopped.json())
        state = self.listing();self.assertIsNone(state['active']);self.assertEqual(len(state['history']),1)
        self.assertEqual(self.control(state['history'][0],'resume')[0].status_code,409)

    def test_countdown_deadline_pause_and_late_resume_complete_exactly(self):
        timer,_ = self.start('countdown',duration_seconds=10)
        self.time += 3100
        timer = self.control(timer,'pause')[0].json()['timer']
        self.assertIsNone(timer['deadline_ms'])
        self.time += 20_000
        timer = self.control(timer,'resume')[0].json()['timer']
        self.assertEqual(timer['deadline_ms'],self.time+6900)
        end = timer['deadline_ms'];self.time=end+120_000
        completed = self.control(timer,'pause')[0].json()['timer']
        self.assertEqual((completed['status'],completed['elapsed_ms'],completed['ended_ms']),('completed',10000,end))
        self.assertIsNone(self.listing()['active'])
        self.assertEqual(len(self.listing()['history']),1)

    def test_defaults_no_next_round_and_once_claim_after_restart(self):
        for mode,seconds in [('focus',1500),('break',300)]:
            timer,_ = self.start(mode)
            self.assertEqual(timer['duration_ms'],seconds*1000)
            self.time += seconds*1000+5000
            restarted = TimerStore(WorkspaceStore(self.tmp.name), clock=lambda:self.time)
            state = restarted.listing(self.owner)
            self.assertIsNone(state['active'])
            due = next(row for row in state['history'] if row['id']==timer['id'])
            self.assertEqual(due['elapsed_ms'],seconds*1000)
            command = {'profile_id':self.owner,'timer_id':timer['id']}
            self.assertTrue(self.post('timer-notify',command).json()['claimed'])
            self.assertFalse(self.post('timer-notify',command).json()['claimed'])
            self.assertFalse(restarted.notify(self.owner,timer['id'])['claimed'])

    def test_owner_revision_duplicate_and_one_active_constraint(self):
        timer,command = self.start()
        self.assertEqual(self.post('timer-start',command).json()['timer']['id'],timer['id'])
        self.assertEqual(self.post('timer-start',{**command,'operation_id':key()}).status_code,409)
        self.assertIsNone(self.listing(self.other)['active'])
        self.assertEqual(self.control(timer,'stop',owner=self.other)[0].status_code,404)
        self.assertEqual(self.post('timer-notify',{'profile_id':self.other,'timer_id':timer['id']}).status_code,404)
        self.assertFalse(self.post('timer-notify',{'profile_id':self.owner,'timer_id':timer['id']}).json()['claimed'])
        paused,_ = self.control(timer,'pause')
        self.assertEqual(self.control(timer,'stop')[0].status_code,409)
        self.assertEqual(self.post('timer-start',{**command,'mode':'focus'}).status_code,409)
        self.assertEqual(self.listing()['active']['id'],paused.json()['timer']['id'])

    def test_invalid_client_clock_duration_and_origin_rejected(self):
        base = {'profile_id':self.owner,'mode':'countdown','duration_seconds':1,'operation_id':key()}
        for change in [{'duration_seconds':0},{'duration_seconds':86401},{'duration_seconds':True},
                       {'duration_seconds':1.5},{'duration_seconds':'3'},{'server_now_ms':1},
                       {'mode':'focus'},{'mode':'stopwatch'},{'mode':'plugin'}]:
            self.assertEqual(self.post('timer-start',{**base,**change}).status_code,422,change)
        self.assertEqual(self.client.post('/workspace/api/timers',json={'profile_id':self.owner}).status_code,403)
        self.assertEqual(self.client.post('/workspace/api/timers',json={'profile_id':self.owner},headers={
            'X-CareerAgent-Workspace':'local-workbench','Origin':'http://127.0.0.1:9999'}).status_code,403)
        self.assertIsNone(self.listing()['active'])

    def test_receipt_failure_rolls_back_start_and_control(self):
        store = WorkspaceStore(self.tmp.name)
        with store.transaction(write=True) as db:
            db.execute("CREATE TRIGGER test_receipt_failure BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        command = {'profile_id':self.owner,'mode':'stopwatch','operation_id':key()}
        self.assertEqual(self.post('timer-start',command).status_code,503)
        self.assertIsNone(self.listing()['active'])
        with store.transaction(write=True) as db:
            db.execute('DROP TRIGGER test_receipt_failure')
        timer = self.post('timer-start',command).json()['timer']
        with store.transaction(write=True) as db:
            db.execute("CREATE TRIGGER test_receipt_failure BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        self.assertEqual(self.control(timer,'pause')[0].status_code,503)
        self.assertEqual(self.listing()['active']['status'],'running')

    def test_schema_three_upgrade_backup_preserves_old_rows_and_failure_rolls_back(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('career_agent.workbench.storage.SCHEMA_VERSION',3),patch('career_agent.workbench.timing.migrate_timing'):
                old = WorkspaceStore(directory)
                owner = old.create_profile(CreateProfile(label='虚构迁移',storage_consent=True,operation_id=key()))['id']
            def fail(db):
                db.execute('CREATE TABLE partial_timer(id TEXT)')
                raise sqlite3.OperationalError('fixture')
            with patch('career_agent.workbench.timing.migrate_timing',side_effect=fail),self.assertRaises(StoreError):
                WorkspaceStore(directory)
            with old.connection() as db:
                self.assertEqual(db.execute('pragma user_version').fetchone()[0],3)
                self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='partial_timer'").fetchone())
            current = WorkspaceStore(directory)
            self.assertEqual(current.profiles()[0]['id'],owner)
            with current.connection() as db:
                self.assertEqual(db.execute('pragma user_version').fetchone()[0],SCHEMA_VERSION)
                self.assertEqual(db.execute('pragma foreign_key_check').fetchall(),[])
            for backup in Path(directory).glob('*.backup-*'):
                with closing(sqlite3.connect(backup)) as db:
                    self.assertEqual(db.execute('pragma user_version').fetchone()[0],3)

    def test_start_after_expiry_settles_prior_and_clock_backwards_clamps(self):
        timer,_ = self.start('countdown',duration_seconds=1)
        self.time += 2000
        next_timer,_ = self.start()
        self.assertNotEqual(next_timer['id'],timer['id'])
        self.assertEqual(self.listing()['history'][0]['status'],'completed')
        self.time -= 10_000
        self.assertEqual(self.listing()['active']['elapsed_ms'],0)
