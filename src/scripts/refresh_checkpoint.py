"""Integrity checks for public-data-only, same-batch collection checkpoints."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

FILES = ("works.jsonl", "yearly_counts.json", "authors.jsonl", "institutions.jsonl", "sources.jsonl")
MARKER = "refresh-complete.json"


def topic_dir(root: Path, slug: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
        raise ValueError(f"Invalid topic slug: {slug!r}")
    return root / slug


def _manifest(path: Path, batch: str) -> dict:
    if path.is_symlink() or any((path / name).is_symlink() for name in FILES):
        raise ValueError("Checkpoint files must be regular files")
    return {"batch": batch, "files": {name: hashlib.sha256((path / name).read_bytes()).hexdigest()
                                    for name in FILES}}


def completed(path: Path, batch: str) -> bool:
    try:
        marker = path / MARKER
        return (not marker.is_symlink() and
                json.loads(marker.read_text()) == _manifest(path, batch))
    except (OSError, ValueError):
        return False


def mark_completed(path: Path, batch: str) -> None:
    temporary = path / (MARKER + ".tmp")
    temporary.write_text(json.dumps(_manifest(path, batch), sort_keys=True))
    os.replace(temporary, path / MARKER)


def has_affiliated_work(works: list[dict]) -> bool:
    return any(i.get("id") for w in works for a in w.get("authorships", [])
               for i in a.get("institutions", []))
