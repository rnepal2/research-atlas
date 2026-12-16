"""Reproduce the production 85/100 interruption across independent runners."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import unittest
from datetime import date
from unittest.mock import patch

import yaml

from src.scripts import refresh_data
from src.scripts.collect_openalex_data import collect_works
from src.scripts.refresh_checkpoint import FILES, completed, mark_completed


class RefreshCheckpointTests(unittest.TestCase):
    def test_tampered_or_old_topic_is_not_a_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            for name in FILES:
                (p / name).write_text("fixture")
            self.assertFalse(completed(p, "batch"))
            mark_completed(p, "batch")
            self.assertTrue(completed(p, "batch"))
            self.assertFalse(completed(p, "old"))
            (p / "yearly_counts.json").write_text("tampered")
            self.assertFalse(completed(p, "batch"))

    def test_broad_unaffiliated_hit_does_not_disable_quality_fallback(self):
        topic = {'slug': 'probe', 'keyword_queries': ['materials informatics']}
        lone = {'id': 'W1', 'title': 'Materials informatics'}
        affiliated = dict(lone, id='W2', title='Materials informatics with experiments',
                          authorships=[{'institutions': [{'id': 'I1'}]}])
        class Client:
            def get(self, path, params):
                rows = [lone, affiliated] if 'search.title_and_abstract' in params else [lone]
                return {'results': rows, 'meta': {}}
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(collect_works(Client(), topic, Path(tmp), 1, recover_affiliations=True),
                             [affiliated])

    def test_85_topics_resume_and_validate_on_fresh_runner(self):
        y = date.today().year
        slugs = [f'topic-{i}' for i in range(1, 101)]
        requests = set()
        interrupted = True

        def get(session, url, params, timeout):
            aggregate = 'group_by' in params
            tid = params['filter'].split('topics.id:')[-1]
            i = int(tid.removeprefix('T'))
            requests.add((i, aggregate))
            work = {'id': f'W{i}', 'title': f'Materials informatics study {i}',
                    'publication_year': y, 'publication_date': f'{y}-01-01',
                    'topics': [{'id': tid}], 'authorships': [
                        {'author': {'id': 'A1', 'display_name': 'Jane Smith'},
                         'institutions': [{'id': 'I1', 'display_name': 'Institute', 'country_code': 'US'}]}]}
            payload = ({'group_by': [{'key': str(y), 'count': 27}, {'key': str(y-1), 'count': 20}],
                        'meta': {'count': 47}} if aggregate else {'results': [work], 'meta': {}})
            class Response:
                status_code = 429 if interrupted and i == 86 and not aggregate else 200
                headers = {'X-RateLimit-Remaining': '0'} if status_code == 429 else {}
                def raise_for_status(self): pass
                def json(self): return payload
            return Response()

        stages = []
        def stage(command):
            script = Path(command[1]).name
            stages.append((script, command))
            with patch.object(sys, 'argv', command[1:]):
                ns = runpy.run_path(command[1], run_name='fixture_stage')
                if script == 'sync_public_data.py':
                    ns['main'].__globals__['ROOT'] = root
                ns['main']()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / 'topics.yml'
            config.write_text(yaml.safe_dump({'topics': [
                {'slug': slug, 'label': slug, 'domain': 'Physical Sciences', 'field': 'Materials Science',
                 'description': 'A test topic', 'keyword_queries': ['materials informatics'],
                 'openalex_topic_ids': [f'T{i}']}
                for i, slug in enumerate(slugs, 1)]}))
            public = root / 'public/data/atlas-index.json'

            def invoke(name):
                argv = ['refresh', '--config', str(config), '--raw-dir', str(root / name),
                        '--cache-dir', str(root / (name + '-http')), '--processed-dir', str(root / 'processed'),
                        '--public-dir', str(root / 'public'), '--public-artifact', str(public.with_name('atlas.json')),
                        '--require-complete-config', '--checkpoint-id', 'matched-batch',
                        '--allow-unauthenticated-openalex', '--min-interval', '0']
                with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'OPENALEX_API_KEY': '', 'GITHUB_OUTPUT': ''}), \
                     patch('requests.Session.get', get), patch.object(refresh_data, 'run', stage), \
                     contextlib.redirect_stdout(io.StringIO()):
                    refresh_data.main()

            invoke('first')
            self.assertFalse(public.exists())
            self.assertEqual([name for name, _ in stages], ['collect_openalex_data.py'])
            self.assertEqual(sum(completed(root / 'first' / slug, 'matched-batch') for slug in slugs), 85)
            self.assertIn((86, True), requests)
            shutil.copytree(root / 'first', root / 'second')
            requests.clear()
            stages.clear()
            interrupted = False
            invoke('second')
            self.assertEqual({i for i, _ in requests}, set(range(86, 101)))
            result = json.loads(public.read_text())
            self.assertEqual(len(result['topics']), 100)
            self.assertEqual(result['skippedTopics'], [])
            self.assertTrue(all(t['networkCounts']['institutionNodes'] > 0 for t in result['topics']))
            validation = next(args for name, args in stages if name == 'validate_static_data.py')
            self.assertIn('--annual-evidence-dir', validation)
            self.assertIn('--require-complete-config', validation)
