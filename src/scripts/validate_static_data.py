#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.scripts.collect_openalex_data import annual_rows, yearly_aggregate_query


TOPIC_KEYS = {
    "slug",
    "label",
    "metrics",
    "quality",
    "insights",
    "yearlyMetrics",
    "authors",
    "institutions",
    "countries",
    "papers",
    "paperCollections",
    "network",
    "institutionNetwork",
    "networkCommunities",
    "subtopicMatrix",
    "frontierCards",
}

NON_PERSON_AUTHOR_MARKERS = (
    "anonymous",
    "assignee",
    "research team",
    "research group",
    "working group",
    "consortium",
    "collaboration",
)
NON_SCHOLARLY_TITLE_PREFIXES = ("data from ", "supplemental ", "supplementary ")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def validate_topic(topic: dict[str, Any]) -> None:
    missing = TOPIC_KEYS - topic.keys()
    require(not missing, f"{topic.get('slug', 'unknown topic')} missing keys: {sorted(missing)}")
    require(topic["yearlyMetrics"], f"{topic['slug']} has no yearly metrics")
    expected_years = set(range(date.today().year - 9, date.today().year + 1))
    actual_years = {int(row["year"]) for row in topic["yearlyMetrics"]}
    require(actual_years == expected_years, f"{topic['slug']} has incomplete yearly metrics")
    require(
        topic["quality"].get("yearlyCountSource") in {"openalex-topic", "curated-search"},
        f"{topic['slug']} yearly metrics are derived from a biased work sample",
    )
    require(topic["quality"].get("yearlyCountYears") == 10, f"{topic['slug']} has incomplete OpenAlex yearly counts")
    require(topic["quality"].get("worksCollected", 0) > 0, f"{topic['slug']} has no topic-relevant sampled works")
    require(
        topic["quality"].get("rawWorksCollected", 0) >= topic["quality"].get("worksCollected", 0),
        f"{topic['slug']} reports more qualifying works than raw works",
    )
    require(all(author.get("recentWorks", 0) >= 2 for author in topic["authors"]), f"{topic['slug']} includes a one-work researcher signal")
    require(all(author.get("citations", 0) >= 0 for author in topic["authors"]), f"{topic['slug']} has invalid author citations")
    require(
        all(
            author.get("name")
            and "*" not in author["name"]
            and not any(marker in author["name"].casefold() for marker in NON_PERSON_AUTHOR_MARKERS)
            for author in topic["authors"]
        ),
        f"{topic['slug']} includes a non-person researcher signal",
    )
    require(
        all(
            not str(author.get("recentWork") or "").casefold().startswith(NON_SCHOLARLY_TITLE_PREFIXES)
            for author in topic["authors"]
        ),
        f"{topic['slug']} includes a supplemental-data researcher signal",
    )
    require(all(paper.get("citations", 0) >= 0 for paper in topic["papers"]), f"{topic['slug']} has invalid paper citations")
    require(
        all(not str(paper.get("title") or "").casefold().startswith(NON_SCHOLARLY_TITLE_PREFIXES) for paper in topic["papers"]),
        f"{topic['slug']} includes a supplemental-data paper",
    )
    require(all(institution.get("works", 0) > 0 for institution in topic["institutions"]), f"{topic['slug']} has an institution without sampled works")
    require(all(country.get("name") for country in topic["countries"]), f"{topic['slug']} has country rows without display names")
    require(all("workShare" in country for country in topic["countries"]), f"{topic['slug']} has country rows without work share")
    require(topic["quality"].get("latestPublicationYear", 0) >= 2020, f"{topic['slug']} has stale publication coverage")
    if topic["authors"]:
        require(topic["network"].get("nodes"), f"{topic['slug']} has no researcher network nodes")
    require(topic["institutionNetwork"].get("nodes"), f"{topic['slug']} has no institution network nodes")
    require(len(topic.get("insights", [])) >= 4, f"{topic['slug']} has too few generated insights")
    require(topic.get("paperCollections", {}).get("recentImpact"), f"{topic['slug']} has no recent-impact papers")



def validate_annual_evidence(topic, config, raw_dir, current_year):
    slug = topic["slug"]
    source, query = yearly_aggregate_query(config, current_year)
    quality = topic["quality"]
    try:
        raw = json.loads((raw_dir / slug / "yearly_counts.json").read_text())
        first_year = current_year - int(config.get("collection", {}).get("years_back", 10)) + 1
        expected = annual_rows(raw.get("sourceGroups"), raw.get("sourceTotal"), first_year, current_year)
        expected = {r["year"]: r["works"] for r in expected}
    except (OSError, ValueError, AttributeError) as exc:
        raise SystemExit(f"{slug} has invalid annual OpenAlex evidence: {exc}") from None
    require(raw.get("source") == quality.get("yearlyCountSource") == source
            and raw.get("query") == quality.get("aggregateQuery") == query,
            f"{slug} has mismatched annual OpenAlex query")
    require(bool(raw.get("generatedAt")) and raw.get("generatedAt") == quality.get("aggregateObservedAt"),
            f"{slug} has mismatched annual OpenAlex observation time")
    published = {r["year"]: r["works"] for r in topic["yearlyMetrics"]}
    require(set(published) <= set(expected) and all(
        type(count) is int and count == expected[year] for year, count in published.items()
    ), f"{slug} annual OpenAlex counts differ from the response")

def main() -> None:
    parser = argparse.ArgumentParser(description="Validate the static Research Atlas artifact.")
    parser.add_argument("--artifact", default="data/processed/atlas.json")
    parser.add_argument("--index-artifact", default="data/processed/atlas-index.json")
    parser.add_argument("--topics-dir", default="data/processed/topics")
    parser.add_argument("--min-topics", type=int, default=3)
    parser.add_argument("--max-artifact-mb", type=float, default=24.0)
    parser.add_argument("--max-index-mb", type=float, default=3.0)
    parser.add_argument("--max-topic-file-mb", type=float, default=0.5)
    parser.add_argument("--config", default="data/config/topics.yaml")
    parser.add_argument("--require-complete-config", action="store_true")
    parser.add_argument("--annual-evidence-dir", type=Path)
    args = parser.parse_args()

    artifact_path = Path(args.artifact)
    require(artifact_path.exists(), f"Missing artifact: {artifact_path}")
    require(artifact_path.stat().st_size <= args.max_artifact_mb * 1024 * 1024, f"Artifact exceeds {args.max_artifact_mb:g} MB")
    artifact = json.loads(artifact_path.read_text())

    topics = artifact.get("topics") or []
    require(artifact.get("version") in {1, 2}, "Unsupported artifact schema version")
    if artifact.get('version') == 2:
        require(artifact.get('metricContractVersion') == '2', 'Schema 2 requires versioned metric definitions')
        require(bool(artifact.get('processedAt')), 'Schema 2 requires a processing timestamp')
    require(len(topics) >= args.min_topics, f"Expected at least {args.min_topics} topics")
    if args.require_complete_config or args.annual_evidence_dir is not None:
        config = yaml.safe_load(Path(args.config).read_text()) or {}
        configured_topics = config.get("topics", []) if isinstance(config, dict) else config
        config_by_slug = {topic["slug"]: topic for topic in configured_topics}
        require(not args.require_complete_config or
            len(topics) == len(configured_topics),
            f"Expected all {len(configured_topics)} configured topics, found {len(topics)}",
        )
    require(artifact.get("taxonomy"), "Artifact taxonomy is empty")
    require(artifact.get("trending"), "Artifact trending list is empty")
    require(artifact.get("coverage"), "Artifact coverage summary is empty")
    coverage = artifact["coverage"]
    require(coverage.get("configuredTopics", 0) >= len(topics), "Coverage is missing configured topic count")
    require(coverage.get("profileCompletionRate", 0) > 0, "Coverage profile completion rate is missing")
    empty_topics = [topic["slug"] for topic in topics if topic.get("quality", {}).get("worksCollected", 0) <= 0]
    require(not empty_topics, "No topic-relevant sampled works for: " + ", ".join(empty_topics)
            + ". See per-topic processing rejection counts above; publication blocked.")
    require(coverage.get("averageWorksPerProfile", 0) > 0, "Coverage average works per profile is missing")
    require(coverage.get("minimumWorksPerProfile", 0) > 0, "Coverage minimum works per profile is missing")
    require(coverage.get("medianWorksPerProfile", 0) > 0, "Coverage median works per profile is missing")
    require(coverage.get("coverageDepthTarget", 0) > 0, "Coverage depth target is missing")
    require(coverage.get("topicsBelowTargetDepth") is not None, "Coverage below-target count is missing")
    require(coverage.get("shallowestTopics"), "Coverage shallowest topic list is missing")
    require(coverage.get("latestPublicationYear", 0) >= 2020, "Coverage latest publication year is stale or missing")
    require(artifact.get("searchIndex"), "Artifact search index is empty")
    index_path = Path(args.index_artifact)
    require(index_path.exists(), f"Missing index artifact: {index_path}")
    require(index_path.stat().st_size <= args.max_index_mb * 1024 * 1024, f"Index artifact exceeds {args.max_index_mb:g} MB")
    topics_dir = Path(args.topics_dir)
    topic_files = list(topics_dir.glob("*.json")) if topics_dir.exists() else []
    require(len(topic_files) == len(topics), f"Expected {len(topics)} topic files, found {len(topic_files)}")
    oversized_topic = next((path for path in topic_files if path.stat().st_size > args.max_topic_file_mb * 1024 * 1024), None)
    require(oversized_topic is None, f"Topic artifact exceeds {args.max_topic_file_mb:g} MB: {oversized_topic}")
    for row in artifact["trending"]:
        require(row.get("signalDrivers"), f"{row.get('slug', 'trending row')} has no signal drivers")
        require(row.get("qualityLabel"), f"{row.get('slug', 'trending row')} has no quality label")
    failures = []
    current_year = date.today().year
    for topic in topics:
        try:
            validate_topic(topic)
            if args.annual_evidence_dir is not None:
                require(topic["slug"] in config_by_slug, f"{topic['slug']} is not configured")
                validate_annual_evidence(topic, config_by_slug[topic["slug"]], args.annual_evidence_dir, current_year)
            if artifact.get('version') == 2:
                quality = topic['quality']
                require(bool(quality.get('aggregateObservedAt')), f'{topic["slug"]} has no aggregate observation date')
                query = quality.get('aggregateQuery') or {}
                require(bool(query.get('filter')), f'{topic["slug"]} has no inspectable annual query')
                if quality['yearlyCountSource'] == 'curated-search':
                    require(bool(query.get('search.title_and_abstract')), f'{topic["slug"]} does not use a declared title-and-abstract aggregate query')
        except SystemExit as exc:
            failures.append(str(exc))
    if failures:
        raise SystemExit("Invalid topic profiles; publication blocked:\n" + "\n".join(failures))
    if len(topics) >= 20:
        current_year_peaks = sum(
            next(row["works"] for row in topic["yearlyMetrics"] if row["year"] == current_year)
            >= max(row["works"] for row in topic["yearlyMetrics"])
            for topic in topics
        )
        require(
            args.annual_evidence_dir is not None or current_year_peaks / len(topics) < 0.8,
            "Current year peaks across most topics; yearly metrics may be derived from a newest-work sample",
        )

    if args.annual_evidence_dir is not None:
        print(f"Verified annual counts against OpenAlex year groups for {len(topics)} topics")

    print(f"Validated {artifact_path} with {len(topics)} topics")


if __name__ == "__main__":
    main()
