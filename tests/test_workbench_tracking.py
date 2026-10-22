"""阶段5人工预期、真实SQLite/HTTP与失败恢复；不调用模型。"""

from contextlib import closing
from datetime import date
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from career_agent.services.file_import_server import create_import_app
from career_agent.workbench.models import CreateProfile
from career_agent.workbench.priority import rank_jobs
from career_agent.workbench.storage import SCHEMA_VERSION, WorkspaceStore


def key():
    return uuid4().hex


class TrackingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enterContext(patch('career_agent.workbench.tracking.hong_kong_today', return_value=date(2026,10,22)))
        self.client = TestClient(create_import_app(port=8132, workspace_enabled=True, workspace_data_dir=self.tmp.name),
                                 base_url='http://127.0.0.1:8132', client=('127.0.0.1',41000))
        self.addCleanup(self.client.close)
        self.owner = self.post('profiles', {'label':'虚构排序A','storage_consent':True,'operation_id':key()}).json()['id']
        self.other = self.post('profiles', {'label':'虚构排序B','storage_consent':True,'operation_id':key()}).json()['id']
        candidate = {'username':'synthetic_candidate','evidence':[{'evidence_id':'ev_python','skill_id':'python','description':'虚构Python练习','level':'practice','source':'人工虚构','verified':False}]}
        self.resume, self.rv = self.version('resume', '虚构简历', candidate)
        self.jobs, self.versions = [], []
        for skill,title,city,deadline in [('sql','Python后端','广州','2026-10-23'),('rag','AI应用','深圳','2026-10-26'),('docker','AI平台','',None)]:
            job = {'job_id':'job_'+skill,'title':title,'requirements':[{'requirement_id':'req_'+s,'skill_id':s,'description':'虚构要求'+s,'category':'required','priority':2} for s in ('python',skill)]}
            doc,version = self.version('jd', title, job, {'company':'虚构公司','direction':title,'city':city,'deadline':deadline})
            self.jobs.append(doc);self.versions.append(version)
        self.analysis = self.post('analyses', {'profile_id':self.owner,'resume_version_id':self.rv,'job_version_ids':self.versions,'data_kind':'synthetic_private_test','analysis_confirmed':True,'operation_id':key()}).json()['analysis_id']

    def post(self, route, body):
        return self.client.post('/workspace/api/'+route,json=body,headers={'X-CareerAgent-Workspace':'local-workbench'})

    def version(self, kind, title, structured, metadata=None):
        body = {'title':title,'text':'虚构来源，资格尚未核对。','structured_json':json.dumps(structured),'metadata':metadata or {}}
        created = self.post('documents', {'profile_id':self.owner,'kind':kind,'body':body,'operation_id':key()})
        self.assertEqual(created.status_code,200,created.text)
        doc = created.json()['document_id']
        confirmed = self.post('versions', {'profile_id':self.owner,'document_id':doc,'revision':0,'confirmed':True,'operation_id':key()})
        self.assertEqual(confirmed.status_code,200,confirmed.text)
        return doc,confirmed.json()['version_id']

    def preferences(self, cities=None, directions=None):
        current = self.post('preferences', {'profile_id':self.owner}).json()
        command = {'profile_id':self.owner,'revision':current['revision'],'body':{'cities':cities or [],'directions':directions or []},'operation_id':key()}
        result = self.post('preferences-save',command)
        self.assertEqual(result.status_code,200,result.text)
        return command

    def compare(self, analysis=None):
        revision = self.post('preferences', {'profile_id':self.owner}).json()['revision']
        command = {'profile_id':self.owner,'analysis_id':analysis or self.analysis,'preference_revision':revision,'operation_id':key()}
        result = self.post('comparisons',command)
        self.assertEqual(result.status_code,200,result.text)
        detail = self.post('comparison', {'profile_id':self.owner,'comparison_id':result.json()['comparison_id']}).json()
        return detail,command

    def preview(self, comparison=None):
        comparison = comparison or self.compare()[0]
        result = self.post('task-preview', {'profile_id':self.owner,'comparison_id':comparison['id'],'operation_id':key()})
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def confirm(self, preview):
        return {'profile_id':self.owner,'preview_id':preview['preview_id'],'items':[{k:item[k] for k in ('key','title','detail')} for item in preview['items']],'confirmed':True,'operation_id':key()}

    def tasks(self):
        return self.post('actions', {'profile_id':self.owner}).json()['actions']

    def state(self, document_id=None, revision=0, status='已投递', availability='open'):
        return {'profile_id':self.owner,'document_id':document_id or self.jobs[0],'revision':revision,'availability':availability,'application_status':status,'note':'人工虚构状态变更','confirmed':True,'operation_id':key()}

    def test_human_oracle_neutral_city_and_direction_without_weights(self):
        neutral,_ = self.compare()
        self.assertEqual([r['title'] for r in neutral['result']], ['Python后端','AI应用','AI平台'])
        self.preferences(cities=['深圳'])
        city,_ = self.compare()
        self.assertEqual([r['title'] for r in city['result']], ['AI应用','Python后端','AI平台'])
        self.preferences(directions=['AI平台'])
        direction,_ = self.compare()
        self.assertEqual([r['title'] for r in direction['result']], ['AI平台','Python后端','AI应用'])
        self.assertTrue(all(r['evidence_group']==1 for r in neutral['result']))
        self.assertTrue(all(r['qualification_status']=='unverified' and r['recruitment_validity']=='not_verified' for r in neutral['result']))

    def test_expired_closed_and_not_considering_are_separate_unknown_is_not_mismatch(self):
        self.post('job-state', self.state(availability='not_considering'))
        compared,_ = self.compare()
        self.assertEqual(compared['result'][-1]['group'],'separate')
        preview=self.preview(compared)
        self.assertEqual(len(next(i for i in preview['items'] if i['key']=='verify:python')['job_version_ids']),2)
        self.assertNotIn('collect:sql',[item['key'] for item in preview['items']])
        context = compared['context']
        snapshots = context['analysis_context']['snapshots'][1:]
        snapshots[0]['body']['metadata']['deadline']='2026-10-21'
        snapshots[1]['body']['metadata']['deadline']='2026-10-22'
        states = context['job_states'];states[self.jobs[0]]['availability']='open'
        rows = rank_jobs(snapshots,context['reports'],{'directions':[],'cities':['深圳']},states,{doc:(str(i),doc) for i,doc in enumerate(self.jobs)},date(2026,10,22))
        self.assertEqual(next(r for r in rows if r['document_id']==self.jobs[0])['group'],'separate')
        self.assertEqual(next(r for r in rows if r['document_id']==self.jobs[1])['group'],'active')
        self.assertIn('地点未知，独立显示，不认定不匹配',next(r for r in rows if r['document_id']==self.jobs[2])['reasons'])
        states[self.jobs[1]]['availability']='closed'
        self.assertEqual(rank_jobs(snapshots,context['reports'],{'directions':[],'cities':[]},states,{doc:(str(i),doc) for i,doc in enumerate(self.jobs)},date(2026,10,22))[-1]['group'],'separate')

    def test_ties_use_document_join_order_not_analysis_selection_order(self):
        detail,_ = self.compare();context = detail['context']
        snapshots = context['analysis_context']['snapshots'][1:]
        for snapshot in snapshots:snapshot['body']['metadata']['deadline']=None
        rows = rank_jobs(snapshots[::-1],context['reports'][::-1],{'directions':[],'cities':[]},context['job_states'],{doc:(str(i),doc) for i,doc in enumerate(self.jobs)},date(2026,10,22))
        self.assertEqual([r['document_id'] for r in rows],self.jobs)

    def test_comparison_retries_once_history_retains_original_preferences_states_and_resume(self):
        detail,command = self.compare()
        self.assertEqual(self.post('comparisons',command).json()['comparison_id'],detail['id'])
        self.preferences(cities=['深圳']);self.post('job-state',self.state())
        body = self.post('document',{'profile_id':self.owner,'document_id':self.resume}).json()['draft']['body'];body['text']='虚构简历第二版'
        self.post('drafts',{'profile_id':self.owner,'document_id':self.resume,'revision':0,'body':body,'operation_id':key()})
        self.post('versions',{'profile_id':self.owner,'document_id':self.resume,'revision':1,'confirmed':True,'operation_id':key()})
        old = self.post('comparison',{'profile_id':self.owner,'comparison_id':detail['id']}).json()
        self.assertEqual(old['result'],detail['result']);self.assertEqual(old['context'],detail['context'])
        self.assertEqual(set(old['changes_since']),{'偏好已更新','岗位状态已更新','资料已有新版本'})
        self.assertEqual(len(self.post('comparison-list',{'profile_id':self.owner}).json()['comparisons']),1)
        self.assertEqual(self.post('comparisons',{**command,'operation_id':key()}).status_code,409)

    def test_shared_gap_preview_only_and_confirm_across_repeated_previews_no_duplicates(self):
        preview=self.preview()
        self.assertEqual(self.tasks(),[]);self.assertEqual(len(preview['items']),4)
        self.assertEqual(len(next(i for i in preview['items'] if i['key']=='verify:python')['job_version_ids']),3)
        command=self.confirm(preview)
        first=self.post('task-confirm',command);self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(self.post('task-confirm',command).json(),first.json())
        self.assertEqual(self.post('task-confirm',{**command,'operation_id':key()}).json(),first.json())
        repeated=self.post('task-confirm',self.confirm(self.preview()))
        self.assertEqual(repeated.status_code,200,repeated.text);self.assertEqual(len(self.tasks()),4)

    def test_stale_task_preview_batch_rolls_back_and_user_can_edit_complete_reopen(self):
        self.post('task-confirm',self.confirm(self.preview()))
        preview=self.preview();task=self.tasks()[0]
        edit={'profile_id':self.owner,'action_id':task['action_id'],'revision':task['revision'],'title':'人工编辑任务','detail':'人工核对材料','status':'completed','confirmed':True,'operation_id':key()}
        saved=self.post('task-edit',edit);self.assertEqual(saved.status_code,200,saved.text)
        before=self.tasks()
        self.assertEqual(self.post('task-confirm',self.confirm(preview)).status_code,409);self.assertEqual(self.tasks(),before)
        self.assertEqual(self.post('task-edit',{**edit,'operation_id':key()}).status_code,409)
        reopened=self.post('task-edit',{**edit,'revision':saved.json()['revision'],'status':'pending','operation_id':key()})
        self.assertEqual(reopened.status_code,200,reopened.text)

    def test_manual_merge_reuses_canonical_task_for_future_gap_without_reopening(self):
        self.post('task-confirm',self.confirm(self.preview()));tasks=self.tasks();source,target=tasks[:2]
        complete={'profile_id':self.owner,'action_id':target['action_id'],'revision':target['revision'],'title':target['body']['title'],'detail':target['body']['detail'],'status':'completed','confirmed':True,'operation_id':key()}
        completed=self.post('task-edit',complete).json()
        merge={'profile_id':self.owner,'action_id':source['action_id'],'target_action_id':target['action_id'],'revision':source['revision'],'target_revision':completed['revision'],'confirmed':True,'operation_id':key()}
        result=self.post('task-merge',merge);self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.post('task-merge',merge).json(),result.json())
        preview=self.preview();confirmed=self.post('task-confirm',self.confirm(preview));self.assertEqual(confirmed.status_code,200,confirmed.text)
        rows=self.tasks();self.assertEqual(len(rows),4);self.assertEqual(sum(t['body']['status']=='merged' for t in rows),1)
        self.assertEqual(next(t for t in rows if t['action_id']==target['action_id'])['body']['status'],'completed')
        self.assertGreaterEqual(len(self.post('task-history',{'profile_id':self.owner,'action_id':source['action_id']}).json()['events']),2)

    def test_application_history_exact_confirm_no_duplicates_and_stale_revision_rejected(self):
        first=self.state();self.assertEqual(self.post('job-state',first).status_code,200)
        self.assertEqual(self.post('job-state',first).status_code,200)
        self.assertEqual(self.post('job-state',self.state()).status_code,409)
        self.assertEqual(self.post('job-state',self.state(revision=1,status='面试')).status_code,200)
        events=self.post('job-history',{'profile_id':self.owner,'document_id':self.jobs[0]}).json()['events']
        self.assertEqual(len(events),2);self.assertEqual([e['body']['after']['application_status'] for e in events],['已投递','面试'])
        for value in [1,'true',False]:self.assertEqual(self.post('job-state',{**self.state(revision=2),'confirmed':value}).status_code,422)

    def test_foreign_profile_ids_cannot_read_or_write_tracking(self):
        comparison,_=self.compare();preview=self.preview(comparison);self.post('task-confirm',self.confirm(preview));task=self.tasks()[0]
        for route,payload in [('comparison',{'comparison_id':comparison['id']}),('job-history',{'document_id':self.jobs[0]}),('job-state',{k:v for k,v in self.state().items() if k!='profile_id'}),('task-history',{'action_id':task['action_id']}),('task-confirm',{k:v for k,v in self.confirm(preview).items() if k!='profile_id'})]:
            self.assertEqual(self.post(route,{'profile_id':self.other,**payload}).status_code,404)
        self.assertEqual(self.post('actions',{'profile_id':self.other}).json()['actions'],[])
        self.assertEqual(self.post('comparison-list',{'profile_id':self.other}).json()['comparisons'],[])

    def test_write_failure_keeps_tasks_and_status_history_atomic(self):
        preview=self.preview();store=WorkspaceStore(self.tmp.name)
        with store.transaction(write=True) as db:db.execute("CREATE TRIGGER deny_tracking_receipts BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT,'fixture'); END")
        self.assertEqual(self.post('task-confirm',self.confirm(preview)).status_code,503);self.assertEqual(self.tasks(),[])
        self.assertEqual(self.post('job-state',self.state()).status_code,503)
        self.assertEqual(self.post('job-history',{'profile_id':self.owner,'document_id':self.jobs[0]}).json()['events'],[])
        self.assertEqual(self.post('jobs',{'profile_id':self.owner}).json()['jobs'][0]['state']['revision'],0)

    def test_schema_two_migration_preserves_legacy_action_id_and_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch('career_agent.workbench.storage.SCHEMA_VERSION',2),patch('career_agent.workbench.tracking.migrate_tracking'), patch('career_agent.workbench.timing.migrate_timing'):
                old=WorkspaceStore(directory)
                owner=old.create_profile(CreateProfile(label='虚构迁移档案',storage_consent=True,operation_id=key()))['id']
                with old.transaction(write=True) as db:
                    db.execute('INSERT INTO runs VALUES(?,?,?,?,?,?)',('run',owner,'completed','{}','{}','fixed'))
                    db.execute('INSERT INTO conversations VALUES(?,?,?,?,?)',('conversation',owner,'run','{}','fixed'))
                    db.execute('INSERT INTO action_proposals VALUES(?,?,?,?,?)',('proposal','conversation',owner,'run','{}'))
                    db.execute('INSERT INTO workspace_actions VALUES(?,?,?,?,?)',('legacy','proposal',owner,json.dumps({'title':'旧行动','detail':'虚构','status':'pending','job_version_ids':[]}),'fixed'))
            current=WorkspaceStore(directory)
            with current.connection() as db:
                self.assertEqual(db.execute('SELECT id FROM workspace_actions').fetchone()[0],'legacy')
                self.assertEqual(db.execute('SELECT count(*) FROM task_events').fetchone()[0],1)
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],SCHEMA_VERSION)
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])
            backups=list(Path(directory).glob('*.backup-*'));self.assertEqual(len(backups),1)
            with closing(sqlite3.connect(backups[0])) as db:
                self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],2)
                self.assertEqual(db.execute('SELECT id FROM workspace_actions').fetchone()[0],'legacy')


if __name__=='__main__':unittest.main()
