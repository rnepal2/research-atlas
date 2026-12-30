"""Refresh the public AI edition: exact annual totals and bounded recent papers.

Existing historical paper evidence is not a raw OpenAlex response. Keep its
observed dates, update only IDs actually seen, and derive all maps/directories
from the same deduplicated evidence set. This is a sampled edition, not the
separate exhaustive-corpus development candidate.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from src.analytics.work_relevance import work_matches_topic
from src.corpus.annual_scopes import AnnualQueryClient, annual_counts, scope_definitions, scope_query
from src.corpus.build import encode, paper_record, publish_records
from src.corpus.relevance import edition_eligible
from src.corpus.scope import edition_policy, edition_topics
from src.corpus.trends import annual_query, union_violations, validate_trends
from src.corpus.validate import validate
from src.scripts.collect_openalex_data import WORK_FIELDS

RECENT_LIMIT = 50
SOURCE_PAGE = 100


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def cached_observation(checkpoint, kind, query, collect):
    """Atomic same-batch checkpoints; no token or raw HTTP cache is retained."""
    checkpoint.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(encode(query)).hexdigest()
    path = checkpoint / f'{kind}-{key}.json'
    if path.exists():
        try:
            data = json.loads(path.read_text())
            if (data['query'] == query and data['sha256'] == hashlib.sha256(encode(data['value'])).hexdigest()
                    and datetime.fromisoformat(data['observedAt']).tzinfo is not None):
                return data['value'], data['observedAt']
        except (ValueError, OSError, KeyError, TypeError):
            pass
    value = collect()
    observed = utc_now()
    temporary = path.with_suffix('.tmp')
    temporary.write_bytes(encode({'query': query, 'value': value, 'observedAt': observed,
                                  'sha256': hashlib.sha256(encode(value)).hexdigest()}))
    temporary.replace(path)
    return value, observed


def checked_aggregate(client, query, year):
    check = client.query(query, check=True)
    cost = check.get('check', {}).get('cost', {}).get('usd')
    if (not check.get('validation', {}).get('valid') or check.get('check', {}).get('valid') is not True
            or type(cost) not in {int, float} or not 0 <= cost <= .001):
        raise ValueError('Annual aggregate query failed validation or exceeds its budget')
    return annual_counts(client.query(query), year)


def annual_context(client, config, checkpoint, year):
    rows, scopes = [], []
    # Use one query language and identical predicate construction for both
    # constituents and unions. REST search and OQO search need not return
    # identical populations; mixing them can invalidate set-union bounds.
    def observe(query, kind='aggregate'):
        return cached_observation(checkpoint, kind, query,
                                  lambda: checked_aggregate(client, query, year))

    for topic in config:
        query = scope_query([topic], year)
        counts, observed = observe(query)
        rows.append({'slug': topic['slug'], 'label': topic['editionLabel'], 'field': topic['field'],
                     'role': topic['editionRole'], 'query': query, 'observedAt': observed, 'years': counts})
        print(f'Edition annual context: {topic["slug"]}', flush=True)

    for definition in scope_definitions(config):
        members = [t for t in config if t['slug'] in definition['topicSlugs']]
        query = scope_query(members, year)
        counts, observed = observe(query)
        scopes.append({**definition, 'query': query, 'observedAt': observed, 'years': counts,
                       'status': 'verified'})
        print(f'Edition annual union: {definition["id"]}', flush=True)

    indexed = {row['slug']: row for row in rows}
    # The source may change while queries run. Re-query only inconsistent
    # unions once (identical queries share a checkpoint) and recheck bounds.
    # An individual query is never replaced by a union or a fabricated count.
    for scope in scopes:
        failures = union_violations(scope['years'], scope['topicSlugs'], indexed)
        if failures:
            print(f'Annual union discrepancy {scope["id"]}: {failures}; rechecking', flush=True)
            scope['years'], scope['observedAt'] = observe(scope['query'], 'recheck')
            failures = union_violations(scope['years'], scope['topicSlugs'], indexed)
            if failures:
                print(f'Withholding inconsistent aggregate {scope["id"]}: {failures}', flush=True)
                scope['status'] = 'unavailable'
                scope['rejectedYears'] = scope['years']
                scope['violations'] = failures
                scope['years'] = []

    payload = {'schemaVersion': 3, 'corpusVersion': edition_policy()['version'], 'throughYear': year,
               'generatedAt': max(r['observedAt'] for r in rows + scopes), 'topics': rows, 'scopes': scopes,
               'definition': 'OpenAlex OQO title-and-abstract query matches, constrained by declared topics, types and years; application queries additionally require AI/ML terminology. Unions are independently queried and not sums of overlapping topics. An inconsistent union is withheld after a bounded recheck; its source observation and violated bounds are retained for audit. Query volume is not verified adoption or a census.'}
    validate_trends(payload, config)
    return payload


def recent_query(topic, year):
    query = annual_query(topic, year)
    return {'search.title_and_abstract': query['search.title_and_abstract'], 'filter': query['filter'],
            'sort': 'publication_date:desc', 'per_page': SOURCE_PAGE,
            'select': WORK_FIELDS + ',referenced_works,updated_date,is_retracted'}


def recent_page(client, query):
    result = client.get('works', query, use_cache=False)
    rows, count = result.get('results'), result.get('meta', {}).get('count')
    if (not isinstance(rows, list) or type(count) is not int or count < 0
            or len(rows) > SOURCE_PAGE or (not rows and count > 0) or (rows and count == 0)
            or any(not isinstance(r, dict) for r in rows)):
        raise ValueError('Invalid or incomplete recent OpenAlex page')
    # This is a bounded sample, not an exhausted cursor. Source rows can lack
    # titles/IDs or duplicate an alias; exclude them without inventing evidence.
    unique = {}
    for row in rows:
        if (re.fullmatch(r'https://openalex.org/W\d+', str(row.get('id', '')))
                and (row.get('title') or row.get('display_name'))
                and type(row.get('publication_year')) is int):
            unique[row['id']] = row
    if len(unique) != len(rows):
        print(f'Excluded {len(rows) - len(unique)} missing/duplicate recent records', flush=True)
    return list(unique.values())



def sample_recent(client, config, checkpoint, year):
    observations = {}
    memberships = {}
    counts = {}
    for topic in config:
        query = recent_query(topic, year)
        rows, observed = cached_observation(checkpoint, 'sample', query, lambda: recent_page(client, query))
        eligible = [w for w in rows if edition_eligible(w, topic) and work_matches_topic(w, topic)][:RECENT_LIMIT]
        counts[topic['slug']] = len(eligible)
        for work in eligible:
            identifier = work['id'].rsplit('/', 1)[-1]
            memberships.setdefault(identifier, set()).add(topic['slug'])
            if identifier not in observations or observed > observations[identifier][1]:
                observations[identifier] = (work, observed)
        print(f'Edition recent papers: {topic["slug"]}: {len(eligible)} eligible', flush=True)
    return observations, memberships, counts


def load_papers(root, manifest):
    validate(root, manifest)
    papers = {}
    for name in manifest['files']:
        if re.fullmatch(r'papers-[0-9a-f]\.json', name):
            papers.update(json.loads((root / manifest['base'] / name).read_text()))
    if len(papers) != manifest['uniqueWorks']:
        raise ValueError('Previous published paper evidence is incomplete')
    return papers


def merge_records(anchor, previous, observations, memberships, config):
    # Historical anchor members survive refreshes. Their last actually observed
    # evidence, including individual dates, is kept from the prior snapshot.
    records = {k: previous.get(k, paper) for k, paper in anchor.items()}
    for identifier, (work, observed) in observations.items():
        prior = records.get(identifier) or previous.get(identifier) or {}
        slugs = memberships[identifier] | set(prior.get('topics', []))
        eligible = {t['slug'] for t in config if t['slug'] in slugs
                    and edition_eligible(work, t) and work_matches_topic(work, t)}
        if eligible:
            records[identifier] = paper_record(work, eligible, observed, config)
    # Current weekly sample replaces last week's rolling sample. Anchor remains
    # fixed, so static evidence and deployment size cannot grow indefinitely.
    return records


def annual_repair_due(current, batch, today):
    return (current.get('refreshBatch') == batch and bool(current.get('unavailableAnnualScopes'))
            and current.get('annualAttemptDay') != today)


def refresh(root, checkpoint, batch, anchor_manifest, client):
    config, year = edition_topics(), datetime.now(timezone.utc).year
    current = json.loads((root / 'research-manifest.json').read_text())
    anchor = json.loads(anchor_manifest.read_text())
    version = edition_policy()['version']
    if current['corpusVersion'] != version or anchor['corpusVersion'] != version:
        raise ValueError('Historical anchor and current edition differ; reconcile before changing scope')
    today = datetime.now(timezone.utc).date().isoformat()
    repair = annual_repair_due(current, batch, today)
    if current.get('refreshBatch') == batch and not repair:
        validate(root, current)
        return current
    # A new data release must be based on actual source records, not a new
    # timestamp applied to the old manifest.
    previous = load_papers(root, current)
    historical = previous if anchor['snapshot'] == current['snapshot'] else load_papers(root, anchor)
    # A partially withheld release does not block the current weekly sample.
    # Retry source aggregates on the following daily wake; anchor the repair
    # checkpoint to the prior attempt so interruptions resume rather than reset.
    annual_checkpoint = checkpoint / ('repair-after-' + (current.get('annualAttemptDay') or current['processedAt'][:10])) if repair else checkpoint
    context = annual_context(client, config, annual_checkpoint, year)
    observations, memberships, counts = sample_recent(client, config, checkpoint, year)
    records = merge_records(historical, previous, observations, memberships, config)
    fresh = set(observations) & set(records)
    if not fresh:
        raise ValueError('No eligible recent edition papers were observed; retaining prior publication')
    old_coverage = json.loads((root / anchor['base'] / 'coverage.json').read_text())
    # Old cursor partitions are historical evidence, not claims that this
    # weekly bounded sample exhausted their current query.
    coverage = {**old_coverage, 'complete': False, 'queriesExhausted': False,
                'limitation': 'Historical sampled corpus plus a bounded recent sample (up to 50 locally eligible papers per topic from the first 100 newest query matches). Historical cursor coverage is not current completeness; individual observation dates are retained.',
                'weeklySample': {'topics': counts, 'observedUniqueWorks': len(fresh),
                                 'newToAnchor': len(set(records) - set(historical)),
                                 'anchorSnapshot': anchor['snapshot']}}
    sample_time = max(observations[k][1] for k in fresh)
    return publish_records(list(records.values()), root, config, coverage, context=context,
                           metadata={'refreshBatch': batch, 'historicalAnchor': anchor['snapshot'],
                                     'paperSampleObservedAt': sample_time, 'annualObservedAt': context['generatedAt'],
                                     'recentObservedWorks': len(fresh), 'historicalRetainedWorks': len(records) - len(fresh),
                                     'annualAttemptDay': today,
                                     'unavailableAnnualScopes': [s['id'] for s in context['scopes'] if s.get('status') == 'unavailable']})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path('data/research'))
    parser.add_argument('--anchor-manifest', type=Path, required=True)
    parser.add_argument('--checkpoint', type=Path, required=True)
    parser.add_argument('--batch', required=True)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9-]+', args.batch):
        parser.error('Invalid refresh batch')
    key = os.environ.get('OPENALEX_API_KEY')
    if not key:
        raise SystemExit('Missing OpenAlex credentials')
    client = AnnualQueryClient(key, Path('.cache/corpus/weekly-http'), min_interval=.7,
                               max_attempts=2, max_retry_wait=15)
    refresh(args.root, args.checkpoint / args.batch, args.batch, args.anchor_manifest, client)


if __name__ == '__main__':
    main()
