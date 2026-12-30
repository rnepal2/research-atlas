"""Verify the public Pages entry point serves the exact two release pointers."""
import argparse
import hashlib
import json
import time
import urllib.request
from pathlib import Path


def verify(base, dist, timeout=600, interval=15):
    manifest = json.loads((dist / 'research/research-manifest.json').read_text())
    paths = ('data/atlas-index.json', 'research/research-manifest.json', 'data/refresh-batch.txt',
             f"research/{manifest['base']}trends.json", f"research/{manifest['base']}landscape.json")
    expected = {p: hashlib.sha256((dist / p).read_bytes()).hexdigest() for p in paths}
    deadline = time.monotonic() + timeout
    while True:
        errors = []
        for path, digest in expected.items():
            try:
                req = urllib.request.Request(f'{base.rstrip("/")}/{path}?verify={time.time_ns()}',
                                             headers={'Cache-Control': 'no-cache', 'User-Agent': 'Research-Atlas-CI'})
                with urllib.request.urlopen(req, timeout=20) as response:
                    if hashlib.sha256(response.read()).hexdigest() != digest:
                        errors.append(f'{path} differs')
            except OSError as exc:
                errors.append(f'{path}: {exc}')
        if not errors:
            print('Verified public profile index, research manifest, annual trends, landscape and refresh batch.')
            return
        if time.monotonic() >= deadline:
            raise RuntimeError('Pages has not served the published release: ' + '; '.join(errors))
        print('Waiting for Pages: ' + '; '.join(errors), flush=True)
        time.sleep(interval)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True)
    parser.add_argument('--dist', type=Path, required=True)
    args = parser.parse_args()
    verify(args.base, args.dist)
