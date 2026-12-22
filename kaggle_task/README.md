# Kaggle Community Benchmark

`bot_bowl_task.py` is the notebook Kaggle runs. It clones this repo, installs what the engine needs, plays the model
against a fixed house model (`HOUSE` in the task file) and returns touchdowns scored minus conceded per game. The harness side is `bench/kaggle.py`.

```bash
pip install kaggle                     # KAGGLE_API_TOKEN in the environment
kaggle benchmarks quota                # what is left of the free model quota, in USD
kaggle benchmarks tasks push bot-bowl-vs-house-model -f kaggle_task/bot_bowl_task.py --wait
kaggle benchmarks tasks models         # model names
kaggle benchmarks tasks run bot-bowl-vs-house-model -m <model> --wait
```

- Every push plays the task once with Kaggle's default model (Gemini 3.8 Flash in December 2026), so it uses quota.
- Measured 2026-12-22, two short games (as many turns as one full game) against GPT-6.2 Sol, house model included:
  Gemini 3.8 Flash $1.61 and 48 minutes, Claude Haiku 5.5 $0.69 and 19 minutes. The house model is about $0.60 of
  each. The free quota is $10 a day and $100 a month.
- The "Kaggle benchmark task" GitHub Actions workflow runs the same commands with the `KAGGLE_API_TOKEN` secret.
- `kaggle benchmarks tasks publish` makes the task public, and its notebook too by default.
- `REF` in the task file picks the version of this repo. Pin it to a commit before publishing.
- Defaults: 2 games (one seed, home and away) of 2 x 4 turns. That is enough to test the setup, not to rank models:
  raise `GAMES` for that. `BOTBOWL_GAMES` and `BOTBOWL_TURNS` override them for local runs.
- A game cut short by Kaggle (quota, bad key, model unavailable) raises an error instead of returning a score.
- Every model calls the tools as JSON text, not through the API's own tool calling: GPT-6.2 Sol refuses tools on Model
  Proxy while it reasons, and forced tool calls switch Claude's thinking off.
- Scores aren't comparable with the site's ratings: games are shorter, there is one opponent, and Kaggle chooses how
  models are served.

## Replays

Each game is saved as `botbowl-data/replays/<match_id>.zip` in the run's output, also when it couldn't be scored
(`admissible: false`). `kaggle benchmarks tasks download bot-bowl-vs-house-model` fetches them. Inside:

- `match.json`: `format` (1), names, model ids, `scored_side`, `house_model` (null: the scripted bot), `git_sha`, score, seed, turns per half, times, stats and `meta`
- `frames.bin` and `timeline.json`: the site's own `.frames` and `.timeline.json` files (`bench/storage.py`)
- `events.jsonl`: the match feed, one `{ts, side, kind, payload}` per line, as in the site's `events` table
- `transcript.jsonl.gz`: the full transcript (`bench/transcript.py`)
