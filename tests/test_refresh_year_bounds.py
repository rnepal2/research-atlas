"""Exercise refresh orchestration and real stages with a synthetic HTTP boundary."""
import contextlib
import io
import json
import os
import runpy
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import yaml

from src.scripts import refresh_data
from src.scripts import collect_openalex_data as collector


class RefreshYearBoundsTests(unittest.TestCase):
    def work(self, year, ident='W1'):
        return {'id': ident, 'title': 'Materials informatics ' + ident,
                'publication_year': year, 'publication_date': f'{year}-01-01',
                'authorships': [{'author': {'id': 'A1', 'display_name': 'Jane Smith'},
                                 'institutions': [{'id': 'I1', 'display_name': 'University', 'country_code': 'US'}]}]}

    def exercise(self, mode):
        year = date.today().year
        current, future = self.work(year), self.work(year + 1, 'W2')
        calls, stages = [], []
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            topics = [{'slug': slug, 'label': slug, 'domain': 'Physical Sciences',
                       'description': 'Synthetic materials fixture', 'field': 'Materials Science', 'keyword_queries': ['materials informatics'],
                       'openalex_topic_ids': []} for slug in ['one', 'two', 'three']]
            config = root / 'topics.yaml'
            config.write_text(yaml.safe_dump({'topics': topics}))
            if mode == 'cached':
                for topic in topics:
                    collector.write_jsonl(root / 'raw' / topic['slug'] / 'works.jsonl', [future, current])

            def get(session, url, params, timeout):
                calls.append(dict(params))
                if 'group_by' in params:
                    payload = {'group_by': [{'key': str(year), 'count': 10}, {'key': str(year - 1), 'count': 20}, {'key': str(year - 4), 'count': 2}], 'meta': {'count': 10}}
                else:
                    # Unbounded newest-page queries can be entirely future-dated.
                    bounded = params['filter'] == f'publication_year:{year - 9}-{year}'
                    rows = [current] if bounded else [future]
                    if mode == 'mixed': rows = [future, current]  # Defensive local rejection too.
                    if mode == 'future-only': rows = [future]
                    if mode in {'empty', 'cached'}: rows = []
                    payload = {'results': rows, 'meta': {}}
                class Response:
                    status_code = 200
                    headers = {}
                    def raise_for_status(self): pass
                    def json(self): return payload
                return Response()

            def run_stage(command):
                stages.append(Path(command[1]).name)
                with patch.object(sys, 'argv', command[1:]):
                    namespace = runpy.run_path(command[1], run_name='fixture_stage')
                    if stages[-1] == 'sync_public_data.py':
                        namespace['main'].__globals__['ROOT'] = root
                    namespace['main']()

            argv = ['refresh', '--config', str(config), '--raw-dir', str(root / 'raw'),
                    '--processed-dir', str(root / 'processed'), '--cache-dir', str(root / 'cache'),
                    '--public-artifact', str(root / 'public/data/atlas.json'),
                    '--public-dir', str(root / 'public'), '--require-complete-config',
                    '--allow-unauthenticated-openalex', '--min-interval', '0']
            output = io.StringIO()
            with patch.object(sys, 'argv', argv), patch.dict(os.environ, {'OPENALEX_API_KEY': '', 'GITHUB_OUTPUT': ''}), \
                 patch('requests.Session.get', get), patch.object(refresh_data, 'run', run_stage), \
                 contextlib.redirect_stdout(output):
                if mode in {'future-only', 'empty'}:
                    with self.assertRaisesRegex(SystemExit, 'No topic-relevant sampled works for: one, two, three'):
                        refresh_data.main()
                    self.assertFalse((root / 'public/data/atlas.json').exists())
                    self.assertNotIn('sync_public_data.py', stages)
                else:
                    refresh_data.main()
                    artifact = json.loads((root / 'public/data/atlas-index.json').read_text())
                    self.assertEqual(artifact['coverage']['minimumWorksPerProfile'], 1)
                    self.assertIn('Refresh outcome: fresh', output.getvalue())
                for topic in topics:
                    rows = collector.read_jsonl(root / 'raw' / topic['slug'] / 'works.jsonl')
                    self.assertTrue(all(row['publication_year'] <= year for row in rows))
                self.assertIn('Processed one:', output.getvalue())
                self.assertIn('future_year=', output.getvalue())
            self.assertIn('validate_static_data.py', stages)
            self.assertTrue(all(p['filter'] == f'publication_year:>{year - 10}'
                                for p in calls if 'group_by' in p))

    def test_future_crowding_is_prevented_by_server_year_bound(self): self.exercise('bounded')
    def test_mixed_response_rejects_future_locally(self): self.exercise('mixed')
    def test_cached_future_is_removed_and_current_reused(self): self.exercise('cached')
    def test_future_only_remains_blocked(self): self.exercise('future-only')
    def test_genuinely_empty_remains_blocked(self): self.exercise('empty')
