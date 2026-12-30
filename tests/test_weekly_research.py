import hashlib
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from src.corpus.build import paper_record, publish_records, encode
from src.corpus.scope import edition_topics, edition_policy
from src.corpus.weekly import (annual_context, cached_observation, merge_records, recent_page,
                              sample_recent, refresh, annual_repair_due)
from src.corpus.validate import validate
from src.corpus.trends import validate_trends
from src.corpus.annual_scopes import scope_query
from src.corpus.preserve_research import restore, prune

TOPIC = {'slug': 'test-ai', 'label': 'AI', 'editionLabel': 'AI', 'field': 'Computer Science',
         'domain': 'Physical Sciences', 'subfield': 'AI', 'editionRole': 'methods',
         'keyword_queries': ['neural network'], 'openalex_topic_ids': []}
YEAR = datetime.now(timezone.utc).year


def work(i):
    return {'id': f'https://openalex.org/W{i}', 'title': f'Neural network inference for {["images vision", "protein folding", "graph algorithms"][i % 3]}',
            'publication_year': YEAR, 'type': 'article', 'cited_by_count': i,
            'abstract_inverted_index': {'neural': [0], 'network': [1], 'learning': [2], 'scientific': [3]},
            'authorships': [{'author': {'id': 'https://openalex.org/A1', 'display_name': 'Jane Smith'},
                             'institutions': [{'id': 'https://openalex.org/I1', 'display_name': 'Institute', 'country_code': 'US'}]}],
            'referenced_works': [], 'is_retracted': False}


class Client:
    def __init__(self):
        self.calls = 0

    def get(self, resource, query, use_cache):
        self.calls += 1
        if 'sort' in query:
            return {'results': [work(6), work(7)], 'meta': {'count': 2}}
        return {'group_by': [{'key': str(YEAR), 'count': 2}], 'meta': {'count': 2}}

    def query(self, query, check=False):
        self.calls += 1
        if check:
            return {'validation': {'valid': True}, 'check': {'valid': True, 'cost': {'usd': .001}}}
        return {'group_by': [{'key': str(YEAR), 'count': 2}], 'meta': {'count': 2}}


class WeeklyTests(unittest.TestCase):
    def test_checkpoint_detects_corruption_and_reuses_source_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            a = cached_observation(root, 'annual', {'q': 1}, lambda: [1])
            b = cached_observation(root, 'annual', {'q': 1}, lambda: self.fail('refetched'))
            self.assertEqual(a, b)
            path = next(root.glob('*.json'))
            value = json.loads(path.read_text())
            value['value'] = [2]
            path.write_text(json.dumps(value))
            self.assertEqual(cached_observation(root, 'annual', {'q': 1}, lambda: [3])[0], [3])

    def test_malformed_recent_page_is_not_accepted(self):
        class Bad:
            def get(self, *args, **kwargs):
                return {'results': [], 'meta': {'count': 2}}
        with self.assertRaises(ValueError):
            recent_page(Bad(), {})

    def test_structured_queries_recheck_and_withhold_only_bad_union(self):
        second = {**TOPIC, 'slug': 'second', 'keyword_queries': ['graph learning']}
        topics = [TOPIC, second]
        wide = scope_query(topics, YEAR)
        class Inconsistent(Client):
            wide_reads = 0
            def __init__(self, corrected):
                super().__init__()
                self.corrected = corrected
            def get(self, *args, **kwargs):
                raise AssertionError('Annual queries must all use the same structured endpoint')
            def query(self, query, check=False):
                if check:
                    return super().query(query, check=True)
                if query == wide:
                    self.wide_reads += 1
                    count = 5 if self.wide_reads == 1 or not self.corrected else 3
                else:
                    count = 2
                return {'meta': {'count': count}, 'group_by': [{'key': str(YEAR), 'count': count}]}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            client = Inconsistent(True)
            good = annual_context(client, topics, root / 'recovered', YEAR)
            self.assertEqual(client.wide_reads, 2)
            self.assertTrue(all(s['status'] == 'verified' for s in good['scopes']))
            self.assertTrue(all(s['years'][-1]['works'] == 3 for s in good['scopes']))
            client = Inconsistent(False)
            partial = annual_context(client, topics, root / 'withheld', YEAR)
            self.assertEqual(client.wide_reads, 2)
            self.assertEqual(partial['schemaVersion'], 3)
            self.assertTrue(all(t['years'][-1]['works'] == 2 for t in partial['topics']))
            for scope in partial['scopes']:
                self.assertEqual(scope['status'], 'unavailable')
                self.assertEqual(scope['years'], [])
                self.assertEqual(scope['rejectedYears'][-1]['works'], 5)
            validate_trends(partial, topics)
            partial['scopes'][0]['violations'][0]['maximum'] = 99
            with self.assertRaisesRegex(ValueError, 'discrepancy'):
                validate_trends(partial, topics)

    def test_inconsistent_scope_is_retried_next_day_without_weekly_batch_reset(self):
        manifest = {'refreshBatch': 'this-week', 'unavailableAnnualScopes': ['all/all'],
                    'annualAttemptDay': '2026-12-30'}
        self.assertFalse(annual_repair_due(manifest, 'this-week', '2026-12-30'))
        self.assertTrue(annual_repair_due(manifest, 'this-week', '2026-12-31'))
        self.assertFalse(annual_repair_due(manifest, 'next-week', '2026-12-31'))
        self.assertFalse(annual_repair_due({**manifest, 'unavailableAnnualScopes': []}, 'this-week', '2026-12-31'))

    def test_short_bounded_page_does_not_claim_cursor_completeness(self):
        class Short:
            def get(self, *args, **kwargs):
                return {'results': [work(1), work(1), {'id': None}], 'meta': {'count': 1000}}
        self.assertEqual([w['id'] for w in recent_page(Short(), {})], [work(1)['id']])

    def test_complete_weekly_release_updates_all_evidence_and_resumes(self):
        with tempfile.TemporaryDirectory() as tmp, patch('src.corpus.weekly.edition_topics', return_value=[TOPIC]):
            root = Path(tmp) / 'research'
            checkpoint = Path(tmp) / 'checkpoint'
            client = Client()
            coverage = {'partitions': [], 'complete': False, 'expectedPartitionCount': 0}
            anchor_records = [paper_record(work(i), {'test-ai'}, '2026-11-09', [TOPIC]) for i in range(1, 7)]
            context = annual_context(client, [TOPIC], checkpoint / 'old', YEAR)
            anchor = publish_records(anchor_records, root, [TOPIC], coverage, context=context)
            anchor_path = root / anchor['base'] / 'manifest.json'
            candidate = refresh(root, checkpoint / 'new', 'test-batch', anchor_path, client)
            self.assertEqual(candidate['uniqueWorks'], 7)
            self.assertEqual(candidate['recentObservedWorks'], 2)
            self.assertEqual(candidate['historicalRetainedWorks'], 5)
            self.assertEqual(candidate['refreshBatch'], 'test-batch')
            self.assertNotEqual(anchor['snapshot'], candidate['snapshot'])
            self.assertEqual(len(json.loads((root / candidate['base'] / 'authors.json').read_text())[0]['works']), 7)
            self.assertEqual(validate(root), None)
            calls = client.calls
            self.assertEqual(refresh(root, checkpoint / 'new', 'test-batch', anchor_path, client), candidate)
            self.assertEqual(client.calls, calls)
            # Ordinary code deployment preserves the latest validated pointer.
            target = Path(tmp) / 'deploy'
            import shutil
            shutil.copytree(root, target)
            (target / 'research-manifest.json').write_bytes(encode(anchor))
            restore(root, target)
            self.assertEqual(json.loads((target / 'research-manifest.json').read_text())['snapshot'], candidate['snapshot'])
            prune(target, [anchor['snapshot']], anchor['snapshot'])
            self.assertTrue((target / anchor['base'] / 'manifest.json').exists())

    def test_failed_source_does_not_replace_pointer(self):
        with tempfile.TemporaryDirectory() as tmp, patch('src.corpus.weekly.edition_topics', return_value=[TOPIC]):
            root = Path(tmp) / 'research'
            checkpoint = Path(tmp) / 'checkpoint'
            context = annual_context(Client(), [TOPIC], checkpoint / 'old', YEAR)
            anchor = publish_records([paper_record(work(i), {'test-ai'}, '2026-11-09', [TOPIC]) for i in range(1, 7)],
                                     root, [TOPIC], {'partitions': [], 'expectedPartitionCount': 0}, context=context)
            class Failing(Client):
                def get(self, *args, **kwargs):
                    raise RuntimeError('source outage')
            with self.assertRaises(RuntimeError):
                refresh(root, checkpoint / 'new', 'new', root / anchor['base'] / 'manifest.json', Failing())
            self.assertEqual(json.loads((root / 'research-manifest.json').read_text()), anchor)


if __name__ == '__main__':
    unittest.main()
