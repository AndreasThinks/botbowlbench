# Reproducing a league snapshot

Analytics explains the official standings. The match runner does not read snapshots. A missing `CURRENT` pointer hides the extra panels, not the game or its replay. Neither the fit nor the filtered views schedule matches.

## Inputs

Use a consistent copy of the league data directory (`bench.db`, `frames`, `transcripts`, `kaggle`) with this checkout's Kaggle results, or a folder containing `matches.jsonl` (one full match object per line), `kaggle.json` (an object with `results`), and the corresponding archives. Do not copy a running SQLite database without its journal: use the SQLite backup API. The export and database forms have different raw row hashes. Preserve the same source representation to reproduce an ID.

For each match ID the reader checks `frames/ID.frames`, `frames/ID.timeline.json` and `transcripts/ID.jsonl.gz`, or `kaggle/ID.zip` for the separate short-game pool. Gzip is detected from bytes. Keep raw inputs, logs, audit receipts and generated databases outside Git. Never publish the raw source directory.

## Build and verify

From the repository root with the benchmark dependencies installed, choose independent source and output paths. Pin the same Python, NumPy, numerical libraries and checkout for comparisons.

```sh
: "${SOURCE:?set source directory}" "${OUT:?set output directory}"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python -m bench.analytics audit --source "$SOURCE" --out "$OUT/audit"
python -m bench.analytics build --source "$SOURCE" --out "$OUT/staging" --workers 1 --resume
python -m bench.analytics verify --source "$SOURCE" --snapshot "$OUT/staging"
```

Inspect `audit/coverage.jsonl` and `audit/summary.json` before accepting a cut. A local sample without the full archive can check the rating fit, but it cannot establish league-wide possession coverage. Check the match counts, protocol, score parity and eligibility separately. `cutoff` is the newest included finish time, not the time the job ran.

`refresh` builds, verifies and switches the pointer in one locked operation. Use an isolated output directory for rehearsal. `--resume` reuses per-game checkpoints only for matching inputs and code. Summary calculations always run on the selected population when the snapshot changes. A changed source during verification invalidates the build. Never rename a partial stage into service. The previous generation is retained on promotion.

## Readback

Start with `/api/analytics/v1/manifest`, then request `rankings`, `models/ID`, `matches/ID` or `compare?a=ID&b=ID` under the same prefix. Pass `snapshot=HASH` on subsequent requests; a 409 means the cut changed, so restart the comparison. A 503 means no readable generation. `stale` warns of an ageing or failed refresh. There are no write endpoints.

Set `pool=main` and `view=overall`, `admissible`, `instrumented` or `provider_clean`. `pool=kaggle` accepts `overall` only. Its fit uses four-turn halves and is not a historical Kaggle submission score. Do not compare ratings across pools. Export `manifest`, `models`, `metrics`, `drives` and `dictionary` as `export/NAME.jsonl` with the same query parameters. Each line wraps the row in `data` with snapshot and selection metadata. Manifest exports are the selected games, not the list of archived games.

## Limits

The main league's fixture blocks reflect the schedule, not shared dice. A normal-approximation rank interval and a fixture-resampling result answer different questions. Neither removes adaptive opponent selection. Missing provider instrumentation is not equivalent to zero interventions. A legal command is not necessarily a successful play. Estimated success and turnover events alone cannot establish the realised dice, reroll decisions or modifiers; no luck score is published.
