#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import tempfile
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.analytics.work_relevance import work_matches_topic, boolean_search_query
from src.scripts.refresh_checkpoint import completed, has_affiliated_work, mark_completed, topic_dir


BASE_URL = "https://api.openalex.org"
DEFAULT_MAX_WORKS = 3000
WORK_FIELDS = ",".join(
    [
        "id",
        "doi",
        "ids",
        "title",
        "display_name",
        "publication_year",
        "publication_date",
        "type",
        "cited_by_count",
        "referenced_works_count",
        "related_works",
        "authorships",
        "primary_topic",
        "topics",
        "primary_location",
        "open_access",
        "locations_count",
        "abstract_inverted_index",
    ]
)
TOPIC_FIELDS = "id,display_name,description,works_count,cited_by_count,domain,field,subfield,keywords"
MAX_RESULTS_PER_QUERY = 100


class OpenAlexCollectionDeferredError(RuntimeError):
    """Raised when the live refresh should stop and fall back to cached raw data."""


class OpenAlexClient:
    def __init__(
        self,
        api_key: str | None,
        cache_dir: Path,
        min_interval: float = 0.28,
        max_attempts: int = 2,
        max_retry_wait: int = 15,
        allow_unauthenticated: bool = False,
    ) -> None:
        self.api_key = api_key
        self.cache_dir = cache_dir
        self.min_interval = min_interval
        self.max_attempts = max_attempts
        self.max_retry_wait = max_retry_wait
        self.allow_unauthenticated = allow_unauthenticated
        self.session = requests.Session()
        if api_key:
            self.session.headers['Authorization'] = f'Bearer {api_key}'
        self.last_request_at = 0.0
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def get(self, path: str, params: dict[str, Any] | None = None, use_cache: bool = True) -> dict[str, Any]:
        params = dict(params or {})
        url = f"{BASE_URL}/{path.lstrip('/')}"
        cache_key = hashlib.sha256(f"{url}?{urlencode(sorted(params.items()))}".encode()).hexdigest()
        cache_path = self.cache_dir / f"{cache_key}.json"
        if use_cache and cache_path.exists() and time.time() - cache_path.stat().st_mtime < 86400:
            return json.loads(cache_path.read_text())

        for attempt in range(self.max_attempts):
            elapsed = time.time() - self.last_request_at
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            try:
                response = self.session.get(url, params=params, timeout=45)
            except requests.RequestException:
                if attempt == self.max_attempts - 1:
                    raise OpenAlexCollectionDeferredError('OpenAlex request failed; resume from the last checkpoint.') from None
                time.sleep(min(self.max_retry_wait, 2 ** attempt))
                continue
            self.last_request_at = time.time()
            if response.status_code == 429 and not self.api_key and not self.allow_unauthenticated:
                raise RuntimeError(
                    "OpenAlex returned 429 without OPENALEX_API_KEY. Set OPENALEX_API_KEY for live collection, "
                    "or rerun with --allow-unauthenticated for a small development probe."
                )
            if response.status_code in {429, 500, 502, 503, 504}:
                if response.status_code == 429:
                    remaining = response.headers.get("X-RateLimit-Remaining")
                    if remaining is not None:
                        try:
                            if float(remaining) <= 0:
                                raise OpenAlexCollectionDeferredError(
                                    "OpenAlex daily API budget is exhausted; using the last complete cached snapshot."
                                )
                        except ValueError:
                            pass
                    if attempt == self.max_attempts - 1:
                        raise OpenAlexCollectionDeferredError(
                            "OpenAlex remained rate-limited after a bounded retry; using the last complete cached snapshot."
                        )
                elif attempt == self.max_attempts - 1:
                    raise OpenAlexCollectionDeferredError(
                        f"OpenAlex remained unavailable with HTTP {response.status_code}; using the last complete cached snapshot."
                    )
                retry_after = response.headers.get("retry-after")
                requested = int(retry_after) if retry_after and retry_after.isdigit() else None
                if requested is not None and requested > self.max_retry_wait:
                    raise OpenAlexCollectionDeferredError(
                        f"OpenAlex requested a {requested}s retry delay; deferring to the next attempt."
                    )
                wait = requested if requested is not None else min(self.max_retry_wait, 2**attempt)
                logging.warning("OpenAlex HTTP %s; retrying in %ss", response.status_code, wait)
                time.sleep(wait)
                continue
            if response.status_code in {401, 403}:
                raise RuntimeError("OpenAlex rejected the API request. Check that OPENALEX_API_KEY is set and valid.")
            response.raise_for_status()
            payload = response.json()
            if use_cache:
                cache_path.write_text(json.dumps(payload, ensure_ascii=False))
            return payload

        response.raise_for_status()
        raise RuntimeError("unreachable")


def short_openalex_id(value: str) -> str:
    return value.rstrip("/").split("/")[-1]


def load_config(path: Path) -> list[dict[str, Any]]:
    config = yaml.safe_load(path.read_text())
    return config.get("topics", [])


def raw_work_count(output_dir: Path, slug: str) -> int:
    path = output_dir / slug / "works.jsonl"
    if not path.exists():
        return 0
    with path.open() as handle:
        return sum(1 for line in handle if line.strip())


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows = []
    with path.open() as handle:
        for line in handle:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))


def collect_topic_metadata(client: OpenAlexClient, topic: dict[str, Any], output_dir: Path) -> list[dict[str, Any]]:
    metadata = []
    for topic_id in topic.get("openalex_topic_ids", []):
        entity_id = short_openalex_id(topic_id)
        try:
            payload = client.get(f"topics/{entity_id}", {"select": TOPIC_FIELDS})
            metadata.append(payload)
        except requests.HTTPError as exc:
            logging.warning("Skipping OpenAlex topic metadata after retries for %s: %s", topic["slug"], exc)

    for query in topic.get("keyword_queries", [])[:2]:
        try:
            payload = client.get("topics", {"search": query, "per-page": 5, "select": TOPIC_FIELDS})
            metadata.extend(payload.get("results", []))
        except requests.HTTPError as exc:
            logging.warning("Skipping OpenAlex topic search after retries for %s: %s", topic["slug"], exc)

    seen = {}
    for item in metadata:
        if item.get("id"):
            seen[item["id"]] = item
    output_path = output_dir / "topic_metadata" / f"{topic['slug']}.json"
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(list(seen.values()), indent=2, ensure_ascii=False))
    return list(seen.values())


def fetch_works_for_params(
    client: OpenAlexClient,
    params: dict[str, Any],
    max_works: int,
    *,
    strict: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    cursor = "*"
    while len(rows) < max_works and cursor:
        page_params = dict(params)
        page_params["cursor"] = cursor
        page_params["per-page"] = min(MAX_RESULTS_PER_QUERY, max_works - len(rows))
        page_params["select"] = WORK_FIELDS
        try:
            payload = client.get("works", page_params)
        except requests.HTTPError as exc:
            if strict:
                raise
            logging.warning("Skipping OpenAlex works page after retries: %s", exc)
            break
        rows.extend(payload.get("results", []))
        cursor = payload.get("meta", {}).get("next_cursor")
        if not payload.get("results"):
            break
    return rows[:max_works]


def collect_works(client: OpenAlexClient, topic: dict[str, Any], output_dir: Path, max_works_override: int | None, *, recover_affiliations: bool = False) -> list[dict[str, Any]]:
    current_year = date.today().year
    years_back = int(topic.get("collection", {}).get("years_back", 10))
    min_year = current_year - years_back
    configured_max = int(topic.get("collection", {}).get("max_works", 0))
    max_works = int(max_works_override if max_works_override is not None else max(configured_max, DEFAULT_MAX_WORKS))
    search_field = topic.get("collection", {}).get("sample_search_field", "search")
    if search_field not in {"search", "search.title_and_abstract"}:
        raise ValueError(f"{topic['slug']} has invalid sample_search_field: {search_field!r}")
    collected: dict[str, dict[str, Any]] = {}
    works_path = output_dir / topic["slug"] / "works.jsonl"

    def sample_year(work: dict[str, Any]) -> int:
        try:
            year = int(work.get("publication_year") or 0)
        except (TypeError, ValueError):
            year = 0
        return year

    def eligible_sample(work: dict[str, Any]) -> bool:
        return bool(work.get("id")) and sample_year(work) <= current_year and work_matches_topic(work, topic)

    cached = read_jsonl(works_path)
    for work in cached:
        if eligible_sample(work):
            collected[work["id"]] = work
    logging.info("Sample cache %s: raw=%s retained_ids=%s rejected_or_duplicate=%s future_year=%s",
                 topic["slug"], len(cached), len(collected), len(cached) - len(collected),
                 sum(sample_year(work) > current_year for work in cached))
    existing_count = len(collected)
    max_works = max(max_works, existing_count)
    topic_ids = [short_openalex_id(value) for value in topic.get("openalex_topic_ids", [])]
    filter_value = f"publication_year:{min_year + 1}-{current_year}"
    if topic_ids:
        filter_value += f",topics.id:{'|'.join(topic_ids)}"

    def sample(field: str) -> None:
        # A separate bounded page for each phrase keeps niche phrases from
        # being crowded out by the first page of a combined query.
        queries = [
            (boolean_search_query([query]) if field == "search.title_and_abstract" else query,
             "cited_by_count:desc")
            for query in topic.get("keyword_queries", [])
        ]
        combined = yearly_search_query(topic)
        if combined:
            queries.append((combined, "publication_date:desc"))
        for query, sort in queries:
            if not query:
                continue
            params = {field: query, "filter": filter_value, "sort": sort}
            rows = fetch_works_for_params(client, params, MAX_RESULTS_PER_QUERY, strict=recover_affiliations)
            eligible = [work for work in rows if eligible_sample(work)]
            before = len(collected)
            for work in eligible:
                collected[work["id"]] = work
            logging.info(
                "Sample %s scope=%s sort=%s query=%s: fetched=%s eligible=%s new_ids=%s future_year=%s",
                topic["slug"], field, sort, query,
                len(rows), len(eligible), len(collected) - before,
                sum(sample_year(work) > current_year for work in rows),
            )

    sample(search_field)
    # Broad OpenAlex search can rank hits whose terms occur only in full text.
    # Retry an empty or unaffiliated production profile in the scope the
    # local validator can inspect, without relaxing eligibility or dates.
    unusable = not collected or (recover_affiliations and not has_affiliated_work(list(collected.values())))
    if unusable and search_field == "search" and yearly_search_query(topic):
        logging.info("Sample %s: broad search did not yield a usable sample, trying title and abstract", topic["slug"])
        sample("search.title_and_abstract")

    works = list(collected.values())[:max_works]
    if recover_affiliations and works and not has_affiliated_work(works):
        affiliated = next((work for work in collected.values() if has_affiliated_work([work])), None)
        if affiliated is not None:
            works[-1] = affiliated
    write_jsonl(works_path, works)
    logging.info("Collected %s works for %s (%+d)", len(works), topic["slug"], len(works) - existing_count)
    return works


def yearly_search_query(topic: dict[str, Any]) -> str:
    return boolean_search_query(topic.get('keyword_queries', []))


def yearly_aggregate_query(topic: dict[str, Any], current_year: int) -> tuple[str, dict[str, Any]]:
    years_back = int(topic.get("collection", {}).get("years_back", 10))
    min_year = current_year - years_back
    topic_ids = [short_openalex_id(value) for value in topic.get("openalex_topic_ids", [])]
    strategy = topic.get("collection", {}).get("yearly_counts", "topic" if topic_ids else "search")

    params: dict[str, Any] = {
        "filter": f"publication_year:>{min_year}",
        "group_by": "publication_year",
        "per-page": MAX_RESULTS_PER_QUERY,
    }
    if strategy == "topic" and topic_ids:
        params["filter"] += f",topics.id:{'|'.join(topic_ids)}"
        source = "openalex-topic"
    else:
        query = yearly_search_query(topic)
        if not query:
            raise RuntimeError(f"{topic['slug']} has no usable query for yearly counts")
        params["search.title_and_abstract"] = query
        source = "curated-search"

    return source, params


def annual_rows(groups: Any, total: Any, first_year: int, current_year: int) -> list[dict[str, int]]:
    if not isinstance(groups, list) or (not groups and (type(total) is not int or total != 0)):
        raise ValueError("missing OpenAlex year groups")
    values = {}
    for row in groups:
        if not isinstance(row, dict) or type(row.get("count")) is not int or row["count"] < 0:
            raise ValueError("invalid OpenAlex year count")
        key = str(row.get("key", ""))
        if not key.isascii() or not key.isdigit():
            raise ValueError("invalid OpenAlex publication year")
        year = int(key)
        if year < first_year or year in values:
            raise ValueError("out-of-scope or duplicate OpenAlex publication year")
        values[year] = row["count"]
    return [{"year": year, "works": values.get(year, 0)} for year in range(first_year, current_year + 1)]


def collect_yearly_counts(client: OpenAlexClient, topic: dict[str, Any], output_dir: Path) -> None:
    current_year = date.today().year
    source, params = yearly_aggregate_query(topic, current_year)
    payload = client.get("works", params, use_cache=False)
    groups = payload.get("group_by")
    total = payload.get("meta", {}).get("count")
    first_year = current_year - int(topic.get("collection", {}).get("years_back", 10)) + 1
    try:
        counts = annual_rows(groups, total, first_year, current_year)
    except ValueError as e:
        raise RuntimeError(f"{topic['slug']}: invalid OpenAlex annual aggregate: {e}") from None
    write_json(
        output_dir / topic["slug"] / "yearly_counts.json",
        {
            "generatedAt": datetime.now(timezone.utc).isoformat(),
            "source": source,
            "query": params,
            "querySemantics": "Topic assignments, or AND within curated title/abstract term sets and OR between sets. API stemming can differ from local eligibility.",
            "years": counts,
            "sourceGroups": groups,
            "sourceTotal": total,
        },
    )
    logging.info("Collected %s yearly count rows for %s", len(counts), topic["slug"])


def collect_entity_extracts(topic: dict[str, Any], works: list[dict[str, Any]], output_dir: Path) -> None:
    authors: dict[str, dict[str, Any]] = {}
    institutions: dict[str, dict[str, Any]] = {}
    sources: dict[str, dict[str, Any]] = {}

    for work in works:
        source = (((work.get("primary_location") or {}).get("source")) or {})
        if source.get("id"):
            sources[source["id"]] = source
        for authorship in work.get("authorships", []):
            author = authorship.get("author") or {}
            if author.get("id"):
                authors[author["id"]] = author
            for institution in authorship.get("institutions", []):
                if institution.get("id"):
                    institutions[institution["id"]] = institution

    base = output_dir / topic["slug"]
    write_jsonl(base / "authors.jsonl", list(authors.values()))
    write_jsonl(base / "institutions.jsonl", list(institutions.values()))
    write_jsonl(base / "sources.jsonl", list(sources.values()))


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect OpenAlex raw data for Research Atlas topics.")
    parser.add_argument("--config", default="data/config/topics.yaml")
    parser.add_argument("--output-dir", default="data/raw")
    parser.add_argument("--cache-dir", default=".cache/openalex")
    parser.add_argument("--topic", help="Optional topic slug to collect")
    parser.add_argument("--max-works", type=int, help="Override max works per topic")
    parser.add_argument("--missing-only", action="store_true", help="Collect only configured topics with no raw works file.")
    parser.add_argument("--stale-below", type=int, help="Collect only topics whose raw works file has fewer than this many rows.")
    parser.add_argument("--sort-by-raw-depth", action="store_true", help="Collect shallower raw topic files first.")
    parser.add_argument("--limit-topics", type=int, help="Limit the number of matching topics collected in this run.")
    parser.add_argument("--allow-unauthenticated", action="store_true", help="Allow live collection without OPENALEX_API_KEY for small development probes.")
    parser.add_argument("--min-interval", type=float, help="Minimum seconds between OpenAlex requests.")
    parser.add_argument("--max-attempts", type=int, help="Maximum attempts for each OpenAlex request.")
    parser.add_argument("--max-retry-wait", type=int, help="Maximum seconds to wait between OpenAlex retries.")
    parser.add_argument("--skip-metadata", action="store_true", help="Skip topic metadata search and collect works/entities only.")
    parser.add_argument("--yearly-only", action="store_true", help="Refresh aggregate publication-year counts without collecting work samples.")
    parser.add_argument("--checkpoint-id", help="Resume checksummed topics in an isolated full-refresh batch.")
    args = parser.parse_args()
    if args.checkpoint_id and (args.topic or args.missing_only or args.stale_below is not None
                               or args.limit_topics is not None or args.yearly_only or not args.skip_metadata):
        parser.error("--checkpoint-id requires full raw collection with --skip-metadata")

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    topics = load_config(Path(args.config))
    output_dir = Path(args.output_dir)
    if args.topic:
        topics = [topic for topic in topics if topic["slug"] == args.topic]
    if args.missing_only:
        topics = [topic for topic in topics if raw_work_count(output_dir, topic["slug"]) == 0]
    if args.stale_below is not None:
        topics = [topic for topic in topics if raw_work_count(output_dir, topic["slug"]) < args.stale_below]
    if args.sort_by_raw_depth:
        topics = sorted(topics, key=lambda topic: raw_work_count(output_dir, topic["slug"]))
    if args.limit_topics is not None and args.limit_topics > 0:
        topics = topics[: args.limit_topics]
    if not topics:
        raise SystemExit("No matching topics found.")

    status_path = Path(args.cache_dir) / "refresh_status.json"
    write_json(
        status_path,
        {
            "complete": False,
            "topicsRequested": len(topics),
            "topicsCompleted": 0,
            "generatedAt": datetime.now(timezone.utc).isoformat(),
        },
    )
    api_key = os.getenv("OPENALEX_API_KEY")
    if not api_key and not args.allow_unauthenticated:
        raise SystemExit(
            "OPENALEX_API_KEY is required for live OpenAlex collection. "
            "Use --fast/--skip-collect for cached processing, or --allow-unauthenticated for a small development probe."
        )

    logging.info("Collecting %s topic(s); target max works per topic is %s", len(topics), args.max_works or DEFAULT_MAX_WORKS)
    min_interval = args.min_interval if args.min_interval is not None else (1.1 if not api_key else 0.28)
    max_attempts = args.max_attempts if args.max_attempts is not None else 2
    max_retry_wait = args.max_retry_wait if args.max_retry_wait is not None else (12 if not api_key and args.allow_unauthenticated else 15)
    client = OpenAlexClient(
        api_key,
        Path(args.cache_dir),
        min_interval=min_interval,
        max_attempts=max_attempts,
        max_retry_wait=max_retry_wait,
        allow_unauthenticated=args.allow_unauthenticated,
    )
    completed_topics = 0
    quality_deferred = []
    if args.checkpoint_id:
        output_dir.mkdir(parents=True, exist_ok=True)
    for topic in topics:
        try:
            if args.checkpoint_id:
                target = topic_dir(output_dir, topic["slug"])
                if completed(target, args.checkpoint_id):
                    logging.info("Resumed verified topic %s", topic["slug"])
                    completed_topics += 1
                    continue
                # Unmarked or corrupted data never seeds the next collection.
                with tempfile.TemporaryDirectory(prefix="atlas-topic-") as name:
                    stage = Path(name)
                    collect_yearly_counts(client, topic, stage)
                    works = collect_works(client, topic, stage, args.max_works, recover_affiliations=True)
                    if not has_affiliated_work(works):
                        quality_deferred.append(topic["slug"])
                        logging.warning("Topic %s has no eligible affiliated works; will retry", topic["slug"])
                        continue
                    collect_entity_extracts(topic, works, stage)
                    if target.is_symlink():
                        target.unlink()
                    elif target.exists():
                        shutil.rmtree(target)
                    # Copy before creating the marker. An interrupted copy is ineligible.
                    shutil.copytree(topic_dir(stage, topic["slug"]), target)
                    mark_completed(target, args.checkpoint_id)
                completed_topics += 1
                continue
            if not args.skip_metadata and not args.yearly_only:
                collect_topic_metadata(client, topic, output_dir)
            collect_yearly_counts(client, topic, output_dir)
            if args.yearly_only:
                completed_topics += 1
                continue
            works = collect_works(client, topic, output_dir, args.max_works)
            collect_entity_extracts(topic, works, output_dir)
            completed_topics += 1
        except OpenAlexCollectionDeferredError as exc:
            logging.error("%s", exc)
            logging.error("Stopped live collection at %s; the last complete published snapshot will be retained.", topic["slug"])
            write_json(
                status_path,
                {
                    "complete": False,
                    "topicsRequested": len(topics),
                    "topicsCompleted": completed_topics,
                    "stoppedAtTopic": topic["slug"],
                    "qualityDeferredTopics": quality_deferred,
                    "reason": str(exc),
                    "generatedAt": datetime.now(timezone.utc).isoformat(),
                },
            )
            break
    else:
        write_json(
            status_path,
            {
                "complete": completed_topics == len(topics),
                "qualityDeferredTopics": quality_deferred,
                "topicsRequested": len(topics),
                "topicsCompleted": completed_topics,
                "generatedAt": datetime.now(timezone.utc).isoformat(),
            },
        )


if __name__ == "__main__":
    main()
