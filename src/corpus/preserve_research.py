"""Keep the latest public research release across code-only deployments."""
from __future__ import annotations

import argparse
import json
import re
import shutil
from datetime import datetime
from pathlib import Path


def manifest(root):
    return json.loads((root / 'research-manifest.json').read_text())


def restore(published, target):
    """Merge immutable directories, never move a pointer back in time."""
    live, built = manifest(published), manifest(target)
    if datetime.fromisoformat(live['processedAt']) >= datetime.fromisoformat(built['processedAt']):
        from src.corpus.validate import validate
        validate(published, live)
        shutil.copytree(published, target, dirs_exist_ok=True)
        print(f"Preserving public research snapshot {live['snapshot']}")
    else:
        # Retain prior immutable links even when the checked-in pointer is newer.
        for directory in (published / 'snapshots').iterdir():
            if directory.is_dir() and not (target / 'snapshots' / directory.name).exists():
                shutil.copytree(directory, target / 'snapshots' / directory.name)
        print(f"Using newer checked-in research snapshot {built['snapshot']}")


def prune(root, pinned, previous):
    """Keep repository-shipped history and the current/previous live releases."""
    current = manifest(root)['snapshot']
    keep = {*pinned, current, previous}
    for path in (root / 'snapshots').iterdir():
        if path.is_dir() and re.fullmatch(r'[a-f0-9]{16}', path.name) and path.name not in keep:
            shutil.rmtree(path)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('published', type=Path)
    parser.add_argument('target', type=Path)
    parser.add_argument('--prune', action='store_true')
    parser.add_argument('--pinned', nargs='*', default=[])
    parser.add_argument('--previous')
    args = parser.parse_args()
    if args.prune:
        prune(args.target, args.pinned, args.previous)
    else:
        restore(args.published, args.target)
