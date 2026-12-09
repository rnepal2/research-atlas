import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from src.scripts import collect_openalex_data as collector


class CollectionTests(unittest.TestCase):
    def test_materials_entry_point_retains_recent_title_abstract_matches(self):
        """A broad-search page can be crowded out by locally ineligible hits."""
        topic = next(t for t in collector.load_config(Path('data/config/topics.yaml'))
                     if t['slug'] == 'materials-informatics')
        recent = {'id': 'https://openalex.org/W1',
                  'title': 'Materials informatics using machine learning',
                  'publication_year': date.today().year}
        old = {'id': 'https://openalex.org/W2',
               'title': 'High throughput materials screening',
               'publication_year': 2018}
        irrelevant = {'id': 'https://openalex.org/W3', 'title': 'Unrelated research',
                      'publication_year': date.today().year}
        calls = []

        def get(client, path, params=None, use_cache=True):
            calls.append(dict(params))
            if 'group_by' in params:
                return {'group_by': [{'key': str(date.today().year), 'count': 7}]}
            # Synthetic boundary fixture, not a recorded OpenAlex response.
            if 'search.title_and_abstract' in params:
                return {'results': [recent, old, irrelevant, recent], 'meta': {}}
            return {'results': [old, irrelevant], 'meta': {}}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            argv = ['collect', '--topic', topic['slug'], '--skip-metadata',
                    '--allow-unauthenticated', '--output-dir', str(root / 'raw'),
                    '--cache-dir', str(root / 'cache')]
            with patch.object(sys, 'argv', argv), \
                 patch.dict(os.environ, {}, clear=True), \
                 patch.object(collector.OpenAlexClient, 'get', get):
                collector.main()
            works = collector.read_jsonl(root / 'raw' / topic['slug'] / 'works.jsonl')
            self.assertIn(recent, works)
            self.assertEqual({w['id'] for w in works}, {recent['id'], old['id']})
            self.assertEqual(len(works), 2)
            self.assertTrue(json.loads((root / 'cache' / 'refresh_status.json').read_text())['complete'])
        samples = [p for p in calls if 'group_by' not in p]
        self.assertEqual(len(samples), len(topic['keyword_queries']) + 1)
        self.assertTrue(all('search' not in p for p in samples))
        self.assertEqual(samples[0]['search.title_and_abstract'],
                         collector.boolean_search_query([topic['keyword_queries'][0]]))
        self.assertEqual(samples[-1]['search.title_and_abstract'], collector.yearly_search_query(topic))
        self.assertEqual(samples[-1]['sort'], 'publication_date:desc')
        self.assertTrue(all(p['per-page'] == 100 for p in samples))

    def test_synthetic_data_scoped_sample_has_recent_eligible_work(self):
        """A nonempty broad sample can contain only a stale work."""
        topic = next(t for t in collector.load_config(Path('data/config/topics.yaml'))
                     if t['slug'] == 'synthetic-data')
        year = date.today().year
        stale = {'id': 'W1', 'title': 'Synthetic data privacy', 'publication_year': year - 8}
        fresh = dict(stale, id='W2', publication_year=year)
        irrelevant = dict(fresh, id='W3', title='Unrelated data')
        future = dict(fresh, id='W4', publication_year=year + 1)
        calls = []

        class Client:
            def get(self, path, params):
                calls.append(params)
                rows = [stale, fresh, irrelevant, future] if 'search.title_and_abstract' in params else [stale]
                return {'results': rows, 'meta': {}}

        with tempfile.TemporaryDirectory() as directory:
            works = collector.collect_works(Client(), topic, Path(directory), None)
        self.assertEqual(works, [stale, fresh])
        self.assertEqual(len(calls), len(topic['keyword_queries']) + 1)
        self.assertTrue(all('search' not in params for params in calls))

    def test_synthetic_biology_scoped_sample_retains_affiliated_work(self):
        topic = next(t for t in collector.load_config(Path('data/config/topics.yaml'))
                     if t['slug'] == 'synthetic-biology')
        year = date.today().year
        unaffiliated = {'id': 'W1', 'title': 'Metabolic engineering in synthetic biology',
                        'publication_year': year, 'authorships': []}
        affiliated = dict(unaffiliated, id='W2', authorships=[
            {'institutions': [{'id': 'https://openalex.org/I1'}]}])
        irrelevant = dict(affiliated, id='W3', title='Unrelated research')
        calls = []

        class Client:
            def get(self, path, params):
                calls.append(params)
                rows = ([unaffiliated, affiliated, irrelevant]
                        if 'search.title_and_abstract' in params else [unaffiliated])
                return {'results': rows, 'meta': {}}

        with tempfile.TemporaryDirectory() as directory:
            works = collector.collect_works(Client(), topic, Path(directory), 1000)
        self.assertEqual(works, [unaffiliated, affiliated])
        self.assertEqual(len(calls), len(topic['keyword_queries']) + 1)
        self.assertTrue(all('search.title_and_abstract' in params for params in calls))

    def test_sampling_keeps_topic_assignment_and_local_eligibility(self):
        topic = {'slug': 'assigned', 'openalex_topic_ids': ['T1'],
                 'keyword_queries': ['materials informatics']}
        good = {'id': 'W1', 'title': 'Materials informatics', 'topics': [{'id': 'T1'}]}
        wrong = dict(good, id='W2', topics=[{'id': 'T2'}])
        calls = []

        class Client:
            def get(self, path, params):
                calls.append(params)
                return {'results': [good, wrong], 'meta': {}}

        with tempfile.TemporaryDirectory() as directory:
            works = collector.collect_works(Client(), topic, Path(directory), None)
        self.assertEqual(works, [good])
        self.assertTrue(all(',topics.id:T1' in p['filter'] for p in calls))

    def test_nonempty_default_topic_preserves_existing_requests(self):
        topics = collector.load_config(Path('data/config/topics.yaml'))
        self.assertEqual({t['slug'] for t in topics
                          if 'sample_search_field' in t.get('collection', {})},
                         {'epigenomics', 'materials-informatics', 'synthetic-biology',
                          'synthetic-data', 'renal-cell-carcinoma'})
        topic = next(t for t in topics if t['slug'] == 'perovskite-solar-cells')
        calls = []
        title = next(iter(topic['keyword_queries']))
        work = {'id': 'W1', 'title': title,
                'topics': [{'id': item} for item in topic.get('openalex_topic_ids', [])]}

        class Client:
            def get(self, path, params):
                calls.append(params)
                return {'results': [work], 'meta': {}}

        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(collector.collect_works(Client(), topic, Path(directory), None), [work])
        queries = topic['keyword_queries']
        self.assertEqual([p['search'] for p in calls], queries + [collector.yearly_search_query(topic)])
        self.assertEqual([p['sort'] for p in calls],
                         ['cited_by_count:desc'] * len(queries) + ['publication_date:desc'])
        self.assertTrue(all('search.title_and_abstract' not in p for p in calls))
        self.assertTrue(all(p['per-page'] == 100 for p in calls))

    def test_empty_broad_sample_falls_back_without_weakening_gates(self):
        year = date.today().year
        topic = {'slug': 'assigned', 'openalex_topic_ids': ['T1'],
                 'keyword_queries': ['materials informatics']}
        good = {'id': 'W1', 'title': 'Materials informatics', 'topics': [{'id': 'T1'}],
                'publication_year': year}
        wrong = [dict(good, id='W2', topics=[{'id': 'T2'}]),
                 dict(good, id='W3', publication_year=year + 1),
                 dict(good, id='W4', title='Unrelated title')]
        calls = []

        class Client:
            def get(self, path, params):
                calls.append(dict(params))
                rows = wrong if 'search' in params else [*wrong, good, good]
                return {'results': rows, 'meta': {'next_cursor': 'another-page'}}

        # A full first page simulates the live one-page cap, even when OpenAlex
        # returns a cursor. Duplicate IDs must still yield a single work.
        class FullPageClient(Client):
            def get(self, path, params):
                payload = super().get(path, params)
                rows = payload['results']
                return dict(payload, results=rows + [rows[0]] * (100 - len(rows)))

        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(collector.collect_works(FullPageClient(), topic, Path(directory), None), [good])
        self.assertEqual(len(calls), 4)
        self.assertEqual([p['sort'] for p in calls],
                         ['cited_by_count:desc', 'publication_date:desc'] * 2)
        self.assertTrue(all('search' in p for p in calls[:2]))
        self.assertTrue(all(p['search.title_and_abstract'] == '(materials AND informatics)' for p in calls[2:]))
        self.assertTrue(all(p['filter'] == f'publication_year:{year - 9}-{year},topics.id:T1' for p in calls))

    def test_invalid_sample_search_field_is_rejected_before_request(self):
        topic = {'slug': 'invalid', 'collection': {'sample_search_field': 'typo'}}
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, 'invalid sample_search_field'):
                collector.collect_works(None, topic, Path(directory), None)
