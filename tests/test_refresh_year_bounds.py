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
            slugs = [f'topic-{i:02}' for i in range(20)] if mode in {'peaks', 'tampered'} else ['one', 'two', 'three']
            topics = [{'slug': slug, 'label': slug, 'domain': 'Physical Sciences',
                       'description': 'Synthetic materials fixture', 'field': 'Materials Science', 'keyword_queries': ['materials informatics'],
                       'openalex_topic_ids': []} for slug in slugs]
            config = root / 'topics.yaml'
            config.write_text(yaml.safe_dump({'topics': topics}))
            if mode == 'cached':
                for topic in topics:
                    collector.write_jsonl(root / 'raw' / topic['slug'] / 'works.jsonl', [future, current])

            def get(session, url, params, timeout):
                calls.append(dict(params))
                if 'group_by' in params:
                    payload = {'group_by': [{'key': str(year), 'count': 30 if mode in {'peaks', 'tampered'} else 10}, {'key': str(year - 1), 'count': 20}, {'key': str(year - 4), 'count': 2}], 'meta': {'count': 10}}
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
                if stages[-1] == 'validate_static_data.py' and mode == 'tampered':
                    file = root / 'processed' / 'atlas.json'
                    atlas = json.loads(file.read_text())
                    next(r for r in atlas['topics'][0]['yearlyMetrics'] if r['year'] == year)['works'] = 31
                    file.write_text(json.dumps(atlas))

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
                elif mode == 'tampered':
                    with self.assertRaisesRegex(SystemExit, 'annual OpenAlex counts differ from the response'):
                        refresh_data.main()
                    self.assertNotIn('sync_public_data.py', stages)
                else:
                    refresh_data.main()
                    artifact = json.loads((root / 'public/data/atlas-index.json').read_text())
                    self.assertEqual(artifact['coverage']['minimumWorksPerProfile'], 1)
                    self.assertIn('Refresh outcome: fresh', output.getvalue())
                for topic in topics:
                    rows = collector.read_jsonl(root / 'raw' / topic['slug'] / 'works.jsonl')
                    self.assertTrue(all(row['publication_year'] <= year for row in rows))
                self.assertIn(f'Processed {slugs[0]}:', output.getvalue())
                self.assertIn('future_year=', output.getvalue())
            self.assertIn('validate_static_data.py', stages)
            self.assertTrue(all(p['filter'] == f'publication_year:>{year - 10}'
                                for p in calls if 'group_by' in p))

    def test_future_crowding_is_prevented_by_server_year_bound(self): self.exercise('bounded')
    def test_mixed_response_rejects_future_locally(self): self.exercise('mixed')
    def test_cached_future_is_removed_and_current_reused(self): self.exercise('cached')
    def test_future_only_remains_blocked(self): self.exercise('future-only')
    def test_genuinely_empty_remains_blocked(self): self.exercise('empty')

    def test_source_backed_current_year_peaks_publish(self): self.exercise('peaks')
    def test_altered_annual_total_blocks_publication(self): self.exercise('tampered')

    def test_openalex_year_buckets_reject_bad_evidence(self):
        y = date.today().year
        for groups in (None, [], [{'key': str(y), 'count': -1}],
                       [{'key': str(y), 'count': 1}, {'key': str(y), 'count': 2}]):
            with self.subTest(groups=groups), self.assertRaises(ValueError):
                collector.annual_rows(groups, 100, y - 9, y)

    def test_openalex_year_buckets_exclude_future_and_preserve_zeros(self):
        y = date.today().year
        rows = collector.annual_rows([{'key': str(y), 'count': 25},
                                      {'key': str(y + 1), 'count': 80}], 105, y - 9, y)
        self.assertEqual([r['works'] for r in rows], [0] * 9 + [25])
