# Kaggle Community Benchmark

`bot_bowl_task.py` is the notebook Kaggle runs. It clones this repo, installs what the engine needs, plays the model
against the scripted bot and returns touchdowns scored minus conceded per game. The harness side is `bench/kaggle.py`.

```bash
pip install kaggle                     # KAGGLE_API_TOKEN in the environment
kaggle benchmarks quota                # what is left of the free model quota, in USD
kaggle benchmarks tasks push bot-bowl-vs-scripted-bot -f kaggle_task/bot_bowl_task.py --wait
kaggle benchmarks tasks models         # model names
kaggle benchmarks tasks run bot-bowl-vs-scripted-bot -m <model> --wait
```

- Pushing probably runs the notebook once with Kaggle's default model, which would use some quota (not confirmed yet).
- `kaggle benchmarks tasks publish` makes the task public, and its notebook too by default.
- `REF` in the task file picks the version of this repo. Pin it to a commit before publishing.
- Defaults: 2 games (one seed, home and away) of 2 x 4 turns. That is enough to test the setup, not to rank models:
  raise `GAMES` for that. `BOTBOWL_GAMES` and `BOTBOWL_TURNS` override them for local runs.
- A game cut short by Kaggle (quota, bad key, model unavailable) raises an error instead of returning a score.
- Scores aren't comparable with the site's ratings: games are shorter, there is one opponent, and Kaggle chooses how
  models are served.
