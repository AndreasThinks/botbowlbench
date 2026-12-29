# Replay review set

Public matches from 29 December 2026 snapshot. Frame indices are zero-based. First eight for development, next four reserved for independent checks, last one for Kaggle. Annotations refer to observed control and scoreboard changes, not reconstructions of unobserved actions. Main frames were individually downloaded and re-packed with zlib level 2; byte digests describe this copy only. Hash order: frames, transcript, timeline, or single Kaggle zip. A missing timeline digest means not downloaded. No private model text.

CI runs the portable raw-frame contract with and without confirmed control. For release, run `BOTBOWL_ANALYTICS_EVIDENCE=/path/to/frozen/source python -m pytest -q -o addopts= tests/bench/analytics` against this frozen export and its archives. Require all four archive checks to run locally, including score reconciliation on all 40 Kaggle replays. Keep the evidence outside Git.
