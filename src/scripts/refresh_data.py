#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SCRIPT_DIR = Path(__file__).resolve().parent


def run(command: list[str]) -> None:
    print("+ " + " ".join(command), flush=True)
    try:
        subprocess.run(command, cwd=ROOT, check=True)
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None


def report_outcome(outcome: str) -> None:
    """Expose refresh state to CI without treating stale data as a new release."""
    if os.getenv("GITHUB_OUTPUT"):
        with Path(os.environ["GITHUB_OUTPUT"]).open("a") as handle:
            handle.write(f"outcome={outcome}\n")
    print(f"Refresh outcome: {outcome}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh Research Atlas data end to end.")
    parser.add_argument("--config", default="data/config/topics.yaml")
    parser.add_argument("--raw-dir", default="data/raw")
    parser.add_argument("--processed-dir", default="data/processed")
    parser.add_argument("--cache-dir", default=".cache/openalex")
    parser.add_argument("--public-artifact", default="frontend/public/data/atlas.json")
    parser.add_argument("--public-dir", default="frontend/public")
    parser.add_argument("--topic")
    parser.add_argument("--max-works", type=int)
    parser.add_argument("--missing-only", action="store_true", help="Collect only configured topics with no raw works.")
    parser.add_argument("--stale-below", type=int, help="Collect only topics with fewer than this many raw works.")
    parser.add_argument("--sort-by-raw-depth", action="store_true", help="Collect shallower raw topic files first.")
    parser.add_argument("--limit-topics", type=int, help="Limit the number of matching topics collected in this run.")
    parser.add_argument("--allow-unauthenticated-openalex", action="store_true", help="Allow unauthenticated OpenAlex collection for small development probes.")
    parser.add_argument("--min-interval", type=float, help="Minimum seconds between OpenAlex requests.")
    parser.add_argument("--max-attempts", type=int, help="Maximum attempts for each OpenAlex request.")
    parser.add_argument("--max-retry-wait", type=int, help="Maximum seconds to wait between OpenAlex retries.")
    parser.add_argument("--fast", action="store_true", help="Use cached/raw data only; equivalent to --skip-collect.")
    parser.add_argument("--skip-collect", action="store_true")
    parser.add_argument("--include-metadata", action="store_true", help="Also refresh OpenAlex topic metadata discovery files.")
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--max-artifact-mb", type=float, default=24.0)
    parser.add_argument("--max-index-mb", type=float, default=3.0)
    parser.add_argument("--max-topic-file-mb", type=float, default=0.5)
    parser.add_argument("--topic-artifacts", action="store_true")
    parser.add_argument(
        "--require-complete-config",
        action="store_true",
        help="Fail validation unless every configured topic is present.",
    )
    parser.add_argument("--checkpoint-id")
    args = parser.parse_args()
    if args.checkpoint_id and (args.skip_collect or args.fast or args.validate_only
                               or not args.require_complete_config):
        parser.error("Checkpointed refresh requires full collection and complete-config validation")

    processed_dir = Path(args.processed_dir)
    artifact = str(processed_dir / "atlas.json")
    index_artifact = str(processed_dir / "atlas-index.json")
    topics_dir = str(processed_dir / "topics")
    public_data_dir = Path(args.public_artifact).parent
    public_index = str(public_data_dir / "atlas-index.json")
    public_topics = str(public_data_dir / "topics")

    validation_args = [
        "--artifact",
        artifact,
        "--index-artifact",
        index_artifact,
        "--topics-dir",
        topics_dir,
        "--max-artifact-mb",
        str(args.max_artifact_mb),
        "--max-index-mb",
        str(args.max_index_mb),
        "--max-topic-file-mb",
        str(args.max_topic_file_mb),
        *(["--config", args.config, "--require-complete-config"] if args.require_complete_config else []),
    ]

    if args.validate_only:
        run([sys.executable, str(SCRIPT_DIR / "validate_static_data.py"), *validation_args])
        return

    if args.fast:
        args.skip_collect = True

    if not args.skip_collect:
        collect = [
            sys.executable,
            str(SCRIPT_DIR / "collect_openalex_data.py"),
            "--config",
            args.config,
            "--output-dir",
            args.raw_dir,
            "--cache-dir",
            args.cache_dir,
        ]
        if args.checkpoint_id:
            collect.extend(["--checkpoint-id", args.checkpoint_id])
        if args.topic:
            collect.extend(["--topic", args.topic])
        if args.max_works:
            collect.extend(["--max-works", str(args.max_works)])
        if args.missing_only:
            collect.append("--missing-only")
        if args.stale_below is not None:
            collect.extend(["--stale-below", str(args.stale_below)])
        if args.sort_by_raw_depth:
            collect.append("--sort-by-raw-depth")
        if args.limit_topics is not None:
            collect.extend(["--limit-topics", str(args.limit_topics)])
        if args.allow_unauthenticated_openalex:
            collect.append("--allow-unauthenticated")
        if args.min_interval is not None:
            collect.extend(["--min-interval", str(args.min_interval)])
        if args.max_attempts is not None:
            collect.extend(["--max-attempts", str(args.max_attempts)])
        if args.max_retry_wait is not None:
            collect.extend(["--max-retry-wait", str(args.max_retry_wait)])
        if not args.include_metadata:
            collect.append("--skip-metadata")
        run(collect)
        collection_status_path = Path(args.cache_dir) / "refresh_status.json"
        if args.checkpoint_id and not collection_status_path.exists():
            raise SystemExit("Checkpointed collection did not report a status.")
        if collection_status_path.exists():
            collection_status = json.loads(collection_status_path.read_text())
            if not collection_status.get("complete"):
                message = (
                    "OpenAlex collection did not complete; retaining the last complete published snapshot "
                    f"({collection_status.get('topicsCompleted', 0)}/{collection_status.get('topicsRequested', 0)} topics fetched)."
                )
                print(message, flush=True)
                if os.getenv("GITHUB_ACTIONS") == "true":
                    print(f"::warning title=OpenAlex refresh deferred::{message}", flush=True)
                report_outcome("deferred")
                return

    process = [
        sys.executable,
        str(SCRIPT_DIR / "process_openalex_data.py"),
        "--config",
        args.config,
        "--raw-dir",
        args.raw_dir,
        "--output-dir",
        args.processed_dir,
    ]
    if not args.require_complete_config:
        process.append("--skip-empty")
    if args.topic_artifacts:
        process.append("--topic-artifacts")
    run(process)

    evidence_args = ["--config", args.config, "--annual-evidence-dir", args.raw_dir] if not args.skip_collect else []
    run([sys.executable, str(SCRIPT_DIR / "validate_static_data.py"), *validation_args, *evidence_args])
    run(
        [
            sys.executable,
            str(SCRIPT_DIR / "sync_public_data.py"),
            "--source",
            artifact,
            "--target",
            args.public_artifact,
            "--index-source",
            index_artifact,
            "--index-target",
            public_index,
            "--topics-source",
            topics_dir,
            "--topics-target",
            public_topics,
        ]
    )
    run([sys.executable, str(SCRIPT_DIR / "generate_static_assets.py"), "--artifact", artifact, "--public-dir", args.public_dir])
    report_outcome("fresh")


if __name__ == "__main__":
    main()
