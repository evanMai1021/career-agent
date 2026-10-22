"""可交付演示文件的契约与人工预期，不依赖个人资料或模型。"""

import json
from pathlib import Path
import unittest

from career_agent.core.job_matching import match_job_requirements
from career_agent.workbench.models import validate_snapshot


ROOT = Path(__file__).resolve().parents[1] / 'examples' / 'workspace'


class WorkspaceDemoTests(unittest.TestCase):
    def test_delivered_files_are_valid_unverified_snapshots(self):
        files = [('resume','resume-v1.json'),('resume','resume-v2.json')]
        files += [('jd','jd-'+name+'.json') for name in ('backend','application','platform')]
        for kind,filename in files:
            with self.subTest(filename=filename):
                raw = (ROOT/filename).read_text(encoding='utf-8')
                self.assertTrue(validate_snapshot(kind, {'title':'虚构演示','text':'人工虚构','structured_json':raw}))
                if kind == 'resume':
                    self.assertTrue(all(item['verified'] is False for item in json.loads(raw)['evidence']))
        metadata = json.loads((ROOT/'job-metadata.json').read_text(encoding='utf-8'))
        self.assertEqual(len(metadata),3)
        self.assertEqual(len({row['company'] for row in metadata}),2)
        self.assertTrue(all((ROOT/row['file']).is_file() for row in metadata))

    def test_v1_v2_manual_expected_states_remain_evidence_bounded(self):
        for version in ('v1','v2'):
            candidate = json.loads((ROOT/f'resume-{version}.json').read_text(encoding='utf-8'))
            for name,second in [('backend','sql'),('application','rag'),('platform','docker')]:
                job = json.loads((ROOT/f'jd-{name}.json').read_text(encoding='utf-8'))
                actual = {row['skill_id']:row['status'] for row in match_job_requirements(job,candidate)}
                expected = {'python':'unverified',second:'unverified' if version=='v2' and second=='sql' else 'missing'}
                self.assertEqual(actual,expected)
