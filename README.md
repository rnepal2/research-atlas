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

Merges to `main` build and publish the site to GitHub Pages. The [refresh workflow](.github/workflows/refresh-data.yml) starts a weekly OpenAlex batch on `main` and checks daily at 07:17 UTC until the batch publishes. An already published batch uses no OpenAlex calls. A rate limit, temporary outage, or missing affiliated sample leaves the current site live; deferred runs save checksummed per-topic raw data and annual evidence so the next attempt can resume. GitHub's cache can be evicted; if it is missing, collection starts fresh. Batches are isolated by UTC week and calendar year, source/config fingerprint, and sample cap. Manual dispatch with the same options resumes the same batch. Only a complete, freshly validated batch publishes; never use `--skip-collect` to publish a resumed batch. The checkpoint cache contains only public OpenAlex records and checksums, never the API token, response cache, or logs. Deployments preserve an equal or newer published topic-profile snapshot.

The focused paper corpus has a separate, resumable backfill on `develop`. It is not part of the weekly production refresh or a claim of complete coverage. Its scope, budget, and publication gates are in the [acquisition guide](docs/focused-corpus.md). Raw records, API caches, and credentials are not committed.
