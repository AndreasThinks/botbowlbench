# Kaggle Community Benchmark

`bot_bowl_task.py` is the notebook Kaggle runs. It clones this repo, installs what the engine needs, plays the games the
model still needs and returns its rating. `bench/kaggle_pool.py` picks the opponents and fits the ratings;
`bench/kaggle.py` plays the games.

- The six `SEEDS` (five models and the free scripted bot) all play each other, home and away. Between two of the models,
  each one's run plays its home game.
- A model added later plays 5 opponents spread across the current ratings, home and away: always 10 games.
- A run can't see other runs, so the site keeps the games for all of them. `kaggle-sync.yml` uploads finished runs' games
  every half hour, the site rates them at once, and each run starts by reading them from `/api/kaggle/results`. If the
  site can't be reached the run stops, since it would otherwise pay to play stored games again.
- `results.jsonl` has the first games. They always count, with those on the site; nothing needs to be added to it.
- The number on Kaggle dates from the model's last run. Running it again when all its games are stored plays nothing,
  costs nothing and updates its rating.
- Claude Haiku 5.5's two games of 2026-12-22 are left out of `results.jsonl`: the harness rejected some of its calls over
  a missing bracket, which has been fixed since.

```bash
pip install kaggle                     # KAGGLE_API_TOKEN in the environment
kaggle benchmarks quota                # what is left of the free model quota, in USD
kaggle benchmarks tasks push botbowl-bench -f kaggle_task/bot_bowl_task.py --wait
kaggle benchmarks tasks models         # model names
kaggle benchmarks tasks run botbowl-bench -m <model> --wait
kaggle benchmarks tasks download botbowl-bench -o out
ADMIN_TOKEN=... python -m bench kaggle-import out --url https://botbowlbench.com   # uploads the new games
python -m bench.kaggle_pool            # prints the current ratings
```

- Every push also runs the task with Kaggle's default model (Gemini 3.8 Flash in December 2026). It also hides the
  earlier version's runs from `tasks download`, so make sure their games are on the site first.
- Measured 2026-12-22, per short game and side: Gemini 3.8 Flash $0.50, GPT-6.2 Sol $0.31, Claude Haiku 5.5 $0.03. A game
  took 8 to 25 minutes. The free quota is $10 a day and $100 a month, and both sides of a game are paid from it.
- The "Kaggle benchmark task" GitHub Actions workflow runs the same commands with the `KAGGLE_API_TOKEN` secret.
- `page.md` is the text of the public Kaggle page and `images/` its pictures, which Kaggle loads from `main`. Kaggle keeps
  the text per version: `python kaggle_task/update_page.py` writes it again, and the workflow does so after each push.
- The [benchmark page](https://www.kaggle.com/benchmarks/crimsoneer/botbowl-bench) is Kaggle's leaderboard on top of the
  task. Only its owner can edit it, in the browser: a new model needs "Add models" there, and after a push the task's
  "Update" button moves it to the new version.
- `kaggle benchmarks tasks publish` makes the task public, and its notebook too by default.
- The `kaggle-headless-v2` tag is a viewer-free snapshot of `68833a97621c8875856c8775a0ee8c64e7d27488`. It keeps the same engine, fixtures, stored results and model-visible reports. Only the viewer import and report lookup were replaced in the retained modules.
- `REF` in the task file pins the commit of this repo that runs play with. Change it only for a new version of the task.
- Games are 2 x 4 turns, half a full game. `BOTBOWL_TURNS` overrides that; each length has its own ratings.
- A game cut short by Kaggle (quota, bad key, model unavailable) raises an error instead of returning a score.
- Every model calls the tools as JSON text, not through the API's own tool calling: GPT-6.2 Sol refuses tools on Model
  Proxy while it reasons, and forced tool calls switch Claude's thinking off.
- Scores aren't comparable with the site's ratings: games are shorter and Kaggle chooses how models are served.

## New models

`kaggle-auto.yml` checks every three hours for models with unfinished games and for models Kaggle has started offering,
and runs one when the quota allows
(`bench/kaggle_auto.py`). It is off until the repository variable `KAGGLE_AUTO_ADD` is `on`.

- Only on a fresh daily quota ($9 of $10 left) and with $20 of the month kept back, one run at a time, at most 4 new
  models a calendar month. A run spends at most one day's quota; a model cut short by it finishes on the next days
  before another one starts.
- From a model's first games it estimates the cost of all 10. Over $25, or after 2 runs that added no game, the model is
  parked: the job fails, which GitHub emails, and nothing else is added until a person settles it.
- Models offered before it started are listed in `models.json` (`known`) and are only started by hand, for example from
  the task's page on Kaggle. A run that stops short is then finished like any other. Put a model in `skip` to keep it out.
- A model Kaggle refuses at once (Kimi K3.1 Pro on 2026-12-23: "not found") gets one try a day for a week.
- Repository variables `MAX_NEW_PER_MONTH`, `MAX_MODEL_USD`, `MIN_DAILY` and `MIN_MONTHLY` change the limits. "Run
  workflow" with "dry run" shows the decision without running anything.

## Replays

Each game is saved as `botbowl-data/replays/<match_id>.zip` in the run's output, also when it couldn't be scored
(`admissible: false`). `kaggle benchmarks tasks download botbowl-bench` fetches them. Inside:

- `match.json`: `format` (1), names, model ids, `scored_side` (the model whose run played the game), `git_sha`, score,
  seed, turns per half, times, stats and `meta`
- `frames.bin` and `timeline.json`: the site's own `.frames` and `.timeline.json` files (`bench/storage.py`)
- `events.jsonl`: the match feed, one `{ts, side, kind, payload}` per line, as in the site's `events` table
- `transcript.jsonl.gz`: the full transcript (`bench/transcript.py`)

## Community entries

`community_entry.py` is the notebook for community entries (bench/community.py, the site's /community page). Anyone
registers an entry on the site and gets this notebook back with it filled in, a token, and `REF` pinned to the site's
commit. They push it as a benchmark task on their own account, run it once on their own quota, publish it, and give the
site the notebook's address. An entry is one of:

- **Strategy notes** (up to 2,000 characters) for a model Kaggle serves.
- **Their own model**: a public Hugging Face repository, pinned to a commit, with merged `.safetensors` weights of up to
  24 GB. The notebook serves it with vLLM on its own GPU (`bench/own_model.py`). A pushed task runs without a GPU, so
  the entrant runs its notebook once more with one.
- **Their own bot**: Python with a function `act(view)`, on its own or asking a Kaggle model with `ask(prompt)`.
  `example_bot.py` is a start, and `python -m bench.bot_sandbox my_bot.py` plays it against the scripted bot at home.
  The bot runs in a separate, unprivileged process without network (`bench/bot_sandbox.py`). It sees what a model sees,
  acts through the same tools, and has the same limits. The site stores its text and never runs it.

How they are run and checked:

- Each entry has a Kaggle task of its own, `botbowl-<entry>`, so its notebook, with the token in it, stays private until
  the entrant publishes it after the run. (Entries registered before this used one shared task, `botbowl-bench-entry`.)
- The entry plays as `<model>+<entry>` (`bot+<entry>` for a bot without a model) against 5 of the benchmark's models
  spread across the ratings, home and away, with its notes in the system prompt, if any, and chat turned off. Its games never reach `results.jsonl` or the league.
- At the start of a run the notebook asks the site for a salt, which goes into every game's dice seed. Every request is
  counted, and only the first salt's games can be verified.
- The site verifies from Kaggle's own copies (`kaggle kernels pull/output <owner>/<notebook>/<version>`), never from an
  upload: the code cells must equal the notebook it gave out, Kaggle's run record must name the registered model, and
  every game's recorded actions (`actions.json` in each replay) are replayed through the engine to confirm its score.
- The server needs `COMMUNITY_ENTRIES=1` to take registrations, `COMMUNITY_OWN_MODELS=1` to take entrants' own models too,
  and Kaggle credentials (`KAGGLE_API_TOKEN`) to verify.
