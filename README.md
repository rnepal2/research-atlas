# Research Atlas

[Research Atlas](https://rnepal2.github.io/research-atlas/) explores AI research and its applications in medicine, biology, physics, chemistry, and materials science using [OpenAlex](https://openalex.org/) data. It brings together publication trends, a paper landscape, and sampled people and collaboration networks.

Publication trends are query-matched OpenAlex aggregates. The paper landscape and entity views use a bounded, partially collected corpus; they are not exhaustive rankings or a census of the selected fields. See [metric definitions](docs/METRIC_CONTRACTS.md) for interpretation.

## Run locally

```bash
cd frontend
npm ci
npm run dev
```

The checked-in snapshot needs no API key. To collect data locally, set `OPENALEX_API_KEY` in an ignored root `.env` file; never expose it through a `VITE_` variable.

## Validate

```bash
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests
python3 -m src.corpus.validate
npm --prefix frontend test
npm --prefix frontend run lint
GITHUB_PAGES=true npm --prefix frontend run build
```

## Data and deployment

Merges to `main` build and publish the site to GitHub Pages. The [refresh workflow](.github/workflows/refresh-data.yml) starts a weekly OpenAlex batch on `main` and checks daily at 07:17 UTC until the batch publishes. An already published batch uses no OpenAlex calls; both public data pointers must carry their respective matching batch IDs. A rate limit, temporary outage, or missing affiliated sample leaves the current site live; deferred runs save checksummed per-topic raw data and annual evidence so the next attempt can resume. GitHub's cache can be evicted; if it is missing, collection starts fresh. Batches are isolated by UTC week and calendar year, source/config fingerprint, and sample cap. Manual dispatch with the same options resumes the same batch. Only a complete, freshly validated batch publishes; never use `--skip-collect` to publish a resumed batch. The checkpoint cache contains only public OpenAlex records and checksums, never the API token, response cache, or logs. Deployments preserve equal or newer published topic-profile and research snapshots independently. The refresh verifies the exact public profile index, research manifest, annual trends, paper landscape, and profile batch marker after Pages publishes. If the current week’s profile batch is already live, the research refresh reuses it without another profile collection.

The public AI edition (the homepage, publication trends, and people/collaboration views) is refreshed in the same weekly batch. It uses the same OpenAlex structured query language for the 100 topic counts and 26 deduplicated scope totals and collects the newest source page per topic, retaining up to 50 locally eligible papers. It combines these recent observations with the checked-in historical anchor, preserves older observation dates, recomputes all maps, themes, authors and institutions from the same evidence, and atomically validates the new snapshot. On interruptions, separate checksummed observations resume within the batch. A completed release only changes after both layers validate. A source union that still violates its constituent bounds after a recheck is explicitly withheld (never replaced with a sum, zero, or stale data); the other verified series and current paper sample can still publish. The daily retry checks withheld scopes again without recollecting an already published profile batch. The rolling supplement is bounded; it is not a complete publication-window crawl, a historical record update feed, or a census. The shipped historical snapshots and the previous weekly release remain available; older rolling releases expire, and saved links offer the latest release if unavailable.

The exhaustive focused paper corpus has a separate, resumable backfill on `develop`. That development candidate is not part of the weekly production refresh or a claim of complete coverage. Its scope, budget, and publication gates are in the [acquisition guide](docs/focused-corpus.md). Raw records, API caches, and credentials are not committed.
